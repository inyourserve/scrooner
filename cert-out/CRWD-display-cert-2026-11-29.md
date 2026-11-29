# CRWD display certification (Ritwik (cloud), approver, 2026-11-29): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/CRWD-coverage-2026-11-28.csv` (sha256 `75245c4497d24891959477da904024948ce1afdb4322652ddfbdf5ebc96d55a1`). Cells by display class: HIDDEN_ROW=24, HIDDEN_YEAR=24, SHOWN_VALUE=366. Seed `CRWD-75245c4497d2`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 1 failing |
| 199 random shown cells (stratified, 6 strata of 359 shown) | 195 match, 0 wrong, 4 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 195 auto-matched, 0 auto-mismatched, 4 need a read; 4 read, 0 pending |
| total_debt census (7 years) | 7 match, 0 wrong, 0 for review |
| Derived cells census (13 undrawn) | 13 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 14 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for CRWD alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 359)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 45/82, balance_sheet|derived 4/6, cash_flow|as_printed 42/76, cash_flow|derived 10/18, income_statement|as_printed 92/168, income_statement|derived 6/9

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** dividends_per_share FY2019 (text): text-stated value (no tagged fact): read the quote at Rcrwd-20200131.htm Item 5 (stated_zero (text: never declared or paid)) of 0001535527-20-000006, read FY2019 10-K of 0001535527-20-000006 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2020 10-K 0001535527-20-000006 Item 5 Dividend Policy: 'We have never declared or paid any cash dividends on our capital stock'; no nonzero dividend fact of any tag in any CRWD 10-K (fsn); shown 0)
- **NEEDS_READ** dividends_per_share FY2020 (text): text-stated value (no tagged fact): read the quote at Rcrwd-20200131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-20-000006 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2020 10-K 0001535527-20-000006 Item 5: 'We have never declared or paid any cash dividends on our capital stock'; no nonzero dividend fact in any CRWD 10-K; shown 0)
- **NEEDS_READ** dividends_per_share FY2023 (text): text-stated value (no tagged fact): read the quote at Rcrwd-20230131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-23-000008 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2023 10-K 0001535527-23-000008 Item 5: 'We have never declared or paid any cash dividends on our capital stock'; no nonzero dividend fact in any CRWD 10-K; shown 0)
- **NEEDS_READ** dividends_per_share FY2025 (text): text-stated value (no tagged fact): read the quote at Rcrwd-20250131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-25-000009 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2025 10-K 0001535527-25-000009 Item 5: 'We have never declared or paid any cash dividends on our capital stock'; no nonzero dividend fact in any CRWD 10-K; shown 0)

## Findings

- **FAIL** gate cash_and_equivalents 2018: hidden cell carries a value
- **LOCATOR** dividends_per_share FY2023: served 0, filing None. text-stated value located by its quote (Rcrwd-20230131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-23-000008), no tag: approver reads the quote
- **LOCATOR** dividends_per_share FY2019: served 0, filing None. text-stated value located by its quote (Rcrwd-20200131.htm Item 5 (stated_zero (text: never declared or paid)) of 0001535527-20-000006, read FY2019 10-K of 0001535527-20-000006), no tag: approver reads the quote
- **LOCATOR** dividends_per_share FY2025: served 0, filing None. text-stated value located by its quote (Rcrwd-20250131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-25-000009), no tag: approver reads the quote
- **LOCATOR** dividends_per_share FY2020: served 0, filing None. text-stated value located by its quote (Rcrwd-20200131.htm Item 5. Market for Registrant’s Common Equity, Dividend Policy of 0001535527-20-000006), no tag: approver reads the quote

## Hidden rows evidenced

- cf_inventory_change: no presented, undimensioned, annual ['IncreaseDecreaseInInventories'] fact at a display-year end in any periodic filing
- dividends_paid: no presented, undimensioned, annual ['PaymentsOfDividends', 'PaymentsOfDividendsCommonStock'] fact at a display-year end in any periodic filing
- inventory: no presented, undimensioned, annual ['InventoryNet'] fact at a display-year end in any periodic filing

## Hidden years evidenced (allowlist)

- cf_inventory_change FY2018: search-evidenced verified absence: 1 periodic filing(s) present 2018-01-31, none prints a cf_inventory_change line
- cf_inventory_change FY2019: search-evidenced verified absence: 2 periodic filing(s) present 2019-01-31, none prints a cf_inventory_change line
- interest_income FY2018: search-evidenced verified absence: 1 periodic filing(s) present 2018-01-31, none prints a interest_income line
- interest_income FY2019: search-evidenced verified absence: 2 periodic filing(s) present 2019-01-31, none prints a interest_income line
- interest_income FY2020: search-evidenced verified absence: 3 periodic filing(s) present 2020-01-31, none prints a interest_income line
- share_buybacks FY2022: allowlisted: 3 periodic filing(s) present 2022-01-31, none prints a share_buybacks line
- share_buybacks FY2023: allowlisted: 3 periodic filing(s) present 2023-01-31, none prints a share_buybacks line
- share_buybacks FY2024: allowlisted: 3 periodic filing(s) present 2024-01-31, none prints a share_buybacks line
- share_buybacks FY2025: allowlisted: 2 periodic filing(s) present 2025-01-31, none prints a share_buybacks line
- share_buybacks FY2026: allowlisted: 1 periodic filing(s) present 2026-01-31, none prints a share_buybacks line
- total_debt FY2019: allowlisted: 4 periodic filing(s) present 2019-01-31, none prints a total_debt line

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
