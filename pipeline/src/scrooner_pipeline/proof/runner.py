"""Proof runner: shown cells -> their filing's FSN structure -> verdicts.

Dry run writes a JSONL report (one Proof.row() per cell) and prints verdict
counts; `write=True` upserts into analytics.cell_proof (migration 0114) when
the table exists. The page never reads this table until
proof.serve_proven_only@1 is ON, so writing proofs is evidence, not serving.

FSN quarters are read from `fsn_root` (downloaded from the fsn-notes bucket
on first use, proof/fsn.py). Cells whose filing falls in a quarter the bucket
does not hold (2024q1 onward as of 2026-10-31) come out UNCHECKED with that
reason, never blank.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import structlog

from scrooner_pipeline.common.rule_flags import OFF, rule_mode
from scrooner_pipeline.mapper.sector_templates import sic_group
from scrooner_pipeline.proof import independent
from scrooner_pipeline.proof.absent_parts import apply_absent_parts
from scrooner_pipeline.proof.derived_parts import apply_derived_parts
from scrooner_pipeline.proof.fsn import (
    DecompressError,
    FilingStructure,
    load_quarter,
    quarter_of,
    require_zstd,
)
from scrooner_pipeline.proof.fsn_db import load_filings
from scrooner_pipeline.proof.identities import (
    apply_identities,
    load_filing_checks,
    load_printed,
)
from scrooner_pipeline.proof.marker import mark_proved
from scrooner_pipeline.proof.note_debt import apply_note_only_debt
from scrooner_pipeline.proof.omitted_lines import apply_omitted_lines
from scrooner_pipeline.proof.perimeter import apply_perimeter
from scrooner_pipeline.proof.prove import (
    DETECTOR_VERSION,
    Shown,
    PROVEN,
    RULE_ID,
    UNCHECKED,
    Proof,
    prove_cell,
)
from scrooner_pipeline.proof.rules import (
    RULES,
    RULES_KEY,
    reproof_rules,
    rules_used,
    stale_rules,
    stored_rules,
)
from scrooner_pipeline.proof.shown import (
    HISTORY_FLOOR,
    group_by_accession,
    load_shown,
)

logger = structlog.get_logger()

_UPSERT = """
insert into analytics.cell_proof
    (company_id, data_point_name, period_grain, period_start, period_end, basis,
     shown_value, shown_tag, shown_accession, shown_source_fact_ids,
     position_value, position_tag, position_accession, position_source,
     fsn_set, fsn_stmt, fsn_line, fsn_label, fsn_calc_parent, position_is_expected_line,
     checks, verdict, reason_code, reason_text, rule_id, detector_version)
values
    (%(company_id)s, %(data_point_name)s, %(period_grain)s, %(period_start)s, %(period_end)s, %(basis)s,
     %(shown_value)s, %(shown_tag)s, %(shown_accession)s, %(shown_source_fact_ids)s,
     %(position_value)s, %(position_tag)s, %(position_accession)s, %(position_source)s,
     %(fsn_set)s, %(fsn_stmt)s, %(fsn_line)s, %(fsn_label)s, %(fsn_calc_parent)s, %(position_is_expected_line)s,
     %(checks)s::jsonb, %(verdict)s, %(reason_code)s, %(reason_text)s, %(rule_id)s, %(detector_version)s)
on conflict (company_id, data_point_name, period_grain, period_start, period_end, basis, rule_id) do update set
    shown_value = excluded.shown_value, shown_tag = excluded.shown_tag, shown_accession = excluded.shown_accession,
    shown_source_fact_ids = excluded.shown_source_fact_ids, position_value = excluded.position_value,
    position_tag = excluded.position_tag, position_accession = excluded.position_accession,
    position_source = excluded.position_source, fsn_set = excluded.fsn_set, fsn_stmt = excluded.fsn_stmt,
    fsn_line = excluded.fsn_line, fsn_label = excluded.fsn_label, fsn_calc_parent = excluded.fsn_calc_parent,
    position_is_expected_line = excluded.position_is_expected_line, checks = excluded.checks,
    verdict = excluded.verdict, reason_code = excluded.reason_code, reason_text = excluded.reason_text,
    detector_version = excluded.detector_version, proved_at = now()
