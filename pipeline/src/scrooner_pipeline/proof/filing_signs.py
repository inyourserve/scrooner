"""Signs of a component sum, read from ONE filing (rule component_parts v4, X244, 2026-12-26).

The company_tag_map says WHICH tags make a data point; it never says how they are signed here. MAN tags
InterestExpense 79.7 in its FY2023 10-K and -79.7 in a later one: a sum taking the sign from the map (one year's) and
the value from another filing (the other year's) read -163.8 for -4.4, and the proof that reused the map's sign agreed.

A part's coefficient comes from the filing's own calculation arcs: the product of the arc weights from the part up to
a total whose direction is known (ANCHORS), turned into the data point's direction (DIRECTIONS). A part that sits
under another claimed part is taken OUT of it (opposite sign). Without a calc path, the face presentation decides
only where it is explicit (a negating line of the income or cash flow statement; a balance sheet line). Otherwise the
part is unsigned and the cell cannot be PROVEN.

The sum is the coefficient times the value AS TAGGED: the coefficient never comes from the fact's sign, but the sum
does rest on it. A filer that tags an expense negative and also gives it a -1 weight flips the part;
prove.untied_parents catches that where the part's parent total is printed and no longer adds up. Pure.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from itertools import combinations

from scrooner_pipeline.proof.fsn import FilingStructure

# data point -> {family: +1 the data point rises with the family's total, -1 it falls}. Families: income (credit
# positive), cash (cash in positive), asset and liability (balance, a part added to its side is positive)
DIRECTIONS: dict[str, dict[str, int]] = {
    "revenue": {"income": 1},
    "interest_income": {"income": 1},
    "other_income_expense_net": {"income": 1},
    "net_income": {"income": 1},
    "income_before_tax": {"income": 1},
    "operating_expenses": {"income": -1},
    "cost_of_revenue": {"income": -1},
    "sga_expense": {"income": -1},
    "interest_expense": {"income": -1},
    "income_tax_expense": {"income": -1},
    "amortization_of_intangibles": {"income": -1, "cash": 1},
    "depreciation_and_amortization": {"income": -1, "cash": 1},
    "sbc": {"income": -1, "cash": 1},
    "capex": {"cash": -1},
    "share_buybacks": {"cash": -1},
    "total_debt": {"liability": 1},
    "accounts_payable": {"liability": 1},
    "accounts_receivable": {"asset": 1},
    "inventory": {"asset": 1},
}

_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
# total line -> (family, +1 a larger value is more of the family, -1 an expense total)
ANCHORS: dict[str, tuple[str, int]] = {
    **{
        t: ("income", 1)
        for t in (
            _PRETAX + "ExtraordinaryItemsNoncontrollingInterest",
            _PRETAX + "MinorityInterestAndIncomeLossFromEquityMethodInvestments",
            _PRETAX + "Domestic",
            "NetIncomeLoss",
            "ProfitLoss",
            "IncomeLossFromContinuingOperations",
            "OperatingIncomeLoss",
            "GrossProfit",
            "Revenues",
            "NonoperatingIncomeExpense",
            "OtherNonoperatingIncomeExpense",
            "InterestAndOtherNonOperatingIncomeExpenses",
        )
    },
    **{
        t: ("income", -1)
        for t in (
            "CostsAndExpenses",
            "OperatingExpenses",
            "CostOfRevenue",
            "BenefitsLossesAndExpenses",
            "NoninterestExpense",
        )
    },
    **{
        t: ("cash", 1)
        for t in (
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
            "NetCashProvidedByUsedInInvestingActivities",
            "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations",
            "NetCashProvidedByUsedInFinancingActivities",
            "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations",
        )
    },
    **{t: ("asset", 1) for t in ("Assets", "AssetsCurrent", "AssetsNoncurrent")},
    **{
        t: ("liability", 1)
        for t in (
            "Liabilities",
            "LiabilitiesCurrent",
            "LiabilitiesNoncurrent",
            "LiabilitiesAndStockholdersEquity",
        )
    },
}

# other income is the non-operating total WITHOUT interest: by the data point's definition, interest lines are taken
# out of a total that includes them, though the filing's calc trees do not link a face total to its note lines
INTEREST_INCLUSIVE_TOTALS = frozenset(
    {
        "NonoperatingIncomeExpense",
        "InterestAndOtherNonOperatingExpenses",
        "InterestAndOtherNonOperatingIncomeExpenses",
    }
)


def base_name(data_point: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if data_point.endswith(suffix):
            return data_point[: -len(suffix)]
    return data_point


def _is_interest(tag: str) -> bool:
    return tag.startswith(
        ("InterestExpense", "InterestIncome", "InvestmentIncomeInterest")
    )


def _paths(st: FilingStructure, tag: str) -> list[tuple[str, int]]:
    """(ancestor, product of arc weights) for every calc path above `tag`. A parent with both weights gives both."""
    out: list[tuple[str, int]] = []
    todo: list[tuple[str, int, frozenset[str]]] = [(tag, 1, frozenset({tag}))]
    while todo and len(out) < 500:
        child, weight, seen = todo.pop()
        for parent in st.calc_parents.get(child, ()):
            if parent in seen:
                continue
            for c, neg in st.calc_children.get(parent, ()):
                if c != child:
                    continue
                w = -weight if neg else weight
                out.append((parent, w))
                todo.append((parent, w, seen | {parent}))
    return out


def _nearest_anchor_signs(
    st: FilingStructure, tag: str, directions: dict[str, int]
) -> set[int]:
    """The coefficients the calc arcs give `tag`: each path stops at its first anchor of one of the data point's
    families. A tag with no path up that IS such a total (the root of its own tree) takes the total's direction."""
    signs: set[int] = set()
    todo: list[tuple[str, int, frozenset[str]]] = [(tag, 1, frozenset({tag}))]
    while todo:
        child, weight, seen = todo.pop()
        for parent in st.calc_parents.get(child, ()):
            if parent in seen:
                continue
            for c, neg in st.calc_children.get(parent, ()):
                if c != child:
                    continue
                w = -weight if neg else weight
                a = ANCHORS.get(parent)
                if a is not None and a[0] in directions:
                    signs.add(w * a[1] * directions[a[0]])
                else:
                    todo.append((parent, w, seen | {parent}))
    if not signs and not st.calc_parents.get(tag) and st.calc_children.get(tag):
        a = ANCHORS.get(tag)
        if a is not None and a[0] in directions:
            signs.add(a[1] * directions[a[0]])
    return signs


