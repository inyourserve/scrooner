# LLY display certification (Ritwik (cloud), approver, 2026-12-25): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/LLY-coverage-2026-12-05.csv` (sha256 `6f9b5932634235aa9f275a99760f54f8ccda7eb19e64e892f2170bd3f412f468`). Cells by display class: HIDDEN_ROW=22, HIDDEN_YEAR=5, SHOWN_VALUE=479. Seed `LLY-6f9b59326342`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 468 shown) | 195 match, 1 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 188 auto-matched, 0 auto-mismatched, 11 need a read; 1 read, 10 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (30 undrawn) | 24 match, 0 wrong, 6 for review |
| Hidden rows and years | 2 failing, 0 for review, 6 evidenced |

**Bound:** 1 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **2.36%** for LLY alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 468)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 47/110, balance_sheet|derived 9/21, cash_flow|as_printed 56/132, cash_flow|combined 5/11, income_statement|as_printed 73/173, income_statement|derived 9/21

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** diluted_eps FY2020 (family): share count 912505000.0000 and 957077.0000 differ in scale (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** other_income_expense_net FY2018 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2020 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2024 (parts): no income statement prints operating income and pretax income: the nonoperating band cannot be read (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** other_income_expense_net FY2025 (identity): the band at 2025-12-31 in 0000059478-26-000013 does not settle it (no printed operating income and pretax lines): read the printed nonoperating lines -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MISMATCH (FY2025 10-K 0000059478-26-000013 R3 line 8 'Other—net, (income) expense' NonoperatingIncomeExpense -571M holds interest: the same filing tags InterestExpenseNonoperating 895M (no separate interest-income fact). Shown -571M as_printed is the wider total; the data point excludes interest (data_points.csv; LLY's own FY2024 cell is derived ex-interest: -218.6 + 780.6 - 175.2 = 386.8). Correct cell: -571 + 895 - interest income (from the note), badged derived, or a reasoned blank if interest income is not disclosed)
- **NEEDS_READ** shares_outstanding FY2016 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2018 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2022 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** shares_outstanding FY2024 (identity): derived derived:issued-treasury-employee_benefit_trust with no parts: the formula is not an identity the facts rebuild -- pending read
- **NEEDS_READ** weighted_basic_shares FY2017 (family): weighted shares x EPS = -199884370.00000000, net income -204100000.0000 (draw_check@11): read the filing; was family match -- pending read
- **NEEDS_READ** weighted_diluted_shares FY2020 (family): share count 912505000.0000 and 957077.0000 differ in scale (draw_check@11): read the filing; was family match -- pending read

## Findings

- **FAIL** hide_reason interest_income 2025: verified_absent, but interest_income is not on the VERIFIED_ABSENT_HIDE allowlist (a search sentence is not evidence, doc 02 2026-12-25)
- **FAIL** hidden_year interest_income 2025: periodic filing 0000059478-26-000013 presents 2025-12-31 (own or comparative column): not a pre-filing year, and interest_income is neither on the hide allowlist nor hidden as reported only combined
- **NOT_FOUND** shares_outstanding FY2016: served 1050875000, filing None. no shares issued or treasury shares fact at 2016-12-31 in 0000059478-17-000098
- **NOT_FOUND** shares_outstanding FY2018: served 1007035000, filing None. no shares issued or treasury shares fact at 2018-12-31 in 0000059478-19-000082
- **NOT_FOUND** shares_outstanding FY2024: served 897538000, filing None. no shares issued or treasury shares fact at 2024-12-31 in 0000059478-25-000067
- **NOT_FOUND** shares_outstanding FY2022: served 900182000, filing None. no shares issued or treasury shares fact at 2022-12-31 in 0000059478-23-000082
- **NOT_FOUND** other_income_expense_net FY2016: served -8300000, filing None. identity inputs not all shown this year: ('income_before_tax', 'operating_income', 'interest_expense', 'interest_income')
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
- shares_outstanding FY2025: allowlisted: 4 periodic filing(s) present 2025-12-31, none prints a shares_outstanding line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
