"""Identities over the SERVED values, a post-pass of the cell proof: the filing's own arithmetic decides.

Founder direction 2026-11-13 (data-team/tags/STRUCTURAL-MAPPING.md): no operand lists. A served member is a node
(tag, column) of ONE filing, the statement filing it is served from (common/authority statement_filing), and that
filing's own calc linkbase arithmetic was already evaluated per column into fsn.filing_check (fsn_store/checks.py:
calc:<parent>:<group>, bs_assets_eq_liabilities_equity, cf_parts_eq_change, is_gross_profit, cross ties).

  node_mismatch          a served member whose value differs from its node in the statement filing (printed,
                         non-dimensional, same column, within the filer's dcml): identity_break (a vintage mix:
                         JPM 2015-Q1 assets from a later 10-Q's summary table).
  filer_arithmetic_fails the statement filing's own check for that column FAILS and the cell is one of its
                         members (the parent or a calc child): the filing is quarantined for those cells, DISAGREE
                         reason filer_arithmetic_fails, checks.identity carries the check id. Never served as PROVEN.
  hand_fallback          only where the filing has no filing_check row for the relation (no calc arcs, ~1%): the
                         minimal gross_profit / operating_income / assets = printed L&SE ties, source hand_fallback.
                         Net income IS to CF start stays (a cross-statement tie served-vs-CF line).

Tolerance is the filer's rounding (0.5 x unit per operand, fsn dcml; fsn_store/checks.tol_of). SKIPPED, never
derived, when a member is not served, not presented, combined, derived-not-printed (mapper/derived_cells.py) or
a derived Q4 / 6M / 9M span (not a filed column). Break marks each member that would be PROVEN as DISAGREE with
checks.identity = {name, source, members, lhs, rhs, diff, tolerance, ...}.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import product
from typing import Any

import psycopg

from scrooner_pipeline.common.filer_calc_lift import (  # noqa: F401  (re-exported: tests and shown.py)
    CHECK_MEMBERS,
    FACE_GAP_PARENT,
    FACE_GAP_RULE,
    PARENT_DP,
    CheckRow,
    face_gap_tie,
    lift_route,
    lifting_row,
    related_tags,
    residual_line_tie,
)
from scrooner_pipeline.mapper.dqc_checks import tolerance
from scrooner_pipeline.fsn_store.stmt_effective import effective_stmt_sql
from scrooner_pipeline.proof.fsn import STD_PREFIXES, FilingStructure, fsn_ddate
from scrooner_pipeline.proof.prove import DISAGREE, NOT_PRESENTED, PROVEN, Proof

REASON = "identity_break"
QUARANTINE_REASON = "filer_arithmetic_fails"

PeriodKey = tuple[str, date, date]  # (grain, start, end)
PrintedKey = tuple[str, date | None, date]  # (tag, start for durations, end)

# operand tags kept ONLY for mapper/derived_cells.py (total liabilities = L&SE - the equity side); no identity uses them
NCI_EQUITY_TAGS: tuple[str, ...] = (
    "MinorityInterest",
    "NonredeemableNoncontrollingInterest",
    "StockholdersEquityAttributableToNoncontrollingInterestContinuingOperations",
)
EQUITY_INCL_NCI_TAG = (
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
)
# mezzanine / temporary-equity operands (triage 2026-11-13, data-team/tags/red-cells/identity-breaks-2026-11-13.csv):
# ALL present are summed. The including-NCI total already holds the redeemable-NCI and parent lines, so those parts
# are dropped when it is printed (never counted twice).
TEMP_EQUITY_TOTAL_TAG = (
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests"
)
TEMP_EQUITY_PART_TAGS: tuple[str, ...] = (
    "TemporaryEquityCarryingAmountAttributableToParent",
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "RedeemableNoncontrollingInterestEquityOtherFairValue",
    "RedeemableNoncontrollingInterestEquityFairValue",
    "RedeemableNoncontrollingInterestEquityPreferredCarryingAmount",
)
TEMP_EQUITY_OTHER_TAGS: tuple[str, ...] = (
    "TemporaryEquityPreferredStockDividendObligation",
    "TemporaryEquityValueExcludingAdditionalPaidInCapital",
    "ConvertibleDebtEquity",
    "DebtInstrumentConvertibleCarryingAmountOfTheEquityComponent",
)
TEMP_EQUITY_TAGS: tuple[str, ...] = (
    TEMP_EQUITY_TOTAL_TAG,
    *TEMP_EQUITY_PART_TAGS,
    *TEMP_EQUITY_OTHER_TAGS,
)
LSE_TAGS = ("LiabilitiesAndStockholdersEquity", "LiabilitiesAndEquity")

NI_START_TAGS = frozenset(
    {"NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"}
)
NCI_INCOME_TAGS = (
    "NetIncomeLossAttributableToNoncontrollingInterest",
    "NetIncomeLossAttributableToRedeemableNoncontrollingInterest",
)
PRINTED_TAGS: tuple[str, ...] = NCI_INCOME_TAGS

# served members tied to their node in the statement filing
NODE_MEMBERS = frozenset(
    {
        "revenue",
        "cost_of_revenue",
        "gross_profit",
        "operating_expenses",
        "operating_income",
        "total_assets",
        "total_liabilities",
        "stockholders_equity",
        "cfo",
        "cash_flow_investing",
        "cash_flow_financing",
        "net_income",
    }
)
# hand fallback applies when the filing's column has none of these check rows
FALLBACK_COVER: dict[str, tuple[str, ...]] = {
    "gross_profit": ("is_gross_profit", "calc:GrossProfit:"),
    "operating_income": ("calc:OperatingIncomeLoss:",),
    "balance_sheet": ("bs_assets_eq_liabilities_equity",),
}


# (accession, ddate, qtrs) -> the filing's check rows for that column
FilingChecks = dict[tuple[str, date, int], list[CheckRow]]


def base_name(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def load_filing_checks(conn: psycopg.Connection, company_id: int) -> FilingChecks:
    """Every fsn.filing_check row of the company's filings, one query (batch per company, never per cell)."""
    out: FilingChecks = defaultdict(list)
    with conn.cursor() as cur:
        cur.execute(
            """
            select f.accession, fc.ddate, fc.qtrs, fc.stmt, fc.check_id, fc.ok, fc.lhs, fc.rhs, fc.tol,
                   fc.detail->'children'
            from fsn.filing_check fc join fsn.filing f on f.id = fc.filing_id
            where f.company_id = %s
            """,
            (company_id,),
        )
        for acc, dd, q, stmt, cid, ok, lhs, rhs, tol, kids in cur.fetchall():
            tags = tuple(k[0] for k in (kids or []) if k)
            out[(acc, dd, int(q))].append(
                CheckRow(
                    stmt,
                    cid,
                    bool(ok),
                    None if lhs is None else Decimal(lhs),
                    None if rhs is None else Decimal(rhs),
                    None if tol is None else Decimal(tol),
                    tags,
                )
            )
        apply_face_gaps(cur, out)
    return dict(out)


