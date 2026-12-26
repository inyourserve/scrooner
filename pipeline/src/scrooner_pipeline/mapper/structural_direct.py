"""Direct serving of the Tag Expert's structural resolver rows (ruling 2026-11-14, Dhairya).

Why: structural-load turns resolver rows into company_tag_map rows with tag eras and the mapper then selects facts by
tag x era through the candidate/vintage loaders. A tag those loaders cannot reach (a NOTE fact such as MSFT
InvestmentIncomeNet, a custom tag off the face) finds no fact, and the cell is blank (era_unmapped) although the
resolver already found it in a named filing. This module serves the resolver's claim DIRECTLY:

  per (company, data point, period) the claim is the resolver row of the filing chosen by authority v2
  (common/authority: face_column_eligible, then latest_eligible: the latest eligible filing presenting that column);
  the value is read from the stored facts of exactly that accession and column (core.fact first, else fsn.value:
  undimensioned, no coreg, iprx 0), summed with the claim's part signs; the resolver CSV value is only a cross-check
  (a part that disagrees with its node value, or a total that disagrees with the CSV value, rejects the claim and
  the cell stays as the tag-era path built it). Lineage = the resolver row (accession, column, nodes, calc_check).

Why the CSV is read at serve time and not stored in company_tag_map: the table has no value column and no DDL is
allowed; its eras are the selection that failed. The committed CSV is the evidence (the same pattern as
common/instance_facts). Hand fix rows (company_tag_map.docmap_fix@1) still win their cells. Decisions served:
mapped, component_sum, and the two ruled derived_not_printed pairs (shares issued - treasury, CI total - NCI; same
filing and column, DERIVED_DIRECT); gross profit and total liabilities stay with the derived path (derived_cells). A filing whose own calc check FAILs is
quarantined (structural_loader.quarantined). Pure parts are unit-testable; the DB reads are two indexed queries.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.common import redeemable_common as rcom
from scrooner_pipeline.common.authority import (
    face_column_eligible,
    latest_eligible,
    Figure,
    filing_places,
    FaceIndex,
    load_face_indexes,
    order_key,
    original_form,
)
from scrooner_pipeline.common import filer_xbrl_errors as fxe
from scrooner_pipeline.common.per_share_guard import (
    FILER_SCALE_REASON,
    at_or_above_floor,
    filer_scale_error,
)
from scrooner_pipeline.mapper.per_share_scale import other_columns
from scrooner_pipeline.common import fsn_dropped_facts as fsn_dropped
from scrooner_pipeline.common import member_facts
from scrooner_pipeline.common.fsn_dates import (
    era_holds,
    fsn_end_matches,
    nearest_month_ends,
)
from scrooner_pipeline.common.polarity import apply_polarity, flip_note
from scrooner_pipeline.mapper import comparative_guard as cg
from scrooner_pipeline.mapper import docmap_loader as dl
from scrooner_pipeline.mapper import reason_guard as rg
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import structural_loader as sl

FIX_RULE_ID = "company_tag_map.docmap_fix@1"
ENV_PATH = "SCROONER_STRUCTURAL_RESOLVER"
ENV_OFF = "SCROONER_STRUCTURAL_DIRECT"  # "off" disables the path
LINE_MAP_DIR = Path(__file__).resolve().parents[4] / "data-team" / "tags" / "line_map"
SERVED = ("mapped", "component_sum")
DERIVED = "derived_not_printed"
QUARTERLY = "quarterly_sum"  # resolver .91: annual DPS = the sum of the filing's four quarterly facts (sl.QUARTERLY_SUM)
QUARTERLY_BADGE = (
    "derived:sum(quarterly_dps)"  # registry data_points.csv dividends_per_share step 4
)
CASH = "cash_and_equivalents"  # ruling 2026-11-14 (Dhairya): the BS face 'cash and cash equivalents' total line only


def resolver_path() -> Path | None:
    env = os.environ.get(ENV_PATH)
    if env:
        return Path(env)
    return rf.resolver_source(
        LINE_MAP_DIR
    )  # the per-company directory (read_claims takes a dir), else the single file


@lru_cache(maxsize=64)
def _claims_by_cik(
    path: str, cik: str | None = None
) -> dict[str, tuple[sl.Claim, ...]]:
    """cik -> served claims. With `cik`, only the directory's files holding that company are parsed."""
    files = None if cik is None else rf.files_for(Path(path), [cik])
    claims, _rejects, _counts = sl.read_claims(Path(path), files)
    out: dict[str, list[sl.Claim]] = defaultdict(list)
    for c in claims:
        if derived_claim(
            c
        ):  # the loader's not_presented statement, with the parts the derivation needs
            c = replace(c, decision=DERIVED, parts=c.derived_parts, locs=c.derived_locs)
        elif c.quarter_parts and c.decision == "not_presented":
            c = replace(
                c, decision=QUARTERLY
            )  # the loader's not_presented statement, with the four quarter parts
        if c.decision in (*SERVED, DERIVED, QUARTERLY) and c.cik:
            out[c.cik].append(c)
    return {k: tuple(v) for k, v in out.items()}


def claims_for(path: Path | str, cik: str) -> tuple[sl.Claim, ...]:
    """One company's served claims (`cik`: 10 digits)."""
    p = str(path)
    # a single file is parsed once for every company; a directory per company
    by_cik = _claims_by_cik(p, cik if Path(p).is_dir() else None)
    return by_cik.get(cik, ())


def derived_claim(c: sl.Claim) -> bool:
    """A derived_not_printed resolver row of a data point served directly (sl.DERIVED_DIRECT, or an X142 split-rebased
    count, sl.SPLIT_DIRECT) that carries its flag."""
    spec = sl.DERIVED_DIRECT.get(c.data_point)
    return (
        c.decision == "not_presented"
        and bool(c.derived_parts)
        and (
            (spec is not None and spec[0] in c.flags)
            or sl.split_flagged(c.data_point, c.flags)
        )
    )


# the resolver's X142 text: '... the mapped value 159629000 x 10 = 1596290000 on the post-split basis'
_SPLIT_FACTOR = re.compile(
    r"split basis \(X142\).*?\bx (\d+(?:\.\d+)?) = (\d+(?:\.\d+)?) on the post-split basis"
)


def split_factor(c: sl.Claim) -> Decimal | None:
    """The ratio an X142 claim's printed count is multiplied by (a plain positive number), or None. Pure."""
    m = _SPLIT_FACTOR.search(c.path or "")
    if not m:
        return None
    f = Decimal(m.group(1))
    return f if f > 0 else None


def split_problem(c: sl.Claim) -> str | None:
    """Why an X142 split-rebased claim is not servable, or None: every part a plus part of the data point's printed
    count (class members allowed, each distinct), one node value and printed R page per part, a plain ratio. Pure."""
    if split_factor(c) is None:
        return "split-rebased row names no plain split ratio"
    spec = sl.DERIVED_DIRECT.get(c.data_point)
    if spec is not None and spec[0] in c.flags:
        return _pair_problem(
            c
        )  # a ruled pair (issued less treasury) re-based as a whole
    plus = sl.SPLIT_DIRECT[c.data_point]
    n = len(c.parts)
    if n < 1:
        return "split-rebased row without parts"
    if any(s != 1 or _part_base(g) not in plus for s, _t, g in c.parts):
        return f"split-rebased parts {', '.join(g for _s, _t, g in c.parts)} are not the printed count {sorted(plus)}"
    if n > 1 and (
        not all(member_facts.is_member_part(g) for _s, _t, g in c.parts)
        or len({g for _s, _t, g in c.parts}) != n
    ):
        return "several parts must each be a distinct class member"
    if len(c.node_values) != n or not all(c.node_values):
        return "split-rebased row without a node value for each part"
    if len(c.locs) != n or not all(rp for rp, _ln in c.locs):
        return "split-rebased row without a printed R page for each part"
    if split_factor(c) is None:
        return "split-rebased row names no plain split ratio"
    return None


# data points whose derivation may sum SEVERAL plus parts, one per class member, before the one minus part: shares issued
# per class less one all-class treasury count (SCHW FY2022-25, resolver resolve_bs X67 by class; approver FAIL a1637b23c)
MULTI_PLUS = frozenset({"shares_outstanding"})


def _part_base(tag: str) -> str:
    """The element of a part: `Tag[Axis=Member]` -> `Tag`. Pure."""
    return (
        member_facts.split_member_part(tag).base
        if member_facts.is_member_part(tag)
        else tag
    )


def derived_problem(c: sl.Claim) -> str | None:
    """Why a derived row is not servable, or None. Parts of one filing and column: the plus tag of the data point's pair
    first, the minus tag last, each with its resolver node value and printed page. Exactly two parts, except a MULTI_PLUS
    data point, whose plus tag may be printed once per class member (distinct members), all before the one minus. Pure."""
    if sl.split_flagged(c.data_point, c.flags):
        return split_problem(c)
    return _pair_problem(c)


