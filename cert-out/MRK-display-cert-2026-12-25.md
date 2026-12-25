# MRK display certification (Ritwik (cloud), approver, 2026-12-25): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/MRK-coverage-2026-12-04.csv` (sha256 `7d902219e79e820d8edbb115f84f27dd0b4196a15ef8b275c29f031b37b2a90e`). Cells by display class: HIDDEN_ROW=11, SHOWN_VALUE=495. Seed `MRK-7d902219e79e`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 484 shown) | 199 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 187 auto-matched, 0 auto-mismatched, 12 need a read; 1 read, 11 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (35 undrawn) | 35 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 1 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for MRK alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 484)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 45/110, balance_sheet|derived 9/22, cash_flow|as_printed 56/137, cash_flow|derived 3/6, income_statement|as_printed 72/176, income_statement|derived 14/33

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** operating_expenses FY2015 (parts): parts are present and sum to the shown value, completeness not proven: the filing does not print an income statement with operating income and a revenue or cost line before it -- pending read
- **NEEDS_READ** operating_expenses FY2016 (parts): parts are present and sum to the shown value, completeness not proven: the filing does not print an income statement with operating income and a revenue or cost line before it -- pending read
- **NEEDS_READ** operating_expenses FY2017 (parts): parts are present and sum to the shown value, completeness not proven: the filing does not print an income statement with operating income and a revenue or cost line before it -- pending read
- **NEEDS_READ** operating_expenses FY2020 (parts): parts are present and sum to the shown value, completeness not proven: the filing does not print an income statement with operating income and a revenue or cost line before it -- pending read
- **NEEDS_READ** operating_expenses FY2025 (parts): parts are present and sum to the shown value, completeness not proven: the filing does not print an income statement with operating income and a revenue or cost line before it -- pending read
- **NEEDS_READ** other_income_expense_net FY2015 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2016 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2018 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2019 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2021 10-K 0000310158-22-000003: R3 prints one nonoperating line 'Other (income) expense, net' (OtherNonoperatingIncomeExpense -129M for 2019, income-positive) and no operating income line; the note holds InterestExpense 893M and InvestmentIncomeInterest 274M inside it; non-interest part = -129 + 893 - 274 = 490M = shown (badge derived:income_before_tax-operating_income+interest_expense-interest_income: equivalent, the line is the whole gap between operations and pretax))
- **NEEDS_READ** other_income_expense_net FY2020 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2022 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** weighted_basic_shares FY2023 (family): weighted shares x EPS = 355180000.00000000, net income 365000000.0000 (draw_check@11): read the filing; was family match -- pending read

## Hidden rows evidenced

- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
