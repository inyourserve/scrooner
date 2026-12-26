"""ONE total_debt perimeter decision for the resolver (data-team/tags/line_map/tools/total_debt.py) and the proof
(proof/perimeter.py). Stdlib only, so the line_map tools import it too.

Founder decision 2026-11-04 (doc 02, item 5): total debt includes finance leases, note ones too. A note finance lease
is therefore owed unless the filing places it inside a debt line the total already carries (the 6da603da0 guard: by
name, value or calc arc). `note_lease_inside` is that decision; both callers pass the evidence they hold and act on
the answer. An unknown location is not evidence: the lease is added (the company's own location list in its other
filings is evidence: IBM 2021-23 'in').

The filer's location list (FinanceLease*StatementOfFinancialPositionExtensibleList) is an instance fact FSN does not
keep: the resolver reads it from the instance and writes the answer as a flag on its row (`flag`); the proof reads it
back from that row (`extensible_list_in_flags`), so both decide from the same evidence.

`current_inside_total`: a face current-debt line beside a claimed figure that includes current maturities
(LongTermDebt, LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities) is inside that figure when the face
current line plus a face noncurrent line add up to it (VST FY2022: 38 + 11,933 = 11,971).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal

# evidence kind -> flag text the resolver writes (and the proof matches)
INSIDE_FLAGS: dict[str, str] = {
    "extensible_list": "finance lease inside a debt line (ExtensibleList 'in'): not added",
    "calc_parent": "finance lease inside a debt line (calc parent): not added",
    "ltd_tie": "finance lease inside long-term debt (face LTD = note LongTermDebt + lease): not added",
    "company_extensible_list": "finance lease inside a debt line in the company's other filings (ExtensibleList 'in'): not added",
    "equals_debt_line": "finance lease equals a face debt line: inside it, not added",
    "debt_and_lease_total": "a debt-and-finance-lease total exists: not added",
}
OUTSIDE_EXTENSIBLE_LIST = "ExtensibleList: out"
# a debt-AND-lease total (LongTermDebtAndFinanceLease*), not the lease schedule (FinanceLeaseLiabilityPaymentsDue*)
DEBT_AND_LEASE_TOTAL = re.compile(
    r"^(DebtCurrentAndFinanceLease|LongTermDebtAndFinanceLease)\w*$"
)


def note_lease_inside(
    *,
    extensible_list: str | None,
    calc_parents: Iterable[str],
    debt_lines: Iterable[str],
    ltd_tie: bool = False,
    equals_debt_line: bool = False,
    debt_and_lease_total: bool = False,
    company_extensible_list: bool = False,
) -> str | None:
    """The evidence kind placing a note finance lease inside a debt line the total carries, else None (the lease is
    owed and added). `extensible_list` is the filer's location answer ('in', 'out' or None); `calc_parents` the
    lease's calc parents; `debt_lines` the debt lines the total carries; `company_extensible_list` the company's own
    location list says 'in' in its other filings (sample 2026-12-22, seed 20261222: 13 of 32 such filings state the
    lease inside a debt line in their own words, 1 outside: the evidence holds)."""
    parents = set(calc_parents)
    debt = set(debt_lines)
    if extensible_list == "out":
        return None
    if extensible_list is None and parents and not parents & debt:
        return None  # a calc arc under a non-debt line: outside
    if extensible_list == "in":
        return "extensible_list"
    if parents & debt:
        return "calc_parent"
    if ltd_tie:
        return "ltd_tie"
    if company_extensible_list:
        return "company_extensible_list"
    if equals_debt_line:
        return "equals_debt_line"
    if debt_and_lease_total:
        return "debt_and_lease_total"
    return None


def flag(kind: str) -> str:
    return INSIDE_FLAGS[kind]


def company_extensible_list_in_flags(flags: str | None) -> bool:
    """The resolver row records that the company's other filings place the lease inside a debt line."""
    return INSIDE_FLAGS["company_extensible_list"] in (flags or "")


def extensible_list_in_flags(flags: str | None) -> str | None:
    """The filer's location answer recorded on a resolver row: 'in', 'out' or None."""
    text = flags or ""
    if INSIDE_FLAGS["extensible_list"] in text:
        return "in"
    if OUTSIDE_EXTENSIBLE_LIST in text:
        return "out"
    return None