def _pair_problem(c: sl.Claim) -> str | None:
    """derived_problem for a ruled DERIVED_DIRECT pair. Pure."""
    spec = sl.DERIVED_DIRECT.get(c.data_point)
    if spec is None or spec[0] not in c.flags:
        return f"{c.data_point}: no derivation ruled for this data point"
    _flag, plus, minus = spec
    n = len(c.parts)
    if n < 2 or (n != 2 and c.data_point not in MULTI_PLUS):
        return f"derived row with {n} parts (exactly 2 are ruled)"
    *pp, (s1, _t1, g1) = c.parts
    if (
        any(s != 1 or _part_base(g) not in plus for s, _t, g in pp)
        or s1 != -1
        or _part_base(g1) not in minus
    ):
        return f"derived parts {', '.join(g for _s, _t, g in c.parts)} are not the ruled pair {sorted(plus)} minus {sorted(minus)}"
    if n > 2 and (
        not all(member_facts.is_member_part(g) for _s, _t, g in pp)
        or len({g for _s, _t, g in pp}) != len(pp)
    ):
        return "several plus parts must each be a distinct class member"
    if len(c.node_values) != n or not all(c.node_values):
        return "derived row without a node value for each part"
    if len(c.locs) != n or not all(rp for rp, _ln in c.locs):
        return "derived row without a printed R page for each part"
    return None


def derived_value(c: sl.Claim, vals: list[Decimal]) -> tuple[Decimal | None, str]:
    """(value, evidence) of a derived claim from its stored part values (plus parts first, the minus part last), or
    (None, why). The evidence is the signed parts, tag=value@accession#R-page joined by ';' (the coverage export's parts
    format); the accession is the claim's own filing, the only one the parts were read from. Pure."""
    why = derived_problem(c)
    if why:
        return None, why
    if len(vals) != len(c.parts):
        return None, f"derived row needs {len(c.parts)} stored part values"
    split = sl.split_flagged(c.data_point, c.flags)
    spec = sl.DERIVED_DIRECT.get(c.data_point)
    if split and not (spec is not None and spec[0] in c.flags):
        fac = split_factor(c) or Decimal(1)
        v = sum(vals, Decimal(0)) * fac
        if v != v.to_integral_value():
            v = v.to_integral_value()
        ev = ";".join(
            f"{p[2]}={x}@{c.accession}#R{c.locs[i][0]}"
            for i, (p, x) in enumerate(zip(c.parts, vals, strict=True))
        )
        return v, f"{ev}; x {fac} (stock split after filing, X142)"
    plus_sum, minus_v = sum(vals[:-1], Decimal(0)), vals[-1]
    if c.data_point == "shares_outstanding" and not (
        plus_sum > minus_v >= 0 and all(v >= 0 for v in vals[:-1])
    ):
        return (
            None,
            "issued shares must exceed treasury shares, which must not be negative",
        )
    signs = [1] * (len(vals) - 1) + [-1]
    ev = ";".join(
        f"{'-' if g < 0 else ''}{p[2]}={v}@{c.accession}#R{c.locs[i][0]}"
        for i, (g, p, v) in enumerate(zip(signs, c.parts, vals))
    )
    if split:
        fac = split_factor(c) or Decimal(1)
        out = (plus_sum - minus_v) * fac
        if out != out.to_integral_value():
            out = out.to_integral_value()
        return out, f"{ev}; x {fac} (stock split after filing, X142)"
    return plus_sum - minus_v, ev


def quarterly_value(
    c: sl.Claim, stored: dict[tuple[str, date], dict[Decimal, set[int]]]
) -> tuple[Decimal, list[int], str] | str:
    """(annual value, fsn.value ids, evidence) of a quarterly-sum DPS claim from the four quarterly facts (qtrs 1) the
    claim's own filing stores, or why it is not servable. `stored` maps (tag, quarter end) -> {value: ids} of exactly
    that filing. Each quarter must hold the resolver's node value; the four sum to the row's value. Pure."""
    if len(c.quarter_parts) != 4:
        return f"quarterly_sum claim with {len(c.quarter_parts)} parts"
    total, ids, ev = Decimal(0), [], []
    for tag, end, nv in c.quarter_parts:
        got = stored.get((tag, end), {})
        want = Decimal(nv)
        if want not in got:
            return f"{tag} quarter ending {end}: the filing stores {sorted(got) or 'no value'}, the resolver node {nv}"
        total += want
        ids.extend(sorted(got[want]))
        ev.append(f"{tag}[quarter ending {end.isoformat()}]={want}@{c.accession}")
    if c.value and Decimal(c.value) != total:
        return f"quarterly parts sum to {total}, the resolver value is {c.value}"
    return total, ids, ";".join(ev)


