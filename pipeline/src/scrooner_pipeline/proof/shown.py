"""Source (a) of the proof: the cell as production shows it.

A displayed statement cell is an analytics.canonical_fact row of one of the 24
statement-line concepts (analytics.statement_line). Its provenance is the
source_fact_ids array: the core.fact rows behind it give the XBRL tag(s) and
the filing (accession) the value was taken from, and whether it is derived
(Q4 / interim subtraction). The proof is then made against THAT filing's
structure (proof/fsn.py), so a and b are tied to the same document.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal

from typing import Any

import psycopg

from scrooner_pipeline.common.authority import (
    FaceIndex,
    face_column_eligible,
    load_face_indexes,
    absent_part_is_zero,
    load_debt_perimeter,
    load_interim_face,
    latest_complete_filing,
    latest_eligible,
    load_calc_parents,
    load_calc_ties,
)
from scrooner_pipeline.common import debt_perimeter as dp
from scrooner_pipeline.common import filer_xbrl_errors as fxe
from scrooner_pipeline.common import fsn_dropped_facts as fdf
from scrooner_pipeline.common.fsn_dates import era_holds, fsn_end_matches
from scrooner_pipeline.common.presentation_scale import company_presentation_scale
from scrooner_pipeline.proof.fsn import fsn_ddate
from scrooner_pipeline.proof.identities import failing_unlifted, load_filing_checks
from scrooner_pipeline.proof.prove import EXPECTED, Claim, Shown

HISTORY_FLOOR = date(2015, 1, 1)


# one company_tag_map row that can drive a claim: (id, decision, stmt, tag, concept, parent, sign,
# era_from, era_to[, rule_id]); the rule_id (index 9) is optional in tests
MapRow = tuple[Any, ...]
STRUCTURAL_RULE_PREFIX = "company_tag_map.structural"


def is_structural(r: MapRow) -> bool:
    """A row written by the structural resolver (the filing's own structure), not a docmap remnant."""
    return len(r) > 9 and str(r[9] or "").startswith(STRUCTURAL_RULE_PREFIX)


def load_map_rows(conn: psycopg.Connection, company_id: int) -> list[MapRow]:
    """The company's value-bearing company_tag_map rows ('concept' and 'component'): the map is the
    claim, the filing is the check."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select m.id, m.decision, m.stmt, m.tag, cc.name, pc.name, m.sign, m.era_from, m.era_to, m.rule_id
            from analytics.company_tag_map m
            left join analytics.canonical_concept cc on cc.id = m.canonical_concept_id
            left join analytics.canonical_concept pc on pc.id = m.parent_concept_id
            where m.company_id = %s and m.decision in ('concept', 'component') and m.tag is not null
            """,
            (company_id,),
        )
        return [tuple(r) for r in cur.fetchall()]  # type: ignore[misc]


PRINTED_ZERO_FAMILY = "company_tag_map:printed_zero"
STATED_ZERO_FAMILY = "company_tag_map:stated_zero"
TEXT_STATED_FAMILY = "company_tag_map:text_stated"
STATED_FAMILIES = (PRINTED_ZERO_FAMILY, STATED_ZERO_FAMILY, TEXT_STATED_FAMILY)


def stated_zero_evidence(
    conn: psycopg.Connection,
    company_id: int,
    name: str,
    end: date,
    kind: str = "stated_zero",
) -> Any:
    """(quote, locator, accession, quote_period), plus the stated value for kind text_stated, of the VALID resolver row of this cell (same company,
    data point, period), the latest file wins; None when there is none (the cell is then not proven). Reads the
    resolver CSV through the loader's own validation, never the DB (the quote is not stored in canonical_fact)."""
    from scrooner_pipeline.mapper import docmap_loader as dl
    from scrooner_pipeline.mapper import structural_direct as sd
    from scrooner_pipeline.mapper import structural_loader as sl

    path = sd.resolver_path()
    if path is None:
        return None
    with conn.cursor() as cur:
        cur.execute("select cik from core.company where id = %s", (company_id,))
        row = cur.fetchone()
    if not row or not row[0]:
        return None
    best = None
    for c in sd.claims_for(path, str(row[0]).zfill(10)):
        if (
            sl.stated_kind(c.decision, c.flags) == kind
            and dl.served_concept(c.data_point, {name}) == name
            and fsn_end_matches(c.period_end, end)
            and sd.stated_zero_claim_problem(c) is None
        ):
            if best is None or (c.file_rank, c.filed, c.accession) >= (
                best.file_rank,
                best.filed,
                best.accession,
            ):
                best = c
    if best is None:
        return None
    ev = (best.quote, best.locator, best.accession, best.quote_period)
    return (*ev, Decimal(best.value)) if kind == "text_stated" else ev


CORRECTION_FAMILIES = (
    "company_tag_map:" + fxe.VALUE_SOURCE,
    "company_tag_map:" + fdf.VALUE_SOURCE,
)


def printed_zero_accession(
    conn: psycopg.Connection, company_id: int, name: str, end: date
) -> str | None:
    """The accession a printed-zero cell cites: the evidence_adsh of the structural claim row of its concept whose
    era holds the period end (the filing the resolver read the dash from; a later 10-K for a comparative fill)."""
    with conn.cursor() as cur:
        cur.execute(
            """select m.era_from, m.era_to, m.evidence_adsh
               from analytics.company_tag_map m
               join analytics.canonical_concept cc on cc.id = m.canonical_concept_id
               where m.company_id = %s and cc.name = %s and m.decision = 'concept' and m.evidence_adsh is not null
               order by m.era_from desc""",
            (company_id, name),
        )
        for ef, et, adsh in cur.fetchall():
            if era_holds(ef, et, end):
                return adsh
    return None


def load_part_parents(conn: psycopg.Connection, company_id: int) -> dict[str, set[str]]:
    """tag -> local calc-parent tags of the company's component rows (evidence_cal_parent 'A;B'): what rule 1 ties."""
    out: dict[str, set[str]] = defaultdict(set)
    with conn.cursor() as cur:
        cur.execute(
            """
            select tag, evidence_cal_parent from analytics.company_tag_map
            where company_id = %s and decision = 'component' and tag is not null and evidence_cal_parent is not null
            """,
            (company_id,),
        )
        for tag, parents in cur.fetchall():
            out[tag].update(
                p.strip().rsplit(":", 1)[-1] for p in parents.split(";") if p.strip()
            )
    return out


def load_combined(
    conn: psycopg.Connection, company_id: int
) -> list[tuple[str, tuple[str, ...], date, date | None]]:
    """The company's 'combined' map rows: (tag, spanned concept names, era_from, era_to)."""
    with conn.cursor() as cur:
        cur.execute(
            "select tag, components, era_from, era_to from analytics.company_tag_map "
            "where company_id = %s and decision = 'combined' and tag is not null",
            (company_id,),
        )
        return [(t, tuple(c or ()), a, b) for t, c, a, b in cur.fetchall()]


