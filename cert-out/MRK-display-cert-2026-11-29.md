# MRK display certification (Ritwik (cloud), approver, 2026-11-29): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/MRK-coverage-2026-11-29.csv` (sha256 `7d902219e79e820d8edbb115f84f27dd0b4196a15ef8b275c29f031b37b2a90e`). Cells by display class: HIDDEN_ROW=11, SHOWN_VALUE=495. Seed `MRK-7d902219e79e`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 484 shown) | 198 match, 0 wrong, 1 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 199 auto-matched, 0 auto-mismatched, 0 need a read; 0 read, 0 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (35 undrawn) | 34 match, 0 wrong, 1 for review |
| Hidden rows and years | 0 failing, 0 for review, 1 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for MRK alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 484)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 45/110, balance_sheet|derived 9/22, cash_flow|as_printed 56/137, cash_flow|derived 3/6, income_statement|as_printed 72/176, income_statement|derived 14/33

## Findings

- **LOCATOR** other_income_expense_net FY2019: served 490000000, filing 490000000.0000. OtherNonoperatingIncomeExpense=-129000000.0000@0000310158-22-000003#R65 (fsn reports R3); InterestExpense=893000000.0000@0000310158-22-000003#R98 (fsn reports -); -InvestmentIncomeInterest=274000000.0000@0000310158-22-000003#R98 (fsn reports -)
- **LOCATOR** other_income_expense_net FY2021: served 2111000000, filing 2111000000.0000. OtherNonoperatingIncomeExpense=1341000000.0000@0000310158-22-000003#R65 (fsn reports R3); InterestExpense=806000000.0000@0000310158-22-000003#R98 (fsn reports -); -InvestmentIncomeInterest=36000000.0000@0000310158-22-000003#R98 (fsn reports -)

## Hidden rows evidenced

- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