def current_inside_total(
    current: Decimal, noncurrent: Iterable[Decimal], total: Decimal, tol: Decimal
) -> bool:
    """The face current line is inside `total` (a figure including current maturities): current plus one face
    noncurrent line equals it within `tol`."""
    return any(abs(current + n - total) <= tol for n in noncurrent)


_LEASE_PART = re.compile(r"^(FinanceLeaseLiability|CapitalLeaseObligations)")
# X251: a debt line printed on an interim filing's own balance sheet is a total_debt component of that period, whether or
# not the year-end 10-K (where a revolver is often zero and has no line) put its element in the company's map.
_LIABILITY_TOTALS = frozenset(
    {"Liabilities", "LiabilitiesCurrent", "LiabilitiesNoncurrent"}
)
# temporary or permanent equity, whatever its caption says ('Redeemable convertible notes' beside the equity lines)
_EQUITY_TAG = re.compile(
    r"Equity|Redeemable|NoncontrollingInterest|AccumulatedOtherComprehensive|AdditionalPaidInCapital"
)
_DEBT_CAPTION = re.compile(
    r"(?i)\b(debt|borrowings?|revolving|lines? of credit|credit (facility|facilities|agreement)|notes? payable|term loans?"
    r"|commercial paper|(senior|convertible|subordinated)( \w+){0,2} (notes?|debentures)|debentures|bonds payable"
    r"|mortgage (notes?|loans?)|loans? payable|secured financings?)\b"
)
_NOT_A_DEBT_LINE = re.compile(
    r"(?i)interest payable|accrued|accounts payable|accounts (and|&) |operating lease|receivable|deposit|derivative|warrant|royalt"
    r"|securities (sold|loaned|lending)|repurchase|federal funds|^\W*total\b|deferred (revenue|income|tax|rent|compensation)"
    r"|income tax|equity|unrealized|conversion (obligation|feature|option)"
)


def face_debt_lines_outside_claim(
    claimed: Iterable[str],
    bs_labels: Mapping[str, str],
    arcs: Iterable[tuple[str, str]],
    values: Mapping[str, Decimal],
) -> list[str]:
    """Tags of the balance-sheet debt lines a component sum misses, read from the filing's structure, not a tag list.
    `bs_labels` {tag: label} of the balance sheet, `arcs` its ADDING calc arcs, `values` {tag: value in the cell's
    column}. A line counts when it carries a positive value, its caption names debt, it is a leaf line under a
    liabilities total of the calc tree, and it is neither above nor below a claimed part. Nothing is added when the
    claim holds a figure the balance sheet does not print (a note total may already hold the line); note finance
    leases are the one note part a face line never repeats."""
    claim = set(claimed)
    if "Deposits" in bs_labels:
        return []  # a deposit taker's debt perimeter (secured funding like deposits) is its own, open question
    if not claim & set(bs_labels) or any(
        t not in bs_labels and not _LEASE_PART.match(t) for t in claim
    ):
        return []
    kids: dict[str, set[str]] = {}
    for p, c in arcs:
        kids.setdefault(p, set()).add(c)

    def below(tag: str) -> set[str]:
        seen: set[str] = set()
        stack = [tag]
        while stack:
            for c in kids.get(stack.pop(), ()):
                if c not in seen:
                    seen.add(c)
                    stack.append(c)
        return seen

    # under a liabilities total, or a line the tree adds straight into total liabilities and equity (no Liabilities line)
    liabilities = set().union(*(below(t) for t in _LIABILITY_TOTALS)) | kids.get(
        "LiabilitiesAndStockholdersEquity", set()
    )
    liabilities -= set().union(
        *(below(t) | {t} for t in kids if t.startswith("StockholdersEquity"))
    )
    under_claim = set().union(*(below(t) for t in claim))
    noted_lease = any(t not in bs_labels for t in claim)
    out = []
    for tag, label in sorted(bs_labels.items()):
        if (
            tag in claim
            or tag in _LIABILITY_TOTALS
            or tag in under_claim
            or tag not in liabilities
            or _EQUITY_TAG.search(tag)
            # trade payables and derivatives, whatever the caption
            or re.search(r"AccountsPayable|Derivative", tag)
        ):
            continue
        if (
            values.get(tag, Decimal(0)) <= 0
            or not _DEBT_CAPTION.search(label)
            or _NOT_A_DEBT_LINE.search(label)
        ):
            continue
        children = below(tag)
        if children & (set(bs_labels) | claim):
            continue
        if noted_lease and re.search(r"(?i)\blease", label):
            continue
        out.append(tag)
    return out