def combined_for(
    rows: list[tuple[str, tuple[str, ...], date, date | None]],
    name: str,
    period_end: date,
) -> tuple[str, ...]:
    base = _base_name(name)
    return tuple(
        sorted(
            {
                t
                for t, comps, a, b in rows
                if a <= period_end
                and (b is None or period_end <= b)
                and (name in comps or base in comps)
            }
        )
    )


def resolver_decision_beats_combined(
    rows: list[MapRow], name: str, period_end: date
) -> bool:
    """ONE-PATH (founder 2026-11-16): the resolver's decision for the cell is the single source of truth. A structural
    (resolver-written) concept or component row of `name` whose era holds the period end beats an older 'combined'
    row of the company's map (a library or docmap remnant) on the same cell: the combined status no longer vetoes
    the value. The proof still checks the value against the filing's own line (AMGN interest expense from a note,
    InterestExpenseDebt). Pure."""
    return any(
        is_structural(r)
        and r[1] in ("concept", "component")
        and (r[4] == name or r[5] == name)
        and era_holds(r[7], r[8], period_end)
        for r in rows
    )


def combined_splits_for(
    rows: list[tuple[str, tuple[str, ...], date, date | None]],
    name: str,
    period_end: date,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(combined tag, spanned concepts) of every combined row spanning `name` whose era holds the period end, with at
    least two spanned concepts (a line over one concept is no split)."""
    base = _base_name(name)
    return tuple(
        sorted(
            {
                (t, tuple(comps))
                for t, comps, a, b in rows
                if a <= period_end
                and (b is None or period_end <= b)
                and len(comps) >= 2
                and (name in comps or base in comps)
            }
        )
    )


def claim_for(
    rows: list[MapRow],
    name: str,
    period_end: date,
    filing_por: date | None = None,
) -> Claim | None:
    """The claim of one cell: the company's rows for this concept whose era holds the period end, or (concept rows,
    per-filing tag era) whose era holds the period of the filing the value was printed in (`filing_por`: MSFT
    FY2016 revenue read from the FY2018 10-K is claimed by the row of THAT filing's era). 'concept' rows win over
    'component' rows. The statement is the latest era's; the tags are those rows of that statement (latest era
    first). Other statements the live concept rows name are kept as `alts` (S16: the printed line may sit on
    another statement than the latest row's). Parts of a component claim are (sign, tag)."""
    held = [r for r in rows if era_holds(r[7], r[8], period_end)]
    # the claim is made by the rows whose era holds the CELL's period. The filing's own period only adds concept rows
    # of the same kind (a per-filing tag era), never over rows that hold the cell's period as components: SHOP
    # total_debt FY2023, read from the FY2024 10-K, is the component sum of FY2023's rows, not the FY2024 era's
    # current-line concept row (916 judged against 0).
    mine = [r for r in held if r[4] == name or r[5] == name]
    cell_has_concept = any(r[1] == "concept" and r[4] == name for r in mine)
    live = list(held)
    if filing_por is not None and (cell_has_concept or not mine):
        live += [
            r
            for r in rows
            if r not in held and r[1] == "concept" and era_holds(r[7], r[8], filing_por)
        ]
    concept = sorted(
        (r for r in live if r[1] == "concept" and r[4] == name),
        key=lambda r: (r[7], r[0]),
        reverse=True,
    )
    # a docmap concept-row remnant whose era also holds the cell never overrides the structural (resolver) row of the
    # same cell: STX OI&E FY2026 (true end 2026-07-03) was judged against the remnant's total line, not the
    # resolver's decision (backstop beside the loader's era cut, NVDA-STX-PERIOD-KEY-TRACE-2026-11-16)
    if any(is_structural(r) for r in concept):
        concept = [r for r in concept if is_structural(r)]
    if concept:
        stmt = concept[0][2]
        tags = tuple(dict.fromkeys(r[3] for r in concept if r[2] == stmt and r[3]))
        alts: dict[str, tuple[list[str], int]] = {}
        for r in concept:
            if r[2] != stmt and r[3]:
                alts.setdefault(r[2], ([], r[6]))[0].append(r[3])
        return Claim(
            "concept",
            stmt,
            tags=tags,
            sign=concept[0][6],
            alts=tuple(
                (st, tuple(dict.fromkeys(ts)), sg) for st, (ts, sg) in alts.items()
            ),
        )
    comps = sorted(
        (r for r in live if r[1] == "component" and r[5] == name),
        key=lambda r: r[0],
    )
    if comps:
        # a claim may mix statements (face debt lines + a note finance-lease total, audit R06): each
        # part keeps its own statement; the same (sign, tag) on two statements counts once
        stmt = comps[0][2]
        seen: dict[tuple[int, str], str] = {}
        for r in comps:
            if r[3]:
                seen.setdefault((r[6], r[3]), r[2])
        return Claim(
            "component",
            stmt,
            parts=tuple(seen),
            part_stmts=tuple(seen.values()),
        )
    return None


def authority_pool(copies, check_failed):
    """The copies that may be the authority: those whose own filing's checks hold (a copy whose filing fails a check
    of its column, with no independent tie lifting it, is no authority; the next eligible copy wins). When every copy
    fails, all stay eligible. `copies` are (accession, value, tag) triples."""
    return [c for c in copies if not check_failed(c[0], c[2])] or list(copies)


def era_component_parts(
    rows: list[MapRow], name: str, filing_por: date | None
) -> tuple[tuple[int, str], ...] | None:
    """The (sign, tag) parts the company's component rows give `name` in the era of a FILING (its period of report):
    the tags that filing prints the line under (MO cost of revenue: the FY2020 10-K prints COGS + OtherCost where the
    FY2018 10-K printed COGS + ExciseAndSalesTaxes). None when no component row holds that period."""
    if filing_por is None:
        return None
    comps = sorted(
        (
            r
            for r in rows
            if r[1] == "component"
            and r[5] == name
            and r[3]
            and era_holds(r[7], r[8], filing_por)
        ),
        key=lambda r: r[0],
    )
    seen: dict[tuple[int, str], None] = {}
    for r in comps:
        seen.setdefault((r[6], str(r[3])), None)
    return tuple(seen) or None


def renamed_part_printed(
    face: Any,
    map_rows: list[MapRow],
    name: str,
    own_part_tags: set[str],
    accession: str,
    start: date | None,
    end: date,
    period_type: str,
) -> bool:
    """Rule absent_part_renamed (proof close-out 2026-11-29, IBM total_debt FY2019-21, TMO FY2018/2020): a part tag absent
    from a filing's column is no zero when that column prints the line under ANOTHER tag the company's map names a
    component of the same concept in some era (IBM's Q3-2020 10-Q prints Dec-2019 long-term debt as LongTermDebtNoncurrent,
    the cell's part being LongTermDebtAndCapitalLeaseObligations; the calc parent ties because the renamed line fills it).
    Such a filing does not print every part under the cell's tags and is not the authority; the older filing that prints
    every part is."""
    alts = {
        str(r[3]) for r in map_rows if r[1] == "component" and r[5] == name and r[3]
    } - own_part_tags
    return any(
        face.prints_column(accession, t, start, end, period_type) for t in sorted(alts)
    )


def component_sum_authority_by_era(
    copies: list[tuple[str, Decimal, str]],
    own_parts: tuple[tuple[int, str], ...],
    era_parts_of: dict[str, tuple[tuple[int, str], ...] | None],
    filed: dict[str, date | None],
    prefer: str | None = None,
    zero_ok=None,
) -> tuple[str, Decimal] | None:
    """Every part is judged from ONE filing's own column, and each filing is read with the parts ITS era names
    (`era_parts_of`: accession -> parts, None = the cell's own claim). The latest filing that prints every part of its
    own era wins (the statement filing first). A part absent from the later filing's era is never counted as 0 there."""
    printed: dict[str, set[str]] = defaultdict(set)
    for a, _v, t in copies:
        printed[a].add(t)
    groups: dict[tuple[tuple[int, str], ...], set[str]] = {}
    for acc in {a for a, _v, _t in copies}:
        parts = era_parts_of.get(acc) or own_parts
        if parts != own_parts and not {t for _s, t in parts} <= printed[acc]:
            # the filing's own era names a part it does not print for this column (TMO Dec-2020 in the Q2-2021 10-Q:
            # era part LongTermDebtAndCapitalLeaseObligations, the column prints LongTermDebtNoncurrent): that era
            # describes the filing's CURRENT columns, not this one. Read the column with the cell's own parts; an
            # absent era part is never zero here (it made 2,628M of 21,735M)
            parts = own_parts
        groups.setdefault(parts, set()).add(acc)
    wins = []
    for parts, accs in groups.items():
        w = component_sum_authority(
            [c for c in copies if c[0] in accs],
            parts,
            filed,
            prefer if prefer in accs else None,
            zero_ok,
        )
        if w is not None:
            wins.append(w)
    if not wins:
        return None
    for w in wins:
        if prefer is not None and w[0] == prefer:
            return w
    return max(wins, key=lambda w: (filed.get(w[0]) or date.min, w[0]))


def _grain(
    period_type: str, fiscal_period: str | None, start: date, end: date
) -> str | None:
    if period_type == "instant":
        return "I"
    if fiscal_period == "FY":
        return "FY"
    if fiscal_period in ("Q1", "Q2", "Q3", "Q4"):
        return "Q" if 80 <= (end - start).days <= 100 else None
    return None


PERIODIC_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
    "10-Q",
    "10-Q/A",
    "10-QT",
    "10-QT/A",
)