def _quarter_values(
    conn: psycopg.Connection, company_id: int, claims: list[sl.Claim]
) -> dict[str, dict[tuple[str, date], dict[Decimal, set[int]]]]:
    """accession -> (tag, quarter end) -> {value: fsn.value ids}: the undimensioned one-quarter facts (qtrs 1) of the
    quarterly-sum claims' own filings, one indexed read."""
    out: dict[str, dict[tuple[str, date], dict[Decimal, set[int]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(set))
    )
    accs = sorted({c.accession for c in claims})
    tags = sorted({t for c in claims for t, _e, _v in c.quarter_parts})
    if not accs or not tags:
        return out
    ends = {
        (c.accession, t): [e for t2, e, _v in c.quarter_parts if t2 == t]
        for c in claims
        for t, _e, _v in c.quarter_parts
    }
    with conn.cursor() as cur:
        cur.execute(
            """select f.accession, t.tag, v.ddate, v.value, v.id
               from fsn.value v
               join fsn.tag t on t.id = v.tag_id
               join fsn.filing f on f.id = v.filing_id
               where v.company_id = %s and f.accession = any(%s) and t.tag = any(%s) and v.qtrs = 1
                 and v.dim_id = 0 and v.coreg = '' and v.iprx = 0 and v.value is not null""",
            (company_id, accs, tags),
        )
        for acc, tag, ddate, value, vid in cur.fetchall():
            for end in ends.get((acc, tag), ()):
                if fsn_end_matches(ddate, end):
                    out[acc][(tag, end)][Decimal(value)].add(vid)
    return out


def enabled() -> bool:
    return os.environ.get(ENV_OFF, "on").lower() != "off"


def _period_hits(
    periods: dict[int, tuple[date, date, str]], end: date, grain: str
) -> list[int]:
    """Every core.period that can stand for the claim's column: instants (grain I) or about-a-year durations (FY)
    whose end the FSN date (rounded to a month end) stands for (common/fsn_dates)."""
    want = "instant" if grain == "I" else "duration"
    return [
        pid
        for pid, (start, e, ptype) in periods.items()
        if ptype == want
        and fsn_end_matches(end, e)
        and (want == "instant" or 330 <= (e - start).days <= 400)
    ]


def _period_id(
    periods: dict[int, tuple[date, date, str]],
    end: date,
    grain: str,
    por_hints: frozenset[date] = frozenset(),
) -> tuple[int, date] | None:
    """The unique core.period (id, true end) of the claim's column. The resolver's period_end is the FSN date,
    rounded to a month end (a 52/53-week year ending 2015-12-26 is 2015-12-31 there), so several periods can match:
    the real year end and stray instants a few days around it (subsequent-event dates, 2018-02-02 vs 2018-02-03).
    Chosen by evidence in order: the exact end; then the period_of_report of a filing the claim is read from
    (por_hints); else ambiguous (None here: direct_cells then tries the stored facts, see _by_stored_facts)."""
    hits = _period_hits(periods, end, grain)
    if len(hits) > 1:
        exact = [pid for pid in hits if periods[pid][1] == end]
        hits = exact if len(exact) == 1 else hits
    if len(hits) > 1 and por_hints:
        by_por = [pid for pid in hits if periods[pid][1] in por_hints]
        hits = by_por if len(by_por) == 1 else hits
    return (hits[0], periods[hits[0]][1]) if len(hits) == 1 else None


def _by_stored_facts(
    periods: dict[int, tuple[date, date, str]],
    hits: list[int],
    claims: list[sl.Claim],
    core_pids: set[tuple[str, str, int]],
) -> tuple[int, date] | None:
    """Last evidence for an ambiguous column: exactly one candidate period holds a stored core.fact of a claim part
    in a claim's own accession (a stray period, e.g. a start one day off with a handful of facts, carries none of
    the filing's face facts). Keyed by period id, so two periods with the SAME end are told apart too."""
    keep = [
        pid
        for pid in hits
        if any(
            (c.accession, tag, pid) in core_pids
            for c in claims
            for _s, _t, tag in c.parts
        )
    ]
    return (keep[0], periods[keep[0]][1]) if len(keep) == 1 else None


def _core_period_hits(
    conn: psycopg.Connection,
    company_id: int,
    accessions: set[str],
    tags: set[str],
    pids: set[int],
) -> set[tuple[str, str, int]]:
    """(accession, tag, period_id) of the stored non-derived core.facts of the pinned filings on the given periods."""
    if not (accessions and tags and pids):
        return set()
    with conn.cursor() as cur:
        cur.execute(
            """select distinct fl.accession_number, c.tag, f.period_id
               from core.fact f
               join core.concept c on c.id = f.concept_id
               join core.filing fl on fl.id = f.filing_id
               where f.company_id = %s and f.period_id = any(%s) and fl.accession_number = any(%s)
                 and c.tag = any(%s) and not f.is_derived""",
            (company_id, sorted(pids), sorted(accessions), sorted(tags)),
        )
        return {(a, t, p) for a, t, p in cur.fetchall()}


def _claim_places(
    claims: list[sl.Claim],
    meta: dict,
    end: date,
    ptype: str,
    face: FaceIndex | None = None,
) -> dict:
    """The shared selector's order of the claim filings of one cell (common/authority.filing_places). The figure of a
    filing is its face print of the claim's elements, else the claim's value; the acceptance time is the face index's,
    else the filing date."""
    accepted = face.order_of() if face is not None else {}
    given, tags = {}, set()
    for c in claims:
        m = meta.get(c.accession)
        if m is None:
            continue
        at = accepted[c.accession][2] if c.accession in accepted else m[1]
        given[c.accession] = (m[2], m[3], at, _claim_value(c))
        tags |= {t for _s, _t, t in c.parts}
    if face is None:
        return filing_places(
            {a: g[:3] for a, g in given.items()},
            {
                a: Figure((("", g[3], None),))
                for a, g in given.items()
                if g[3] is not None
            },
        )
    start = None if ptype == "instant" else _column_start(end, ptype, claims)
    return face.places(sorted(tags) or None, start, end, ptype, given=given)


def _column_start(end: date, ptype: str, claims: list) -> date | None:
    """A period start that stands for the claims' grain (FaceIndex columns are (ddate, quarters))."""
    quarters = {"Q": 1, "H1": 2, "9M": 3}.get(claims[0].grain, 4) if claims else 4
    return end - timedelta(days=quarters * 91)


def pick_claim(
    claims: list[sl.Claim],
    meta: dict[str, tuple[str | None, date | None, str, date | None]],
    end: date,
    ptype: str,
    face: FaceIndex | None = None,
) -> sl.Claim | None:
    """Authority v2 across the claims of one cell: only claims whose filing prints the column as a face column
    (face_column_eligible) compete, the latest filed wins (ties to the lower accession). meta: accession ->
    (filing key, filed, form, period_of_report). Unknown filing: not eligible (no evidence it prints the column)."""
    elig: dict[str, date | None] = {}
    place = _claim_places(claims, meta, end, ptype, face)
    for c in claims:
        m = meta.get(c.accession)
        if m is None:
            continue
        if face_column_eligible(m[2], m[3], end, ptype):
            elig[c.accession] = place.get(c.accession)
    best = latest_eligible(elig)
    if best is None:
        return None
    return next(c for c in claims if c.accession == best)


def pick_stated(
    claims: list[sl.Claim],
    meta: dict[str, tuple[str | None, date | None, str, date | None]],
    end: date | None = None,
    ptype: str = "instant",
    face: FaceIndex | None = None,
) -> sl.Claim | None:
    """The text_stated / stated_zero claim of a cell that no face-column claim wins. Such a claim is read from the
    filing's TEXT (a five-year summary, Item 5: "we have never paid a dividend"), never from a face column, so
    face_column_eligible cannot admit it (CVX dividends_per_share FY2015-17 quoted from the FY2019 10-K, TMUS FY2015-19).
    Its evidence is its own quote and locator: among the stated claims of a known filing that carry both, the latest
    filed wins (latest_eligible, ties to the lower accession). Pure."""
    elig: dict[str, date | None] = {}
    place = _claim_places(claims, meta, end or date.max, ptype, face)
    for c in claims:
        m = meta.get(c.accession)
        if (
            m is not None
            and sl.stated_kind(c.decision, c.flags)
            and (c.quote or "").strip()
            and (c.locator or "").strip()
        ):
            elig[c.accession] = place.get(c.accession)
    best = latest_eligible(elig)
    return next((c for c in claims if c.accession == best), None)


def _fix_covers(
    rows, concept_id: int, end: date, claim: sl.Claim | None = None
) -> bool:
    """A hand fix row covers the cell and wins it. It does not win when `claim` (the cell's picked resolver claim) is a
    component_sum whose parts strictly contain every covering fix's tags (sl.sum_supersedes_fix: the fix read one
    printed line of the sum, KO other_income_expense_net FY2015-25)."""
    fixes = [
        r
        for r in rows
        if sl.hand_fix_wins(r.rule_id, r.serve_note)
        and r.decision != "excluded"
        and concept_id in (r.canonical_concept_id, r.parent_concept_id)
        and era_holds(r.era_from, r.era_to, end)
    ]
    return (
        bool(fixes)
        and not sl.sum_supersedes_fix((r.tag for r in fixes), claim)
        and not sl.combined_badge_supersedes_fix(
            ((r.decision, r.reason_class) for r in fixes), claim
        )
    )


# a map row that says the company's filing prints this line as part of a combined line, or that the concept is not in
# the template: a resolver claim must not override it (JPM accounts receivable is 'Accrued interest and accounts
# receivable', 11 cells were served with no claim at all, 2026-11-14)
NO_SERVE_CLASSES = frozenset({"line_presented_combined", "combined"})


def map_forbids(rows, concept_id: int, end: date) -> str | None:
    """The reason a covering company_tag_map row forbids serving the concept at `end`, or None. Forbidden: a
    not_in_template / combined row (reason_class line_presented_combined or combined, or decision combined) that no
    value-bearing claim row (concept / component) of the same concept covers. Pure."""
    covering = [
        r
        for r in rows
        if concept_id in (r.canonical_concept_id, r.parent_concept_id)
        and era_holds(r.era_from, r.era_to, end)
    ]
    if any(r.decision in ("concept", "component") and r.tag for r in covering):
        return None
    for r in covering:
        if r.decision == "combined" or (
            r.decision == "not_in_template"
            and (r.reason_class or "") in NO_SERVE_CLASSES
        ):
            return f"map row {r.decision}/{r.reason_class or '-'} covers this period: the line is a combined line, not this concept"
    return None


STRUCTURAL_RULE_ID = sl.RULE_ID
PRINTED_ZERO = "printed_zero"
NO_STORED_FACT = "no stored fact for the part in that filing and column"


def printed_zero_ok(claim: sl.Claim, why: str, i: int = 0) -> bool:
    """Ruling 2026-11-14 (Dhairya): a line printed on the face with a dash or a zero is served as 0 with no fact id,
    the resolver's R page and line being the evidence. For a `mapped` claim flagged printed_zero whose value and node
    are exactly 0. Ruling 2026-11-16 (Dhairya): the same for a part of a `component_sum` (a dash inside the sum,
    NVDA FY2019 ConvertibleDebtCurrent): part `i`'s node is exactly 0 and printed on an R page (never a NOTE part).
    Both only when the filing stores no fact for the part (a stored fact is read as any other part). Pure."""
    if why != NO_STORED_FACT:
        return False
    try:
        if claim.decision == "component_sum":
            rp = claim.locs[i][0] if i < len(claim.locs) else None
            return (
                i < len(claim.node_values)
                and claim.node_values[i] != ""
                and Decimal(claim.node_values[i]) == 0
                and rp is not None
                and claim.stmts[i] != "NOTE"
            )
        if claim.decision != "mapped" or PRINTED_ZERO not in {
            f.strip() for f in claim.flags.split(";")
        }:
            return False
        return Decimal(claim.value) == 0 and all(
            Decimal(v) == 0 for v in claim.node_values if v
        )
    except (ArithmeticError, ValueError):
        return False


STATED_ZERO = sl.STATED_ZERO
TEXT_STATED = sl.TEXT_STATED


def stated_zero_claim_problem(claim: sl.Claim) -> str | None:
    """Ruling 2026-11-16 (Dhairya): a zero the filing STATES for the period is served as 0 with no fact id. The claim
    must carry the exact quote, the locator, the accession and a quote_period equal to its period. Pure."""
    return sl.stated_zero_problem(
        {
            "quote": claim.quote,
            "locator": claim.locator,
            "value": claim.value,
            "quote_period": claim.quote_period,
        },
        claim.period_end,
        claim.accession,
        sl.stated_kind(claim.decision, claim.flags) or STATED_ZERO,
    )


def comparative_refusals(
    conn: psycopg.Connection,
    company_id: int,
    rows,
    periods: dict[int, tuple[date, date, str]],
    concept_info: dict[int, tuple[str, str]],
) -> list[dict]:
    """Comparative-column guard (Ritwik 2026-11-15): a covering no-filing reason (no_public_filing_for_period /
    no_10k_presents_period) is refused for every period an accepted annual filing of the company prints a column
    for. Same shape as refuted_map_reasons entries; the cell stays open for the resolver. Read-only."""
    nf = [
        r
        for r in rows
        if (r.reason_class or "") in cg.NO_FILING_CODES
        and r.canonical_concept_id in concept_info
    ]
    if not nf:
        return []
    cols = cg.read_columns(conn, [company_id]).get(company_id, [])
    out = []
    for r in nf:
        cid = r.canonical_concept_id
        instant = concept_info[cid][1] == "balance_sheet"
        for pid, (_s, end, ptype) in periods.items():
            if (ptype == "instant") != instant or not era_holds(
                r.era_from, r.era_to, end
            ):
                continue
            hit = cg.presenting(cols, end, instant)
            if hit:
                out.append(
                    {
                        "canonical_concept_id": cid,
                        "period_id": pid,
                        "concept": concept_info[cid][0],
                        "period_end": end.isoformat(),
                        "accession": hit[0].accession,
                        "tag": "",
                        "value": "",
                        "decision": "comparative_presented",
                    }
                )
    return out


def refuted_map_reasons(
    conn: psycopg.Connection,
    company_id: int,
    cik: str | None,
    rows,
    periods: dict[int, tuple[date, date, str]],
    concept_info: dict[int, tuple[str, str]],
    path: Path | None = None,
) -> list[dict]:
    """False-reason guard on the serving side (reason_guard): the covering not_presented / combined map rows whose
    cited filing's own column holds evidence of the line, as {canonical_concept_id, period_id, ...}. Those reasons
    are not served (their blanks are dropped, they never forbid a value): the cell stays open. Read-only."""
    comparative = comparative_refusals(conn, company_id, rows, periods, concept_info)
    cand = []
    for r in rows:
        kind = rg.kind_of(r.decision, r.reason_class)
        cid = r.canonical_concept_id
        if kind and r.evidence_adsh and cid in concept_info:
            cand.append((r, kind, cid))
    if not cand:
        return comparative
    names = {concept_info[cid][0] for _r, _k, cid in cand}
    ctags = rg.concept_tags(conn, names)
    path = path or resolver_path()
    own: dict[tuple[str, str], set[str]] = {}
    if enabled() and path is not None and cik:
        own = sl.claim_tags(list(claims_for(path, cik.zfill(10))))
    todo = []  # (row, kind, cid, pid, end, instant, tags)
    for r, kind, cid in cand:
        name = rg.base_name(concept_info[cid][0])
        instant = concept_info[cid][1] == "balance_sheet"
        tags = ctags.get(name, set()) | own.get((cik or "", name), set())
        for pid, (_s, end, ptype) in periods.items():
            if (ptype == "instant") == instant and era_holds(r.era_from, r.era_to, end):
                todo.append((r, kind, cid, pid, end, instant, tags))
    facts = rg.read_facts(
        conn, company_id, {(t[0].evidence_adsh, g) for t in todo for g in t[6]}
    )
    ruled = rg.ruled_true_reasons()
    face = rg.read_face_tags(
        conn,
        {
            t[0].evidence_adsh
            for t in todo
            if rg.FACE_REASON in f"{t[0].reason or ''} {t[0].evidence_plabel or ''}"
        },
    )
    out = []
    for r, kind, cid, pid, end, instant, tags in todo:
        ev = rg.evidence_for(
            kind,
            end,
            instant,
            tags,
            f"{r.reason or ''} {r.evidence_plabel or ''}",
            {g: facts.get((r.evidence_adsh, g), []) for g in tags},
            rg.ruled_tags(
                ruled,
                r.evidence_adsh,
                rg.base_name(concept_info[cid][0]),
                {x.year for x in nearest_month_ends(end) | {end}},
                kind,
                tags,
            ),
        )
        ev = rg.face_evidence(
            ev, r.evidence_adsh, f"{r.reason or ''} {r.evidence_plabel or ''}", face
        )
        if ev:
            out.append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "concept": concept_info[cid][0],
                    "period_end": end.isoformat(),
                    "accession": r.evidence_adsh,
                    "tag": ev[0]["tag"],
                    "value": str(ev[0]["value"]),
                    "decision": r.decision,
                }
            )
    return comparative + out


