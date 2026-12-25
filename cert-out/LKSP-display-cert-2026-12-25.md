# LKSP display certification (Ritwik (cloud), approver, 2026-12-25): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/LKSP-coverage-2026-12-14.csv` (sha256 `ec160039612be4fe1049e31c468c23043ce7a508df21dfb3b424981c11ff289e`). Cells by display class: HIDDEN_ROW=24, SHOWN_VALUE=22. Seed `LKSP-ec160039612b`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 21 random shown cells (stratified, 7 strata of 21 shown) | 21 match, 1 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 17 auto-matched, 0 auto-mismatched, 4 need a read; 1 read, 3 pending |
| total_debt census (1 years) | 0 match, 0 wrong, 1 for review |
| Derived cells census (0 undrawn) | 0 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 5 for review, 19 evidenced |

**Bound:** 1 error(s) in 21 random shown cells: Clopper-Pearson 95% upper bound **20.67%** for LKSP alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 21), a census of every shown cell). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 6/6, balance_sheet|combined 1/1, balance_sheet|derived 1/1, cash_flow|as_printed 3/3, cash_flow|combined 1/1, income_statement|as_printed 8/8, income_statement|combined 1/1

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** basic_eps FY2025 (family): weighted shares x EPS cannot be checked against net income (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** diluted_eps FY2025 (family): weighted shares x EPS cannot be checked against net income (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** revenue FY2025 (family): no fact of the checker's revenue family at 2025-12-31 in 0001477932-26-000781 (custom, dimensioned or note-only line): read the filing -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MISMATCH (Served revenue FY2025 = 360,173 from tag GeneralAndAdministrativeExpense (0001477932-26-000781 R4): an operating EXPENSE line served as revenue; the filing tags no revenue fact at 2025-12-31 (no Revenue*/Sales* fact in fsn for that filing). Correct cell: revenue not presented (hide with evidence), never G&A)
- **NEEDS_READ** shares_outstanding FY2025 (parts): temporary-equity shares exist beside the share count (draw_check@11): read the filing; was parts match -- pending read

## Findings

- **REVIEW** hidden_row cash_paid_for_income_taxes *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** hidden_row cash_paid_for_interest *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** hidden_row cf_ar_change *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** hidden_row weighted_basic_shares *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** hidden_row weighted_diluted_shares *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** total_debt FY2025: served 94360.0000, filing 0. face {}; lease no lease facts

## Hidden rows evidenced

- accounts_receivable: no presented, undimensioned, annual ['AccountsAndOtherReceivablesNetCurrent', 'AccountsNotesAndLoansReceivableNetCurrent', 'AccountsReceivableNet', 'AccountsReceivableNetCurrent', 'PremiumsReceivableAtCarryingValue', 'ReceivablesNetCurrent'] fact at a display-year end in any periodic filing
- amortization_of_intangibles: no presented, undimensioned, annual ['AmortizationOfIntangibleAssets'] fact at a display-year end in any periodic filing
- capex: no presented, undimensioned, annual ['PaymentsToAcquireProductiveAssets', 'PaymentsToAcquirePropertyPlantAndEquipment'] fact at a display-year end in any periodic filing
- cf_inventory_change: no presented, undimensioned, annual ['IncreaseDecreaseInInventories'] fact at a display-year end in any periodic filing
- comprehensive_income: no presented, undimensioned, annual ['ComprehensiveIncomeNetOfTax'] fact at a display-year end in any periodic filing
- cost_of_revenue: no presented, undimensioned, annual ['CostOfGoodsAndServicesSold', 'CostOfRevenue'] fact at a display-year end in any periodic filing
- depreciation_and_amortization: no presented, undimensioned, annual ['DepreciationAmortizationAndAccretionNet', 'DepreciationAndAmortization', 'DepreciationDepletionAndAmortization'] fact at a display-year end in any periodic filing
- dividends_paid: no presented, undimensioned, annual ['PaymentsOfDividends', 'PaymentsOfDividendsCommonStock'] fact at a display-year end in any periodic filing
- dividends_per_share: no presented, undimensioned, annual ['CommonStockDividendsPerShareCashPaid', 'CommonStockDividendsPerShareDeclared'] fact at a display-year end in any periodic filing
- goodwill: no presented, undimensioned, annual ['Goodwill'] fact at a display-year end in any periodic filing
- gross_profit: no presented, undimensioned, annual ['GrossProfit'] fact at a display-year end in any periodic filing
- interest_expense: no presented, undimensioned, annual ['InterestAndDebtExpense', 'InterestExpense', 'InterestExpenseDebt', 'InterestExpenseNonoperating', 'InterestExpenseOperating'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- operating_expenses: no presented, undimensioned, annual ['CostsAndExpenses', 'OperatingCostsAndExpenses', 'OperatingExpenses'] fact at a display-year end in any periodic filing
- other_income_expense_net: no presented, undimensioned, annual ['NonoperatingIncomeExpense', 'OtherNonoperatingIncomeExpense'] fact at a display-year end in any periodic filing
- ppe_net: no presented, undimensioned, annual ['PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetExcludingLessorAssetUnderOperatingLeaseAfterAccumulatedDepreciationAndAmortization', 'PropertyPlantAndEquipmentNet', 'PublicUtilitiesPropertyPlantAndEquipmentNet', 'RealEstateInvestmentPropertyNet'] fact at a display-year end in any periodic filing
- research_and_development: no presented, undimensioned, annual ['ResearchAndDevelopmentExpense'] fact at a display-year end in any periodic filing
- sbc: no presented, undimensioned, annual ['AllocatedShareBasedCompensationExpense', 'ShareBasedCompensation', 'ShareBasedCompensationArrangementByShareBasedPaymentAwardCompensationCost1'] fact at a display-year end in any periodic filing
- share_buybacks: no presented, undimensioned, annual ['PaymentsForRepurchaseOfCommonStock'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