def _periodic_copies(
    conn: psycopg.Connection,
    company_id: int,
    floor: date,
    face: FaceIndex | None = None,
) -> tuple[
    dict[tuple[str, int], list[tuple[str, Decimal, str]]],
    dict[tuple[str, int], set[tuple[str, str]]],
    dict[str, date | None],
    dict[str, date | None],
    dict[str, int],
]:
    """(base canonical name, period_id) -> every periodic-form copy (accession,
    value, xbrl tag) of the cell in core.fact, authoritative or not: the resolver keeps
    one, the proof must see them all (restated copies that disagree are hidden,
    founder ruling)."""
    out: dict[tuple[str, int], list[tuple[str, Decimal, str]]] = defaultdict(list)
    auth: dict[tuple[str, int], set[tuple[str, str]]] = defaultdict(set)
    filed: dict[str, date | None] = {}
    por_of: dict[str, date | None] = {}
    vals_by_acc: dict[str, list[Decimal]] = defaultdict(list)
    with conn.cursor() as cur:
        cur.execute(
            """
            select cc.name, f.period_id, fl.accession_number, f.value, p.period_type, p.end_date,
                   fl.period_of_report, c.tag, f.is_authoritative, fl.form, fl.filing_date, p.start_date
            from core.fact f
            join core.filing fl on fl.id = f.filing_id
            join core.period p on p.id = f.period_id
            join core.concept c on c.id = f.concept_id
            join analytics.concept_mapping cm on cm.concept_id = f.concept_id and cm.confidence <> 'rejected'
            join analytics.canonical_concept cc on cc.id = cm.canonical_concept_id
            where f.company_id = %s and not f.is_derived and fl.form = any(%s) and p.end_date >= %s
            """,
            (company_id, list(PERIODIC_FORMS), floor),
        )
        for (
            name,
            pid,
            acc,
            value,
            ptype,
            end,
            por,
            tag,
            is_auth,
            form,
            fdate,
            pstart,
        ) in cur.fetchall():
            # a copy counts only where its filing can print the period as a face column (shared
            # authority rule, common/authority.py): older instants are cash-flow/equity opening
            # balances, and a filer that misdates one (HD 0000354950-19-000010 files the 2018
            # goodwill at 2015-02-01) must neither make a shown cell "restated" nor be its
            # authoritative copy. The filing of the period itself is always eligible.
            if not face_column_eligible(form, por, end, ptype):
                continue
            # statement coherence: the filing's FACE statement must print this tag for the column (a summary table
            # of a later 10-Q is no copy of the cell); note-claimed tags and filings outside the FSN store are exempt
            if face is not None and not face.printed_ok(acc, tag, pstart, end, ptype):
                continue
            # the filer's XBRL error, corrected to the printed value (common/filer_xbrl_errors): the stored copy
            # is the filer's mistake, not a vintage that disagrees with the cell
            qtrs = (
                0 if ptype == "instant" else (4 if (end - pstart).days >= 330 else -1)
            )
            value = fxe.corrected_value(acc, tag, qtrs, Decimal(value))
            out[(name, pid)].append((acc, Decimal(value), tag))
            filed[acc] = fdate
            por_of[acc] = por
            if is_auth:
                auth[(name, pid)].add((acc, tag))
            vals_by_acc[acc].append(Decimal(value))
    # a filing's own rounding: the median trailing-zero exponent of its printed values (LLY FY2024 10-K prints
    # 96.7M, its FY2025 10-K prints the same figure as 97M)
    from scrooner_pipeline.common.presentation_scale import presentation_scale

    scale_by = {a: presentation_scale(vs) for a, vs in vals_by_acc.items()}
    return out, auth, filed, por_of, scale_by


def _same_number(a: Decimal, b: Decimal, scale: int) -> bool:
    from scrooner_pipeline.common.presentation_scale import same_number

    return same_number(a, b, scale)


