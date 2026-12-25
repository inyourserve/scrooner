# CRAC display certification (Ritwik (cloud), approver, 2026-12-25): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/CRAC-coverage-2026-12-14.csv` (sha256 `7e744bd1c34300bdf5ad7bde135935b0a07494e7a46568467c18b71a2d2fd912`). Cells by display class: HIDDEN_ROW=6, SHOWN_VALUE=7. Seed `CRAC-7e744bd1c343`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 7 random shown cells (stratified, 3 strata of 7 shown) | 7 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 6 auto-matched, 0 auto-mismatched, 1 need a read; 0 read, 1 pending |
| total_debt census (0 years) | 0 match, 0 wrong, 0 for review |
| Derived cells census (0 undrawn) | 0 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 1 for review, 5 evidenced |

**Bound:** 0 error(s) in 7 random shown cells: Clopper-Pearson 95% upper bound **34.82%** for CRAC alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 7), a census of every shown cell). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 4/4, balance_sheet|combined 1/1, balance_sheet|derived 2/2

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** shares_outstanding FY2025 (parts): temporary-equity shares exist beside the share count (draw_check@11): read the filing; was parts match -- pending read

## Findings

- **REVIEW** hidden_row cash_and_equivalents *: no tag family on file for this data point: approver checks the filings by hand -- read-settled by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: At every fiscal year-end the balance sheet's only cash-type line is 'Cash and marketable securities held in Trust Account' (AssetsHeldInTrustNoncurrent: 173,403,838 at 2025-12-31 in FY2025 10-K 0001213900-26-035701 and the 2026 10-Qs), which is restricted trust assets outside cash_and_equivalents. The operating 'Current assets - Cash' line (CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents 25,053 / 25,149) is printed only at the 2025-06-30 and 2025-09-30 quarter ends, not at a fiscal year-end: the annual row is correctly not presented

## Hidden rows evidenced

- accounts_receivable: no presented, undimensioned, annual ['AccountsAndOtherReceivablesNetCurrent', 'AccountsNotesAndLoansReceivableNetCurrent', 'AccountsReceivableNet', 'AccountsReceivableNetCurrent', 'PremiumsReceivableAtCarryingValue', 'ReceivablesNetCurrent'] fact at a display-year end in any periodic filing
- goodwill: no presented, undimensioned, annual ['Goodwill'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- ppe_net: no presented, undimensioned, annual ['PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetExcludingLessorAssetUnderOperatingLeaseAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentNet', 'PublicUtilitiesPropertyPlantAndEquipmentNet', 'RealEstateInvestmentPropertyNet'] fact at a display-year end in any periodic filing
- total_debt: no presented, undimensioned, annual ['CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent', 'CommercialPaper', 'ConvertibleDebtCurrent', 'ConvertibleDebtNoncurrent', 'ConvertibleLongTermNotesPayable', 'ConvertibleNotesPayableCurrent', 'DebtAndCapitalLeaseObligations', 'DebtCurrent', 'FinanceLeaseLiabilityCurrent', 'FinanceLeaseLiabilityNoncurrent', 'LoansPayableCurrent', 'LongTermDebt', 'LongTermDebtAndCapitalLeaseObligations', 'LongTermDebtAndCapitalLeaseObligationsCurrent', 'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities', 'LongTermDebtCurrent', 'LongTermDebtNoncurrent', 'LongTermLoansPayable', 'LongTermNotesPayable', 'NotesPayableCurrent', 'OtherShortTermBorrowings', 'SecuredDebt', 'SeniorLongTermNotes', 'SeniorNotes', 'SeniorNotesCurrent', 'ShortTermBorrowings', 'ShortTermDebt', 'UnsecuredLongTermDebt'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