"""


def _json_default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    raise TypeError(type(o))


class StructureCache:
    """FSN structures per accession, loading each quarter once for all the
    accessions that fall in it. Quarters missing from the bucket are remembered."""

    def __init__(
        self,
        fsn_root: Path,
        conn: psycopg.Connection | None = None,
        source: str = "files",
    ):
        """source 'db' (needs conn) reads each company's filings from schema fsn (proof/fsn_db.py); a filing the
        store does not hold falls back to the quarter files and is logged and counted in `fallbacks`."""
        if source not in ("db", "files"):
            raise ValueError(f"fsn source must be db or files, not {source!r}")
        if source == "db" and conn is None:
            raise ValueError("the db fsn source needs a connection")
        self.conn = conn
        self.source = source
        self.company: str = ""  # the cik being proved, for the fallback log
        self.fallbacks: list[tuple[str, str, str]] = []  # (cik, accession, quarter)
        self.fsn_root = fsn_root
        self.loaded: dict[str, dict[str, FilingStructure]] = {}
        self.missing_quarters: set[str] = set()
        self.dims_loaded: set[tuple[str, str]] = (
            set()
        )  # (quarter, adsh) loaded with dimensional rows

    def get_many(
        self, by_quarter: dict[str, set[str]], dims: bool = False
    ) -> dict[str, FilingStructure]:
        """dims=True also loads the dimensional num rows (dim.tsv.zst) for member claims; a quarter whose dim file
        is not in the bucket keeps its plain structure, so member parts stay UNCHECKED and plain cells are untouched."""
        out: dict[str, FilingStructure] = {}
        for q, accs in sorted(by_quarter.items()):
            # a quarter the bucket lacks (one filing of one company, filed after the latest set) only closes the FILE
            # path: a filing the store holds (EDGAR-built, fsn.filing) is still read from the database. Skipping the
            # whole quarter hid every later company's stored 2026m11 filing as "not in the bucket yet" (2026-11-29).
            quarter_closed = q in self.missing_quarters
            have = self.loaded.setdefault(q, {})
            need = {a for a in accs if a not in have}
            if dims:
                need |= {
                    a for a in accs if a in have and (q, a) not in self.dims_loaded
                }
            if need and self.source == "db":
                assert self.conn is not None
                got_db = load_filings(self.conn, need, with_dims=dims)
                have.update(got_db)
                if dims:
                    self.dims_loaded.update((q, a) for a in got_db)
                need = need - set(got_db)
                for a in sorted(need):
                    self.fallbacks.append((self.company, a, q))
                    logger.warning(
                        "cell_proof.fsn_db_fallback_to_files",
                        cik=self.company,
                        accession=a,
                        quarter=q,
                    )
            if need and not quarter_closed:
                try:
                    got = None
                    if dims:
                        try:
                            got = load_quarter(self.fsn_root, q, need, with_dims=True)
                            self.dims_loaded.update((q, a) for a in need)
                        except FileNotFoundError:
                            got = None  # no dim file: plain structure below, member parts UNCHECKED
                    if got is None:
                        got = load_quarter(self.fsn_root, q, need)
                    have.update(got)
                except FileNotFoundError:
                    self.missing_quarters.add(q)
                    logger.warning("cell_proof.fsn_quarter_missing", quarter=q)
                    continue
            out.update({a: have[a] for a in accs if a in have})
        return out


def _filing_dates(conn: psycopg.Connection, accessions: list[str]) -> dict[str, date]:
    """accession -> filing date. core.filing first; a filing it lacks falls back to the FSN store's own date
    (fsn.filing.filed). A successor company's predecessor-CIK filings (APO, BG, CI, APA, PSKY ...: new holding
    company, old registrant) sit in fsn.filing under the successor's company id but not in core.filing, so
    without the fallback their cells had no quarter and read "no FSN structure for the shown accession"."""
    if not accessions:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "select accession_number, filing_date from core.filing where accession_number = any(%s)",
            (accessions,),
        )
        out = {a: d for a, d in cur.fetchall() if d}
        rest = [a for a in accessions if a not in out]
        if rest:
            cur.execute(
                "select accession, filed from fsn.filing where accession = any(%s)",
                (rest,),
            )
            out.update({a: d for a, d in cur.fetchall() if d})
        return out


def _own_filing_loader(
    conn: psycopg.Connection,
    cache: StructureCache,
    structures: dict[str, FilingStructure],
    dims: bool,
):
    """accession -> its FilingStructure from the same store (FilingStructure.load_filing): a component sum handed
    another filing's structure reads its parts from the shown value's own filing. None when the store lacks it."""

    def load(adsh: str) -> FilingStructure | None:
        if adsh in structures:
            return structures[adsh]
        filed = _filing_dates(conn, [adsh]).get(adsh)
        if filed is None:
            return None
        got = cache.get_many({quarter_of(filed): {adsh}}, dims=dims).get(adsh)
        if got is not None:
            got.load_filing = load
            structures[adsh] = got
        return got

    return load


def _nearest_filing(
    periodic: list[tuple], target: date, exclude: str, not_after: date | None = None
) -> tuple[str, date] | None:
    """(accession, filing_date) of the periodic filing whose period of report is within 10 days of `target`: the
    closest, then the latest filed; `not_after` drops later filings."""
    near = [
        (abs((por - target).days), -fdate.toordinal(), acc, fdate)
        for acc, por, fdate in periodic
        if acc != exclude
        and abs((por - target).days) <= 10
        and (not_after is None or fdate <= not_after)
    ]
    if not near:
        return None
    best = min(near)
    return best[2], best[3]


_CONTINUING = "ContinuingOperations"


def _with_total_element(
    prior: FilingStructure, tags: tuple[str, ...]
) -> FilingStructure | None:
    """The prior-quarter filing with its cash-flow TOTAL line also readable under the ...ContinuingOperations element a
    later filing uses for the same line. Only when it has no discontinued-operations cash flow and never uses that
    element itself (then total = continuing). None when nothing applies. Pure."""
    face = {pre.tag for pre in prior.pre if pre.stmt == "CF"}
    if any("DiscontinuedOperations" in t for t in face):
        return None
    alias = {
        t.removesuffix(_CONTINUING): t
        for t in tags
        if t.startswith("NetCashProvidedByUsedIn")
        and t.endswith(_CONTINUING)
        and t.removesuffix(_CONTINUING) in face
        and not any(k[0] == t for k in prior.num)
    }
    if not alias:
        return None
    num = prior.num.copy()
    for (tag, d, q), values in prior.num.items():
        if tag in alias:
            num[(alias[tag], d, q)] = values
    return replace(prior, num=num)


def _other_prior(p: Proof, source: str, accession: str) -> Proof:
    """Rule prior_quarter_vintage: record that the prior year-to-date came from another filing or element."""
    p.checks["prior_vintage"] = {
        "status": "n/a",
        "source": source,
        "accession": accession,
    }
    return p


def with_own_filing(
    conn: psycopg.Connection, company_id: int, shown: list[Shown]
) -> list[Shown]:
    """Component claims learn their period's own periodic filing (the earliest filed one of that period of report):
    prove_component reads signs there when the shown value's filing states none."""
    if not any(s.claim is not None and s.claim.kind == "component" for s in shown):
        return shown
    periodic = conn.execute(
        "select accession_number, period_of_report, filing_date from core.filing "
        "where company_id = %s and form in ('10-K', '10-Q', '10-KT', '10-QT') and period_of_report is not null",
        (company_id,),
    ).fetchall()
    out = []
    for s in shown:
        if s.claim is not None and s.claim.kind == "component":
            own = [
                (fdate, acc)
                for acc, por, fdate in periodic
                if abs((por - s.period_end).days) <= 10
            ]
            if own:
                s = replace(s, own_filing=min(own)[1])
        out.append(s)
    return out