def unclaimed(rows, cells: list[dict], periods, concept_info) -> list[dict]:
    """Claim sync: every cell served from the resolver must have a covering structural@1 value claim row in the map
    (company_tag_map.structural@1, decision concept/component). The cells that have none, as {concept, period_end}:
    structural-load did not write their claim (reject or conflict in its CSVs), so the serve and the map diverge. Pure."""
    out = []
    for c in cells:
        if c.get("value_source") in (STATED_ZERO, TEXT_STATED):
            continue  # carries its own quote and locator in the serve note; no map claim row by design
        cid = c["canonical_concept_id"]
        end = periods[c["period_id"]][1]
        if not any(
            r.rule_id == STRUCTURAL_RULE_ID
            and r.decision in ("concept", "component")
            and cid in (r.canonical_concept_id, r.parent_concept_id)
            and era_holds(r.era_from, r.era_to, end)
            for r in rows
        ):
            out.append({"concept": concept_info[cid][0], "period_end": end.isoformat()})
    return out


def _cash_components(
    conn: psycopg.Connection, accessions: set[str]
) -> set[tuple[str, str]]:
    """(accession, tag) of every tag that the filing's own calc tree makes a COMPONENT of a cash total printed on the
    balance-sheet face (AXP 2023: CashAndDueFromBanks 7,118 under 'Total cash and cash equivalents' 46,596). Such a
    node is a part of the face total, not the total: a cash_and_equivalents claim on it is not served."""
    if not accessions:
        return set()
    with conn.cursor() as cur:
        cur.execute(
            """select distinct f.accession, c.tag
               from fsn.calc_arc a
               join fsn.filing f on f.id = a.filing_id
               join fsn.tag p on p.id = a.parent_tag_id
               join fsn.tag c on c.id = a.child_tag_id
               where f.accession = any(%s) and p.tag like 'Cash%%' and p.tag <> c.tag
                 and exists (select 1 from fsn.line l
                             where l.filing_id = a.filing_id and l.stmt = 'BS' and l.tag_id = a.parent_tag_id)""",
            (sorted(accessions),),
        )
        return {(acc, tag) for acc, tag in cur.fetchall()}


def _stored_values(
    conn: psycopg.Connection,
    company_id: int,
    accessions: set[str],
    tags: set[str],
    ends: set[date],
):
    """(accession, tag, end) -> {'core': {value: ids}, 'fsn': {value: ids}} for exactly the pinned filings."""
    out: dict[tuple[str, str, date], dict[str, dict[Decimal, set[int]]]] = defaultdict(
        lambda: {
            "core": defaultdict(set),
            "fsn": defaultdict(set),
            "auth": defaultdict(set),
        }
    )
    if not accessions or not tags:
        return out
    with conn.cursor() as cur:
        cur.execute(
            """select fl.accession_number, c.tag, p.end_date, f.value, f.id, f.is_authoritative
               from core.fact f
               join core.concept c on c.id = f.concept_id
               join core.period p on p.id = f.period_id
               join core.filing fl on fl.id = f.filing_id
               where f.company_id = %s and fl.accession_number = any(%s) and c.tag = any(%s)
                 and p.end_date = any(%s) and not f.is_derived""",
            (company_id, sorted(accessions), sorted(tags), sorted(ends)),
        )
        for acc, tag, end, value, fid, auth in cur.fetchall():
            out[(acc, tag, end)]["core"][Decimal(value)].add(fid)
            if auth:
                out[(acc, tag, end)]["auth"][Decimal(value)].add(fid)
        cur.execute(
            """select f.accession, t.tag, v.ddate, v.qtrs, v.value, v.id
               from fsn.value v
               join fsn.tag t on t.id = v.tag_id
               join fsn.filing f on f.id = v.filing_id
               where v.company_id = %s and f.accession = any(%s) and t.tag = any(%s)
                 and v.dim_id = 0 and v.coreg = '' and v.iprx = 0 and v.value is not null""",
            (company_id, sorted(accessions), sorted(tags)),
        )
        fsn_rows = cur.fetchall()
    for acc, tag, ddate, qtrs, value, vid in fsn_rows:
        for end in ends:
            if fsn_end_matches(ddate, end) and (
                qtrs == 0 or 3 <= qtrs <= 5
            ):  # instant, or a yearly column
                out[(acc, tag, end)]["fsn"][Decimal(value)].add(vid)
    return out


def _fix_fit(
    fix: fxe.Correction, got: tuple[Decimal, str, set[int]] | str
) -> str | None:
    """Why a filer XBRL correction does not fit the part's stored facts, or None. The CSV cross-check stays: a correcting
    row needs the stored value to be its xbrl_value (or already the printed one); a supplying row needs no stored fact
    for the column at all (a different stored value there means the CSV is stale). Pure."""
    if isinstance(got, str):
        if fix.supplies and got.startswith("no stored fact"):
            return None
        return f"filer_xbrl_errors row does not fit the stored facts: {got}"
    v = got[0]
    if fix.supplies:
        return (
            None
            if v == fix.printed_value
            else (f"filer_xbrl_errors supplies {fix.printed_value} but {v} is stored")
        )
    if v in (fix.xbrl_value, fix.printed_value):
        return None
    return f"stored {v} is neither the CSV xbrl_value {fix.xbrl_value} nor the printed {fix.printed_value}"