def component_sum_authority(
    copies: list[tuple[str, Decimal, str]],
    parts: tuple[tuple[int, str], ...],
    filed: dict[str, date | None],
    prefer: str | None = None,
    zero_ok=None,
) -> tuple[str, Decimal] | None:
    """(accession, sum) a component-sum cell is authoritatively read from: the latest face-column-eligible filing
    that prints EVERY part (common/authority.latest_complete_filing, the function the mapper picks its parts with).
    `copies` are the eligible per-part facts, `parts` the claim's (sign, tag). A part's own per-tag authoritative
    flag says nothing about the sum: SG&A parts live in different filings (MSFT FY2016: G&A kept its original copy,
    S&M restated in the FY2018 10-K), and comparing one part with the total is a category error. None when no
    filing prints every part or a part is printed twice with different values in that filing."""
    by_part: list[dict[str, Decimal]] = []
    for _sign, tag in parts:
        prints: dict[str, set[Decimal]] = defaultdict(set)
        for acc, v, t in copies:
            if t == tag:
                prints[acc].add(v)
        if any(len(vs) > 1 for vs in prints.values()):
            return None
        by_part.append({a: next(iter(vs)) for a, vs in prints.items()})
    if zero_ok is not None:
        # rule 1 (common/authority.absent_part_is_zero): a part absent from a filing whose face omits it and whose calc
        # parent ties without it is 0 in that filing, so that filing prints every part
        every = set().union(*(set(p) for p in by_part)) if by_part else set()
        for (_sign, tag), p in zip(parts, by_part):
            for a in every - set(p):
                if zero_ok(a, tag):
                    p[a] = Decimal(0)
    best = latest_complete_filing(
        [{a: filed.get(a) for a in p} for p in by_part], prefer
    )
    if best is None:
        return None
    total = sum((s * p[best] for (s, _t), p in zip(parts, by_part)), Decimal(0))
    return str(best), total


def matching_copies(
    copies: list[tuple[str, Decimal, str]], tags: tuple[str, ...]
) -> list[tuple[str, Decimal]]:
    """Copies of the shown cell: facts under the cell's own XBRL tag(s). A fact
    reported under another tag that maps to the same canonical name is not a copy
    (MDT FY17 net income NetIncomeLoss 4,028 vs ProfitLoss 4,024, Release approver
    ruling 2026-11-10). A cell with no source tag keeps the by-canonical-name
    behaviour."""
    if not tags:
        return [(a, v) for a, v, _t in copies]
    return [(a, v) for a, v, t in copies if t in tags]


def era_tag_copies(
    copies: list[tuple[str, Decimal, str]],
    map_rows: list[MapRow],
    name: str,
    shown_tags: tuple[str, ...],
    por_by: dict[str, date | None],
) -> list[tuple[str, Decimal, str]]:
    """Copies under ANOTHER tag that the company's map assigns to this concept in the era of the copy's own filing
    (per-filing tag era; the mapper reads the same rows, company_tag_map._filing_in_era). Not a copy: a fact under
    a tag no concept row of that filing's era names (MDT NetIncomeLoss vs ProfitLoss stays two lines)."""
    if not shown_tags:
        return []
    out = []
    for acc, v, t in copies:
        if t in shown_tags:
            continue
        por = por_by.get(acc)
        if por is None:
            continue
        if any(
            r[1] == "concept"
            and r[4] == name
            and r[3] == t
            and era_holds(r[7], r[8], por)
            for r in map_rows
        ):
            out.append((acc, v, t))
    return out


def rounding_equal(
    a: Decimal, b: Decimal, scale_a: int | None, scale_b: int | None
) -> bool:
    """One figure printed at two precisions: the values differ by at most half a unit of the COARSER filing's own
    rounding scale (96.7M vs 97M, the later filing prints whole millions). Only when the coarser value really sits on
    that grid (a multiple of the unit), so a genuine restatement is never absorbed."""
    s = max(scale_a or 0, scale_b or 0)
    if s <= 0:
        return False
    unit = Decimal(10) ** s
    coarse = a if (scale_a or 0) >= (scale_b or 0) else b
    if coarse % unit != 0:
        return False
    return abs(a - b) <= unit / 2


def _print_unit(v: Decimal) -> Decimal:
    """The rounding unit a figure is printed at: the largest power of ten (up to 10^9) that divides it. Pure."""
    v = abs(v)
    if v == 0 or v != v.to_integral_value():
        return Decimal(1)
    u = Decimal(1)
    while u < Decimal(10) ** 9 and v % (u * 10) == 0:
        u *= 10
    return u


# rule authority_copy_role v3 (nci_inclusive_total, 2026-12-05): a copy tagged with the including-NCI variant of a parent
# measure is the consolidated total, not the parent's figure; the cell shows the parent measure (ruling 2026-11-21 pm:
# parent equity = total equity minus NCI; net income attributable to the parent). {including tag: its NCI part tags}
NCI_INCLUSIVE_TAGS: dict[str, tuple[str, ...]] = {
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": (
        "MinorityInterest",
        "NonredeemableNoncontrollingInterest",
        "StockholdersEquityAttributableToNoncontrollingInterest",
    ),
    "ProfitLoss": ("NetIncomeLossAttributableToNoncontrollingInterest",),
    "ComprehensiveIncomeNetOfTax": (
        "ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest",
    ),
}
_NCI_PART_TAGS = tuple({t for ts in NCI_INCLUSIVE_TAGS.values() for t in ts})