def _face_signs(st: FilingStructure, tag: str, directions: dict[str, int]) -> set[int]:
    """Only an explicit presentation: a negating (subtracted) line of the cash flow statement, or a balance sheet line of
    the data point's own side. Never the income statement: its negating label depends on whether the section is printed
    income-positive or expense-positive (CIK of company 205 negates both 'Other income' and 'Other expenses')."""
    signs: set[int] = set()
    for ln in st.pre:
        if ln.tag != tag:
            continue
        if ln.stmt == "CF" and ln.negating and "cash" in directions:
            signs.add(-directions["cash"])
        elif ln.stmt == "BS":
            for family in ("asset", "liability"):
                if family in directions:
                    signs.add(
                        -directions[family] if ln.negating else directions[family]
                    )
    return signs


def _unrelated_totals(st: FilingStructure, tags: tuple[str, ...]) -> set[str]:
    """Claimed parts that are totals the calc arcs do not relate to any other part (neither above, below nor beside
    it): whether the others are added to such a total or taken out of it is not stated (GrossProfit - OperatingIncome)."""
    out: set[str] = set()
    for t in tags:
        if t not in ANCHORS:
            continue
        others = [o for o in tags if o != t]
        above = {a for a, _w in _paths(st, t)}
        beside = st.calc_parents.get(t, set())
        if others and not any(
            o in above
            or t in {a for a, _w in _paths(st, o)}
            or beside & st.calc_parents.get(o, set())
            for o in others
        ):
            out.add(t)
    return out


def filing_signs(
    st: FilingStructure, data_point: str, tags: tuple[str, ...]
) -> dict[str, int]:
    """tag -> +1/-1: the coefficient of the filing's own value of the tag in the data point. A tag the filing does not
    sign, or signs both ways, is absent from the result."""
    name = base_name(data_point)
    directions = DIRECTIONS.get(name)
    if not directions:
        return {}
    out: dict[str, int] = {}
    other = name == "other_income_expense_net"
    unrelated = _unrelated_totals(st, tags)
    if other:  # settled below by the data point's definition
        unrelated -= INTEREST_INCLUSIVE_TOTALS
    for tag in tags:
        if tag in unrelated:
            continue
        signs = _nearest_anchor_signs(st, tag, directions) or _face_signs(
            st, tag, directions
        )
        if len(signs) != 1:
            continue
        sign = next(iter(signs))
        # inside another claimed part: it is taken out of that total
        if any(a in tags and a != tag for a, _w in _paths(st, tag)):
            sign = -sign
        # a balance is never subtracted: a negative weight there is a filer's calc error, not a sign (no proof)
        if sign < 0 and directions.keys() & {"asset", "liability"}:
            continue
        out[tag] = sign
    if other:
        totals = [t for t in tags if t in INTEREST_INCLUSIVE_TOTALS]
        for tag in [t for t in out if _is_interest(t)]:
            inside = {a for a, _w in _paths(st, tag)}
            if inside & set(tags):
                continue  # inside a claimed line: the arcs already took it out
            if not totals:
                del out[
                    tag
                ]  # interest is not other income, and no claimed total holds it: no proof
                continue
            mine = st.calc_parents.get(tag, set())
            if any(mine & st.calc_parents.get(t, set()) for t in totals):
                del out[tag]  # printed beside the total, so not inside it: no proof
            else:
                out[tag] = -out[tag]
    return out