def _part_value(
    got: dict[str, dict[Decimal, set[int]]], want: Decimal | None
) -> tuple[Decimal, str, set[int]] | str:
    """One stored value for a part, its source and ids; or the reason there is none. Two stored values (units: EPS in
    USD and USD/shares, a restated copy) resolve only by evidence: exactly one authoritative value, else the one the
    resolver node printed (the node value picks among stored values, it is never a value itself)."""
    core, fsn = got["core"], got["fsn"]
    if len(core) > 1:
        auth = got["auth"]
        if len(auth) == 1:
            core = dict(auth)
        elif want is not None and want in core:
            core = {want: core[want]}
    if len(core) == 1:
        ((v, ids),) = core.items()
        if fsn and v not in fsn:
            return "core.fact and fsn.value print different values for the part"
        return v, "sec_api", ids
    if len(core) > 1:
        return "two stored values for the part in that filing (units)"
    if len(fsn) > 1 and want is not None and want in fsn:
        fsn = {want: fsn[want]}
    if len(fsn) == 1:
        ((v, ids),) = fsn.items()
        return v, "fsn_xbrl", ids
    if len(fsn) > 1:
        return "two fsn values for the part in that filing"
    return "no stored fact for the part in that filing and column"


def _claim_value(c: sl.Claim) -> Decimal | None:
    """The value the resolver row claims for its cell, or None when it carries none (a text-only row). Pure."""
    if not c.value:
        return None
    try:
        return Decimal(str(c.value).replace(",", ""))
    except ArithmeticError:
        return None


DIFFERS_FROM_RESOLVER = "differs_from_resolver"
_MAX_SCALE = 6  # a filing reports at most in millions (XBRL decimals -6)


def _scale(v: Decimal) -> int:
    """The power of ten a whole value is rounded to, read from its trailing zeros (capped at millions). Pure."""
    if v != v.to_integral_value():
        return 0
    n, k = abs(int(v)), 0
    while n and n % 10 == 0 and k < _MAX_SCALE:
        n //= 10
        k += 1
    return k


def _rounds_to(exact: Decimal, rounded: Decimal) -> bool:
    k = _scale(rounded)
    floor = 10 ** (
        k + 1
    )  # under two significant digits left, the rounding proves nothing
    if k == 0 or abs(rounded) < floor:
        return False
    q = Decimal(10) ** k
    return (exact / q).quantize(Decimal(1), rounding="ROUND_HALF_UP") * q == rounded


def agrees(served: Decimal, want: Decimal) -> bool:
    """Equal, or one is the other at a coarser reporting scale: a later filing reprints the column in millions with one
    decimal (MRVL sbc FY2021: 241,500,000 in the FY2023 10-K, 241,539,000 in the FY2022 10-K the resolver read). A scale
    error (2,770,000 vs 2.77) or a partial line (short-term debt vs total) never agrees. Pure."""
    served, want = Decimal(served), Decimal(want)
    return served == want or _rounds_to(want, served) or _rounds_to(served, want)


def shape(served: Decimal, want: Decimal) -> str:
    """How a served copy differs from the resolver value: scale (10^3 / 10^6), sign, zero_vs_value or other. Pure."""
    served, want = Decimal(served), Decimal(want)
    if want == 0 or served == 0:
        return "zero_vs_value"
    if served == -want:
        return "sign"
    r = abs(served / want)
    if any(r in (k, 1 / k) for k in (Decimal(1000), Decimal(1000000))):
        return "scale"
    return "other"


def restated_later(c: dict, r: dict, filed: dict) -> bool:
    """Authority v2 (founder): a copy from a STRICTLY LATER filing than the resolver's is that filing's restated or
    recast column (ABT 2016 operating income, NVDA dividends_per_share after the 2021 split) and stays served, unless
    it differs by scale, sign or zero, which no restatement explains (STX dividends_per_share 2,770,000). Pure."""
    of = filed.get(c.get("_accession"))
    nf = filed.get(r.get("accession")) or r.get("filed")
    return (
        bool(of and nf and order_key(of) > order_key(nf))
        and shape(c["value"], r["value"]) == "other"
    )


def enforce_resolver(
    cells: list[dict],
    stats: dict,
    resolver_values: list[dict],
    periods: dict[int, tuple[date, date, str]],
    grain_of,
    rule_id: str,
    filed: dict | None = None,
) -> list[dict]:
    """A served value must equal its resolver node's value (Dhairya 2026-11-21: STX dividends_per_share FY2022 served
    2,770,000 and MRVL total_debt served the short-term part while the resolver held 2.77 and the full totals). Any cell
    of a key the resolver claims, from either path (a rejected direct claim leaves the tag-era cell; a later filing's
    copy is kept by apply_direct; a derived step fills a key), whose value differs is HELD: never served, an evidenced
    defect blank naming both values and the resolver's accession (the cell stays OPEN). A restated column of a strictly
    later filing (restated_later) stays served and is listed in stats['resolver_kept_restated']. `filed` maps accession
    -> filing date. Returns the held cells. Pure."""
    want = {(r["canonical_concept_id"], r["period_id"]): r for r in resolver_values}
    filed = filed or {}
    cell_orders = stats.pop(
        "_cell_orders", {}
    )  # an amendment's place in one cell (apply_direct)
    keep: list[dict] = []
    held: list[dict] = []
    restated: list[dict] = []
    for c in cells:
        r = want.get((c["canonical_concept_id"], c["period_id"]))
        if r is None or agrees(c["value"], r["value"]):
            keep.append(c)
            continue
        key_ = (c["canonical_concept_id"], c["period_id"])
        if restated_later(c, r, filed | cell_orders.get(key_, {})):
            keep.append(c)
            restated.append(
                {
                    "concept": r["concept"],
                    "period_id": c["period_id"],
                    "served": c["value"],
                    "served_accession": c.get("_accession"),
                    "resolver": r["value"],
                    "resolver_accession": r["accession"],
                }
            )
            continue
        held.append(c)
        key = {
            "canonical_concept_id": c["canonical_concept_id"],
            "period_id": c["period_id"],
        }
        stats.setdefault("held", []).append({**key, "reason": DIFFERS_FROM_RESOLVER})
        stats["blanks"] = [
            b
            for b in stats.get("blanks", [])
            if (b.get("canonical_concept_id"), b.get("period_id"))
            != (key["canonical_concept_id"], key["period_id"])
        ]
        start, end, ptype = periods[c["period_id"]]
        grain = grain_of(start, end, ptype)
        if grain is None:
            continue
        stats["blanks"].append(
            {
                **key,
                "concept_name": r["concept"],
                "state": "defect",
                "defect_class": "guard_hidden",
                "owner": "data_engineer_l1",
                "reason_code": DIFFERS_FROM_RESOLVER,
                "reason": f"stored copy {c['value']} ({c.get('_accession') or c.get('value_source')}) differs from "
                f"the resolver value {r['value']} ({r['accession']}): held, the served value must be the resolver's",
                "rule_id": rule_id,
                "period_start": start,
                "period_end": end,
                "grain": grain,
            }
        )
    cells[:] = keep
    stats["resolver_kept_restated"] = restated
    stats["resolver_held"] = [
        {
            "concept": want[(c["canonical_concept_id"], c["period_id"])]["concept"],
            "period_id": c["period_id"],
            "served": c["value"],
            "resolver": want[(c["canonical_concept_id"], c["period_id"])]["value"],
            "resolver_accession": want[(c["canonical_concept_id"], c["period_id"])][
                "accession"
            ],
        }
        for c in held
    ]
    return held


