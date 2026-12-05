# TMO display certification (Ritwik (cloud), approver, 2026-12-05): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/TMO-coverage-2026-12-04.csv` (sha256 `f7e41ac20abe1101b18375060c30e5e60cc67670cd41220e602fa7f4d31b5eae`). Cells by display class: SHOWN_VALUE=506. Seed `TMO-f7e41ac20abe`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 495 shown) | 198 match, 1 wrong, 0 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 198 auto-matched, 0 auto-mismatched, 1 need a read; 0 read, 1 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (37 undrawn) | 37 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 0 evidenced |

**Bound:** 1 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **2.36%** for TMO alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 495)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 44/110, balance_sheet|derived 9/22, cash_flow|as_printed 54/136, cash_flow|derived 4/7, income_statement|as_printed 73/184, income_statement|derived 15/36

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** gross_profit FY2017 (identity): derived derived:revenue-cost_of_revenue: no parts and no identity the filing's facts complete -- pending read

## Findings

- **REVIEW** restate cost_of_revenue 2017: latest face-column filing 0000097745-20-000009 lacks CostOfGoodsSold, CostOfServices and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate depreciation_and_amortization 2017: latest face-column filing 0000097745-20-000009 lacks DepreciationDepletionAndAmortization and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate depreciation_and_amortization 2018: latest face-column filing 0000097745-21-000011 lacks DepreciationDepletionAndAmortization and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate operating_expenses 2018: latest face-column filing 0000097745-21-000011 lacks RestructuringSettlementAndImpairmentProvisions and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate other_income_expense_net 2018: latest face-column filing 0000097745-21-000011 lacks OtherIncomeExpenseNet and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate shares_outstanding 2017: latest face-column filing 0000097745-19-000007 lacks TreasuryStockShares and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate total_debt 2018: latest face-column filing 0000097745-20-000009 lacks LongTermDebtAndCapitalLeaseObligations and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate total_debt 2020: latest face-column filing 0000097745-22-000011 lacks LongTermDebtNoncurrent and no identity rebuilds the total: an approver reads the cell
- **MISMATCH** gross_profit FY2017: served 9448000000, filing 9445000000. shown revenue 20918000000 - shown cost_of_revenue 11473000000

## Hidden rows evidenced


## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
