# LLY display certification (Ritwik (cloud), approver, 2026-11-29): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/LLY-coverage-2026-11-29.csv` (sha256 `6f9b5932634235aa9f275a99760f54f8ccda7eb19e64e892f2170bd3f412f468`). Cells by display class: HIDDEN_ROW=22, HIDDEN_YEAR=5, SHOWN_VALUE=479. Seed `LLY-6f9b59326342`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 468 shown) | 195 match, 1 wrong, 0 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 194 auto-matched, 0 auto-mismatched, 5 need a read; 1 read, 4 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (30 undrawn) | 23 match, 0 wrong, 7 for review |
| Hidden rows and years | 0 failing, 0 for review, 7 evidenced |

**Bound:** 1 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **2.36%** for LLY alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 468)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 47/110, balance_sheet|derived 9/21, cash_flow|as_printed 56/132, cash_flow|combined 5/11, income_statement|as_printed 73/173, income_statement|derived 9/21

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** other_income_expense_net FY2025 (identity): the band at 2025-12-31 in 0000059478-26-000013 does not settle it (no printed operating income and pretax lines): read the printed nonoperating lines -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MISMATCH (FY2025 10-K 0000059478-26-000013 R3 line 8 'Other—net, (income) expense' NonoperatingIncomeExpense -571M holds interest: the same filing tags InterestExpenseNonoperating 895M (no separate interest-income fact). Shown -571M as_printed is the wider total; the data point excludes interest (data_points.csv; LLY's own FY2024 cell is derived ex-interest: -218.6 + 780.6 - 175.2 = 386.8). Correct cell: -571 + 895 - interest income (from the note), badged derived, or a reasoned blank if interest income is not disclosed)
- **NEEDS_READ** shares_outstanding FY2016 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2018 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2022 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2024 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read

## Findings

- **NOT_FOUND** shares_outstanding FY2016: served 1050875000, filing None. no shares issued or treasury shares fact at 2016-12-31 in 0000059478-17-000098
- **NOT_FOUND** shares_outstanding FY2018: served 1007035000, filing None. no shares issued or treasury shares fact at 2018-12-31 in 0000059478-19-000082
- **NOT_FOUND** shares_outstanding FY2024: served 897538000, filing None. no shares issued or treasury shares fact at 2024-12-31 in 0000059478-25-000067
- **NOT_FOUND** shares_outstanding FY2022: served 900182000, filing None. no shares issued or treasury shares fact at 2022-12-31 in 0000059478-23-000082
- **NOT_FOUND** other_income_expense_net FY2016: served -8300000, filing None. identity inputs not all shown this year: ('income_before_tax', 'operating_income', 'interest_expense', 'interest_income')
- **LOCATOR** other_income_expense_net FY2021: served 112800000, filing 112800000.0000. NonoperatingIncomeExpense=-201600000.0000@0000059478-22-000068#R107 (fsn reports R3); InterestExpense=339800000.0000@0000059478-22-000068#R107 (fsn reports -); -InvestmentIncomeInterest=25400000.0000@0000059478-22-000068#R107 (fsn reports -)
- **NOT_FOUND** shares_outstanding FY2017: served 1050008000, filing None. no shares issued or treasury shares fact at 2017-12-31 in 0000059478-18-000089
- **NOT_FOUND** shares_outstanding FY2019: served 907526000, filing None. no shares issued or treasury shares fact at 2019-12-31 in 0000059478-20-000057
- **NOT_FOUND** shares_outstanding FY2020: served 906590000, filing None. no shares issued or treasury shares fact at 2020-12-31 in 0000059478-21-000083
- **NOT_FOUND** shares_outstanding FY2021: served 903653000, filing None. no shares issued or treasury shares fact at 2021-12-31 in 0000059478-22-000068
- **NOT_FOUND** shares_outstanding FY2023: served 899379000, filing None. no shares issued or treasury shares fact at 2023-12-31 in 0000059478-24-000065

## Hidden rows evidenced

- operating_expenses: no presented, undimensioned, annual ['CostsAndExpenses', 'OperatingCostsAndExpenses', 'OperatingExpenses'] fact at a display-year end in any periodic filing
- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Hidden years evidenced (allowlist)

- comprehensive_income FY2017: only combined: 3 periodic filing(s) present 2017-12-31, none prints a comprehensive_income line
- comprehensive_income FY2018: only combined: 3 periodic filing(s) present 2018-12-31, none prints a comprehensive_income line
- comprehensive_income FY2019: only combined: 3 periodic filing(s) present 2019-12-31, none prints a comprehensive_income line
- interest_income FY2025: search-evidenced verified absence: 1 periodic filing(s) present 2025-12-31, none prints a interest_income line
- shares_outstanding FY2025: allowlisted: 4 periodic filing(s) present 2025-12-31, none prints a shares_outstanding line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
