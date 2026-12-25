# MA display certification (Ritwik (cloud), approver, 2026-12-25): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/MA-coverage-2026-12-20.csv` (sha256 `d982df758b460799fa2e59b9179b0f5f2d81847b78ff4623429cf9c78da0f0d6`). Cells by display class: HIDDEN_ROW=77, SHOWN_VALUE=429. Seed `MA-d982df758b46`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 6 strata of 418 shown) | 199 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@11, the filing's own facts) | 190 auto-matched, 0 auto-mismatched, 9 need a read; 3 read, 6 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (19 undrawn) | 19 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 7 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for MA alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 418)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 52/110, balance_sheet|derived 6/11, cash_flow|as_printed 57/121, cash_flow|derived 6/11, income_statement|as_printed 69/147, income_statement|derived 9/18

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** cash_paid_for_interest FY2025 (family): no fact of the checker's cash_paid_for_interest family at 2025-12-31 in 0001141391-26-000013 (custom, dimensioned or note-only line): read the filing -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2025 10-K 0001141391-26-000013 tags the interest-paid series as InterestExpenseDebt (undimensioned, not on an R page): 477M (2023) and 571M (2024) equal the FY2024 10-K's InterestPaidNet for the same years (0001141391-25-000011: 477M, 571M) and differ from IS interest expense (575M, 646M), so 680M is FY2025 interest paid; IS interest expense FY2025 is 722M)
- **NEEDS_READ** other_income_expense_net FY2017 (identity): the band at 2017-12-31 in 0001141391-18-000009 does not settle it (IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=6522000000.0000 (dcml -6, 2017-12-31, qtrs 4) - OperatingIncomeLoss=6622000000.0000 (dcml -6, 2017-12-31, qtrs 4) unsplit 'Investment income' InvestmentIncomeNet=56000000.0000 (dcml -6, 2017-12-31, qtrs 4) + 'Interest expense' InterestExpense=154000000.0000 (dcml -6, 2017-12-31, qtrs 4)): read the printed nonoperating lines -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2017 10-K 0001141391-18-000009 R4 IS line 12 'Other income (expense), net' OtherNonoperatingIncomeExpense = -2M (undimensioned), printed apart from Investment income 56 and Interest expense 154; 56 - 154 - 2 = -100 = printed 'Total other income (expense)')
- **NEEDS_READ** other_income_expense_net FY2018 (identity): the band at 2018-12-31 in 0001141391-19-000013 does not settle it (IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=7204000000.0000 (dcml -6, 2018-12-31, qtrs 4) - OperatingIncomeLoss=7282000000.0000 (dcml -6, 2018-12-31, qtrs 4) unsplit 'Investment income' InvestmentIncomeNet=122000000.0000 (dcml -6, 2018-12-31, qtrs 4) + 'Interest expense' InterestExpense=186000000.0000 (dcml -6, 2018-12-31, qtrs 4)): read the printed nonoperating lines -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2018 10-K 0001141391-19-000013 R4 IS line 12 'Other income (expense), net' OtherNonoperatingIncomeExpense = -14M (undimensioned), printed apart from Investment income 122 and Interest expense 186; 122 - 186 - 14 = -78 = printed 'Total other income (expense)')
- **NEEDS_READ** shares_outstanding FY2015 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** shares_outstanding FY2016 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** shares_outstanding FY2018 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** shares_outstanding FY2020 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** shares_outstanding FY2021 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read
- **NEEDS_READ** shares_outstanding FY2025 (parts): Class B/V beside a noncontrolling interest and no line shows it pairs 1:1 with an exchangeable unit (draw_check@11): read the filing; was parts match -- pending read

## Hidden rows evidenced

- cf_inventory_change: no presented, undimensioned, annual ['IncreaseDecreaseInInventories'] fact at a display-year end in any periodic filing
- comprehensive_income: no presented, undimensioned, annual ['ComprehensiveIncomeNetOfTax'] fact at a display-year end in any periodic filing
- cost_of_revenue: no presented, undimensioned, annual ['CostOfGoodsAndServicesSold', 'CostOfRevenue'] fact at a display-year end in any periodic filing
- gross_profit: no presented, undimensioned, annual ['GrossProfit'] fact at a display-year end in any periodic filing
- interest_income: no presented, undimensioned, annual ['InterestAndOtherIncome', 'InterestIncomeNonoperating', 'InterestIncomeOperating', 'InterestIncomeOther', 'InvestmentIncomeInterest', 'InvestmentIncomeInterestAndDividend'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing
- research_and_development: no presented, undimensioned, annual ['ResearchAndDevelopmentExpense'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