def direct_cells(
    conn: psycopg.Connection,
    company_id: int,
    cik: str | None,
    rows,
    periods: dict[int, tuple[date, date, str]],
    concept_info: dict[int, tuple[str, str]],
    path: Path | None = None,
) -> tuple[list[dict], dict[str, Any]]:
    """Cells served straight from the resolver, and counters (rejects carry the reason)."""
    stats: dict[str, Any] = {
        "claims": 0,
        "served": 0,
        "rejected": [],
        "fix_won": 0,
        "fix_won_cells": [],
        "no_claim_row": [],
        "resolver_values": [],
    }
    stats["refuted_reasons"] = refuted_map_reasons(
        conn, company_id, cik, rows, periods, concept_info, path
    )
    refuted_keys = {
        (x["canonical_concept_id"], x["period_id"]) for x in stats["refuted_reasons"]
    }
    path = path or resolver_path()
    if not enabled() or path is None or not cik:
        return [], stats
    mine = claims_for(path, cik.zfill(10))
    if not mine:
        return [], stats
    ids = {n: i for i, (n, _s) in concept_info.items()}
    groups: dict[tuple[str, date, str], list[sl.Claim]] = defaultdict(list)
    for c in mine:
        name = dl.served_concept(c.data_point, set(ids))
        if name in ids:
            groups[(name, c.period_end, c.grain)].append(c)
    stats["claims"] = len(groups)
    accessions = {c.accession for cs in groups.values() for c in cs}
    with conn.cursor() as cur:
        cur.execute(
            "select accession_number, id, filing_date, form, period_of_report from core.filing "
            "where accession_number = any(%s)",
            (sorted(accessions),),
        )
        meta = {a: (i, fd, form, por) for a, i, fd, form, por in cur.fetchall()}
        missing = sorted(accessions - set(meta))
        if missing:
            cur.execute(
                "select accession, id, accepted, form, period from fsn.filing where accession = any(%s)",
                (missing,),
            )
            for a, i, acc, form, per in cur.fetchall():
                meta[a] = (-i, acc.date() if acc else None, form, per)
    tags = {
        tag
        for cs in groups.values()
        for c in cs
        for _s, _t, tag in c.parts
        if not member_facts.is_member_part(tag)
    }
    member_rows = member_facts.read_member_rows(
        conn,
        company_id,
        accessions,
        {b for cs in groups.values() for c in cs for b in sl.member_bases(c.parts)},
    )

    def por_hints(cs: list[sl.Claim]) -> frozenset[date]:
        return frozenset(
            m[3] for c in cs if (m := meta.get(c.accession)) and isinstance(m[3], date)
        )

    col = {
        k: _period_id(periods, k[1], k[2], por_hints(cs)) for k, cs in groups.items()
    }
    ambiguous = {
        k: _period_hits(periods, k[1], k[2]) for k, v in col.items() if v is None
    }
    amb_pids = {p for hs in ambiguous.values() for p in hs}
    core_pids = _core_period_hits(conn, company_id, accessions, tags, amb_pids)
    for k, hs in ambiguous.items():
        if len(hs) > 1:
            col[k] = _by_stored_facts(periods, hs, groups[k], core_pids)
    stored = _stored_values(
        conn,
        company_id,
        accessions,
        tags,
        {v[1] for v in col.values() if v},
    )
    cash_parts = _cash_components(
        conn,
        {c.accession for k, cs in groups.items() if k[0] == CASH for c in cs},
    )
    quarter = _quarter_values(
        conn,
        company_id,
        [c for cs in groups.values() for c in cs if c.decision == QUARTERLY],
    )
    # the figures and acceptance times an amendment is ordered by (common/authority.filing_places)
    face = (
        load_face_indexes(conn, [company_id])[company_id]
        if any(original_form(m[2]) for m in meta.values())
        else None
    )
    cells: list[dict] = []
    fixes = fxe.load()
    dropped_facts = fsn_dropped.load()
    for (name, end, grain), cs in sorted(groups.items(), key=lambda kv: repr(kv[0])):
        cid = ids[name]

        def reject(why: str, name: str = name, end: date = end) -> None:
            stats["rejected"].append(
                {"concept": name, "period_end": end.isoformat(), "why": why}
            )

        located = col[(name, end, grain)]
        if located is None:
            cand = sorted(
                periods[p][1].isoformat() for p in _period_hits(periods, end, grain)
            )
            reject(
                "no unique core.period for the claim's column: "
                + (f"candidate ends {cand}" if cand else "no matching period")
            )
            continue
        pid, te = located
        home = sl.STATEMENT_CODE.get(concept_info[ids[name]][1], "")
        live = [c for c in cs if sl.quarantined(c, home) is None]
        picked = pick_claim(live, meta, te, periods[pid][2], face) if live else None
        if (
            picked is None and live
        ):  # a text_stated / stated_zero claim speaks from its quote, not a face column
            picked = pick_stated(live, meta, te, periods[pid][2], face)
        if _fix_covers(rows, cid, te, picked):
            stats["fix_won"] += 1
            stats["fix_won_cells"].append(
                {"concept": name, "period_end": te.isoformat()}
            )
            continue
        forbid = None if (cid, pid) in refuted_keys else map_forbids(rows, cid, te)
        if forbid:
            reject(forbid)
            continue
        if not live:
            reject("every claim's filing is quarantined (its own calc check failed)")
            continue
        if picked is None:
            reject("no filing that prints the column as a face column")
            continue
        c = picked
        if c.decision == DERIVED:
            why = derived_problem(c)
            if why:
                reject(why)
                continue
        if c.decision == QUARTERLY:
            qgot = quarterly_value(c, quarter.get(c.accession, {}))
            if isinstance(qgot, str):
                reject(qgot)
                continue
            qv, qids, qev = qgot
            stats["resolver_values"].append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": qv,
                    "accession": c.accession,
                    "filed": meta[c.accession][1],
                    "concept": name,
                }
            )
            cells.append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": qv,
                    "value_source": "fsn_xbrl",
                    "source_fact_ids": [],
                    "source_value_ids": qids,
                    "serve_note": f"structural resolver direct: {c.accession} column {end.isoformat()}; {QUARTERLY_BADGE}: "
                    f"the filing reports no annual per-share fact, the sum of its four quarterly facts {qev}",
                    "_scaled": False,
                    "_filing_id": meta[c.accession][0],
                    "_accession": c.accession,
                    "_filed": meta[c.accession][1],
                    "_dcml_keys": [],
                    "_structural_direct": True,
                }
            )
            continue
        if name == CASH and any(
            (c.accession, tag) in cash_parts for _s, _t, tag in c.parts
        ):
            reject(
                "cash node is a component of the BS face total cash line, not the total"
            )
            continue
        if c.decision == "component_sum" and periods[pid][2] == "instant":
            if sl.instant_sum_refused_for(c, name, concept_info[cid][1]):
                reject("instant component sum refused (only total_debt)")
                continue
        expect = _claim_value(c)
        if (
            expect is not None
        ):  # the resolver's claim for the key: enforce_resolver holds any served value that differs
            stats["resolver_values"].append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": expect,
                    "accession": c.accession,
                    "filed": meta[c.accession][1],
                    "concept": name,
                }
            )
        kind = sl.stated_kind(c.decision, c.flags)
        if kind:
            why = stated_zero_claim_problem(c)
            if why:
                reject(why)
                continue
            cells.append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": Decimal(c.value) if kind == TEXT_STATED else Decimal(0),
                    "value_source": kind,
                    "source_fact_ids": [],
                    "source_value_ids": [],
                    "serve_note": (
                        f"structural resolver direct: {c.accession} column {end.isoformat()}; {kind}: "
                        f"the filing states the value in its text, served with no fact id; "
                        f'locator: {c.locator}; quote: "{c.quote}"'
                    ),
                    "_scaled": False,
                    "_filing_id": meta[c.accession][0],
                    "_accession": c.accession,
                    "_filed": meta[c.accession][1],
                    "_dcml_keys": [],
                    "_structural_direct": True,
                }
            )
            continue
        parts: list[tuple[int, str, Decimal, str, set[int]]] = []
        label_part = False
        used_fixes: list[fxe.Correction] = []
        used_dropped: list[fsn_dropped.DroppedFact] = []
        member_cites: dict[str, str] = {}
        bad = None
        for i, (sign, _tax, tag) in enumerate(c.parts):
            want = (
                Decimal(c.node_values[i])
                if i < len(c.node_values) and c.node_values[i]
                else None
            )
            if tag == rcom.FACE_LABEL_PART:
                rp, ln = c.locs[i] if i < len(c.locs) else (None, None)
                label = face_label(conn, c.accession, rp, ln)
                counts = rcom.label_share_counts(label)
                if want is None or (
                    counts != [want] and want not in rcom.excluded_counts(label)
                ):
                    bad = f"{tag}: R{rp}:{ln} of {c.accession} does not print {want} (label {label!r})"
                    break
                member_cites[tag] = f'R{rp}:{ln} label "{label}"'
                label_part = True
                parts.append((sign, tag, want, "face_label", set()))
                continue
            if member_facts.is_member_part(tag):
                spec = member_facts.split_member_part(tag)
                hit = member_facts.resolve_member_part(
                    member_rows.get((c.accession, spec.base), []),
                    spec,
                    te,
                    want,
                    member_facts.axis_hint_of(c.flags),
                )
                if isinstance(hit, str):
                    bad = f"{tag}: {hit}"
                    break
                v, src, got_ids = hit.value, "fsn_xbrl", set(hit.ids)
                if hit.dropped:  # the filing prints it, the FSN ingest dropped it: the CSV row is the source
                    src = fsn_dropped.VALUE_SOURCE
                    used_dropped.extend(hit.dropped)
                tag = hit.part_tag
                rp, ln = c.locs[i] if i < len(c.locs) else (None, None)
                if rp:
                    member_cites[tag] = f"R{rp}" + (f":{ln}" if ln else "")
            else:
                got = _part_value(stored[(c.accession, tag, te)], want)
                fix = fxe.pick(
                    fixes.get((c.accession, tag, 0 if grain == "I" else 4), ()),
                    None if isinstance(got, str) else got[0],
                )
                if fix is not None:
                    why = _fix_fit(fix, got)
                    if why:
                        bad = f"{tag}: {why}"
                        break
                    parts.append(
                        (sign, tag, fix.printed_value, fxe.VALUE_SOURCE, set())
                    )
                    used_fixes.append(fix)
                    if i < len(c.node_values) and c.node_values[i]:
                        if Decimal(c.node_values[i]) != fix.printed_value:
                            bad = f"{tag}: printed {fix.printed_value} differs from the resolver node {c.node_values[i]}"
                            break
                    continue
                drop = dropped_facts.get(
                    (c.accession, tag, 0 if grain == "I" else 4, "")
                )
                if drop is not None and (
                    isinstance(got, str) and got.startswith("no stored fact")
                ):  # an undimensioned fact the filing prints and the FSN ingest dropped
                    parts.append(
                        (sign, tag, drop.value, fsn_dropped.VALUE_SOURCE, set())
                    )
                    used_dropped.append(drop)
                    continue
                if isinstance(got, str) and printed_zero_ok(c, got, i):
                    parts.append((sign, tag, Decimal(0), PRINTED_ZERO, set()))
                    continue
                if isinstance(got, str):
                    bad = f"{tag}: {got}"
                    break
                v, src, got_ids = got
            if i < len(c.node_values) and c.node_values[i]:
                if Decimal(c.node_values[i]) != v:
                    bad = f"{tag}: stored {v} differs from the resolver node {c.node_values[i]}"
                    break
            parts.append((sign, tag, v, src, got_ids))
        if bad:
            reject(bad)
            continue
        if c.decision == DERIVED:
            served, dev = derived_value(c, [p[2] for p in parts])
            flipped = False
            if served is None:
                reject(dev)
                continue
        elif c.decision == "mapped":
            served, flipped = apply_polarity(name, parts[0][2])
        else:
            signs = tuple(p[0] for p in parts)
            if c.value:  # the resolver's nodes carry no weights: the signs under which the stored parts sum to it
                sg, why = sl.solve_signs(c, [{p[2]} for p in parts])
                if sg is None:
                    reject(f"component sum not verified: {why}")
                    continue
                signs = sg
            served = Decimal(sum(g * p[2] for g, p in zip(signs, parts)))
            flipped = False
        if c.value and Decimal(c.value) != served:
            reject(f"stored value {served} differs from the resolver value {c.value}")
            continue
        if at_or_above_floor(name, served):
            # filer-scale hold (common/per_share_guard.py): a rare cell, so its other columns are read here (one batched
            # read of its (accession, tag) pairs); a filer_xbrl_errors correction already replaced the part value above
            _oth = other_columns(conn, company_id, {(c.accession, p[1]) for p in parts})
            if filer_scale_error(name, served, [o for vs in _oth.values() for o in vs]):
                if (
                    expect is not None
                ):  # the claim itself is the filer-scale value: it is no reference to enforce
                    stats["resolver_values"].pop()
                reject(
                    f"{FILER_SCALE_REASON}: {served} is 10^3 or 10^6 times the filing's other columns of the tag"
                )
                continue
        fix_src = any(p[3] == fxe.VALUE_SOURCE for p in parts)
        drop_src = any(p[3] == fsn_dropped.VALUE_SOURCE for p in parts)
        zero_src = any(p[3] == PRINTED_ZERO for p in parts)
        fsn_src = any(p[3] == "fsn_xbrl" for p in parts)
        core_ids = sorted({i for p in parts if p[3] == "sec_api" for i in p[4]})
        vids = sorted({i for p in parts if p[3] == "fsn_xbrl" for i in p[4]})
        note = (
            f"structural resolver direct: {c.accession} column {end.isoformat()} "
            + "; ".join(
                f"{t}={v}" + (f" [{member_cites[t]}]" if t in member_cites else "")
                for _s, t, v, _x, _f in parts
            )
            + (f"; filing checks: {c.checks}" if c.checks else "")
        )
        if flipped:
            note += "; " + flip_note(parts[0][2])
        for fx in used_fixes:
            note += "; " + fx.note()
        for df in used_dropped:
            note += "; " + df.note()
        if zero_src:
            zi = next(i for i, p in enumerate(parts) if p[3] == PRINTED_ZERO)
            rp, ln = c.locs[zi] if zi < len(c.locs) else (None, None)
            note += f"; printed_zero: the line is printed with a dash or 0 (R{rp}:{ln}), served as 0 with no fact id"
        fid = meta[c.accession][0]
        if c.decision == DERIVED:
            cells.append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": served,
                    "value_source": DERIVED,
                    "source_fact_ids": [],
                    "source_value_ids": [],
                    "serve_note": f"{DERIVED}: {dev} (printed in the same filing and column; the filing prints no {c.data_point} line)"
                    + (f"; filing checks: {c.checks}" if c.checks else ""),
                    "_scaled": False,
                    "_derived_not_printed": True,
                    "_filing_id": fid,
                    "_accession": c.accession,
                    "_filed": meta[c.accession][1],
                    "_dcml_keys": [],
                    "_structural_direct": True,
                }
            )
            continue
        cells.append(
            {
                "canonical_concept_id": cid,
                "period_id": pid,
                "value": served,
                "value_source": PRINTED_ZERO
                if zero_src
                else (
                    fxe.VALUE_SOURCE
                    if fix_src
                    else (
                        fsn_dropped.VALUE_SOURCE
                        if drop_src
                        else ("fsn_xbrl" if fsn_src else "sec_api")
                    )
                ),
                "source_fact_ids": [] if fsn_src else core_ids,
                "source_value_ids": vids if fsn_src else [],
                "serve_note": note,
                "_scaled": False,
                "_filing_id": fid,
                "_accession": c.accession,
                "_filed": meta[c.accession][1],
                "_dcml_keys": [],
                "_structural_direct": True,
                # the authority rule's input (cell_rules): undimensioned SEC-fact parts only, never a fix / dropped / printed-zero one
                "_restate": (
                    (
                        name.removesuffix("_resolved"),
                        str(te.year),
                        te.isoformat(),
                        0 if grain == "I" else 4,
                        c.accession,
                        [
                            (p[1], "", (1 if c.decision == "mapped" else signs[i]))
                            for i, p in enumerate(parts)
                        ],
                        served,
                    )
                    if not (fix_src or drop_src or zero_src or label_part)
                    and not any("[" in p[1] for p in parts)
                    and c.decision in ("mapped", "component_sum")
                    else None
                ),
            }
        )
    apply_authoritative_copy(conn, cells, meta, stats)
    stats["precise_kept"] = keep_precise_cells(
        conn, company_id, cells, meta, stats, periods
    )
    stats["served"] = len(cells)
    stats["no_claim_row"] = unclaimed(rows, cells, periods, concept_info)
    return cells, stats


