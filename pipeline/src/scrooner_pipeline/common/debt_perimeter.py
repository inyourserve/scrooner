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
from collections.abc import Iterable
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
# the debt-role elements of a balance sheet (total_debt.py reads them; cell_rules.partial_sum_gap treats an unclaimed
# one printed in the column as a part the map does not hold)
DEBT_LINE = re.compile(r'^(ShortTermBorrowings|OtherShortTermBorrowings|CommercialPaper|DebtCurrent|LongTermDebtCurrent|LongTermDebtNoncurrent|LongTermDebt|'
                 r'LongTermDebtAndCapitalLeaseObligations\w*|DebtAndCapitalLeaseObligations|DebtCurrentAndFinanceLease\w*|LongTermDebtAndFinanceLease\w*|'
                 r'ShortTermBankLoansAndNotesPayable|NotesPayable\w*|LongTermNotesPayable\w*|LinesOfCreditCurrent|LineOfCredit|LongTermLineOfCredit\w*|LoansPayable\w*|'
                 r'SeniorNotes\w*|ConvertibleNotesPayable\w*|ConvertibleDebt\w*|ConvertibleLongTermNotesPayable|SecuredDebt\w*|UnsecuredDebt\w*|OtherLongTermDebt\w*|'
                 r'SubordinatedDebt\w*|OtherSecuredFinancings|JuniorSubordinated\w*|DebtLongtermAndShorttermCombinedAmount|UnsecuredLongTermDebt|SecuredLongTermDebt|LongTermNotesAndLoans|LongTermLoansPayable|ShortTermNonBankLoansAndNotesPayable|OtherBorrowings|BankBorrowings|FederalHomeLoanBankAdvances\w*|AdvancesFromFederalHomeLoanBanks|AdvancesFederalHomeLoanBank|LongTermFederalHomeLoanBankAdvances\w*|WarehouseAgreementBorrowings|'
                 r'FinanceLeaseLiability\w*|CapitalLeaseObligations\w*|DebtInstrumentCarryingAmount|LongTermDebtFairValue|'
                 r'SaleLeasebackTransactionAmountDueUnderFinancingArrangement)$')   # population audit 2026-12-21: FDBC 'FHLB advances' (AdvancesFederalHomeLoanBank), CPSS 'Warehouse lines of credit'; ASC 840 failed sale-leaseback financing (TMUS 'Tower obligations'; perimeter definition 2026-11-17)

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