def printed_total(
    st: FilingStructure, data_point: str, tags: tuple[str, ...]
) -> tuple[str, int] | None:
    """(total tag, coefficient) of the one calc total of this filing whose children are exactly the claimed parts."""
    directions = DIRECTIONS.get(base_name(data_point))
    if not directions or len(tags) < 2:
        return None
    found = []
    for parent, children in st.calc_children.items():
        if parent in tags or {c for c, _n in children} != set(tags):
            continue
        signs = _nearest_anchor_signs(st, parent, directions) or _face_signs(
            st, parent, directions
        )
        if len(signs) == 1:
            found.append((parent, next(iter(signs))))
    return found[0] if len(found) == 1 else None


_CLASS_PART = re.compile(
    r"CommonStockSharesOutstanding\[(?:Statement)?ClassOfStock=(?P<member>[A-Za-z0-9]+);?\]"
)
# a member that names ONE class and nothing else: no 'Including', 'SubjectTo', 'And', 'Total'
_ONE_CLASS = re.compile(
    r"(?:Common|Capital|Ordinary)?(?:Stock|Shares)?Class(?P<letter>[A-Z])(?:Common|Capital|Ordinary)?(?:Stock|Shares)?"
)
_TEMP_PARTS = ("TemporaryEquitySharesOutstanding", "TemporaryEquitySharesFaceLabel")


# Ritwik 2026-12-26: a sum of disjoint classes adds up to the shown value by construction, so it is never PROVEN by itself:
# only a tie to an all-class total the filing prints at the period date proves it. Otherwise it is UNCHECKED, shown DERIVED
CLASS_SUM_WHY = "derived: sum of disjoint share classes, no printed all-class total"
CLASS_SUM_BADGE = "derived:sum(class shares outstanding)"
# undimensioned share facts of a statement; never the later-dated cover (dei:EntityCommonStockSharesOutstanding)
_ALL_CLASS_TOTALS = ("CommonStockSharesOutstanding", "SharesOutstanding")


def share_class_total(
    st: FilingStructure, ddate: date, total: Decimal, dcmls: list[int | None]
) -> tuple[str, Decimal, int | None] | None:
    """(tag, value, decimals) of the all-class count the filing states at `ddate` that the class sum `total` ties to,
    within the half unit of each part's and the total's own printed precision; None when it states none."""
    for tag in _ALL_CLASS_TOTALS:
        for v in st.num.get((tag, ddate, 0), []):
            if not v.uom.upper().startswith("SHARES"):
                continue
            slack = sum(
                (Decimal("0.5") * Decimal(10) ** -d for d in [*dcmls, v.dcml] if d),
                Decimal(0),
            )
            if abs(v.value - total) <= slack:
                return tag, v.value, v.dcml
    return None


def share_class_signs(
    data_point: str, values: list[tuple[str, str, Decimal]]
) -> dict[str, int]:
    """base tag -> +1 for a share count that is the sum of DISJOINT share classes, else {} (the sum stays unsigned, so
    UNCHECKED). A share count has no calc arc: it is additive because no part holds another. `values`: (claimed tag, base
    tag, value). Allowed: one class count per class letter, or one undimensioned permanent count; plus at most one
    temporary-equity count, larger than every permanent part (a class that is not below it may hold it already). Never a
    member that says it includes others (MKLY 'ClassAOrdinarySharesIncludingSubjectToPossibleRedemption'), never a part
    equal to the sum of other parts."""
    if base_name(data_point) != "shares_outstanding" or len(values) < 2:
        return {}
    letters: list[str] = []
    plain, temp, permanent = 0, [], []
    for tag, base, value in values:
        if value < 0:
            return {}
        if base in _TEMP_PARTS:
            temp.append(value)
            continue
        if base != "CommonStockSharesOutstanding":
            return {}
        permanent.append(value)
        if tag == base:
            plain += 1
            continue
        part = _CLASS_PART.fullmatch(tag)
        member = _ONE_CLASS.fullmatch(part["member"]) if part else None
        if member is None:
            return {}
        letters.append(member["letter"])
    if len(set(letters)) != len(letters) or len(temp) > 1 or plain > 1:
        return {}
    if plain and (letters or not temp):
        return {}
    if temp and any(v >= temp[0] for v in permanent):
        return {}
    counts = [v for _t, _b, v in values]
    for i, whole in enumerate(counts):
        others = counts[:i] + counts[i + 1 :]
        if whole and any(
            sum(c) == whole
            for n in range(2, len(others) + 1)
            for c in combinations(others, n)
        ):
            return {}
    return {base: 1 for _t, base, _v in values}