def prove_company(
    conn: psycopg.Connection,
    company_id: int,
    cache: StructureCache,
    floor: date | None = None,
) -> list[Proof]:
    shown = (
        load_shown(conn, company_id, floor=floor)
        if floor
        else load_shown(conn, company_id)
    )
    shown = with_own_filing(conn, company_id, shown)
    groups = group_by_accession(shown)
    accs = [a for a in groups if a]
    fdates = _filing_dates(conn, accs)
    by_quarter: dict[str, set[str]] = defaultdict(set)
    for a in accs:
        if a in fdates:
            by_quarter[quarter_of(fdates[a])].add(a)
    # derived quarters need the PRIOR quarter's filing too (its year-to-date line), and so does every quarter cell:
    # a quarter column the face does not print is proven by subtraction from the printed year-to-date inputs
    prior_for: dict[tuple[str, date], str] = {}
    comparative_for: dict[tuple[str, date], str] = {}
    if any(s.period_grain == "Q" for s in shown):
        with conn.cursor() as cur:
            cur.execute(
                "select accession_number, period_of_report, filing_date from core.filing "
                "where company_id = %s and form in ('10-K', '10-Q', '10-K/A', '10-Q/A') and period_of_report is not null",
                (company_id,),
            )
            periodic = cur.fetchall()
        por_of = {acc: (por, fdate) for acc, por, fdate in periodic}
        for s in shown:
            if s.period_grain != "Q":
                continue
            prior_end = s.period_start - timedelta(days=1)
            best = _nearest_filing(periodic, prior_end, s.accession)
            if best is not None:
                prior_for[(s.accession, s.period_start)] = best[0]
                fdates[best[0]] = best[1]
                by_quarter[quarter_of(best[1])].add(best[0])
            # a quarter shown from a comparative column (a filing about a year after it): the prior year-to-date of
            # the same vintage is the comparative of the filing one year after the prior quarter (restated figures,
            # or an element the original prior filing did not use)
            own = por_of.get(s.accession)
            if own is None or (own[0] - s.period_end).days <= 300:
                continue
            comp = _nearest_filing(
                periodic, prior_end + timedelta(days=365), s.accession, own[1]
            )
            if comp is not None:
                comparative_for[(s.accession, s.period_start)] = comp[0]
                fdates[comp[0]] = comp[1]
                by_quarter[quarter_of(comp[1])].add(comp[0])
    wants_dims = any(
        s.claim is not None and any("[" in t for _sg, t in s.claim.parts) for s in shown
    )
    structures = cache.get_many(by_quarter, dims=wants_dims)
    load = _own_filing_loader(conn, cache, structures, wants_dims)
    for st in structures.values():
        st.load_filing = load
    proofs: list[Proof] = []
    for acc, cells in groups.items():
        structure = structures.get(acc) if acc else None
        q = quarter_of(fdates[acc]) if acc in fdates else None
        for s in cells:
            prior = (
                structures.get(prior_for.get((acc, s.period_start), ""))
                if s.period_grain == "Q"
                else None
            )
            p = prove_cell(s, structure, q, prior)
            comp = (
                structures.get(comparative_for.get((acc, s.period_start), ""))
                if s.period_grain == "Q"
                else None
            )
            if p.verdict == UNCHECKED and comp is not None:
                again = prove_cell(s, structure, q, comp)
                if again.verdict == PROVEN:
                    p = _other_prior(again, "comparative", comp.adsh)
            # no prior year-to-date of the same vintage: the ORIGINAL prior filing's total line, when the element alone
            # differs (MKTX 2016). Its verdict stands either way: a value mixing vintages does not subtract
            if p.verdict == UNCHECKED and s.is_derived and prior is not None:
                total = _with_total_element(prior, s.tags)
                if total is not None:
                    again = prove_cell(s, structure, q, total)
                    p = _other_prior(again, "total_element", total.adsh)
            if structure is None and acc and q in cache.missing_quarters:
                p.reason_text = f"FSN quarter {q} is not in the fsn-notes bucket yet"
            proofs.append(p)
    return proofs