def apply_face_gaps(cur: Any, checks: FilingChecks) -> None:
    """Pass the failed L&SE calc rows that only omit printed mezzanine / noncontrolling lines (filer_calc_lift.
    face_gap_tie), for every reader of the company's check rows: the identity quarantine and the authority pool. One
    query each for lines, values and calc arcs, only when the company has such a failed row."""
    failed = [
        (key, row)
        for key, rows in checks.items()
        for row in rows
        if not row.ok and row.check_id.startswith(f"calc:{FACE_GAP_PARENT}:")
    ]
    if not failed:
        return
    accessions = sorted({key[0] for key, _row in failed})
    cur.execute(
        f"""
        select f.accession, l.report, l.line, t.tag, l.plabel, t.version
        from fsn.line l join fsn.filing f on f.id = l.filing_id join fsn.tag t on t.id = l.tag_id
        where f.accession = any(%s) and {effective_stmt_sql("l")} = 'BS' and not l.inpth
        """,
        (accessions,),
    )
    face: dict[str, list] = defaultdict(list)
    for acc, report, line, tag, label, version in cur.fetchall():
        custom = not str(version).startswith(STD_PREFIXES)
        face[acc].append((report, line, tag, label or "", custom))
    cur.execute(
        """
        select f.accession, t.tag, v.ddate, v.value
        from fsn.value v join fsn.filing f on f.id = v.filing_id join fsn.tag t on t.id = v.tag_id
        where f.accession = any(%s) and v.dim_id = 0 and v.qtrs = 0 and v.uom = 'USD' and v.coreg = ''
          and v.value is not null
        order by v.iprx desc
        """,
        (accessions,),
    )
    values = {(acc, tag, dd): Decimal(v) for acc, tag, dd, v in cur.fetchall()}
    cur.execute(
        """
        select f.accession, p.tag, c.tag
        from fsn.calc_arc a join fsn.filing f on f.id = a.filing_id
        join fsn.tag p on p.id = a.parent_tag_id join fsn.tag c on c.id = a.child_tag_id
        where f.accession = any(%s)
        """,
        (accessions,),
    )
    kids: dict[tuple[str, str], set[str]] = defaultdict(set)
    for acc, parent, child in cur.fetchall():
        kids[(acc, parent)].add(child)
    for (acc, ddate, _qtrs_), row in failed:
        below: set[str] = set()
        todo = list(row.children)
        while todo:
            for child in kids.get((acc, todo.pop()), ()):
                if child not in below:
                    below.add(child)
                    todo.append(child)
        found = face_gap_tie(
            row,
            face.get(acc, []),
            lambda t, a=acc, d=ddate: values.get((a, t, d)),
            below,
        )
        if found is not None:
            row.ok, row.face_gap = True, found


