# ETS display certification (Ritwik (cloud), approver, 2026-12-25): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/ETS-coverage-2026-12-15.csv` (sha256 `75b25559a17b320f4967a0d0344d1cb49aeee2c98d0f659bb71e495ea0dbb8b1`). Cells by display class: HIDDEN_ROW=8, SHOWN_VALUE=38. Seed `ETS-75b25559a17b`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 37 random shown cells (stratified, 4 strata of 37 shown) | 37 match, 1 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 32 auto-matched, 0 auto-mismatched, 5 need a read; 1 read, 4 pending |
| total_debt census (1 years) | 1 match, 0 wrong, 0 for review |
| Derived cells census (0 undrawn) | 0 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 8 evidenced |

**Bound:** 1 error(s) in 37 random shown cells: Clopper-Pearson 95% upper bound **12.19%** for ETS alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 37), a census of every shown cell). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 11/11, cash_flow|as_printed 8/8, cash_flow|derived 1/1, income_statement|as_printed 17/17

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** basic_eps FY2025 (family): weighted shares x EPS = -2234908.64000000, net income -2185987.0000 (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** diluted_eps FY2025 (family): weighted shares x EPS = -2234908.64000000, net income -2185987.0000 (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** interest_income FY2025 (family): no fact of the checker's interest_income family at 2025-11-30 in 0001104659-26-021557 (custom, dimensioned or note-only line): read the filing -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MISMATCH (FY2025 10-K 0001104659-26-021557 R4 prints one line 'Interest income (expense)' InterestIncomeExpenseNonoperatingNet = 191,475 (a NET line); served 191,475 badged as_printed as interest_income, while the same coverage hides interest_expense as 'reported only combined' in that line. Only-combined rule (2bc5a106): the cell must carry combined:Interest income (expense), not as_printed)
- **NEEDS_READ** weighted_basic_shares FY2025 (family): weighted shares x EPS = -2234908.64000000, net income -2185987.0000 (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** weighted_diluted_shares FY2025 (family): weighted shares x EPS = -2234908.64000000, net income -2185987.0000 (draw_check@11): read the filing; was family match -- pending read

## Hidden rows evidenced

- cf_inventory_change: no presented, undimensioned, annual ['IncreaseDecreaseInInventories'] fact at a display-year end in any periodic filing
- comprehensive_income: no presented, undimensioned, annual ['ComprehensiveIncomeNetOfTax'] fact at a display-year end in any periodic filing
- dividends_paid: no presented, undimensioned, annual ['PaymentsOfDividends', 'PaymentsOfDividendsCommonStock'] fact at a display-year end in any periodic filing
- dividends_per_share: no presented, undimensioned, annual ['CommonStockDividendsPerShareCashPaid', 'CommonStockDividendsPerShareDeclared'] fact at a display-year end in any periodic filing
- interest_expense: no presented, undimensioned, annual ['InterestAndDebtExpense', 'InterestExpense', 'InterestExpenseDebt', 'InterestExpenseNonoperating', 'InterestExpenseOperating'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- sbc: no presented, undimensioned, annual ['AllocatedShareBasedCompensationExpense', 'ShareBasedCompensation', 'ShareBasedCompensationArrangementByShareBasedPaymentAwardCompensationCost1'] fact at a display-year end in any periodic filing
- share_buybacks: no presented, undimensioned, annual ['PaymentsForRepurchaseOfCommonStock'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