def write_proofs(conn: psycopg.Connection, proofs: list[Proof]) -> int:
    rows = []
    for p in proofs:
        r = p.row()
        r["checks"] = json.dumps(r["checks"], default=_json_default)
        rows.append(r)
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(_UPSERT, rows)
        mark_proved(cur, [r["company_id"] for r in rows])
    return len(rows)


class OlderProofCode(RuntimeError):
    """The stored proofs were written by newer proof code than this checkout."""


def unknown_stored_rules(conn: psycopg.Connection, company_id: int) -> list[str]:
    """Rule ids recorded on the company's stored proof rows that this code's registry does not know. One indexed read."""
    rows = conn.execute(
        "select distinct jsonb_object_keys(checks->'rules') from analytics.cell_proof "
        "where company_id = %s and rule_id = %s and jsonb_typeof(checks->'rules') = 'object'",
        (company_id, RULE_ID),
    ).fetchall()
    return sorted(r[0] for r in rows if r[0] not in RULES)


def resolver_debt_flags(cik: str) -> dict[Any, str]:
    """{period_end: flags} of the company's served total_debt resolver rows (the latest file wins): the finance-lease
    location answer the resolver read from the instance (common/debt_perimeter), for the perimeter post-pass."""
    from scrooner_pipeline.mapper import structural_direct as sd

    path = sd.resolver_path()
    if path is None:
        return {}
    best: dict[Any, Any] = {}
    for c in sd.claims_for(path, str(cik).zfill(10)):
        if c.data_point != "total_debt":
            continue
        b = best.get(c.period_end)
        if b is None or (c.file_rank, c.filed, c.accession) >= (
            b.file_rank,
            b.filed,
            b.accession,
        ):
            best[c.period_end] = c
    return {k: c.flags for k, c in best.items()}