def face_label(
    conn, accession: str, report: int | str | None, line: int | str | None
) -> str:
    """The exact label of one balance-sheet face line of a filing, '' when there is none."""
    if not report or not line:
        return ""
    row = conn.execute(
        "select coalesce(l.plabel, '') from fsn.line l join fsn.filing f on f.id = l.filing_id "
        "where f.accession = %s and l.report = %s and l.line = %s and l.stmt = 'BS' and not l.inpth",
        (accession, int(report), int(line)),
    ).fetchone()
    return row[0] if row else ""


def apply_authoritative_copy(conn, cells: list[dict], meta: dict, stats: dict) -> None:
    """Decision 12 (2026-11-29), once, in mapper/cell_rules: a served cell shows the value of the LATEST filing that prints its
    period as a face column, badge `restated`. Cells that carry `_restate` are judged in one batch; a differing latest copy replaces
    value, filing and fact ids, and the note starts with the `restated` marker. Cells with no face filing, a note-only figure or no
    identity keep their value. Listed in stats['restated']."""
    from scrooner_pipeline.certification import display_cert as dc
    from scrooner_pipeline.mapper import cell_rules as cr

    todo = [c for c in cells if c.get("_restate")]
    if not todo:
        return
    won = cr.authoritative_copies(
        [c["_restate"] for c in todo],
        dc.SqlFactSource(conn, timeout_ms=cr.AUTHORITY_READ_TIMEOUT_MS),
    )
    if not won:
        return
    accs = sorted({w.accession for w in won.values()} - set(meta))
    with conn.cursor() as cur:
        if accs:
            cur.execute(
                "select accession_number, id, filing_date, form, period_of_report from core.filing where accession_number = any(%s)",
                (accs,),
            )
            for a, i, fd, form, por in cur.fetchall():
                meta[a] = (i, fd, form, por)
            gone = sorted(set(accs) - set(meta))
            if gone:
                cur.execute(
                    "select accession, id, accepted, form, period from fsn.filing where accession = any(%s)",
                    (gone,),
                )
                for a, i, acc, form, per in cur.fetchall():
                    meta[a] = (-i, acc.date() if acc else None, form, per)
    done = []
    for c in todo:
        w = won.get(c["_restate"][:5])
        if w is None or w.accession not in meta:
            continue
        ids = cr.fsn_value_ids(conn, w)
        if len({t for t, _ in w.used}) != len(ids):
            continue  # a part of the later copy has no fsn row to cite: the shown value stays
        done.append(
            {
                "concept": w.key[0],
                "period_end": w.key[2],
                "was": str(c["value"]),
                "now": str(w.value),
                "accession": w.accession,
            }
        )
        c.update(
            value=w.value,
            value_source="fsn_xbrl",
            source_fact_ids=[],
            source_value_ids=ids,
            serve_note=f"{w.note}; {c['serve_note']}",
            _filing_id=meta[w.accession][0],
            _accession=w.accession,
            _filed=meta[w.accession][1],
            _restated=True,
        )
    stats["restated"] = done


