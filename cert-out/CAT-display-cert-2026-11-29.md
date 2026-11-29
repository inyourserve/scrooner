# CAT display certification (Ritwik (cloud), approver, 2026-11-29): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/CAT-coverage-2026-11-29.csv` (sha256 `904207a91b4c37af34348d01de645995cc2acdb9b45a6fcdf2a8785c363cef19`). Cells by display class: HIDDEN_ROW=11, SHOWN_VALUE=495. Seed `CAT-904207a91b4c`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 484 shown) | 199 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 197 auto-matched, 0 auto-mismatched, 2 need a read; 0 read, 2 pending |
| total_debt census (11 years) | 6 match, 0 wrong, 5 for review |
| Derived cells census (31 undrawn) | 30 match, 0 wrong, 1 for review |
| Hidden rows and years | 0 failing, 0 for review, 1 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for CAT alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 484)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 50/122, balance_sheet|derived 4/10, cash_flow|as_printed 54/132, cash_flow|derived 5/11, income_statement|as_printed 72/176, income_statement|derived 14/33

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** other_income_expense_net FY2020 (identity): the band at 2020-12-31 in 0000018230-21-000063 does not settle it (IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=3995000000.0000 (dcml -6, 2020-12-31, qtrs 4) - OperatingIncomeLoss=4553000000.0000 (dcml -6, 2020-12-31, qtrs 4) unsplit 'Interest Expense' (no fact)): read the printed nonoperating lines -- pending read
- **NEEDS_READ** other_income_expense_net FY2025 (identity): the band at 2025-12-31 in 0000018230-26-000008 does not settle it (IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=11541000000.0000 (dcml -6, 2025-12-31, qtrs 4) - OperatingIncomeLoss=11151000000.0000 (dcml -6, 2025-12-31, qtrs 4) unsplit 'Interest expense excluding Financial Products' (no fact)): read the printed nonoperating lines -- pending read

## Findings

- **REVIEW** total_debt FY2015: served 38013000000.0000, filing 0. face {}; lease no lease facts
- **REVIEW** total_debt FY2016: served 36783000000.0000, filing 0. face {}; lease no lease facts
- **REVIEW** total_debt FY2017: served 34878000000.0000, filing 0. face {}; lease no lease facts
- **REVIEW** total_debt FY2018: served 36553000000.0000, filing 0. face {}; lease no lease facts
- **REVIEW** total_debt FY2019: served 37657000000.0000, filing 0. face {}; lease no lease facts
- **NOT_FOUND** stockholders_equity FY2016: served 13137000000, filing None. derived cell with no tag, parts or known identity: approver checks by hand

## Hidden rows evidenced

- interest_income: no presented, undimensioned, annual ['InterestAndOtherIncome', 'InterestIncomeNonoperating', 'InterestIncomeOperating', 'InterestIncomeOther', 'InvestmentIncomeInterest', 'InvestmentIncomeInterestAndDividend'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
