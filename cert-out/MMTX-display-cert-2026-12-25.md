# MMTX display certification (Ritwik (cloud), approver, 2026-12-25): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/MMTX-coverage-2026-12-14.csv` (sha256 `02c9f0dc723af0b6584218804d5879581ff4c8786567763265b0bfbc5cbff449`). Cells by display class: HIDDEN_ROW=6, SHOWN_VALUE=7. Seed `MMTX-02c9f0dc723a`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 7 random shown cells (stratified, 1 strata of 7 shown) | 7 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 6 auto-matched, 0 auto-mismatched, 1 need a read; 0 read, 1 pending |
| total_debt census (0 years) | 0 match, 0 wrong, 0 for review |
| Derived cells census (0 undrawn) | 0 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 6 evidenced |

**Bound:** 0 error(s) in 7 random shown cells: Clopper-Pearson 95% upper bound **34.82%** for MMTX alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 7), a census of every shown cell). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 7/7

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** shares_outstanding FY2025 (family): no second share count to check the scale against (draw_check@11): read the filing; was family match -- pending read

## Findings

- **REVIEW** restate current_liabilities 2025: latest face-column filing 0001493152-26-050736 lacks LiabilitiesCurrent and no identity rebuilds the total: an approver reads the cell -- read-settled by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: FY2025 10-K 0001493152-26-006447 R2 prints Total Current Liabilities (LiabilitiesCurrent) 50,748 at 2025-12-31. The later 10-Qs (0001493152-26-037813, -050736) drop the current subtotal line but print the same Total Liabilities 740,748 and Accrued Expenses 50,000 at 2025-12-31: not restated

## Hidden rows evidenced

- accounts_payable: no presented, undimensioned, annual ['AccountsPayableCurrent', 'AccountsPayableCurrentAndNoncurrent', 'AccountsPayableTradeCurrent'] fact at a display-year end in any periodic filing
- accounts_receivable: no presented, undimensioned, annual ['AccountsAndOtherReceivablesNetCurrent', 'AccountsNotesAndLoansReceivableNetCurrent', 'AccountsReceivableNet', 'AccountsReceivableNetCurrent', 'PremiumsReceivableAtCarryingValue', 'ReceivablesNetCurrent'] fact at a display-year end in any periodic filing
- goodwill: no presented, undimensioned, annual ['Goodwill'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- ppe_net: no presented, undimensioned, annual ['PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetExcludingLessorAssetUnderOperatingLeaseAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentNet', 'PublicUtilitiesPropertyPlantAndEquipmentNet', 'RealEstateInvestmentPropertyNet'] fact at a display-year end in any periodic filing
- total_debt: no presented, undimensioned, annual ['CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent', 'CommercialPaper', 'ConvertibleDebtCurrent', 'ConvertibleDebtNoncurrent', 'ConvertibleLongTermNotesPayable', 'ConvertibleNotesPayableCurrent', 'DebtAndCapitalLeaseObligations', 'DebtCurrent', 'FinanceLeaseLiabilityCurrent', 'FinanceLeaseLiabilityNoncurrent', 'LoansPayableCurrent', 'LongTermDebt', 'LongTermDebtAndCapitalLeaseObligations', 'LongTermDebtAndCapitalLeaseObligationsCurrent', 'LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities', 'LongTermDebtCurrent', 'LongTermDebtNoncurrent', 'LongTermLoansPayable', 'LongTermNotesPayable', 'NotesPayableCurrent', 'OtherShortTermBorrowings', 'SecuredDebt', 'SeniorLongTermNotes', 'SeniorNotes', 'SeniorNotesCurrent', 'ShortTermBorrowings', 'ShortTermDebt', 'UnsecuredLongTermDebt'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