def keep_precise_cells(
    conn: psycopg.Connection,
    company_id: int,
    cells: list[dict],
    meta: dict,
    stats: dict,
    periods: dict[int, tuple[date, date, str]],
) -> int:
    """Decision 12 precision for resolver cells, by the shared selector (FaceIndex.precise_filing): a cell read from a
    print that only re-rounds an earlier filing's figures takes that filing's, and its claim value moves with it."""
    todo = [c for c in cells if c.get("_restate") and c["period_id"] in periods]
    if not todo:
        return 0
    face = load_face_indexes(conn, [company_id])[company_id]
    n = 0
    for c in todo:
        keys = c["_restate"][5]
        tags = [t for t, _d, _s in keys]
        start, end, ptype = periods[c["period_id"]]
        fine = face.precise_filing(tags, c["_accession"], start, end, ptype)
        if fine is None:
            continue
        got = conn.execute(
            "select t.tag, v.id, v.value, f.id, f.filed from fsn.value v join fsn.tag t on t.id = v.tag_id "
            "join fsn.filing f on f.id = v.filing_id where f.accession = %s and t.tag = any(%s) and v.dim_id = 0 "
            "and v.coreg = '' and v.iprx = 0 and v.value is not null and v.qtrs = %s and v.ddate between %s and %s",
            (
                fine,
                tags,
                c["_restate"][3],
                end - timedelta(days=16),
                end + timedelta(days=16),
            ),
        ).fetchall()
        by_tag = {t: (vid, val, fid, fd) for t, vid, val, fid, fd in got}
        if set(by_tag) != set(tags):
            continue
        sign = 1 if len(keys) > 1 else (-1 if c["value"] < 0 else 1)
        value = (
            sum(s * by_tag[t][1] for t, _d, s in keys)
            if len(keys) > 1
            else sign * abs(by_tag[tags[0]][1])
        )
        _vid, _val, fid, fd = by_tag[tags[0]]
        meta.setdefault(fine, (-fid, fd, None, None))
        for r in stats.get("resolver_values", []):
            if (r["canonical_concept_id"], r["period_id"]) == (
                c["canonical_concept_id"],
                c["period_id"],
            ):
                r.update(value=value, accession=fine, filed=meta[fine][1])
        c.update(
            value=value,
            value_source="fsn_xbrl",
            source_fact_ids=[],
            source_value_ids=sorted(by_tag[t][0] for t in tags),
            serve_note=f"precise print of {fine} ({c['_accession']} only re-rounds it); {c['serve_note']}",
            _filing_id=meta[fine][0],
            _accession=fine,
            _filed=meta[fine][1],
        )
        n += 1
    return n


def _another_element(tag_era: dict, direct: dict) -> bool:
    """The tag-era cell reads no element the resolver claim reads: not a restated column of the claimed line. EPD FY2020:
    the resolver claims 'Depreciation, amortization and accretion' 2,071.9M; the FY2022 10-K's narrower 'Depreciation and
    accretion' 1,697M (amortization now printed apart) is in the tag era of that later filing and was kept as "later".
    A real rename is decided by the decision-12 face check (apply_authoritative_copy), which proves the line. Pure."""
    restate = direct.get("_restate")
    claim = {t for t, _, _ in restate[5]} if restate else set()
    read = {t for _, t, _ in tag_era.get("_dcml_keys") or ()}
    return bool(claim and read and not claim & read)


def _company_of(conn, meta: dict) -> int | None:
    """The company of the amendments among `meta` (accession -> (form, period_of_report)); None when there is none."""
    amended = sorted(a for a, m in meta.items() if original_form(m[0]))
    if not amended:
        return None
    row = conn.execute(
        "select company_id from fsn.filing where accession = any(%s) limit 1",
        (amended,),
    ).fetchone()
    return row[0] if row else None


def _cell_orders(
    face: FaceIndex | None, meta: dict, filed: dict, old: dict, direct: dict
) -> dict:
    """accession -> Place of two copies of one cell, `direct` carrying the column (its _restate tuple); empty when no
    amendment is involved or the column is unknown (the filing dates stand)."""
    restate = direct.get("_restate")
    if face is None or not restate:
        return {}
    end, quarters = date.fromisoformat(restate[2]), restate[3]
    accepted = face.order_of()
    given = {}
    for c in (old, direct):
        acc = c.get("_accession")
        if acc in meta and filed.get(acc) is not None:
            at = accepted[acc][2] if acc in accepted else filed[acc]
            given[acc] = (*meta[acc], at, c["value"])
    ptype = "instant" if quarters == 0 else "duration"
    start = None if quarters == 0 else end - timedelta(days=quarters * 91)
    return face.places([t for t, _d, _s in restate[5]], start, end, ptype, given=given)


def apply_direct(
    conn: psycopg.Connection,
    cells: list[dict],
    stats: dict,
    direct: list[dict],
    refuted: list[dict] | None = None,
) -> int:
    """Splice direct cells into the tag-era cells, and drop the held/blank entries of a replaced key (the resolver
    found the value). Authority v2 still rules between the two paths: a resolver row speaks for its own filing, so a
    tag-era cell read from a STRICTLY LATER eligible filing (the restated column: ABT 2016 operating income) stays,
    unless it differs from the resolver cell by scale (10^3 / 10^6), sign or zero, which no restatement explains (shape);
    from the same or an earlier filing, or no cell at all, the resolver cell wins. Kept cells that differ are listed
    in stats['structural_direct_kept_later_filing']. Returns how many cells were replaced or added."""
    have = {(c["canonical_concept_id"], c["period_id"]): c for c in cells}
    accs = sorted(
        {c["_accession"] for c in [*have.values(), *direct] if c.get("_accession")}
    )
    filed: dict[str, Any] = {}
    meta: dict[str, tuple] = {}  # accession -> (form, period_of_report)
    if accs:
        with conn.cursor() as cur:
            cur.execute(
                "select accession_number, filing_date, form, period_of_report from core.filing "
                "where accession_number = any(%s)",
                (accs,),
            )
            for acc, fd, *rest in cur.fetchall():
                filed[acc] = fd
                if rest:
                    meta[acc] = tuple(rest)
    # a direct cell's own filing date (core.filing or, for a filing the SEC API never loaded, fsn.filing.accepted): the authority
    # rule serves the LATEST face-column filing, which may exist only in fsn.*; enforce_resolver must still see it as later
    for d in direct:
        if d.get("_accession") and d.get("_filed"):
            filed.setdefault(d["_accession"], d["_filed"])
    # the shared selector's order (common/authority.filing_places): per cell, the figures decide an amendment's place
    face = (
        load_face_indexes(conn, [company_id_of])[company_id_of]
        if (company_id_of := _company_of(conn, meta)) is not None
        else None
    )
    stats["_filed_by_accession"] = filed
    use: list[dict] = []
    kept: list[dict] = []
    for d in direct:
        k = (d["canonical_concept_id"], d["period_id"])
        old = have.get(k)
        if old is not None and old.get("_accession"):
            of = filed.get(old["_accession"])
            nf = filed.get(d.get("_accession") or "") or d.get("_filed")
            order = _cell_orders(face, meta, filed, old, d)
            if order:
                stats.setdefault("_cell_orders", {})[k] = order
            of, nf = (
                order.get(old["_accession"], of),
                order.get(d.get("_accession") or "", nf),
            )
            # a later copy off by scale, sign or zero is no restatement (restated_later): the resolver cell wins (STX
            # dividends_per_share FY2022: the FY2024 10-K's 2,770,000 copy lost to the own 10-K's 2.77, resolver .91)
            if (
                of
                and nf
                and order_key(of) > order_key(nf)
                and not _another_element(old, d)
                and shape(old["value"], d["value"]) == "other"
            ):
                if old["value"] != d["value"]:
                    kept.append(
                        {
                            "key": k,
                            "kept": old["value"],
                            "direct": d["value"],
                            "kept_filing": old["_accession"],
                        }
                    )
                continue
        use.append(d)
    stats["structural_direct_kept_later_filing"] = kept
    keys = {(d["canonical_concept_id"], d["period_id"]) for d in use}
    cells[:] = [
        c for c in cells if (c["canonical_concept_id"], c["period_id"]) not in keys
    ] + use
    stats["held"] = [
        h
        for h in stats.get("held", [])
        if (h["canonical_concept_id"], h["period_id"]) not in keys
    ]
    gone = keys | {(x["canonical_concept_id"], x["period_id"]) for x in (refuted or [])}
    stats["blanks"] = [
        b
        for b in stats.get("blanks", [])
        if (b.get("canonical_concept_id"), b.get("period_id")) not in gone
    ]
    return len(use)