def refuse_older_code(conn: psycopg.Connection, company_id: int) -> None:
    """A write from a checkout OLDER than the code that wrote the stored rows would put back verdicts a newer rule fixed:
    ORCL cost_of_revenue FY2024 was PROVEN at 08:08Z (identity_costs_and_expenses v1) and rewritten DISAGREE at 08:10Z by
    proof code without that rule (its record {identities, text_stated} names no such rule; 2026-11-29). A stored rule this
    registry does not know means this code is behind: refuse the company's write (the run logs it as errored)."""
    unknown = unknown_stored_rules(conn, company_id)
    if unknown:
        raise OlderProofCode(
            f"stored proofs of company {company_id} used rules this code does not know {unknown}: "
            "the checkout is older than the code that wrote them; run from current main"
        )


def fresh_rules_moved(
    stored: dict[str, int] | None, shown: Any, fresh_checks: dict[str, Any]
) -> set[str]:
    """Rules the fresh proof used at a version the stored row did not run (a legacy row ran each at its
    legacy_version). Pure."""
    used = rules_used(shown, fresh_checks)
    eff = (
        dict(stored)
        if stored is not None
        else {rid: RULES[rid].legacy_version for rid in used}
    )
    return {rid for rid, v in used.items() if eff.get(rid) != v}


# checks keys that do not move a row on their own: the rule record (compared by reproof_rules) and the claim, which says
# where the expected line came from (about 700 rows per company differ only there since company_tag_map.select)
_NOT_A_RESULT = (RULES_KEY, "claim")


def _result_checks(checks: dict[str, Any]) -> dict[str, Any]:
    """The checks that are a result, as jsonb gives them back (Decimal and date as text, tuple as list)."""
    out = json.loads(json.dumps(checks, default=_json_default))
    return {k: v for k, v in out.items() if k not in _NOT_A_RESULT}


def result_moved(
    p: Proof, verdict: str, reason_code: str | None, checks: dict
) -> list[str]:
    """What of the fresh proof differs from the stored row's result, with unchanged rules and value: the proof's INPUTS
    moved (a refreshed fsn.filing_check row, a new filing copy). Empty = the row already says this. Pure."""
    out = []
    if verdict != p.verdict:
        out.append("verdict_changed")
    if reason_code != p.reason_code:
        out.append("reason_code_changed")
    # the independent reading is an observation of the same value: a proof run without the flag does not rewrite a row
    # just to drop it (the orchestrator's dry run and an unflagged run would otherwise take turns on every row)
    if independent.RULE_KEY not in p.checks:
        checks = {k: v for k, v in checks.items() if k != independent.RULE_KEY}
    if _result_checks(checks) != _result_checks(p.checks):
        out.append("checks_changed")
    return out


