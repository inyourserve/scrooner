"""Two rules on what a filing print may serve (X262). Pure; the DB side is mapper/print_gates.py.

1. Revenue never comes from an expense element or an expense calc branch (4075: 'Total operating expenses' served as the
   revenue of a company whose 10-K says it generated no revenues).
2. Decision 12 with doc 02 (FSN store, point 3): the latest print serves only if it passes its filing checks; a printed
   balance-sheet total that does not tie to its own lines is held, never replaced by an older vintage (5773: 'Total
   Current Liabilities' 31,560,781 over lines that add to 31,510,781)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from itertools import product

NO_REVENUE_LINE = "no_revenue_line"
TOTAL_FAILS_FOOTING = "printed_total_fails_own_footing"

_EXPENSE_ELEMENT = re.compile(
    r"^CostOf|^(?!.*(Revenue|Sales|Income|Gain|Recover|Reimburs))\w*(Expense|Expenses|Costs|Cost)$"
)
_EXPENSE_TOTALS = frozenset(
    {
        "CostsAndExpenses",
        "OperatingExpenses",
        "OperatingCostsAndExpenses",
        "BenefitsLossesAndExpenses",
        "NoninterestExpense",
    }
)
_NAMES_INCOME = re.compile(r"Revenue|Sales|Income")
_HEADER = re.compile(
    r"(Abstract|Axis|Domain|Member|Table|LineItems)$|^CommitmentsAndContingencies$"
)
_MEZZANINE = re.compile(
    r"^(TemporaryEquity\w*|RedeemableNoncontrollingInterest\w*(CarryingAmount|Value)\w*)$"
)


def revenue_from_expense(tag: str, arcs: Mapping[tuple[str, str], Decimal]) -> bool:
    """True when `tag` can never be revenue: its element names an expense or cost, or the filer's calc adds it (weight
    > 0, at any depth) into an expense total. arcs: {(parent_tag, child_tag): weight} of the filing that is read."""
    if _EXPENSE_ELEMENT.search(tag):
        return True
    if _NAMES_INCOME.search(tag):
        return False
    seen, todo = {tag}, [tag]
    while todo:
        child = todo.pop()
        for (parent, c), weight in arcs.items():
            if c != child or weight <= 0 or parent in seen:
                continue
            if parent in _EXPENSE_TOTALS:
                return True
            seen.add(parent)
            todo.append(parent)
    return False


# X262: a cell that cited an expense serves the revenue the filing PRINTS instead. Revenue elements only, never
# investment income (VanEck Merk Gold's NetInvestmentIncome is its net investment LOSS). "Revenues" is the total.
REVENUE_ELEMENTS = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet",
    "RevenuesNetOfInterestExpense",
    "OperatingLeaseLeaseIncome",
    "RealEstateRevenueNet",
    "RegulatedAndUnregulatedOperatingRevenue",
    "OilAndGasRevenue",
    "HealthCareOrganizationRevenue",
)
_BANK_PARTS = ("InterestIncomeExpenseNet", "NoninterestIncome")
_NAMED_REVENUE = re.compile(
    r"^(?!CostOf)(?!.*(Cost|Expense|Deferred|Abstract))\w*(Revenue|Sales)"
)
NOT_RESOLVED = "revenue_printed_not_resolved"


def printed_revenue(
    face: list[str],
    values: list[tuple[str, bool, str, Decimal, int]],
) -> tuple[str, tuple, Decimal | None, list[int]]:
    """The revenue one period of an income statement prints -> (reason or "", basis, value, fsn.value ids).

    face: the elements of the statement's lines (member headers included). values: (element, dimensioned, segments,
    value, id) of those elements in the period. A 0 counts only as a filed 0 on a face element; a missing value is
    never one. A value held only under members serves only where the member is the statement's whole-company column;
    face segment lines cannot be told from note splits in the store, so they are never summed (tie or hold)."""
    whole = {t: (v, i) for t, dim, _, v, i in values if not dim}
    printed = [t for t in REVENUE_ELEMENTS if t in face and t in whole]
    named = {t for t, _, _, v, _ in values if v and _NAMED_REVENUE.search(t)}
    if printed:
        tag = printed[0]
        value = whole[tag][0]
        other = {t for t in named if t in whole and whole[t][0] != value}
        if tag == "Revenues" or (
            len({whole[t][0] for t in printed}) == 1 and not other
        ):
            return "", ((tag, ""),), value, [whole[tag][1]]
        return NOT_RESOLVED, (), None, []
    members = [t[: -len("Member")] for t in face if t.endswith("Member")]
    for tag in REVENUE_ELEMENTS:
        if tag not in face:
            continue
        for t, _, segments, v, i in values:
            if t != tag or segments.count(";") != 1:
                continue
            axis, member = segments[:-1].split("=", 1)
            column = (axis, member) == (
                "OperatingActivitiesSegment",
                "SegmentContinuingOperations",
            ) or members == [member]
            if column:
                return "", ((tag, segments),), v, [i]
    if not named and all(t in face and t in whole for t in _BANK_PARTS):
        parts = [whole[t] for t in _BANK_PARTS]
        return (
            "",
            tuple((t, "") for t in _BANK_PARTS),
            sum((v for v, _ in parts), Decimal(0)),
            [i for _, i in parts],
        )
    if named:
        return NOT_RESOLVED, (), None, []
    return NO_REVENUE_LINE, (), None, []


def leg_signs(value: Decimal, legs: list[Decimal]) -> tuple[int, ...] | None:
    """How a cell's value comes from the facts it cited: one fact as is, a derived quarter as a difference or sum."""
    if not legs or len(legs) > 4:
        return None
    options = [(1,)] if len(legs) == 1 else list(product((1, -1), repeat=len(legs)))
    return next(
        (s for s in options if sum(k * v for k, v in zip(s, legs)) == value), None
    )


