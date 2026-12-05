# PFE display certification (Ritwik (cloud), approver, 2026-12-05): PASS

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/PFE-coverage-2026-12-04.csv` (sha256 `b555b760a6ba254ce4209884e1f0c237ad4067e25bed3172e28afb79eec727fb`). Cells by display class: HIDDEN_ROW=22, HIDDEN_YEAR=1, SHOWN_VALUE=483. Seed `PFE-b555b760a6ba`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 5 strata of 472 shown) | 199 match, 0 wrong, 0 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 199 auto-matched, 0 auto-mismatched, 0 need a read; 0 read, 0 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (18 undrawn) | 18 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 3 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for PFE alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 472)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 51/121, balance_sheet|derived 5/11, cash_flow|as_printed 59/142, income_statement|as_printed 74/176, income_statement|derived 10/22

## Findings

- **REVIEW** restate depreciation_and_amortization 2021: latest face-column filing 0000078003-24-000039 lacks DepreciationDepletionAndAmortizationIncludingDiscontinuedOperationDepreciationandAmortization and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate depreciation_and_amortization 2022: latest face-column filing 0000078003-25-000054 lacks DepreciationDepletionAndAmortizationIncludingDiscontinuedOperationDepreciationandAmortization and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate share_buybacks 2023: latest face-column filing 0000078003-26-000026 lacks PaymentsForRepurchaseOfCommonStock and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate share_buybacks 2024: latest face-column filing 0000078003-26-000026 lacks PaymentsForRepurchaseOfCommonStock and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate shares_outstanding 2022: latest face-column filing 0000078003-24-000039 lacks TreasuryStockShares and no identity rebuilds the total: an approver reads the cell
- **REVIEW** restate shares_outstanding 2025: latest face-column filing 0000078003-26-000127 lacks CommonStockSharesIssued, TreasuryStockCommonShares and no identity rebuilds the total: an approver reads the cell

## Hidden rows evidenced

- operating_expenses: no presented, undimensioned, annual ['CostsAndExpenses', 'OperatingCostsAndExpenses', 'OperatingExpenses'] fact at a display-year end in any periodic filing
- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Hidden years evidenced (allowlist)

- share_buybacks FY2025: allowlisted: 1 periodic filing(s) present 2025-12-31, none prints a share_buybacks line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
