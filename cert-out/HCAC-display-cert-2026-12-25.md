# HCAC display certification (Ritwik (cloud), approver, 2026-12-25): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/HCAC-coverage-2026-12-12.csv` (sha256 `4d5757830de9a429b8e3fb7f728a534579cde89040d9ff8e2dc19c7a27ad3a73`). Cells by display class: HIDDEN_ROW=5, SHOWN_VALUE=8. Seed `HCAC-4d5757830de9`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 8 random shown cells (stratified, 2 strata of 8 shown) | 7 match, 0 wrong, 1 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 7 auto-matched, 0 auto-mismatched, 1 need a read; 0 read, 1 pending |
| total_debt census (0 years) | 0 match, 0 wrong, 0 for review |
| Derived cells census (0 undrawn) | 0 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 5 evidenced |

**Bound:** 0 error(s) in 8 random shown cells: Clopper-Pearson 95% upper bound **31.23%** for HCAC alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 8), a census of every shown cell). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 7/7, balance_sheet|derived 1/1

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** shares_outstanding FY2025 (parts): temporary-equity shares exist beside the share count (draw_check@11): read the filing; was parts match -- pending read

## Findings

- **LOCATOR** stockholders_equity FY2025: served -7566498.0000, filing 7566498.0000. StockholdersEquity=-7566498.0000@0001829126-26-012510#R2 (fsn reports R5)

## Hidden rows evidenced

- accounts_receivable: no presented, undimensioned, annual ['AccountsAndOtherReceivablesNetCurrent', 'AccountsNotesAndLoansReceivableNetCurrent', 'AccountsReceivableNet', 'AccountsReceivableNetCurrent', 'PremiumsReceivableAtCarryingValue', 'ReceivablesNetCurrent'] fact at a display-year end in any periodic filing
- goodwill: no presented, undimensioned, annual ['Goodwill'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- ppe_net: no presented, undimensioned, annual ['PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetExcludingLessorAssetUnderOperatingLeaseAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentNet', 'PublicUtilitiesPropertyPlantAndEquipmentNet', 'RealEstateInvestmentPropertyNet'] fact at a display-year end in any periodic filing
- total_debt: no presented, undimensioned, annual ['CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent', 'CommercialPaper', 'ConvertibleDebtCurrent', 'ConvertibleDebtNoncurrent', 'ConvertibleLongTermNotesPayable', 'ConvertibleNotesPayableCurrent', 'DebtAndCapitalLeaseObligations', 'DebtCurrent', 'FinanceLeaseLiabilityCurrent', 'FinanceLeaseLiabilityNoncurrent', 'LoansPayableCurrent', 'LongTermDebt', 'LongTermDebtAndCapitalLeaseObligations', 'LongTermDebtAndCapitalLeaseObligationsCurrent', 'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities', 'LongTermDebtCurrent', 'LongTermDebtNoncurrent', 'LongTermLoansPayable', 'LongTermNotesPayable', 'NotesPayableCurrent', 'OtherShortTermBorrowings', 'SecuredDebt', 'SeniorLongTermNotes', 'SeniorNotes', 'SeniorNotesCurrent', 'ShortTermBorrowings', 'ShortTermDebt', 'UnsecuredLongTermDebt'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