def mark_face_gaps(proofs: list[Proof], checks: FilingChecks) -> None:
    """Record on each cell of a column that passed on the face-complete sum why it passed. A PROVEN cell carries the
    reason in reason_text (cell_proof allows a reason_code on DISAGREE and NOT_PRESENTED only)."""
    for p in proofs:
        s = p.shown
        key = (s.accession or "", fsn_ddate(s.period_end), _qtrs(s.period_grain))
        for row in checks.get(key, []):
            if row.face_gap and related_tags(row, base_name(s.data_point_name), s.tags):
                p.checks[FACE_GAP_RULE] = row.face_gap
                if p.verdict == PROVEN and not p.reason_text:
                    lines = ", ".join(row.face_gap["omitted_face_lines"])
                    p.reason_text = (
                        f"{FACE_GAP_RULE}: {row.check_id} ties with the printed {lines}"
                    )
                break


def load_printed(
    conn: psycopg.Connection, company_id: int, floor: date
) -> dict[PrintedKey, Decimal]:
    """Printed (non-derived, authoritative) NCI income values (the net_income_cf tie). A key with two distinct
    values is ambiguous and dropped (never guess an operand)."""
    out: dict[PrintedKey, set[Decimal]] = defaultdict(set)
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.tag, p.period_type, p.start_date, p.end_date, f.value
            from core.fact f
            join core.concept c on c.id = f.concept_id
            join core.period p on p.id = f.period_id
            where f.company_id = %s and f.is_authoritative and not f.is_derived
              and c.taxonomy = 'us-gaap' and c.tag = any(%s) and p.end_date >= %s
            """,
            (company_id, list(PRINTED_TAGS), floor),
        )
        for tag, ptype, start, end, value in cur.fetchall():
            out[(tag, start if ptype == "duration" else None, end)].add(Decimal(value))
    return {k: next(iter(v)) for k, v in out.items() if len(v) == 1}


def not_printed(p: Proof) -> bool:
    """A cell that is no printed line: derived (a Q4 or a sum from a derived fact), or served with no source fact
    at all (mapper/derived_cells.py: gross profit = revenue - cost of revenue, total liabilities = L&SE - equity,
    family company_tag_map:derived_not_printed). An identity over it would only restate its own derivation."""
    s = p.shown
    return s.is_derived or (not s.source_fact_ids and not s.tags)


def cf_start_value(
    structures: dict[str, FilingStructure], proof: Proof
) -> tuple[str, Decimal] | None:
    """(tag, value) of the first cash-flow line of the filing the net_income cell came from, at the cell's
    annual column; None when the structure or the line is not there."""
    s = proof.shown
    st = structures.get(s.accession or "")
    if st is None or s.period_grain != "FY":
        return None
    lines = st.lines_on("CF")
    if not lines or lines[0].tag not in NI_START_TAGS:
        return None
    v = st.value(lines[0].tag, fsn_ddate(s.period_end), 4)
    if v is None:
        return None
    return lines[0].tag, v.value


def _qtrs(grain: str) -> int:
    return {"I": 0, "FY": 4}.get(grain, 1)


def _unit(nv: Any) -> Decimal:
    """The filer's rounding unit (fsn dcml); an exact print (dcml beyond 20, 'INF') has none."""
    d = nv.dcml
    if d is None:
        return Decimal(1)
    if abs(int(d)) > 20:
        return Decimal(0)
    return Decimal(10) ** (-int(d))