def scope_proofs(
    conn: psycopg.Connection,
    company_id: int,
    proofs: list[Proof],
    floor: date | None = None,
) -> tuple[list[Proof], list[tuple[int, dict[str, int]]], int, Counter]:
    """Rule-scoped re-prove (ONE-PATH step 1). Split a company's fresh proofs against its stored rows:
    to_write  cells with no stored row, a row of another floor version, or a row whose judged value or filing, rules
              (reproof_rules), verdict, reason_code or checks (claim aside) moved (result_moved);
    to_stamp  (row id, rule record) of unselected LEGACY rows (no record yet): their verdict stands, the record is added;
    kept      unselected rows that already carry a current record (untouched);
    why       count of the rules or changes that selected cells.
    The proofs are all computed (identities need the whole period); only the writes are scoped, so a selected cell's
    verdict is exactly what a full re-prove writes."""
    stored: dict[tuple, tuple] = {}
    for rid, name, grain, start, end, dv, checks, *judged in conn.execute(
        """select id, data_point_name, period_grain, period_start, period_end, detector_version, checks,
                  shown_value, shown_accession, verdict, reason_code
           from analytics.cell_proof
           where company_id = %s and basis = 'latest' and rule_id = %s and period_end >= %s""",
        (company_id, RULE_ID, floor or HISTORY_FLOOR),
    ).fetchall():
        stored[(name, grain, start, end)] = (rid, dv, checks or {}, *judged)
    to_write: list[Proof] = []
    to_stamp: list[tuple[int, dict[str, int]]] = []
    kept = 0
    why: Counter = Counter()
    for p in proofs:
        s = p.shown
        row = stored.get(
            (s.data_point_name, s.period_grain, s.period_start, s.period_end)
        )
        if row is None or row[1] != DETECTOR_VERSION:
            to_write.append(p)
            why["no_current_floor_row"] += 1
            continue
        rid, _dv, checks, value, accession, verdict, reason_code = row
        # the stored verdict judged another value or filing (the mapper re-served the cell since: VZ/PG parent equity
        # PROVEN on 2026-11-29 for the including-NCI total while the derived parent equity is served since
        # 2026-12-07): its rules did not move, but it is no verdict on the shown value, so the cell is written again
        if (
            (value is None) != (s.value is None)
            or (value is not None and Decimal(value) != s.value)
            or (accession or None) != (s.accession or None)
        ):
            to_write.append(p)
            why["shown_value_changed"] += 1
            continue
        rec = stored_rules(checks)
        reasons = reproof_rules(rec, s, checks)
        # a rule the FRESH proof ran that the stored row did not run at that version (a new check-key rule such as
        # identity_costs_and_expenses: its key exists only in the fresh checks, so the stored checks never name it)
        reasons = sorted(set(reasons) | fresh_rules_moved(rec, s, p.checks))
        # same value and rules, another result: the proof's inputs moved (stale filer_arithmetic_fails rows judged from
        # fsn.filing_check rows that the checks refresh has since passed were never rewritten)
        reasons = reasons or result_moved(p, verdict, reason_code, checks)
        if reasons:
            to_write.append(p)
            why.update(reasons)
        elif rec is None:
            to_stamp.append((rid, rules_used(s, checks)))
        else:
            kept += 1
    return to_write, to_stamp, kept, why


def stamp_rules(
    conn: psycopg.Connection, stamps: list[tuple[int, dict[str, int]]]
) -> int:
    """Add the rule record to legacy rows whose rules are unchanged. Touches only checks->'rules'; verdict, value and
    proved_at stay as they were."""
    rows = [{"id": i, "rec": json.dumps(r)} for i, r in stamps]
    with conn.transaction(), conn.cursor() as cur:
        for k in range(0, len(rows), 5000):
            cur.executemany(
                "update analytics.cell_proof set checks = jsonb_set(coalesce(checks, '{}'::jsonb), "
                f"'{{{RULES_KEY}}}', %(rec)s::jsonb) where id = %(id)s and not (checks ? '{RULES_KEY}')",
                rows[k : k + 5000],
            )
    return len(rows)


def purge_unserved(
    conn: psycopg.Connection,
    company_id: int,
    proofs: list[Proof],
    floor: date | None = None,
) -> int:
    """A PROVEN or UNCHECKED verdict belongs to a served value. After a company's proofs are written, the rows of
    that company in the proof's window whose cell is no longer served (the mapper held or removed it since: NFLX
    total_debt 2015 stayed PROVEN after the era guard unserved it) are deleted. DISAGREE rows stay (the mapper's
    proof guard reads them to keep a wrong value held) and NOT_PRESENTED rows stay (a stored reason for a blank).
    Returns the number of rows deleted."""
    served = {
        (
            p.shown.data_point_name,
            p.shown.period_grain,
            p.shown.period_start,
            p.shown.period_end,
        )
        for p in proofs
    }
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """select id, data_point_name, period_grain, period_start, period_end
               from analytics.cell_proof
               where company_id = %s and basis = 'latest' and rule_id = %s
                 and verdict in ('PROVEN', 'UNCHECKED') and period_end >= %s""",
            (company_id, RULE_ID, floor or HISTORY_FLOOR),
        )
        stale = [r[0] for r in cur.fetchall() if tuple(r[1:]) not in served]
        for i in range(0, len(stale), 5000):
            cur.execute(
                "delete from analytics.cell_proof where id = any(%s)",
                (stale[i : i + 5000],),
            )
        if stale:
            mark_proved(cur, [company_id])
    return len(stale)


