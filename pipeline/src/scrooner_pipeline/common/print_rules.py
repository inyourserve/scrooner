"""Rules on what a filing print may serve (X262, X272). Pure; the DB side is mapper/print_gates.py.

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

NO_REVENUE_LINE = "no_revenue_line"
REVENUE_LINE_UNVALUED = "revenue_line_unvalued"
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

# X272 (2026-12-27): capex net of disposals. A printed line that nets a sale of property and equipment against its
# purchase is never capex. Judged from the filing's own caption, never from the element the line is tagged with (NXT
# FY2017: 'Proceeds from sale / purchase of property & equipment, net', tagged PaymentsToAcquirePropertyPlantAndEquipment).
CAPEX_NET_OF_DISPOSALS = "capex_net_of_disposals"
# the elements that state a gross purchase; a second printed amount of the same filing is taken from one of these
CAPEX_PURCHASE_ELEMENTS = (
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
)
_PPE_ASSET = re.compile(
    r"propert(y|ies)|\bplants?\b|equipment|\bp ?& ?e\b|\bppe\b|(fixed|capital|productive) assets?|capital expenditures?|premises"
)
_PURCHASE = re.compile(
    r"purchas|acqui(re|red|res|ring|sition)|addition|expenditure|invest(ment|ments|ed|ing)? in\b|payments? (for|to)\b"
)
_DISPOSAL = re.compile(
    r"\bsales?\b|\bsold\b|dispos(al|als|ed|ition|itions)\b|divest|\bproceeds\b"
)
# 'Premises and equipment, net of disposals' names no purchase, but netting a disposal off says there is one
_NETTED = re.compile(r"\bnet of (the )?(proceeds|dispos|sales?\b)")
# words that look like a disposal or a purchase and are neither
_NOT_A_SIDE = re.compile(
    r"(held|available)[ -]for[ -](re)?sale|(for|to) (re)?sale\b|\bfor resale|to be sold|point[ -]of[ -]sale|sales[ -]type leases?|"
    r"(government )?grants? proceeds|cost of sales|sales tax(es)?|sales (equipment|offices?|and marketing)|"
    r"(subject to|under|pending) (a )?sale[ -]?(and[ -])?lease[ -]?backs?|"
    r"proceeds (from|of) (the )?(\w+ )?(borrowings?|debt|loans?|notes?|issuance|financing|grants?)|"
    r"acquired (in|through|under|by|from)\b|\bof (previously |newly )?acquired|cash acquired"
)


# A line stored under its element's taxonomy label has no printed caption to judge: FSN keeps that label for some
# filings whose page prints another one (RDN 0000890926-21-000092 prints 'Purchases of property and equipment', stored
# as 'Payments for (Proceeds from) Productive Assets'). Of the standard us-gaap labels in fsn.tag only this one reads
# as combined (query 2026-12-27).
_STANDARD_LABELS = frozenset({"payments for (proceeds from) productive assets"})


def capex_net_of_disposals(caption: str | None) -> bool:
    """True when one printed caption covers both a sale/disposal/proceeds and a purchase/acquisition/addition of
    property and equipment (X272). No printed caption (none stored, or only the element's standard label) is no
    evidence: False."""
    plain = " ".join((caption or "").lower().split())
    if plain in _STANDARD_LABELS:
        return False
    text = _NOT_A_SIDE.sub(" ", plain)
    bought = _PURCHASE.search(text) or _NETTED.search(text)
    return bool(_PPE_ASSET.search(text) and bought and _DISPOSAL.search(text))


# figures that are not cash paid or received: never a gross purchase or a sale proceed
_NOT_CASH = re.compile(
    r"accru|payable|non-?cash|unpaid|not (yet )?paid|liabilit|leases?\b|included in|change in|financ|exchange|deposit|"
    r"carrying|book value|held for sale|receivable"
)
_GAIN = re.compile(r"\b(gains?|loss(es)?)\b")
_CAPTION_AMOUNT = re.compile(
    r"\b((?:19|20)\d\d),\s*(\$\s?\(?[\d,]+(?:\.\d+)?\)?|nil\b)(\s*(?:thousand|million|billion))?"
)


# A figure counts only when its caption opens by saying what it is: not a phrase that merely mentions buying or selling
# (OMER 'Reduction of equipment cost basis due to assets purchased with grant funding'; FLG 'Dispositions of premises
# and equipment', a non-cash disclosure under the cash flow statement).
_OPENS_PURCHASE = re.compile(
    r"^\W*(gross |cash )?(purchases?|additions?|acquisitions?|capital expenditures?|expenditures?|payments?|investments?)\b"
)
_OPENS_SALE = re.compile(r"^\W*((gross |cash )?proceeds\b|sales? of\b)")


def purchase_caption(caption: str | None) -> bool:
    """A printed line that states purchases or additions of property and equipment, gross and in cash."""
    text = _NOT_A_SIDE.sub(" ", (caption or "").lower())
    return bool(
        _OPENS_PURCHASE.search(text)
        and _PPE_ASSET.search(text)
        and not (_DISPOSAL.search(text) or _GAIN.search(text) or _NOT_CASH.search(text))
    )


def sale_proceeds_caption(caption: str | None) -> bool:
    """A printed line that states what was received for property and equipment sold."""
    text = _NOT_A_SIDE.sub(" ", (caption or "").lower())
    return bool(
        _OPENS_SALE.search(text)
        and _PPE_ASSET.search(text)
        and not (_PURCHASE.search(text) or _GAIN.search(text) or _NOT_CASH.search(text))
    )


def gain_on_sale_caption(caption: str | None) -> bool:
    """A gain or loss on property sold: evidence that there were sales."""
    text = (caption or "").lower()
    return bool(
        _GAIN.search(text)
        and _DISPOSAL.search(text)
        and re.search(r"propert|plant|equipment|premises|assets?\b", text)
    )


def caption_sales(caption: str | None, year: int) -> tuple[Decimal, str] | None:
    """The sales a combined caption itself prints for `year` ('..., net of sales: 2022, $1; 2021, $41'): (amount as
    printed, unit word or ''). 'nil' is a printed zero; a bracketed figure is negative. None: nothing printed for that
    year, or two different figures for it."""
    found = {
        (
            Decimal(0)
            if amount == "nil"
            else Decimal(re.sub(r"[$,()\s]", "", amount))
            * (-1 if "(" in amount else 1),
            unit.strip(),
        )
        for y, amount, unit in _CAPTION_AMOUNT.findall((caption or "").lower())
        if int(y) == year
    }
    return found.pop() if len(found) == 1 else None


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
NOT_RESOLVED = "revenue_printed_not_resolved"
# captions, never element names, say that a line no standard revenue element names is revenue
_REVENUE_CAPTION = re.compile(r"\b(revenues?|sales)\b(?!-type)", re.I)
_NOT_REVENUE_CAPTION = re.compile(
    r"cost|expense|marketing|deferred|\bgain|\bloss|proceeds|discontinued", re.I
)
_NOT_A_LINE_OF_REVENUE = re.compile(
    r"^(GainLoss|Gains?|Loss|Proceeds|Deferred|IncreaseDecrease)"
)
# only ever a reason to HOLD, never to call a line revenue: another element that may be revenue forbids serving a part
_MAY_BE_REVENUE = re.compile(
    r"^(?!CostOf|GainLoss)(?!.*(Cost|Expense|Deferred|Abstract))\w*(Revenue|Sales)"
)

# a printed result that a whole-company revenue less a printed expense line must equal
_RESULTS = (
    "GrossProfit",
    "OperatingIncomeLoss",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
)
_NII_LABEL = re.compile(r"net interest (and dividend )?income", re.I)
_NONINTEREST_TOTAL_LABEL = re.compile(
    r"^\s*total\s+(non[\s-]?interest|other\s+operating)\s+(income|revenues?)\b", re.I
)


def _is_statement_total(
    value: Decimal, segments: str, values: list[tuple[str, bool, str, Decimal, int]]
) -> bool:
    """A member value is the statement's revenue only when the statement's own arithmetic uses it: value less a printed
    expense line equals a printed result (Banner's 21,343 'Mortgage banking operations' under the one member on its
    face is one line of non-interest income and ties to nothing)."""
    column = [(t, v) for t, dim, seg, v, _ in values if not dim or seg == segments]
    expenses = [
        v for t, v in column if t in _EXPENSE_TOTALS or _EXPENSE_ELEMENT.search(t)
    ]
    results = [v for t, v in column if t in _RESULTS]
    return bool(value) and any(
        abs(value - e - r) <= _tol([value, e, r]) for e in expenses for r in results
    )


def revenue_lines_of(lines: list[tuple[str, str]]) -> list[str]:
    """The revenue lines of an income statement, by structure: a standard revenue element; else, above the statement's
    first result, a line whose caption says revenue or sales, or a line standing under a header whose caption does. An
    expense line or a result ends that section. An element's name alone never makes a line revenue (AQB's
    GainLossOnSalesOfAssets is an impairment)."""
    out: list[str] = []
    section = closed = False
    for tag, label in lines:
        caption = bool(_REVENUE_CAPTION.search(label)) and not (
            _NOT_REVENUE_CAPTION.search(label)
        )
        if _HEADER.search(tag):
            if not tag.endswith(("Member", "Axis", "Domain", "Table", "LineItems")):
                section = caption
            continue
        if tag in _EXPENSE_TOTALS or _EXPENSE_ELEMENT.search(tag):
            section = False
            continue
        if tag in _CLOSING:
            section, closed = False, True
            continue
        if tag in REVENUE_ELEMENTS or (
            not closed
            and (caption or section)
            and not _NOT_A_LINE_OF_REVENUE.search(tag)
            and not _NOT_REVENUE_CAPTION.search(label)
        ):
            out.append(tag)
    return list(dict.fromkeys(out))


# the results a whole statement closes on, for a member line that the filer's calc adds straight into one of them
_CLOSING = (*_RESULTS, "ProfitLoss", "NetIncomeLoss")


def _calc_closes(
    tag: str,
    value: Decimal,
    whole: Mapping[str, tuple[Decimal, int]],
    arcs: Mapping[tuple[str, str], Decimal],
) -> bool:
    """True when the filer's calc adds `tag` into a printed result beside an expense, and the result's printed children,
    with `value` for `tag`, add to it (AMH FY2021: revenue - total expenses + gains + other = net income). Every child
    must carry a value: a missing one leaves the statement unclosed."""
    for parent in _CLOSING:
        kids = {c: w for (p, c), w in arcs.items() if p == parent}
        if (
            kids.get(tag, 0) <= 0
            or parent not in whole
            or not all(c == tag or c in whole for c in kids)
            or not any(
                w < 0 and (c in _EXPENSE_TOTALS or _EXPENSE_ELEMENT.search(c))
                for c, w in kids.items()
            )
        ):
            continue
        parts = [w * (value if c == tag else whole[c][0]) for c, w in kids.items()]
        total = whole[parent][0]
        if abs(sum(parts, Decimal(0)) - total) <= _tol([total, *parts]):
            return True
    return False


def _bank_parts(
    lines: list[tuple[str, str]], whole: Mapping[str, tuple[Decimal, int]]
) -> tuple[str, str] | None:
    """(net interest income element, non-interest income total element) of a bank's face, found by where the lines sit
    and what they are called: Banner tags 'Total non-interest income' as OperatingIncomeLoss."""
    nii = None
    for tag, label in lines:
        if tag == "InterestIncomeExpenseNet" and _NII_LABEL.search(label):
            nii = tag
        elif nii and (
            tag == "NoninterestIncome" or _NONINTEREST_TOTAL_LABEL.search(label)
        ):
            return (nii, tag) if nii in whole and tag in whole else None
    return None


def printed_revenue(
    lines: list[tuple[str, str]],
    values: list[tuple[str, bool, str, Decimal, int]],
    arcs: Mapping[tuple[str, str], Decimal] | None = None,
    dashed: frozenset[str] = frozenset(),
) -> tuple[str, tuple, Decimal | None, list[int]]:
    """The revenue one period of an income statement prints -> (reason or "", basis, value, fsn.value ids).

    lines: (element, label) of the statement's lines in order, member headers included. values: (element, dimensioned,
    segments, value, id) of those elements in the period. A 0 counts only as a filed 0 on a face element; a missing
    value is never one, except a revenue line whose face cell is recorded as literally printing a dash (`dashed`: those
    elements) and that holds no value under any member. A value held only under members serves only where it is the
    statement's: the whole-company column whose arithmetic uses it, or the only revenue line of the face with which the
    filer's calc (`arcs`) closes a printed result. Face segment lines cannot be told from note splits in the store, so
    they are never summed (tie or hold)."""
    face = [t for t, _ in lines]
    revenue_lines = revenue_lines_of(lines)
    # a value under a Range member is a term of a contract (a minimum, a maximum), never a figure of the statement
    values = [x for x in values if not (x[1] and "Range=" in x[2])]
    # a member row that holds only 0 (ABEO's sublicense member) says no more than an empty one
    values = [x for x in values if not (x[0] in revenue_lines and x[1] and x[3] == 0)]
    whole = {t: (v, i) for t, dim, _, v, i in values if not dim}
    printed = [t for t in REVENUE_ELEMENTS if t in face and t in whole]
    named = {t for t, _, _, v, _ in values if v and t in revenue_lines}
    veto = named | {t for t, _, _, v, _ in values if v and _MAY_BE_REVENUE.search(t)}
    if printed:
        tag = printed[0]
        value = whole[tag][0]
        other = {t for t in veto if t in whole and whole[t][0] != value}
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
            if column and _is_statement_total(v, segments, values):
                return "", ((tag, segments),), v, [i]
    valued = {t for t, *_ in values}
    if len(revenue_lines) == 1 and (tag := revenue_lines[0]) not in whole:
        under = {
            (v, segments, i)
            for t, _, segments, v, i in values
            if t == tag and segments.count(";") == 1
        }
        if len({v for v, _, _ in under}) == 1:
            v, segments, i = min(under, key=lambda x: x[2])
            if _calc_closes(tag, v, whole, arcs or {}):
                return "", ((tag, segments),), v, [i]
    bank = _bank_parts(lines, whole)
    if bank and not any(t in whole for t in veto):
        return (
            "",
            tuple((t, "") for t in ("InterestIncomeExpenseNet", "NoninterestIncome")),
            sum((whole[t][0] for t in bank), Decimal(0)),
            [whole[t][1] for t in bank],
        )
    # revenue is printed somewhere on the face but no one line of it is the total: say that, not "none printed"
    if (
        named
        or any(t in REVENUE_ELEMENTS for t, *_ in values if t in face)
        or any(
            t == "InterestIncomeExpenseNet" and _NII_LABEL.search(n) for t, n in lines
        )
    ):
        return NOT_RESOLVED, (), None, []
    if revenue_lines:
        filed = {t for t in revenue_lines if t in valued}
        if any(t not in whole or whole[t][0] for t in filed):
            return (
                NOT_RESOLVED,
                (),
                None,
                [],
            )  # a figure under a member: not a blank line
        if (
            set(revenue_lines) - filed <= dashed
        ):  # every line is a filed 0 or a printed dash
            ids = [whole[t][1] for t in revenue_lines if t in filed]
            return "", ((revenue_lines[0], ""),), Decimal(0), ids
        return REVENUE_LINE_UNVALUED, (), None, []
    return NO_REVENUE_LINE, (), None, []


def period_signs(quarters: int, legs: list[tuple[date, int]]) -> list[int] | None:
    """The sign of each cited period, from the periods alone: one period is the cell itself; a derived quarter is the
    longest period ending latest less the others, and the quarters must add up. legs: (end, quarters), distinct."""
    if len(legs) == 1:
        return [1] if legs[0][1] == quarters else None
    top = max(range(len(legs)), key=lambda i: legs[i])
    rest = [q for i, (_, q) in enumerate(legs) if i != top]
    if legs[top][1] - sum(rest) != quarters:
        return None
    return [1 if i == top else -1 for i in range(len(legs))]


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