def node_mismatch(
    st: FilingStructure, dp: str, p: Proof, ddate: date, qtrs: int
) -> dict[str, Any] | None:
    """A served single-tag member whose value is not its node (tag, column) in the statement filing.
    The node is the cell's CLAIMED tag (the proof's claim, set from the mapping), not a tag of the source
    records: a resolver-served cell has source records of only some of its parts (MSFT/TXN opex = R&D + SG&A +
    restructuring listed as one part's tag; AMD cost of revenue claimed on CostOfGoodsAndServicesSold, source
    tag AmortizationOfAcquisitionRelatedIntangibles). A component-sum claim is no single node."""
    claim = p.checks.get("claim") or {}
    if claim.get("kind") == "component":
        return None
    tags = tuple(claim.get("tags") or ()) or p.shown.tags
    if len(tags) != 1:
        return None
    tag = tags[0]
    nv = st.value(tag, ddate, qtrs)
    if nv is None:
        return None
    tol = Decimal("0.5") * _unit(nv)
    diff = p.shown.value - nv.value
    if abs(diff) <= tol:
        return None
    return {
        "name": "node_mismatch",
        "source": "filing_check",
        "members": {dp: str(p.shown.value)},
        "tag": tag,
        "accession": st.adsh,
        "lhs": str(p.shown.value),
        "rhs": str(nv.value),
        "diff": str(diff),
        "tolerance": str(tol),
    }


def related(row: CheckRow, dp: str, p: Proof) -> bool:
    """Is the served cell a member of this check (named members, or the calc parent / one of its children)?"""
    return related_tags(row, dp, p.shown.tags)


def failing_unlifted(
    rows: list[CheckRow], dp: str, tags: tuple[str, ...]
) -> list[CheckRow]:
    """The failed checks of a filing column the cell belongs to that no independent tie lifts."""
    return [
        r
        for r in rows
        if not r.ok
        and related_tags(r, dp, tags)
        and lifting_row(rows, r, dp, tags) is None
    ]


def _covered(rows: list[CheckRow], identity: str) -> bool:
    return any(r.check_id.startswith(c) for r in rows for c in FALLBACK_COVER[identity])


# us-gaap elements whose definition is the total of cost of revenue AND operating expenses ("Total costs of sales and
# operating expenses for the period"). OperatingCostsAndExpenses excludes the costs related to production: not here.
OPEX_INCLUDING_COST_OF_REVENUE_TAGS = frozenset({"CostsAndExpenses"})


def opex_includes_cost_of_revenue(p: Proof | None) -> bool:
    """The served operating_expenses cell is ONE printed costs-and-expenses total (a single tag of
    OPEX_INCLUDING_COST_OF_REVENUE_TAGS), so cost of revenue sits inside it. A list of tags (a derivation, e.g.
    CostsAndExpenses minus the cost lines) is not that total. Pure."""
    return (
        p is not None
        and len(p.shown.tags) == 1
        and p.shown.tags[0] in OPEX_INCLUDING_COST_OF_REVENUE_TAGS
    )


def _usable(p: Proof | None) -> bool:
    """A member that may enter an identity: served, line presented, not a combined line."""
    return (
        p is not None
        and p.verdict != NOT_PRESENTED
        and not p.shown.combined
        and not (p.reason_code and "combined" in p.reason_code)
    )


def _lift_route_in(
    st: FilingStructure | None,
    rows: list[CheckRow],
    failed: CheckRow,
    dp: str,
    tags: tuple[str, ...],
    ddate: date,
    qtrs: int,
) -> dict[str, Any] | None:
    """common/filer_calc_lift.lift_route over this filing's structure (the loader calls the same function)."""
    if st is None:
        return lift_route(rows, failed, dp, tags)
    children: Sequence[tuple[str, bool]] = ()
    if failed.check_id.startswith("calc:"):
        _c, parent, grp = (failed.check_id.split(":") + ["", ""])[:3]
        children = st.calc_groups.get(parent, {}).get(grp) or ()

    def value_of(tag: str) -> Decimal | None:
        nv = st.value(tag, ddate, qtrs)
        return None if nv is None else nv.value

    return lift_route(
        rows,
        failed,
        dp,
        tags,
        children=children,
        value_of=value_of,
        face_tags=[ln.tag for ln in st.lines_on(failed.stmt)],
    )


