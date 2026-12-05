# SCHW display certification (Ritwik (cloud), approver, 2026-12-05): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/SCHW-coverage-2026-11-30.csv` (sha256 `8d7a821b30ee555dfaf0b60270316d7804c6fe556024d47f2130acef42435f67`). Cells by display class: HIDDEN_ROW=77, HIDDEN_YEAR=5, SHOWN_VALUE=347. Seed `SCHW-8d7a821b30ee`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 2 failing |
| 199 random shown cells (stratified, 6 strata of 336 shown) | 199 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 199 auto-matched, 0 auto-mismatched, 0 need a read; 0 read, 0 pending |
| total_debt census (11 years) | 7 match, 1 wrong, 3 for review |
| Derived cells census (8 undrawn) | 8 match, 0 wrong, 0 for review |
| Hidden rows and years | 4 failing, 2 for review, 6 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for SCHW alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 336)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 39/66, balance_sheet|derived 5/7, cash_flow|as_printed 55/93, cash_flow|combined 6/10, cash_flow|derived 4/6, income_statement|as_printed 90/154

## Findings

- **FAIL** restate depreciation_and_amortization 2018: shown_is_not_the_authoritative_copy: shown 306000000, latest face-column filing 0000316709-21-000012 gives 277000000.0000 (DepreciationAndAmortization at 2018-12-31)
- **FAIL** restate depreciation_and_amortization 2019: shown_is_not_the_authoritative_copy: shown 349000000, latest face-column filing 0000316709-22-000009 gives 322000000.0000 (DepreciationAndAmortization at 2019-12-31)
- **REVIEW** restate ppe_net 2021: latest face-column filing 0000316709-23-000009 lacks PropertyPlantAndEquipmentNet and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate shares_outstanding 2021: latest face-column filing 0000316709-23-000009 lacks CommonStockSharesIssued and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate total_debt 2018: latest face-column filing 0000316709-20-000012 lacks ShortTermBorrowings and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate total_debt 2022: latest face-column filing 0000316709-24-000018 lacks ShortTermBorrowings and no identity rebuilds the total: an approver reads the cell
- **REVIEW** hidden_row accounts_payable *: no tag family on file for this data point: approver checks the filings by hand
- **REVIEW** hidden_row cf_ar_change *: no tag family on file for this data point: approver checks the filings by hand
- **FAIL** hidden_year shares_outstanding 2022: 0000316709-23-000009 presents 2022-12-31 and prints the line (CommonStockSharesIssued, TreasuryStockShares); a printed value or dash must be shown
- **FAIL** hidden_year shares_outstanding 2023: 0000316709-24-000018 presents 2023-12-31 and prints the line (CommonStockSharesIssued, CommonStockSharesOutstanding); a printed value or dash must be shown
- **FAIL** hidden_year shares_outstanding 2024: 0000316709-25-000010 presents 2024-12-31 and prints the line (CommonStockSharesIssued, CommonStockSharesOutstanding); a printed value or dash must be shown
- **FAIL** hidden_year shares_outstanding 2025: 0000316709-26-000009 presents 2025-12-31 and prints the line (CommonStockSharesIssued, CommonStockSharesOutstanding); a printed value or dash must be shown
- **MISMATCH** total_debt FY2020: served 13632000000, filing 13638000000.0000. face {'LongTermDebt': Decimal('13632000000.0000')}; lease FinanceLeaseLiability=6000000.0000 ()
- **REVIEW** total_debt FY2023: served 59081000000, filing 32681000000.0000. face {'LongTermDebtAndCapitalLeaseObligations': Decimal('26128000000.0000'), 'OtherShortTermBorrowings': Decimal('6553000000.0000')}; lease leases inside face lines
- **REVIEW** total_debt FY2024: served 45127000000, filing 28427000000.0000. face {'LongTermDebtAndCapitalLeaseObligations': Decimal('22428000000.0000'), 'OtherShortTermBorrowings': Decimal('5999000000.0000')}; lease leases inside face lines
- **REVIEW** total_debt FY2025: served 30962000000, filing 29112000000.0000. face {'LongTermDebtAndCapitalLeaseObligations': Decimal('22199000000.0000'), 'OtherShortTermBorrowings': Decimal('6913000000.0000')}; lease leases inside face lines

## Hidden rows evidenced

- cf_ap_change: no presented, undimensioned, annual ['IncreaseDecreaseInAccountsPayable', 'IncreaseDecreaseInAccountsPayableTrade'] fact at a display-year end in any periodic filing
- cf_inventory_change: no presented, undimensioned, annual ['IncreaseDecreaseInInventories'] fact at a display-year end in any periodic filing
- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing
- other_income_expense_net: no presented, undimensioned, annual ['NonoperatingIncomeExpense', 'OtherNonoperatingIncomeExpense'] fact at a display-year end in any periodic filing
- sga_expense: no presented, undimensioned, annual ['GeneralAndAdministrativeExpense', 'SellingGeneralAndAdministrativeExpense'] fact at a display-year end in any periodic filing

## Hidden years evidenced (allowlist)

- share_buybacks FY2015: allowlisted: 3 periodic filing(s) present 2015-12-31, none prints a share_buybacks line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