def load_nci_parts(
    conn: psycopg.Connection, company_id: int, floor: date
) -> dict[tuple[str, int], dict[str, set[Decimal]]]:
    """(accession, period_id) -> {NCI part tag: values} of the company's periodic filings (rule nci_inclusive_total)."""
    out: dict[tuple[str, int], dict[str, set[Decimal]]] = defaultdict(
        lambda: defaultdict(set)
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            select fl.accession_number, f.period_id, c.tag, f.value
            from core.fact f
            join core.filing fl on fl.id = f.filing_id
            join core.period p on p.id = f.period_id
            join core.concept c on c.id = f.concept_id
            where f.company_id = %s and not f.is_derived and fl.form = any(%s) and p.end_date >= %s
              and c.tag = any(%s)
            """,
            (company_id, list(PERIODIC_FORMS), floor, list(_NCI_PART_TAGS)),
        )
        for acc, pid, tag, val in cur.fetchall():
            out[(acc, pid)][tag].add(Decimal(val))
    return out


def authority_skips(
    disagreeing: list[tuple[str, str]],
    shown_value: Decimal,
    name: str,
    cell_triples: list[tuple[str, Decimal, str]],
    parents: dict[str, set[str]],
    nci_parts: dict[str, dict[str, set[Decimal]]] | None = None,
) -> tuple[list[tuple[str, str]], tuple[tuple[str, str, str], ...]]:
    """Rule authority_copy_role (close-out 2026-11-23): the disagreeing copies that are no authority for the cell, split off
    with the reason. Pure. A copy is skipped when it is
      coarser_print  a coarser rounding of the shown figure (its print unit at least 100x coarser, within half that unit):
                     ruling 15, the finer figure wins (LRCX goodwill FY2024 1,626,528K vs the FY2025 10-K's 1.6B, MRK
                     amortization FY2021-22 1,636 / 2,085 vs the FY2023 10-K's narrative 1.6B / 2.1B);
      filer_scale    a per-share copy exactly 10^3 or 10^6 times the shown value (the filer's monetary scale, STX DPS);
      sub_line       a copy whose tag, in its own filing, sits under another copy of the cell as a calc child: the copy is
                     a part line, not the cell's line (PFE revenue FY2021: the FY2023 10-K tags 'Product revenues' 73,636
                     with the element FY2021's 'Total revenues' used; that filing's Revenues line holds the cell);
      sign_only      the copy equals minus the shown value (v2): never a disagreement, the printed-line check judges;
      nci_inclusive_total  (v3) the copy is tagged with the including-NCI variant of the parent measure and equals the shown
                     value plus an NCI part printed in the same filing and period (VZ/PG/T parent equity, ruling 2026-11-21 pm).
                     `nci_parts` = {accession: {part tag: values}} of this cell's period."""
    from scrooner_pipeline.common.per_share_guard import is_per_share

    tags_at: dict[str, set[str]] = defaultdict(set)
    for a, _v, t in cell_triples:
        tags_at[a].add(t)
    tag_of: dict[tuple[str, str], set[str]] = defaultdict(set)
    for a, v, t in cell_triples:
        tag_of[(a, str(v))].add(t)
    kept: list[tuple[str, str]] = []
    skipped: list[tuple[str, str, str]] = []
    for a, vs in disagreeing:
        v = Decimal(vs)
        why = None
        unit = _print_unit(v)
        if unit >= 100 * _print_unit(shown_value) and abs(v - shown_value) <= unit / 2:
            why = "coarser_print"
        elif any(
            t in NCI_INCLUSIVE_TAGS
            and any(
                v - n == shown_value
                for pt in NCI_INCLUSIVE_TAGS[t]
                for n in (nci_parts or {}).get(a, {}).get(pt, ())
            )
            for t in tag_of.get((a, vs), ())
        ):
            why = "nci_inclusive_total"
        elif shown_value != 0 and v == -shown_value:
            # sign_only (v2, 2026-11-29): the copy is the shown figure with the opposite sign (a later filing's
            # presentation sign, QCOM IncreaseDecreaseInInventories FY2017-19, DIS InterestExpense FY2021-22); the cell's
            # own filing's printed line judges the value and its sign
            why = "sign_only"
        elif (
            is_per_share(name)
            and shown_value != 0
            and abs(v / shown_value) in (Decimal(1000), Decimal(10) ** 6)
        ):
            why = "filer_scale"
        else:
            ts = tag_of.get((a, vs)) or set()
            if ts and all(
                any(o != t and o in parents.get(t, set()) for o in tags_at[a])
                for t in ts
            ):
                why = "sub_line"
        if why:
            skipped.append((a, vs, why))
        else:
            kept.append((a, vs))
    return kept, tuple(skipped)


def tag_sum_parts(
    srcs: list[tuple[str, str | None, Any, bool, Decimal]], shown_value: Decimal
) -> tuple[tuple[int, str], ...] | None:
    """Rule authority_tag_sum (close-out 2026-11-23, TMO total_debt FY2018/2020, IBM FY2019-21): a cell served from facts
    of SEVERAL tags without a component claim is a sum, judged as a sum, never one tag's copy against the total. The
    signed parts are recovered from the cell's own source facts: the one sign per tag (+1 or -1) under which the source
    values add to the shown value. None when no single sign assignment does (the cell then has no tag-sum authority). Pure."""
    by: dict[str, Decimal] = {}
    for t, _a, _d, _der, v in srcs:
        if not t:
            continue
        if t in by and by[t] != v:
            return None
        by[t] = v
    tags = sorted(by)
    if len(tags) < 2 or len(tags) > 8:
        return None
    from itertools import product

    hits = [
        signs
        for signs in product((1, -1), repeat=len(tags))
        if sum((s * by[t] for s, t in zip(signs, tags)), Decimal(0)) == shown_value
    ]
    if len(hits) != 1:
        return None
    return tuple(zip(hits[0], tags))


def disagreeing_copies(
    copies: list[tuple[str, Decimal]],
    shown_value: Decimal,
    scale: int,
    copy_scales: dict[str, int] | None = None,
    shown_scale: int | None = None,
) -> list[tuple[str, str]]:
    from scrooner_pipeline.common.presentation_scale import same_number

    cs = copy_scales or {}
    return sorted(
        {
            (a, str(v))
            for a, v in copies
            if not same_number(v, shown_value, scale)
            and not rounding_equal(v, shown_value, cs.get(a), shown_scale)
        }
    )


def _base_name(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def stated_family_concepts(conn: psycopg.Connection, company_id: int) -> set[str]:
    """Concept names of the company's served stated_zero / text_stated / printed_zero values. Such a value carries no
    company_tag_map claim row, so without its concept in the loader's names it is never loaded, never proven, and
    surfaces as UNCHECKED no_proof_row with a served value (GILD interest_income FY2024, text_stated, outside EXPECTED).
    The derived-not-printed family is loaded for the same reason (rule derived_parts owns this function: AAR
    shares_outstanding, 2,135 shown cells with no proof row on 2026-12-22)."""
    from scrooner_pipeline.proof.derived_parts import DERIVED_NOT_PRINTED_FAMILY

    with conn.cursor() as cur:
        cur.execute(
            """
            select distinct cc.name
            from analytics.canonical_fact cf
            join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
            where cf.company_id = %s and cf.family = any(%s)
            """,
            (company_id, [*STATED_FAMILIES, DERIVED_NOT_PRINTED_FAMILY]),
        )
        return {n for (n,) in cur.fetchall()}


def derived_and_source(
    grain: str,
    shown_value: Decimal,
    end: date,
    srcs: list[tuple],
    core_ids: list[int],
    facts: dict[int, tuple],
    fact_period: dict[int, tuple[date | None, date]],
    from_loader: bool,
) -> tuple[bool, str | None, bool]:
    """(is the cell computed or derived, the accession it came from, did the computed-quarter clauses change either:
    rule computed_quarter_source). `srcs` are (tag, accession, filed, derived,
    value) of every source; `core_ids` the core facts among them. Pure.

    A quarter is computed when its value equals none of its source facts (FY - 9M), or it has several source facts of
    which none STATES the quarter (AES dividends: H1 172 - Q1 86 = 86 equals the Q1 fact, which is another period).

    The proof compares the value against the filing it CAME FROM: among the source facts, prefer those whose value
    equals the canonical value (a later filing's recast comparative must not be the reference for an as-filed value:
    MSFT FY2016 total assets 193,694M as filed vs 193,468M recast in the FY2017 10-K), then the latest-filed of those.
    A computed quarter comes from the filing of its longer year-to-date, the source ending at the cell's end: the other
    input may be a later restated comparative (MKTX Q4 2016)."""
    at_end = [f for f in core_ids if abs((fact_period[f][1] - end).days) <= 7]
    computed = grain == "Q" and bool(srcs) and all(v != shown_value for *_r, v in srcs)
    before = computed or any(der for _t, _a, _d, der, _v in srcs)
    if grain == "Q" and not computed and len(core_ids) >= 2 and not from_loader:
        computed = not any(
            facts[f][4] == shown_value
            and (start := fact_period[f][0]) is not None
            and (fact_period[f][1] - start).days < 150
            for f in at_end
        )
    derived = computed or any(der for _t, _a, _d, der, _v in srcs)
    carriers = [
        (acc, fdate) for _t, acc, fdate, _der, v in srcs if acc and v == shown_value
    ]
    every = [(acc, fdate) for _t, acc, fdate, _der, _v in srcs if acc]
    plain = carriers or every
    if computed and any(facts[f][1] for f in at_end):
        carriers = [(facts[f][1], facts[f][2]) for f in at_end if facts[f][1]]
    pool = carriers or every
    accession = max(pool, key=lambda af: af[1] or date.min)[0] if pool else None
    was = max(plain, key=lambda af: af[1] or date.min)[0] if plain else None
    return derived, accession, derived != before or accession != was


def claim_with_interim_face_debt(
    claim: Claim | None,
    name: str,
    accession: str | None,
    end: date,
    evidence: dict[str, tuple],
    zero_parts: tuple[str, ...] = (),
) -> tuple[Claim | None, tuple[str, ...]]:
    """Rule interim_face_debt (X251): a total_debt component claim read from a 10-Q also holds the debt lines that
    balance sheet prints in the cell's column (common/debt_perimeter.face_debt_lines_outside_claim, the mapper's
    decision), and the tags added."""
    if (
        claim is None
        or claim.kind != "component"
        or name.removesuffix("_resolved") != "total_debt"
        or accession not in evidence
    ):
        return claim, ()
    labels, arcs, values = evidence[accession]
    ddate = fsn_ddate(end)
    added = tuple(
        dp.face_debt_lines_outside_claim(
            # parity with the mapper: it drops the parts evidenced as zero (absent from this face) before X251
            [t for _s, t in claim.parts if t not in zero_parts],
            labels,
            arcs,
            {t: v for (t, d), v in values.items() if d == ddate},
        )
    )
    if not added:
        return claim, ()
    stmts = claim.part_stmts + ("BS",) * len(added) if claim.part_stmts else ()
    return (
        replace(
            claim, parts=claim.parts + tuple((1, t) for t in added), part_stmts=stmts
        ),
        added,
    )


def claim_with_chapter11(
    claim: Claim | None,
    name: str,
    accession: str | None,
    end: date,
    evidence: dict[str, tuple],
    zero_parts: tuple[str, ...] = (),
) -> tuple[Claim | None, bool, tuple[str, ...]]:
    """Rule chapter11_lstc_debt (doc 02 e0e3dfa60), the mapper's decision (common/debt_perimeter.chapter11_debt):
    (claim with the parts added, held as lstc_debt_unitemized, tags added)."""
    if (
        claim is None
        or name.removesuffix("_resolved") != "total_debt"
        or accession not in evidence
    ):
        return claim, False, ()
    labels, values, _vie = evidence[accession]
    ddate = fsn_ddate(end)
    claimed = [t for _s, t in claim.parts if t not in zero_parts] or list(claim.tags)
    state, tags = dp.chapter11_debt(
        claimed, labels, {t: v for (t, d), v in values.items() if d == ddate}
    )
    if state == "hold":
        return claim, True, ()
    if not tags:
        return claim, False, ()
    parts = claim.parts or tuple((1, t) for t in claim.tags[:1])
    stmts = claim.part_stmts or (claim.stmt,) * len(parts)
    return (
        replace(
            claim,
            kind="component",
            parts=parts + tuple((1, t) for t in tags),
            part_stmts=stmts + tuple("BS" if t in labels else "NOTE" for t in tags),
        ),
        False,
        tuple(tags),
    )


def perimeter_names(
    claim: Claim | None,
    accession: str | None,
    end: date,
    evidence: dict[str, tuple],
    face_debt_added: tuple[str, ...],
    chapter11_added: tuple[str, ...],
) -> tuple[str, ...]:
    """The names the perimeter badge of a total carries: the consolidated VIE / CIP debt of a total that took a 10-Q face
    line (X251), and debt subject to compromise (Chapter 11)."""
    out: list[str] = []
    if face_debt_added and claim is not None and accession in evidence:
        labels, _values, hits = evidence[accession]
        ddate = fsn_ddate(end)
        out += dp.vie_names(
            [t for _s, t in claim.parts], labels, {t for t, d in hits if d == ddate}
        )
    if any(dp.LSTC_DEBT_ELEMENT.match(t) for t in chapter11_added):
        out.append(dp.CHAPTER11_BADGE_NAME)
    return tuple(out)


def load_shown(
    conn: psycopg.Connection, company_id: int, *, floor: date = HISTORY_FLOOR
) -> list[Shown]:
    """Every displayed statement cell of the company since `floor`, with its
    source tags, accession (latest-filed source fact wins) and derived flag."""
    scale = company_presentation_scale(conn, company_id)
    map_rows = load_map_rows(conn, company_id)
    combined_rows = load_combined(conn, company_id)
    names = {*EXPECTED, "total_debt_resolved"}
    for r in map_rows:
        names.update(n for n in (r[4], r[5]) if n)
    with conn.cursor() as cur:
        names.update(stated_family_concepts(conn, company_id))
        cur.execute(
            """
            select cc.name, p.period_type, p.fiscal_period, p.start_date, p.end_date, cf.value, cf.source_fact_ids, p.id,
                   cf.source_value_ids, cf.family
            from analytics.canonical_fact cf
            join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
            join core.period p on p.id = cf.period_id
            where cf.company_id = %s and p.end_date >= %s and p.fiscal_period is not null
              and cc.name = any(%s)
            """,
            # the proof's own concepts: joining analytics.statement_line dropped every concept
            # without a statement row (D&A) and repeated a concept with two rows
            (company_id, floor, sorted(names)),
        )
        rows = cur.fetchall()
        fact_ids = sorted({f for r in rows for f in (r[6] or [])})
        facts: dict[int, tuple[str, str | None, date | None, bool, Decimal]] = {}
        fact_period: dict[int, tuple[date | None, date]] = {}
        # a cell built from the filing's own XBRL (value_source fsn_xbrl, e.g. a component sum with a custom
        # tag) carries fsn.value ids, not core.fact ids: tag, accession and filing date come from fsn
        value_ids = sorted({v for r in rows for v in (r[8] or [])})
        fsn_facts: dict[int, tuple[str, str | None, date | None, bool, Decimal]] = {}
        for i in range(0, len(value_ids), 5000):
            cur.execute(
                """
                select v.id, t.tag, f.accession, f.filed, v.value
                from fsn.value v
                join fsn.tag t on t.id = v.tag_id
                join fsn.filing f on f.id = v.filing_id
                where v.id = any(%s)
                """,
                (value_ids[i : i + 5000],),
            )
            for vid, tag, acc, filed, vval in cur.fetchall():
                fsn_facts[vid] = (tag, acc, filed, False, Decimal(vval))
        for i in range(0, len(fact_ids), 5000):
            cur.execute(
                """
                select f.id, c.tag, fl.accession_number, fl.filing_date, f.is_derived, f.value,
                       pd.start_date, pd.end_date
                from core.fact f
                join core.concept c on c.id = f.concept_id
                join core.period pd on pd.id = f.period_id
                left join core.filing fl on fl.id = f.filing_id
                where f.id = any(%s)
                """,
                (fact_ids[i : i + 5000],),
            )
            for fid, tag, acc, fdate, der, fval, pstart, pend in cur.fetchall():
                facts[fid] = (tag, acc, fdate, bool(der), Decimal(fval))
                fact_period[fid] = (pstart, pend)
    # rule interim_face_debt (X251): balance sheets of the 10-Qs total_debt cells are read from, one read
    interim_face = (
        load_interim_face(
            conn,
            {
                a
                for r in rows
                if r[0].removesuffix("_resolved") == "total_debt"
                for a in [facts[f][1] for f in (r[6] or []) if f in facts]
                + [fsn_facts[v][1] for v in (r[8] or []) if v in fsn_facts]
                if a
            },
        )
        if any(r[1] == "component" and r[5] == "total_debt_resolved" for r in map_rows)
        or any(r[1] == "component" and r[5] == "total_debt" for r in map_rows)
        else {}
    )
    # total_debt perimeter badges and Chapter 11 (any form): the balance sheets the cells are read from
    debt_ev = load_debt_perimeter(
        conn,
        {
            a
            for r in rows
            if r[0].removesuffix("_resolved") == "total_debt"
            for a in [facts[f][1] for f in (r[6] or []) if f in facts]
            + [fsn_facts[v][1] for v in (r[8] or []) if v in fsn_facts]
            if a
        },
    )
    out: list[Shown] = []
    filing_checks = load_filing_checks(conn, company_id)
    face = load_face_indexes(conn, [company_id])[company_id]
    ties = load_calc_ties(conn, [company_id])
    part_parents = load_part_parents(conn, company_id)
    for t, ps in load_calc_parents(
        conn,
        company_id,
        [r[3] for r in map_rows if r[1] == "component" and r[3]],
    ).items():
        part_parents[t] |= ps
    copies_by, auth_by, filed_by, por_by, scale_by = _periodic_copies(
        conn, company_id, floor, face
    )
    # calc parents of every copy's tag (rule authority_copy_role: a copy under a part line is no copy of the cell)
    copy_parents = load_calc_parents(
        conn, company_id, sorted({t for cs in copies_by.values() for _a, _v, t in cs})
    )
    nci_all = load_nci_parts(conn, company_id, floor)
    for name, ptype, fp, start, end, value, src, period_id, src_vals, family in rows:
        if name not in names:
            continue
        grain = _grain(ptype, fp, start, end)
        if grain is None:
            continue
        srcs = [facts[f] for f in (src or []) if f in facts]
        srcs += [fsn_facts[v] for v in (src_vals or []) if v in fsn_facts]
        tags = tuple(sorted({t for t, _a, _d, _der, _v in srcs if t}))
        shown_value = Decimal(value)
        derived, accession, source_moved = derived_and_source(
            grain, shown_value, end, srcs, [f for f in (src or []) if f in facts],
            facts, fact_period, bool(src_vals),
        )  # fmt: skip
        pz = family == PRINTED_ZERO_FAMILY and Decimal(value) == 0
        sz = family == STATED_ZERO_FAMILY
        sz_ev = stated_zero_evidence(conn, company_id, name, end) if sz else None
        ts = family == TEXT_STATED_FAMILY
        ts_ev = (
            stated_zero_evidence(conn, company_id, name, end, "text_stated")
            if ts
            else None
        )
        if sz and sz_ev:
            accession = sz_ev[2]
        if ts and ts_ev:
            accession = ts_ev[2]
        if (
            pz or family in CORRECTION_FAMILIES
        ) and accession is None:  # no fact id: the claim's evidence filing
            accession = printed_zero_accession(conn, company_id, name, end)
        all_copies = copies_by.get((_base_name(name), period_id), [])
        # per-filing tag era: a later filing may print the period under the tag ITS OWN era row uses (MSFT revenue)
        cell_triples = (
            [(a, v, t) for a, v, t in all_copies if t in tags]
            + era_tag_copies(all_copies, map_rows, name, tags, por_by)
            if tags
            else list(all_copies)
        )
        copies = [(a, v) for a, v, _t in cell_triples]

        def check_failed(a: str, t: str, _g=grain, _e=end, _n=_base_name(name)) -> bool:
            """The copy's own filing fails a check of the column the copy is a member of, and no independent tie in
            that filing lifts it: that filing's print is no authority (AMD FY2021 cash flow in the FY2023 10-K)."""
            rows = filing_checks.get(
                (a, fsn_ddate(_e), {"I": 0, "FY": 4}.get(_g, 1)), []
            )
            return bool(failing_unlifted(rows, _n, (t,)))

        # authority is read among the copies whose own filing's checks hold; none holds: all stay eligible
        auth_triples = authority_pool(cell_triples, check_failed)
        disagreeing = disagreeing_copies(
            copies,
            shown_value,
            scale,
            scale_by,
            scale_by.get(accession) if accession else None,
        )
        # the authoritative copies OF THIS CELL: only flags of the cell's own copies (its tags, and the tags its
        # filings' eras name) count; flags of OTHER tags say nothing about the cell (JNJ cash 2022: the
        # restricted-cash tag's FY2022 copy was taken for the cell's authority). A flagged copy under one tag is
        # superseded by a LATER flagged copy under another tag of the cell (MSFT revenue: FY2017 SalesRevenueNet
        # vs the FY2018 10-K's renamed tag), the later filing chosen by common/authority.latest_eligible. No
        # flagged copy: the latest eligible copy of the cell.
        flags = auth_by.get((_base_name(name), period_id), set())
        flagged: dict[str, set[str]] = defaultdict(set)
        for a, _v, t in auth_triples:
            if (a, t) in flags:
                flagged[a].add(t)
        newest = latest_eligible({a: filed_by.get(a) for a in flagged})
        auth_accs = {
            a
            for a, ts in flagged.items()
            if a == newest
            or (filed_by.get(a) or date.min) >= (filed_by.get(newest) or date.min)
            or ts & flagged[newest]
        }
        if not flagged:
            only = latest_eligible({a: filed_by.get(a) for a, _v, _t in auth_triples})
            auth_accs = {only} if only else set()
        claim = claim_for(
            map_rows, name, end, por_by.get(accession) if accession else None
        )
        # rule 1: the parts of a component claim the cell's own filing omits on its face while its calc parent ties
        zero_parts = tuple(
            t
            for _s, t in (claim.parts if claim is not None else ())
            if absent_part_is_zero(
                face, ties, accession, t, part_parents.get(t), start, end, ptype
            )
        )
        # rule interim_face_debt (X251): the 10-Q's own face debt lines are parts of its total_debt
        claim, face_debt_added = claim_with_interim_face_debt(
            claim, name, accession, end, interim_face, zero_parts
        )
        claim, chapter11_hold, chapter11_added = claim_with_chapter11(
            claim, name, accession, end, debt_ev, zero_parts
        )
        perimeter = perimeter_names(
            claim, accession, end, debt_ev, face_debt_added, chapter11_added
        )
        # statement coherence: every member of the statement and period is read from the statement filing (the
        # latest face-eligible filing that prints the column, common/authority); its copy is THE authoritative one
        # of this cell when it has one. Notes-claimed cells follow their own note rule.
        cstmt = claim.stmt if claim is not None else ""
        cstmt = "IS" if cstmt == "CI" else cstmt
        sf = (
            face.statement_filing(cstmt, start, end, ptype)
            if cstmt in ("BS", "IS", "CF")
            else None
        )
        if sf is not None and any(a == sf for a, _v, _t in auth_triples):
            auth_accs = {sf}
        if claim is not None and claim.kind == "component" and len(claim.parts) > 1:
            # a component sum is judged as a sum, never part against total
            comp_copies = copies_by.get((_base_name(name), period_id), [])
            comp_copies = authority_pool(comp_copies, check_failed)
            win = component_sum_authority_by_era(
                comp_copies,
                tuple((s, t) for s, t in claim.parts),
                {
                    a: era_component_parts(map_rows, name, por_by.get(a))
                    for a in {
                        a
                        for a, _v, _t in copies_by.get(
                            (_base_name(name), period_id), []
                        )
                    }
                },
                filed_by,
                sf,
                zero_ok=lambda a, t, _s=start, _e=end, _p=ptype, _n=name, _parts=claim.parts: (
                    absent_part_is_zero(
                        face, ties, a, t, part_parents.get(t), _s, _e, _p
                    )
                    is not None
                    and not renamed_part_printed(
                        face, map_rows, _n, {pt for _sg, pt in _parts}, a, _s, _e, _p
                    )
                ),
            )
            disagreeing = []
            auth_accs = set()
            if win is not None:
                acc_w, total_w = win
                auth_accs = {acc_w}
                if not _same_number(total_w, shown_value, scale) and not rounding_equal(
                    total_w,
                    shown_value,
                    scale_by.get(acc_w),
                    scale_by.get(accession or ""),
                ):
                    disagreeing = [(acc_w, str(total_w))]
        elif len(tags) > 1 and (parts := tag_sum_parts(srcs, shown_value)) is not None:
            # rule authority_tag_sum: several source tags and no component claim: judged as a sum of the cell's own
            # signed source tags, never one tag's copy against the total (TMO total_debt Dec-2018: DebtCurrent 1,271).
            # v2: only when the source tags DO sum to the shown value; a cell whose tags are alternatives (MSFT SG&A,
            # shown = one tag's value) is no sum and keeps the per-copy judgement and its disagreement history
            disagreeing = []
            auth_accs = set()
            win = component_sum_authority(
                authority_pool([c for c in all_copies if c[2] in tags], check_failed),
                parts,
                filed_by,
                sf,
            )
            if win is not None:
                acc_w, total_w = win
                auth_accs = {acc_w}
                if not _same_number(total_w, shown_value, scale) and not rounding_equal(
                    total_w,
                    shown_value,
                    scale_by.get(acc_w),
                    scale_by.get(accession or ""),
                ):
                    disagreeing = [(acc_w, str(total_w))]
        # rule authority_copy_role: a coarser print, a filer-scale per-share copy or a part line is no authority
        disagreeing, skips = authority_skips(
            disagreeing,
            shown_value,
            name,
            all_copies,
            copy_parents,
            {a: tv for (a, pid), tv in nci_all.items() if pid == period_id},
        )
        # the authoritative (latest accepted periodic filing) copy is what the cell must show; an
        # earlier copy that differs is restated history (audit R13)
        # a differing fact of the SAME filing the value was taken from is no other vintage: the
        # filing's own printed line judges it
        auth_differs = [
            d for d in disagreeing if d[0] in auth_accs and d[0] != accession
        ]
        out.append(
            Shown(
                company_id=company_id,
                data_point_name=name,
                period_grain=grain,
                period_start=start,
                period_end=end,
                value=Decimal(value),
                tags=tags,
                accession=accession,
                source_fact_ids=tuple(sorted(f for f in (src or []))),
                is_derived=derived,
                computed_source=source_moved,
                presentation_scale=scale,
                copies_disagree=tuple(disagreeing) or None,
                authoritative_disagrees=tuple(auth_differs) or None,
                copies=len(copies),
                claim=claim,
                combined=(
                    ()
                    if resolver_decision_beats_combined(map_rows, name, end)
                    else combined_for(combined_rows, name, end)
                ),
                combined_splits=combined_splits_for(combined_rows, name, end),
                zero_parts=zero_parts,
                printed_zero=pz,
                stated_zero=sz,
                stated_zero_evidence=sz_ev,
                text_stated=ts,
                text_stated_evidence=ts_ev,
                authority_skips=skips,
                face_debt_added=face_debt_added,
                chapter11_added=chapter11_added,
                chapter11_hold=chapter11_hold,
                perimeter=perimeter,
            )
        )
    return out


def group_by_accession(shown: list[Shown]) -> dict[str | None, list[Shown]]:
    out: dict[str | None, list[Shown]] = defaultdict(list)
    for s in shown:
        out[s.accession].append(s)
    return out