def _evaluate(
    name: str,
    members: dict[str, Proof],
    lhs: Decimal,
    rhs: Decimal,
    extra: list[Decimal] | None = None,
    detail: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """The hand-fallback record when lhs and rhs differ beyond the operands' rounding slack, else None."""
    tol = tolerance([p.shown.value for p in members.values()] + list(extra or []))
    if abs(lhs - rhs) <= tol:
        return None
    rec: dict[str, Any] = {
        "name": name,
        "source": "hand_fallback",
        "members": {dp: str(p.shown.value) for dp, p in members.items()},
        "lhs": str(lhs),
        "rhs": str(rhs),
        "diff": str(lhs - rhs),
        "tolerance": str(tol),
    }
    if detail:
        rec["operands"] = detail
    return rec


FACE_ITEMS_MAX = 4


def _calc_descendants(st: FilingStructure, tags: set[str]) -> set[str]:
    """Every calc descendant of `tags` in the filing (all groups). Pure."""
    out: set[str] = set()
    todo = list(tags)
    while todo:
        for child, _neg in st.calc_children.get(todo.pop(), ()):
            if child not in out:
                out.add(child)
                todo.append(child)
    return out


def face_operating_items(
    st: FilingStructure | None,
    members: dict[str, Proof],
    ddate: date,
    qtrs: int,
    residual: Decimal,
) -> dict[str, Any] | None:
    """The served operating-income identity misses only the filer's other operating items: lines its income statement
    prints AFTER the served expense total and the other operands and BEFORE the operating income line, outside every
    operand's calc tree (UDR FY2024 10-K: total revenues 1,671,842 - 'Total operating expenses' 1,404,140 + 'Gain/(loss)
    on sale of real estate owned' 16,867 = operating income 284,569; EPD equity income; impairments, litigation and
    restructuring lines printed below the expense total). The residual (OI minus the operand arithmetic) must equal
    the sum of ALL such lines (each line enters once, its sign free: gains add, charges subtract), within the
    operands' rounding. The served opex must be a printed total (a calc parent in the filing), so a line the filer
    prints below it is outside it by construction. Same filing (the OI cell's), same column, undimensioned values.
    None when the face does not explain the residual. Pure."""
    oi = members.get("operating_income")
    opex = members.get("operating_expenses")
    if st is None or oi is None or opex is None:
        return None
    if len(oi.shown.tags) != 1 or len(opex.shown.tags) != 1:
        return None
    if not st.calc_children.get(opex.shown.tags[0]):
        return None  # the served opex is no printed total: a line below it may belong inside it
    lines = st.lines_on("IS")
    rep = next((ln.report for ln in lines if ln.tag == oi.shown.tags[0]), None)
    if rep is None:
        return None
    order: list[str] = []
    for ln in lines:
        if ln.report == rep and ln.tag not in order:
            order.append(ln.tag)
    oi_at = order.index(oi.shown.tags[0])
    operand_tags: set[str] = set()
    last = -1
    for dp, p in members.items():
        if dp == "operating_income":
            continue
        at = [order.index(t) for t in p.shown.tags if t in order]
        if not at:  # an operand not on this face: no position to read the items from
            return None
        last = max(last, *at)
        operand_tags.update(p.shown.tags)
    if last >= oi_at:
        return None
    inside = _calc_descendants(st, operand_tags)
    items: list[tuple[str, Decimal]] = []
    for tag in order[last + 1 : oi_at]:
        if tag in operand_tags or tag in inside:
            continue
        if _calc_descendants(st, {tag}) & operand_tags:
            return None  # a subtotal over an operand sits between: not a plain item
        nv = st.value(tag, ddate, qtrs)
        if nv is not None:
            items.append((tag, nv.value))
    if not items or len(items) > FACE_ITEMS_MAX:
        return None
    tol = tolerance([p.shown.value for p in members.values()] + [v for _t, v in items])
    for signs in product((1, -1), repeat=len(items)):
        if abs(sum(s * v for s, (_t, v) in zip(signs, items)) - residual) <= tol:
            return {
                "relation": "operands + printed operating items = operating_income",
                "accession": st.adsh,
                "items": {t: str(s * v) for s, (t, v) in zip(signs, items)},
                "residual": str(residual),
                "tolerance": str(tol),
            }
    return None


def _check_period(
    cells: dict[str, Proof],
    grain: str,
    start: date,
    end: date,
    printed: dict[PrintedKey, Decimal],
    cf_start: tuple[str, Decimal] | None,
    structures: dict[str, FilingStructure] | None,
    checks: FilingChecks | None,
) -> list[tuple[dict[str, Any], dict[str, Proof], str]]:
    """Every failed check of one company period: (record, member proofs, reason code)."""
    out: list[tuple[dict[str, Any], dict[str, Proof], str]] = []
    if grain == "Q" and (end - start).days > 100:
        return out  # a 6M/9M span is no filed column (C3)
    ddate, qtrs = fsn_ddate(end), _qtrs(grain)

    def get(*dps: str) -> dict[str, Proof] | None:
        got = {d: cells.get(d) for d in dps}
        if all(_usable(p) for p in got.values()):
            members: dict[str, Proof] = got  # type: ignore[assignment]
            # a derived Q4 is no filed column (C3); a derived-not-printed member would only restate its derivation
            if any(
                (grain == "Q" and p.shown.is_derived)
                or (d in ("gross_profit", "total_liabilities") and not_printed(p))
                for d, p in members.items()
            ):
                return None
            return members
        return None

    def v(m: dict[str, Proof], dp: str) -> Decimal:
        return m[dp].shown.value

    def add(rec: dict[str, Any] | None, m: dict[str, Proof]) -> None:
        if rec is not None:
            out.append((rec, m, REASON))

    def add_oi(rec: dict[str, Any] | None, m: dict[str, Proof]) -> None:
        """The operating-income hand fallback; a break the filer's printed operating items explain is no break
        (rule identity_face_operating_items, recorded on the members so the rule-scoped re-prove selects them)."""
        if rec is not None:
            oi = m["operating_income"]
            route = face_operating_items(
                (structures or {}).get(oi.shown.accession or ""),
                m,
                ddate,
                qtrs,
                Decimal(rec["rhs"]) - Decimal(rec["lhs"]),
            )
            if route is not None:
                for p in m.values():
                    p.checks["identity_face_operating_items"] = route
                return
        add(rec, m)

    # 1. each served member equals its node in the statement filing; 2. that filing's own check passes
    rows_of: dict[str, list[CheckRow]] = {}
    for dp, p in cells.items():
        if dp not in NODE_MEMBERS or not _usable(p) or not_printed(p):
            continue
        if grain == "Q" and p.shown.is_derived:
            continue
        acc = p.shown.accession or ""
        st = (structures or {}).get(acc)
        if st is not None:
            add(node_mismatch(st, dp, p, ddate, qtrs), {dp: p})
        rows = (checks or {}).get((acc, ddate, qtrs), [])
        rows_of[dp] = rows
        for r in rows:
            if not r.ok and related(r, dp, p):
                route = _lift_route_in(st, rows, r, dp, p.shown.tags, ddate, qtrs)
                if route is not None:
                    # the filing's own printed arithmetic ties (route recorded): the failed group is an incomplete
                    # or mis-weighted calc linkbase, not a wrong value
                    p.checks.setdefault("quarantine_lifted", []).append(
                        {
                            "failed_check": r.check_id,
                            "accession": acc,
                            "lhs": str(r.lhs),
                            "rhs": str(r.rhs),
                            **route,
                        }
                    )
                    continue
                rec = {
                    "name": r.check_id,
                    "source": "filing_check",
                    "check_id": r.check_id,
                    "stmt": r.stmt,
                    "accession": acc,
                    "members": {dp: str(p.shown.value)},
                    "lhs": str(r.lhs),
                    "rhs": str(r.rhs),
                    "diff": str((r.lhs or 0) - (r.rhs or 0)),
                    "tolerance": str(r.tol),
                }
                out.append((rec, {dp: p}, QUARANTINE_REASON))

    def uncovered(identity: str, dp: str) -> bool:
        """No filing_check row for the relation in the member's filing column: the hand fallback judges it."""
        return not _covered(rows_of.get(dp, []), identity)

    if grain in ("FY", "Q"):
        m = get("revenue", "cost_of_revenue", "gross_profit")
        if m and uncovered("gross_profit", "gross_profit"):
            add(
                _evaluate(
                    "gross_profit",
                    m,
                    v(m, "revenue") - v(m, "cost_of_revenue"),
                    v(m, "gross_profit"),
                ),
                m,
            )
        m = get("gross_profit", "operating_expenses", "operating_income")
        if m:
            if uncovered("operating_income", "operating_income"):
                add_oi(
                    _evaluate(
                        "operating_income",
                        m,
                        v(m, "gross_profit") - v(m, "operating_expenses"),
                        v(m, "operating_income"),
                    ),
                    m,
                )
        elif cells.get("gross_profit") is None and opex_includes_cost_of_revenue(
            cells.get("operating_expenses")
        ):
            # the served operating expenses are the filer's total costs and expenses, cost of revenue inside them (ORCL
            # FY2024 'Total operating expenses' 37,608 holds its three cost lines 15,143): revenue - opex = OI, and
            # cost of revenue is no second operand (it was subtracted twice: 210 vs 15,353)
            m = get("revenue", "operating_expenses", "operating_income")
            if m and uncovered("operating_income", "operating_income"):
                # rule identity_costs_and_expenses (proof/rules.py): recorded on the period's cells, the cost cell too,
                # so the rule-scoped re-prove selects them
                for dp in (
                    "revenue",
                    "cost_of_revenue",
                    "operating_expenses",
                    "operating_income",
                ):
                    if cells.get(dp) is not None:
                        cells[dp].checks["identity_costs_and_expenses"] = {
                            "relation": "revenue - operating_expenses = operating_income",
                            "opex_tag": "CostsAndExpenses",
                        }
                add_oi(
                    _evaluate(
                        "operating_income",
                        m,
                        v(m, "revenue") - v(m, "operating_expenses"),
                        v(m, "operating_income"),
                    ),
                    m,
                )
        elif cells.get("gross_profit") is None:
            m = get(
                "revenue", "cost_of_revenue", "operating_expenses", "operating_income"
            )
            if m and uncovered("operating_income", "operating_income"):
                add_oi(
                    _evaluate(
                        "operating_income",
                        m,
                        v(m, "revenue")
                        - v(m, "cost_of_revenue")
                        - v(m, "operating_expenses"),
                        v(m, "operating_income"),
                    ),
                    m,
                )
    if grain == "I":
        m = get("total_assets", "total_liabilities", "stockholders_equity")
        if m and uncovered("balance_sheet", "total_assets"):
            # fallback: assets = the filing's printed L&SE (the face total); never derived from the parts
            st = (structures or {}).get(m["total_assets"].shown.accession or "")
            lse = next(
                (
                    lv
                    for t in LSE_TAGS
                    if st is not None and (lv := st.value(t, ddate, 0)) is not None
                ),
                None,
            )
            if lse is not None:
                add(
                    _evaluate(
                        "balance_sheet",
                        {"total_assets": m["total_assets"]},
                        v(m, "total_assets"),
                        lse.value,
                        [lse.value],
                        {"LiabilitiesAndStockholdersEquity": str(lse.value)},
                    ),
                    m,
                )
    if grain == "FY":
        m = get("net_income")
        if m and cf_start is not None:
            tag, start_v = cf_start
            ni = v(m, "net_income")
            extra: list[Decimal] = []
            detail = {tag: str(start_v)}
            rhs = start_v
            nci_inc: Decimal | None = Decimal(0)
            if tag == "ProfitLoss":
                nci_inc = next(
                    (
                        x
                        for t in NCI_INCOME_TAGS
                        if (x := printed.get((t, start, end))) is not None
                    ),
                    None,
                )
                if nci_inc is None and ni == start_v:
                    nci_inc = Decimal(0)
            if (
                nci_inc is not None
            ):  # NCI income not printed: parent vs total cannot be told apart
                rhs = start_v - nci_inc
                if tag == "ProfitLoss":
                    extra.append(nci_inc)
                    detail["nci_income"] = str(nci_inc)
                add(
                    _evaluate("net_income_cf", m, ni, rhs, [start_v, *extra], detail),
                    m,
                )
    return out


SPLIT_REASON = "split_parts_do_not_sum_to_combined_line"


def _check_splits(
    cells: dict[str, Proof],
    grain: str,
    end: date,
    structures: dict[str, FilingStructure] | None,
) -> list[tuple[dict[str, Any], dict[str, Proof], str]]:
    """Founder decision 2026-11-16 (CERTIFICATION-METHOD): a combined face line split into data points from the notes
    must be the SUM of its parts. For each combined row spanning a served cell (Shown.combined_splits), when every
    spanned concept is served, PROVEN, printed and read from ONE filing, and that filing prints the combined line in
    the column, the parts' SIGNED sum (split_part_weight below) must equal the printed line within the filer's rounding.
    Judged only when parts and line are all non-negative. A part that is missing, unproven or from another filing
    leaves the split unjudged here (that is coverage, not a wrong value)."""

    def split_part_weight(
        st: FilingStructure,
        line_tag: str,
        concept: str,
        member: Proof,
        members: dict[str, Proof | None],
    ) -> Decimal:
        """The sign a split part enters its combined face line with. (1) The filing's own calc weight when the part's one
        printed tag is a calc child of the line. (2) Otherwise (the part is a NOTE fact, MRK 'Other (income) expense, net'
        = other 831 + interest income 343 - interest expense 772 = 402 FY2018) the concept's polarity
        (common/polarity.py): when the split mixes fixed-positive concepts (expenses) with signed ones, the line is a
        signed net line and every expense part enters it negatively. A split of only expenses (or only signed concepts)
        adds plainly (D&A = depreciation + amortization)."""
        from scrooner_pipeline.common.polarity import (
            is_fixed_positive,
        )

        tags = member.shown.tags
        if len(tags) == 1:
            for child, negative in st.calc_children.get(line_tag) or []:
                if child == tags[0]:
                    return Decimal(-1) if negative else Decimal(1)
        fixed = {c: is_fixed_positive(c) for c, m in members.items() if m is not None}
        if len(set(fixed.values())) > 1 and fixed[concept]:
            return Decimal(-1)
        return Decimal(1)

    out: list[tuple[dict[str, Any], dict[str, Proof], str]] = []
    if not structures:
        return out
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for p in list(cells.values()):
        for tag, comps in p.shown.combined_splits:
            if (tag, comps) in seen:
                continue
            seen.add((tag, comps))
            members = {c: cells.get(base_name(c)) for c in comps}
            if not all(
                m is not None and _usable(m) and m.verdict == PROVEN
                for m in members.values()
            ):
                continue
            accs = {m.shown.accession for m in members.values() if m is not None}
            acc = next(iter(accs)) if len(accs) == 1 else None
            st = structures.get(acc or "")
            if st is None:
                continue
            ddate, qtrs = fsn_ddate(end), _qtrs(grain)
            line = st.value(tag, ddate, qtrs)
            if line is None:
                continue
            vals = [m.shown.value for m in members.values() if m is not None]
            if line.value < 0 or any(v < 0 for v in vals):
                continue
            weights = {
                c: split_part_weight(st, tag, c, m, members)
                for c, m in members.items()
                if m is not None
            }
            total = sum(
                (weights[c] * m.shown.value for c, m in members.items() if m),
                Decimal(0),
            )
            tol = tolerance([*vals, line.value])
            for m in members.values():
                assert m is not None
                m.checks["split_parts"] = {
                    "status": "pass" if abs(total - line.value) <= tol else "fail",
                    "combined_tag": tag,
                    "combined_line": str(line.value),
                    "parts_sum": str(total),
                    "weights": {c: str(w) for c, w in weights.items()},
                    "accession": acc,
                }
            if abs(total - line.value) <= tol:
                continue
            rec = {
                "name": f"split:{tag}",
                "source": "split_check",
                "members": {c: str(m.shown.value) for c, m in members.items() if m},
                "lhs": str(total),
                "rhs": str(line.value),
                "diff": str(total - line.value),
                "tolerance": str(tol),
            }
            out.append(
                (rec, {c: m for c, m in members.items() if m is not None}, SPLIT_REASON)
            )
    return out


def apply_identities(
    proofs: list[Proof],
    printed: dict[PrintedKey, Decimal] | None = None,
    structures: dict[str, FilingStructure] | None = None,
    checks: FilingChecks | None = None,
) -> dict[str, int]:
    """Post-pass over a company's proofs (in place). Returns {check name: failures}; a quarantined column counts
    under its check id. `checks` None = filing_check not loaded: every identity is judged by the hand fallback."""
    printed = printed or {}
    mark_face_gaps(proofs, checks or {})
    by_period: dict[PeriodKey, dict[str, Proof]] = defaultdict(dict)
    for p in proofs:
        s = p.shown
        key = (s.period_grain, s.period_start, s.period_end)
        b = base_name(s.data_point_name)
        cur = by_period[key].get(b)
        if cur is None or (
            s.data_point_name.endswith("_resolved")
            and not cur.shown.data_point_name.endswith("_resolved")
        ):
            by_period[key][b] = p
    counts: dict[str, int] = defaultdict(int)
    seen_columns: set[tuple[str, str, date, int]] = set()
    for (grain, start, end), cells in by_period.items():
        ni = cells.get("net_income")
        cf_start = cf_start_value(structures, ni) if structures and ni else None
        for rec, members, reason in [
            *_check_period(
                cells, grain, start, end, printed, cf_start, structures, checks
            ),
            *_check_splits(cells, grain, end, structures),
        ]:
            if reason in (REASON, SPLIT_REASON):
                counts[rec["name"]] += 1
            else:  # one filing column's failed check counts once, however many cells it holds
                col = (rec["accession"], rec["check_id"], end, _qtrs(grain))
                if col not in seen_columns:
                    seen_columns.add(col)
                    counts[rec["name"]] += 1
            for p in members.values():
                p.checks.setdefault("identity", rec)
                if p.verdict == PROVEN:
                    p.verdict, p.reason_code = DISAGREE, reason
                    p.reason_text = (
                        f"identity {rec['name']} breaks: {rec['lhs']} vs {rec['rhs']} "
                        f"(diff {rec['diff']}, tolerance {rec['tolerance']})"
                        if reason in (REASON, SPLIT_REASON)
                        else f"the filing's own check {rec['check_id']} fails: {rec['lhs']} vs {rec['rhs']} "
                        f"(tolerance {rec['tolerance']})"
                    )
    return dict(counts)
