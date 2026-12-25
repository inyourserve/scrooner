"""One definition of when a filer's FAILED calc check is lifted (quarantine lifted), shared by the proof
(proof/identities.py: lifting_row, residual_line_tie) and the structural loader (mapper/structural_loader.py
quarantined / structural_direct): a lifted filing is both loaded and proven. Pure: no DB, no FilingStructure.

A failed calc group of a filing column says the filer's calc linkbase omits or mis-weights a child; the cell is lifted
ONLY from the same filing column, by one of these routes (recorded as `route` in the check detail):

  independent_tie              a passing printed-totals check of the column names the parent's data point, or an
                               alternative calc group of the same parent passes (LLY CFO 2019).
  cf_parts_eq_change           the failed group is the net-change-in-cash tree (CF_CHANGE_RE) and the same column's
                               cf_parts_eq_change passes (ISRG FY2019; fsn_store/checks.cf_change_check records
                               calc_tree_failed when the printed numbers tie but the tree does not).
  printed_residual_child_excluded / printed_residual_line_omitted
                               the group's residual (parent minus children sum) equals exactly one printed line
                               within the filer's rounding: a child the printed parent does not include (NEE FY2020
                               opex, gain on disposal) or a same-statement face line the group omits (NEE FY2020
                               operating income; NEE FY2024 L&SE + 401 redeemable NCI).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from scrooner_pipeline.fsn_store.checks import CF_CHANGE_RE

# data points that are members of a filing_check by name (the calc:<parent>:<group> checks are matched by tag)
CHECK_MEMBERS: dict[str, tuple[str, ...]] = {
    "bs_assets_eq_liabilities_equity": (
        "total_assets",
        "total_liabilities",
        "stockholders_equity",
    ),
    "cf_parts_eq_change": ("cfo", "cash_flow_investing", "cash_flow_financing"),
    "is_gross_profit": ("revenue", "cost_of_revenue", "gross_profit"),
    "is_ni_total_minus_nci_eq_parent": ("net_income",),
    "cross_cf_ni_eq_is_ni": ("net_income",),
}


class CheckRow:
    """One fsn.filing_check row of a filing column."""

    __slots__ = ("check_id", "children", "face_gap", "lhs", "ok", "rhs", "stmt", "tol")

    def __init__(
        self,
        stmt: str,
        check_id: str,
        ok: bool,
        lhs: Decimal | None,
        rhs: Decimal | None,
        tol: Decimal | None,
        children: tuple[str, ...] = (),
    ) -> None:
        self.stmt, self.check_id, self.ok = stmt, check_id, ok
        self.lhs, self.rhs, self.tol, self.children = lhs, rhs, tol, children
        # set when a failed row passes on the face-complete sum (face_gap_tie)
        self.face_gap: dict[str, Any] | None = None


def related_tags(row: CheckRow, dp: str, tags: tuple[str, ...]) -> bool:
    """Is a cell (data point `dp`, source `tags`) a member of this check (named members, or the calc parent / one of
    its children)?"""
    if row.check_id in CHECK_MEMBERS:
        return dp in CHECK_MEMBERS[row.check_id]
    if row.check_id.startswith("calc:"):
        parent = row.check_id.split(":")[1]
        return any(t == parent or t in row.children for t in tags)
    return False


# calc parents that are served totals the named identities (CHECK_MEMBERS) tie by data point
PARENT_DP: dict[str, str] = {
    "NetCashProvidedByUsedInOperatingActivities": "cfo",
    "NetCashProvidedByUsedInInvestingActivities": "cash_flow_investing",
    "NetCashProvidedByUsedInFinancingActivities": "cash_flow_financing",
    "Assets": "total_assets",
    "Liabilities": "total_liabilities",
    "StockholdersEquity": "stockholders_equity",
    "GrossProfit": "gross_profit",
    "NetIncomeLoss": "net_income",
}


def lifting_row(
    rows: list[CheckRow], failed: CheckRow, dp: str, tags: tuple[str, ...]
) -> CheckRow | None:
    """The independent tie that lifts a failed calc group's quarantine, ONLY from the SAME filing column (`rows`).
    The group's parent total must be tied independently of the failed sum: a printed-totals identity of that column
    that PASSES and names the parent's data point (cf_parts_eq_change for the three cash-flow totals, the balance-sheet
    identity, gross profit), or an alternative calc group of the same parent that passes. The failed group then only
    says the filer's calc linkbase omits a child (LLY CFO 2019: the Elanco discontinued-operations line is no calc
    child). A cell that is the parent is lifted by that; a CHILD cell needs its own passing tie as well (net income
    IS = CF), because a failed sum cannot say which child is wrong. Returns the tie row or None. Pure."""
    if not failed.check_id.startswith("calc:"):
        return None
    parent = failed.check_id.split(":")[1]
    tie: CheckRow | None = None
    for r in rows:
        if r is failed or r.check_id == failed.check_id or not r.ok:
            continue
        if r.check_id.startswith("calc:"):
            if r.check_id.split(":")[1] == parent:
                tie = r
                break
        elif PARENT_DP.get(parent) in CHECK_MEMBERS.get(r.check_id, ()):
            tie = r
            break
        elif r.check_id == "cf_parts_eq_change" and CF_CHANGE_RE.match(parent):
            # the failed group is the filer's net-change-in-cash tree; the same column's printed cash-flow totals
            # tie to the printed change (cf_parts_eq_change passes, calc_tree_failed recorded): ISRG FY2019
            tie = r
            break
    if tie is None:
        return None
    if parent in tags:
        return tie
    own = next(
        (
            r
            for r in rows
            if r.ok
            and r.check_id != failed.check_id
            and not r.check_id.startswith("calc:")
            and related_tags(r, dp, tags)
        ),
        None,
    )
    return tie if own is not None else None


FACE_GAP_RULE = "filer_calc_omits_face_line"
FACE_GAP_PARENT = "LiabilitiesAndStockholdersEquity"

# temporary equity and noncontrolling interests, the lines a balance sheet prints between liabilities and equity
_MEZZANINE_TAG = re.compile(
    r"Redeemable|TemporaryEquity|MinorityInterest|NoncontrollingInterest"
)
_MEZZANINE_LABEL = re.compile(
    r"redeemable|temporary equity|non-?controlling interest|minority interest",
    re.IGNORECASE,
)
# totals that hold equity or liabilities whatever their name says
_NOT_MEZZANINE = re.compile(
    r"StockholdersEquity|PartnersCapital|^Liabilit|IncludingPortion"
)
# calc children that are not liability lines: they never set where the liabilities section ends
_EQUITY_SIDE = re.compile(
    r"Equity|PartnersCapital|MembersCapital|Redeemable|MinorityInterest|NoncontrollingInterest|RetainedEarnings|"
    r"Stock|PaidInCapital|ComprehensiveIncome"
)


def face_gap_tie(
    failed: CheckRow,
    face: Sequence[tuple[int, int, str, str, bool]],
    value_of: Callable[[str], Decimal | None],
    descendants: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Rule filer_calc_omits_face_line (Dhairya, 2026-12-25). The filer's L&SE calc group leaves out lines the balance
    sheet prints between liabilities and equity: redeemable stock, temporary equity, noncontrolling interests. The
    total is checked against the face-complete sum: it passes only when the group's residual equals, within the
    filer's rounding, the sum of ALL those printed lines (AES FY2017: 36,124 - 32,436 = 782 + 2,906). A residual that
    needs any other line stays failed. Only lines printed between the end of the liabilities section (the last of the
    `Liabilities` total and the group's liability children) and the L&SE total count; a balance sheet where neither is
    printed stays failed. `face` = the balance sheet's (report, line, tag, label, is_custom);
    `descendants` = calc descendants of the group's children (already inside the sum). Pure."""
    if (
        failed.ok
        or failed.stmt != "BS"
        or failed.check_id.split(":")[:2] != ["calc", FACE_GAP_PARENT]
        or failed.lhs is None
        or failed.rhs is None
        or failed.tol is None
    ):
        return None
    children = set(failed.children)
    inside = children | set(descendants)
    for report, total_line, tag, _label, _custom in face:
        if tag != FACE_GAP_PARENT:
            continue
        above = [f for f in face if f[0] == report and f[1] < total_line]
        liabilities_end = max(
            (
                f[1]
                for f in above
                if f[2] == "Liabilities"
                or (f[2] in children and not _EQUITY_SIDE.search(f[2]))
            ),
            default=None,
        )
        if liabilities_end is None:
            continue
        lines: dict[str, Decimal] = {}
        for _r, line, t, label, custom in above:
            if line <= liabilities_end or t in inside or _NOT_MEZZANINE.search(t):
                continue
            if not (
                _MEZZANINE_TAG.search(t) or (custom and _MEZZANINE_LABEL.search(label))
            ):
                continue
            v = value_of(t)
            if v:
                lines[t] = v
        total = sum(lines.values(), Decimal(0))
        if (
            abs(total) > 2 * failed.tol
            and abs(failed.lhs - failed.rhs - total) <= failed.tol
        ):
            return {
                "rule": FACE_GAP_RULE,
                "check_id": failed.check_id,
                "total": str(failed.lhs),
                "calc_sum": str(failed.rhs),
                "omitted_face_lines": {t: str(v) for t, v in lines.items()},
            }
    return None


