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


# ---- capex: a counted line's LABEL must name a PP&E-type asset (Verifier v18: BAM "Other assets" 127M is not capex). One test
# for the quarter path (scripts/slot_records/cf_da_capex_variants) and the FY resolver (line_map/tools/resolve_cf, X241).
ASSET_NAMED = re.compile(
    r"propert|plant|equipment|premises|capital|construction|building|land\b|vessel|aircraft|fleet|\brigs?\b|tower|software|"
    r"leas|rental|drilling|completion|\bwells?\b|gathering|water|facilit|infrastructure|network|fixed asset|instrument|tooling|"
    r"\bstores?\b|restaurant|productive asset|capex|field service|midstream|pipeline|terminal|\bmines?\b|mineral|furniture|"
    r"computer|technology|improvement|development|machinery|vehicle|truck|railcar|satellite|data center|\boil\b|\bgas\b|"
    r"containers|revenue equipment|operating assets|renewals and replacements|turnaround|maintenance|catalyst|dry.?dock",
    re.I,
)


def names_capex_asset(label: str | None) -> bool:
    """True when a line's own label names a property, plant or equipment type asset."""
    return bool(ASSET_NAMED.search(label or ""))


# X275 (2026-12-27): a line is capex only when its PRINTED caption is capex-type; the element never makes it capex
# (IVT's 'Other liabilities' tagged PaymentsForProceedsFromProductiveAssets; Ambow's 'Purchase of other non-current
# assets' tagged PaymentsToAcquireOtherProductiveAssets).
CAPEX_CAPTION_NOT_PURCHASE = "capex_caption_not_purchase"
# FSN stores only the element's label for a counted line and nobody has read the filing page: not known to be capex
CAPTION_UNREAD = "caption_unread"
# words that hold a word of ASSET_NAMED and name no asset, and lease financing
_NO_ASSET_WORDS = re.compile(
    r"return (of|on) capital|working capital|capital stock|capital contributions?|contributions? (of|to) capital|"
    r"other real estate( owned)?|(principal |payments? (on|of|under) )[\w ,-]*leases?( obligations?| liabilit\w+)?|"
    r"(capital|finance) lease (obligations?|liabilit\w+|payments?)"
)
# money put into an entity or a security, not spent on an asset
_NOT_OWN_ASSET = re.compile(
    r"\b(invest\w*|contributions?|advances?|distributions?)\b[\w ,'-]{0,40}?"
    r"\b(joint ventures?|unconsolidated|securit(y|ies)|partnerships?|affiliates?)\b"
)
_ONLY_SOLD = re.compile(
    r"^\W*((gross |cash |net )?proceeds\b|(net )?sales? of\b|dispositions?\b)"
)


# Dhairya's caption rulings (X275, 2026-12-27).
_BARE_PURCHASES = re.compile(r"^\W*purchases?\W*$")
_SECTION_WORDS = re.compile(
    r"cash flows?( used in| from| provided by)?|investing activit\w+"
)
_HELD_ASSET = re.compile(r"\binvest(ment)?s?\b|securit(y|ies)")
_NUCLEAR_FUEL = re.compile(r"\bnuclear fuel\b")
# a hotel or a property bought whole is not capex; its improvements, furniture and equipment are
_ACQUIRED_PROPERTY = re.compile(
    r"\b(acquisitions?|acquire\w*|purchases?)\b[\w ,'-]{0,30}?\bhotels?\b|\b(hotel|property) acquisitions?\b|"
    r"\bacquisitions? of (?:[\w-]+ ){0,2}?properties\b|"
    r"\bacquisitions? of (hotel|investment|income[- ]producing|rental|operating) property\b|"
    r"\bpurchases? of (investment|income[- ]producing|rental|operating) propert(y|ies)\b"
)
_NOT_THE_PROPERTY = re.compile(
    r"equipment|furniture|fixtures|plant|software|improvement|renovat|addition|oil|gas"
)
_HOTEL_SPEND = re.compile(
    r"\b(invest\w*|payments? for)\b[\w ,'-]*?\bhotels?\b|\bhotel investments?\b"
)
_INTANGIBLE = re.compile(
    r"intangible|patent|trademark|licen[sc]|spectrum|\bcontent\b|film library"
)
# what keeps a line that also names an intangible: capitalized software, or a physical asset bought with it
_SOFTWARE_OR_PHYSICAL = re.compile(
    r"software|long[- ]lived|\btangible\b|\bfixed\b|propert|plant|equipment|premises|building|construction|real estate|\bland\b"
)
_MORE_ASSETS = re.compile(
    r"real estate|\bpp ?& ?e\b|\btangible\b|\bfixed (and|&) intangible|long[- ]lived assets?"
)


def heading_is_capex(heading: str | None) -> bool | None:
    """What a printed sub-heading of the investing section says about the lines under it: True a PP&E or capex group,
    False an investments or securities group, None neither (the section heading itself)."""
    text = _SECTION_WORDS.sub(" ", " ".join((heading or "").lower().split()))
    asset = bool(_PPE_ASSET.search(text) or re.search(r"software|real estate", text))
    held = bool(_HELD_ASSET.search(text))
    return None if asset == held else asset


def capex_type_caption(
    caption: str | None, heading: str | None = None, utility: bool = False
) -> bool | None:
    """True when a printed caption is capex-type (X275): property, equipment, real estate, software, development,
    construction, improvements, long-lived or another PP&E-type asset; hotel investments; nuclear fuel of a utility.
    False: a sale alone, lease financing, money put into an entity or security, a hotel or property acquisition, an
    intangible other than software. None: the words do not place the line (a bare 'Purchases' takes its printed
    parent heading). Judge only a PRINTED caption: an element's taxonomy label is no evidence."""
    text = " ".join((caption or "").lower().split())
    if _BARE_PURCHASES.search(text):
        return heading_is_capex(heading)
    if _NOT_OWN_ASSET.search(text):
        return False
    # a line that names a purchase beside the sale is a net line: X272 judges it
    if _ONLY_SOLD.search(text) and not _PURCHASE.search(text):
        return False
    if _ACQUIRED_PROPERTY.search(text) and not _NOT_THE_PROPERTY.search(text):
        return False
    if _INTANGIBLE.search(text) and not _SOFTWARE_OR_PHYSICAL.search(text):
        return False
    if _NUCLEAR_FUEL.search(text):
        return True if utility else None
    if _HOTEL_SPEND.search(text):
        return True
    text = _NO_ASSET_WORDS.sub(" ", text)
    return bool(
        names_capex_asset(text) or _PPE_ASSET.search(text) or _MORE_ASSETS.search(text)
    )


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
_NAMED_REVENUE = re.compile(
    r"^(?!CostOf)(?!.*(Cost|Expense|Deferred|Abstract))\w*(Revenue|Sales)"
)
NOT_RESOLVED = "revenue_printed_not_resolved"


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
) -> tuple[str, tuple, Decimal | None, list[int]]:
    """The revenue one period of an income statement prints -> (reason or "", basis, value, fsn.value ids).

    lines: (element, label) of the statement's lines in order, member headers included. values: (element, dimensioned,
    segments, value, id) of those elements in the period. A 0 counts only as a filed 0 on a face element; a missing
    value is never one. A value held only under members serves only where the member is the statement's whole-company
    column AND the statement's arithmetic uses it; face segment lines cannot be told from note splits in the store, so
    they are never summed (tie or hold)."""
    face = [t for t, _ in lines]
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
            if column and _is_statement_total(v, segments, values):
                return "", ((tag, segments),), v, [i]
    bank = _bank_parts(lines, whole)
    if bank and not any(t in whole for t in named):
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