def stale_companies(
    conn: psycopg.Connection, company_ids: list[int], floor: date | None = None
) -> dict[int, Counter]:
    """Read-only: the companies holding a floor-version proof row whose recorded rules moved version (or that has no
    record yet), with the count per moved rule. After a rule bump these are exactly the companies a rule-scoped
    `run --write` must touch; every other company's verdicts are current. Reads only checks->'rules' (small)."""
    out: dict[int, Counter] = {}
    for i in range(0, len(company_ids), 50):
        for cid, rec in conn.execute(
            f"""select company_id, checks->'{RULES_KEY}'
               from analytics.cell_proof
               where company_id = any(%s) and basis = 'latest' and rule_id = %s and detector_version = %s
                 and period_end >= %s""",
            (
                company_ids[i : i + 50],
                RULE_ID,
                DETECTOR_VERSION,
                floor or HISTORY_FLOOR,
            ),
        ).fetchall():
            why = stale_rules({RULES_KEY: rec} if isinstance(rec, dict) else {})
            if why:
                out.setdefault(cid, Counter()).update(why)
    return out


def table_exists(conn: psycopg.Connection) -> bool:
    with conn.cursor() as cur:
        cur.execute("select to_regclass('analytics.cell_proof')")
        return cur.fetchone()[0] is not None