def residual_line_tie(
    failed: CheckRow,
    children: Sequence[tuple[str, bool]],
    value_of: Callable[[str], Decimal | None],
    face_tags: Iterable[str],
) -> dict[str, Any] | None:
    """The filing's PRINTED arithmetic ties although its calc group does not: the group's residual (parent minus the
    children sum) equals, within the filer's rounding, EXACTLY ONE printed line, either a child the printed parent
    does not include (NEE FY2020 operating expenses: the gain on disposal is a -1 child, 13,234 - 12,881 = 353) or a
    same-statement face line the calc group omits (NEE FY2020 operating income: 17,997 - 13,234 + 353 = 5,116;
    NEE FY2024 L&SE: 129,283 + 401 redeemable NCI + 60,460 = 190,144). Same filing, same column, undimensioned
    values only; the line must exceed twice the tolerance so rounding cannot explain it. None when no single line
    explains the residual. Pure."""
    if (
        not failed.check_id.startswith("calc:")
        or failed.lhs is None
        or failed.rhs is None
        or failed.tol is None
    ):
        return None
    parent = failed.check_id.split(":")[1]
    if len(children) < 2:
        return None
    residual = failed.lhs - failed.rhs
    tol = failed.tol
    child_tags = {c for c, _n in children}
    for ctag, neg in children:  # a printed child the printed parent does not include
        v = value_of(ctag)
        if v is None or abs(v) <= 2 * tol:
            continue
        w = Decimal(-1) if neg else Decimal(1)
        if abs(residual + w * v) <= tol:
            return {
                "rule": "printed_residual_child_excluded",
                "line": ctag,
                "value": str(v),
                "weight": str(w),
                "residual": str(residual),
            }
    seen: set[str] = set()
    for tag in face_tags:
        if tag in child_tags or tag == parent or tag in seen:
            continue
        seen.add(tag)
        v = value_of(tag)
        if v is None or abs(v) <= 2 * tol:
            continue
        for sign in (1, -1):
            if abs(residual - sign * v) <= tol:
                return {
                    "rule": "printed_residual_line_omitted",
                    "line": tag,
                    "value": str(v),
                    "sign": sign,
                    "residual": str(residual),
                }
    return None


def lift_route(
    rows: list[CheckRow],
    failed: CheckRow,
    dp: str,
    tags: tuple[str, ...],
    *,
    children: Sequence[tuple[str, bool]] = (),
    value_of: Callable[[str], Decimal | None] | None = None,
    face_tags: Iterable[str] = (),
) -> dict[str, Any] | None:
    """The route that lifts a failed calc check, with its detail, or None (the filing stays quarantined). `rows` are
    the check rows of the SAME filing column; children/value_of/face_tags describe that filing's group (the loader
    reads them from fsn.calc_arc / fsn.value / fsn.line, the proof from its FilingStructure)."""
    tie = lifting_row(rows, failed, dp, tags)
    if tie is not None:
        route = (
            "cf_parts_eq_change"
            if tie.check_id == "cf_parts_eq_change"
            else "independent_tie"
        )
        return {
            "route": route,
            "lifted_by": tie.check_id,
            "tie_lhs": str(tie.lhs),
            "tie_rhs": str(tie.rhs),
        }
    if value_of is not None:
        rt = residual_line_tie(failed, children, value_of, face_tags)
        if rt is not None:
            return {"route": rt["rule"], "lifted_by": rt["rule"], "printed_line": rt}
    return None
