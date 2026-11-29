# BA display certification (Ritwik (cloud), approver, 2026-11-29): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/BA-coverage-2026-11-28.csv` (sha256 `7f6afa12690ec8a2c0489f51fc1079fad5f2f8c6443353dba3989f0a0f29d7db`). Cells by display class: HIDDEN_ROW=11, HIDDEN_YEAR=3, SHOWN_VALUE=492. Seed `BA-7f6afa12690e`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 2 failing |
| 199 random shown cells (stratified, 5 strata of 481 shown) | 195 match, 0 wrong, 4 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 195 auto-matched, 0 auto-mismatched, 4 need a read; 4 read, 0 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (13 undrawn) | 13 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 4 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for BA alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 481)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 51/123, balance_sheet|derived 4/9, cash_flow|as_printed 58/140, income_statement|as_printed 80/195, income_statement|derived 6/14

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** dividends_paid FY2022 (text): text-stated value (no tagged fact): read the quote at R8 of 0000012927-23-000007 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2022 10-K 0000012927-23-000007 R8 cash flow prints line 40 'Dividends paid' (PaymentsOfDividendsCommonStock) with no nonzero 2022 fact in any BA filing (fsn: nonzero values only for 2019 4,630M and 2020 1,158M); FY2024 10-K 0000012927-25-000015 Item 7: 'we did not pay any dividends to common shareholders in 2024, 2023 and 2022'; shown 0)
- **NEEDS_READ** dividends_paid FY2025 (text): text-stated value (no tagged fact): read the quote at RItem 7. Management’s Discussion and Analysis of Financial Condition and Results of Operati, p. 43 of 0001628280-26-004357 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2025 10-K 0001628280-26-004357 Item 7: 'Our dividend to common shareholders has been suspended since 2020'; the R8 line 'Dividends paid on Mandatory convertible preferred stock' (PaymentsOfDividends 331M) is preferred, outside the data point ('Cash dividends paid to common shareholders', data_points.csv); no common-dividend fact; shown 0)
- **NEEDS_READ** dividends_per_share FY2021 (text): text-stated value (no tagged fact): read the quote at Rba-20211231.htm Item 7 of 0000012927-22-000010 of 0000012927-22-000010 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2021 10-K 0000012927-22-000010 Item 7: 'During the year ended December 31, 2021, we paid no dividends' (dividend suspended March 2020); no nonzero CommonStockDividendsPerShare* fact after 2019 in any BA filing; shown 0)
- **NEEDS_READ** dividends_per_share FY2024 (text): text-stated value (no tagged fact): read the quote at RItem 7. Management’s Discussion and Analysis of Financial Condition and Results of Operati, p. 43 of 0000012927-25-000015 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2024 10-K 0000012927-25-000015 Item 7: 'we did not pay any dividends to common shareholders in 2024, 2023 and 2022'; no nonzero CommonStockDividendsPerShare* fact after 2019 in any BA filing; shown 0)

## Findings

- **FAIL** restate comprehensive_income 2016: shown_is_not_the_authoritative_copy: shown 4020000000, latest face-column filing 0000012927-19-000010 gives 4159000000.0000 (ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest+ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest at 2016-12-31)
- **FAIL** restate comprehensive_income 2017: shown_is_not_the_authoritative_copy: shown 8444000000, latest face-column filing 0000012927-20-000014 gives 8705000000.0000 (ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest+ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest at 2017-12-31)
- **LOCATOR** dividends_paid FY2022: served 0, filing None. text-stated value located by its quote (R8 of 0000012927-23-000007), no tag: approver reads the quote
- **LOCATOR** dividends_paid FY2025: served 0, filing None. text-stated value located by its quote (RItem 7. Management’s Discussion and Analysis of Financial Condition and Results of Operati, p. 43 of 0001628280-26-004357), no tag: approver reads the quote
- **LOCATOR** dividends_per_share FY2024: served 0, filing None. text-stated value located by its quote (RItem 7. Management’s Discussion and Analysis of Financial Condition and Results of Operati, p. 43 of 0000012927-25-000015), no tag: approver reads the quote
- **LOCATOR** dividends_per_share FY2021: served 0, filing None. text-stated value located by its quote (Rba-20211231.htm Item 7 of 0000012927-22-000010 of 0000012927-22-000010), no tag: approver reads the quote

## Hidden rows evidenced

- interest_income: no presented, undimensioned, annual ['InterestAndOtherIncome', 'InterestIncomeNonoperating', 'InterestIncomeOperating', 'InterestIncomeOther', 'InvestmentIncomeInterest', 'InvestmentIncomeInterestAndDividend'] fact at a display-year end in any periodic filing

## Hidden years evidenced (allowlist)

- share_buybacks FY2023: allowlisted: 3 periodic filing(s) present 2023-12-31, none prints a share_buybacks line
- share_buybacks FY2024: allowlisted: 2 periodic filing(s) present 2024-12-31, none prints a share_buybacks line
- share_buybacks FY2025: allowlisted: 1 periodic filing(s) present 2025-12-31, none prints a share_buybacks line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