def _unit(v: Decimal) -> Decimal:
    k = 0
    while k < 9 and v != 0 and v % (10 ** (k + 1)) == 0:
        k += 1
    return Decimal(10) ** k


def _tol(values: Iterable[Decimal]) -> Decimal:
    return sum((_unit(v) / 2 for v in values), Decimal(0)) or Decimal(1)


def calc_fails(
    total: Decimal, groups: list[list[tuple[Decimal, Decimal | None]]]
) -> bool:
    """True when the filer's calc children do not add to the printed total. groups: one list of (weight, printed value;
    None = no undimensioned value held) per calc network; one network that adds up is enough. A network is judged only
    when it has two or more children and EVERY one carries a value: a missing value may be a dash, a member-only fact
    or a fact the store does not hold, and none of those is evidence that the print is wrong."""
    judged = [
        [(w, v) for w, v in g if v is not None]
        for g in groups
        if len(g) >= 2 and all(v is not None for _, v in g)
    ]
    return bool(judged) and all(
        abs(sum((w * v for w, v in g), Decimal(0)) - total)
        > _tol([total, *(v for _, v in g)])
        for g in judged
    )


def total_fails_footing(
    total: Decimal,
    lines_above: list[tuple[str, Decimal | None]],
    groups: list[list[tuple[Decimal, Decimal | None]]],
) -> bool:
    """A printed total FAILS only when both readings fail: the calc children (calc_fails), and every unbroken run of the
    face lines printed directly above it, (element, value), as printed or without one line: a wrong subtotal does not
    fail a grand total that adds its lines (5773 total liabilities 33,650,459), nor does an 'of which' line, or a fact of
    another day that FSN rounds to the same month end (AMD's 2018-12-30 lease asset). A line above without a held value (a
    custom line) means the face cannot be added up, and nothing is failed."""
    if not calc_fails(total, groups):
        return False
    block: list[
        Decimal
    ] = []  # the lines above the total, nearest first, back to the asset total
    for tag, v in reversed(lines_above):
        if tag == "Assets" and block:
            break
        if v is not None:
            block.append(v)
        elif not _HEADER.search(tag):
            return False  # a printed line whose value is not held (a custom line): the face cannot be added up
    run: list[Decimal] = []
    for v in block:
        run.append(v)
        gap = sum(run, Decimal(0)) - total
        tol = _tol([total, *run])
        if abs(gap) <= tol or (
            len(run) > 2 and any(x and abs(gap - x) <= tol for x in run)
        ):
            return False
    return True


def ties_balance_identity(
    tag: str, total: Decimal, values: Mapping[str, Decimal]
) -> bool:
    """A grand total that the rest of the same column confirms: assets = liabilities and equity; liabilities =
    liabilities and equity less equity (with noncontrolling interest) and temporary equity."""
    if tag in ("AssetsCurrent", "LiabilitiesCurrent"):
        # all of it is current: the confirmed grand total is the same figure (Good Gaming's 10-Q/A, whose XBRL leaves
        # out a printed line, so its current lines cannot be added up)
        grand = values.get(tag.removesuffix("Current"))
        return (
            grand is not None
            and abs(grand - total) <= _tol([grand, total])
            and ties_balance_identity(tag.removesuffix("Current"), grand, values)
        )
    lse = values.get("LiabilitiesAndStockholdersEquity")
    if lse is None:
        return False
    if tag == "Assets":
        return abs(lse - total) <= _tol([lse, total])
    if tag != "Liabilities":
        return False
    whole = values.get(
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    )
    if whole is not None:
        equity = [whole]
    elif "StockholdersEquity" in values:
        equity = [
            v
            for t in ("StockholdersEquity", "MinorityInterest")
            if (v := values.get(t)) is not None
        ]
    else:
        return False
    mezzanine = [v for t, v in values.items() if _MEZZANINE.match(t)]
    return any(
        abs(lse - sum(equity + extra) - total) <= _tol([lse, total, *equity, *extra])
        for extra in ([], mezzanine)
    )


def authoritative_print(prints: list[tuple[date, str, str, Decimal]]) -> str | None:
    """The accession whose print is the latest one (decision 12). prints: (filed, accession, form, value) of one total at
    one date. An amendment that only repeats an earlier print says nothing new and does not move the latest print."""
    best = None
    seen: set[Decimal] = set()
    for filed, accession, form, value in sorted(prints):
        if not (form.endswith("/A") and value in seen):
            best = accession
        seen.add(value)
    return best