def run(
    conn: psycopg.Connection,
    ciks: set[str],
    *,
    fsn_root: Path,
    report_path: Path | None = None,
    write: bool = False,
    floor: date | None = None,
    fsn_source: str = "db",
    scoped: bool = False,
    only_stale: bool = False,
) -> dict[str, Any]:
    # reads run in autocommit: one transaction across companies and FSN downloads held
    # AccessShareLocks on canonical_fact for 19 min and blocked a migration ALTER (2026-11-01)
    require_zstd()  # fail before any work; a missing tool must not degrade to UNCHECKED
    conn.commit()
    conn.autocommit = True
    conn.execute("set idle_in_transaction_session_timeout = '2min'")
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id, sic_code from core.company where cik = any(%s)",
            (sorted(ciks),),
        )
        found = cur.fetchall()
    ids = {cik: company_id for cik, company_id, _ in found}
    groups = {
        cik: sic_group(cik, int(sic) if (sic or "").strip().isdigit() else None)
        for cik, _, sic in found
    }
    if write and not table_exists(conn):
        raise RuntimeError(
            "analytics.cell_proof does not exist (migration 0114 not applied); use the report instead"
        )
    cache = StructureCache(fsn_root, conn, fsn_source)
    totals: dict[str, Any] = {"companies": 0, "cells": 0, "errored": 0}
    # --only-stale: prove only the companies holding a proof row at an older rule version (a rule bump); a company
    # whose rows are all current is skipped without loading a filing
    stale = stale_companies(conn, sorted(ids.values()), floor) if only_stale else None
    if stale is not None:
        totals["stale_rules"] = dict(sum(stale.values(), Counter()).most_common())
        totals["skipped_current"] = 0
    verdicts: Counter = Counter()
    identity_breaks: Counter = Counter()
    reasons: Counter = Counter()
    per_company: dict[str, dict[str, int]] = {}
    scope_why: Counter = Counter()
    report = report_path.open("a") if report_path else None
    try:
        for cik in sorted(ciks):
            company_id = ids.get(cik)
            if company_id is None:
                continue
            if stale is not None and company_id not in stale:
                totals["skipped_current"] += 1
                continue
            totals["companies"] += 1
            cache.company = cik
            try:
                proofs = prove_company(conn, company_id, cache, floor)
                structures = {
                    a: st
                    for by_acc in cache.loaded.values()
                    for a, st in by_acc.items()
                }
                # a component part the shown filing presents on no face contributes nothing (rule
                # component_part_not_presented); before the identities, which then judge the cell like any other
                apply_absent_parts(proofs, structures)
                # identities over the served values, after the per-cell proof and before the upsert
                id_counts = apply_identities(
                    proofs,
                    load_printed(conn, company_id, floor or HISTORY_FLOOR),
                    structures,
                    load_filing_checks(conn, company_id),
                )
                identity_breaks.update(id_counts)
                apply_perimeter(  # total_debt perimeter (audit R07)
                    proofs, structures, resolver_flags=resolver_debt_flags(cik)
                )
                # a left-out line keeps a total open (X252)
                apply_omitted_lines(proofs, structures)
                # an unread note print is no pass
                apply_note_only_debt(proofs, structures)
                # the independent reading (flag proof.independent_reading@1, default off), before derived parts so a
                # derived cell is composed from the parts' final verdicts, and again after for the cells it proves
                reading_mode = rule_mode(independent.FLAG)
                reading = Counter(
                    independent.apply_independent(
                        proofs, structures, reading_mode, groups[cik]
                    )
                )
                # derived FY/instant cells from their parts, after every part's verdict is final (rule derived_parts)
                totals["derived_parts_proven"] = totals.get(
                    "derived_parts_proven", 0
                ) + apply_derived_parts(proofs, structures)
                reading.update(
                    independent.apply_independent(
                        proofs, structures, reading_mode, groups[cik]
                    )
                )
                if reading_mode != OFF:
                    totals["independent_reading"] = dict(
                        Counter(totals.get("independent_reading", {})) + reading
                    )
                if write and proofs:
                    refuse_older_code(conn, company_id)
                    if scoped:
                        to_write, to_stamp, kept, why = scope_proofs(
                            conn, company_id, proofs, floor
                        )
                        write_proofs(conn, to_write)
                        stamp_rules(conn, to_stamp)
                        for k, v in (
                            ("rewritten", len(to_write)),
                            ("stamped", len(to_stamp)),
                            ("kept", kept),
                        ):
                            totals[k] = totals.get(k, 0) + v
                        scope_why.update(why)
                    else:
                        write_proofs(conn, proofs)
                if write:
                    totals["purged_unserved"] = totals.get(
                        "purged_unserved", 0
                    ) + purge_unserved(conn, company_id, proofs, floor)
                    # the serving rows follow the new proofs (0143; a no-op while the table does not exist).
                    # Imported here: cell_display_state imports top100_coverage, which imports proof modules.
                    from scrooner_pipeline.mapper import cell_display_state as cds

                    totals["served_rows"] = totals.get("served_rows", 0) + sum(
                        cds.refresh_shown_cell_store(conn, [company_id]).values()
                    )
            except DecompressError:
                raise  # abort the whole run; never mark cells UNCHECKED for a broken tool
            except Exception as exc:  # noqa: BLE001
                totals["errored"] += 1
                logger.error(
                    "cell_proof.company_failed", cik=cik, error=repr(exc)[:200]
                )
                conn.rollback()
                continue
            c = Counter(p.verdict for p in proofs)
            per_company[cik] = dict(c)
            verdicts.update(c)
            reasons.update(p.reason_code for p in proofs if p.reason_code)
            totals["cells"] += len(proofs)
            if report is not None:
                for p in proofs:
                    report.write(
                        json.dumps({"cik": cik, **p.row()}, default=_json_default)
                        + "\n"
                    )
    finally:
        if report is not None:
            report.close()
    totals["verdicts"] = dict(verdicts)
    totals["identity_breaks"] = dict(identity_breaks)
    totals["reasons"] = dict(reasons.most_common())
    if scoped:
        totals["scope_reasons"] = dict(scope_why.most_common())
    totals["fsn_source"] = fsn_source
    totals["fsn_db_fallbacks"] = len(cache.fallbacks)
    totals["fsn_quarters_missing"] = sorted(cache.missing_quarters)
    totals["per_company"] = per_company
    logger.info(
        "cell_proof.done", **{k: v for k, v in totals.items() if k != "per_company"}
    )
    return totals
