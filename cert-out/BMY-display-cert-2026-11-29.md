# BMY display certification (Ritwik (cloud), approver, 2026-11-29): FAIL

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/BMY-coverage-2026-11-29.csv` (sha256 `dc57d7564ac080d7e330909ebbf7f25027fd1bb2a5fd96154320910726d4b2b1`). Cells by display class: HIDDEN_ROW=11, SHOWN_VALUE=495. Seed `BMY-dc57d7564ac0`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 2 failing |
| 199 random shown cells (stratified, 5 strata of 484 shown) | 195 match, 0 wrong, 4 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 195 auto-matched, 0 auto-mismatched, 4 need a read; 4 read, 0 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (25 undrawn) | 25 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 1 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for BMY alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 484)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 50/121, balance_sheet|derived 5/11, cash_flow|as_printed 58/143, income_statement|as_printed 72/176, income_statement|derived 14/33

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** accounts_receivable FY2015 (text): text-stated value (no tagged fact): read the quote at R4.htm (face) + R81.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-16-000288, read FY2015 10-K of 0000014272-16-000288 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2015 10-K 0000014272-16-000288: AccountsReceivableNetCurrent (undimensioned, receivables note 'net trade receivables') at 2015-12-31 = 2,948M; face 'Receivables' 4,299M also holds other receivables (OtherReceivables 211M and alliance receivables))
- **NEEDS_READ** accounts_receivable FY2021 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + R87.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-22-000051, read FY2021 10-K of 0000014272-22-000051 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2021 10-K 0000014272-22-000051: AccountsReceivableNetCurrent (undimensioned, R87 'net trade receivables') at 2021-12-31 = 7,979M; face 'Receivables' 9,369M = 7,979 + OtherReceivables 1,390)
- **NEEDS_READ** accounts_receivable FY2024 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: trade receivables, net)) of 0000014272-25-000039, read FY2024 10-K of 0000014272-25-000039 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2024 10-K 0000014272-25-000039: AccountsReceivableNetCurrent (undimensioned, receivables note) at 2024-12-31 = 9,012M; face 'Receivables' 10,747M = 9,012 + OtherReceivables 1,735)
- **NEEDS_READ** accounts_receivable FY2025 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + R98.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-26-000004, read FY2025 10-K of 0000014272-26-000004 -- read by Ritwik (cloud) approver session_01GLmSDz8UUfjBrVex2j8ugb: MATCH (FY2025 10-K 0000014272-26-000004: AccountsReceivableNetCurrent (undimensioned, R98 'net trade receivables') at 2025-12-31 = 9,592M; face 'Receivables' 11,414M includes OtherReceivables 1,821M)

## Findings

- **FAIL** restate operating_expenses 2020: shown_is_not_the_authoritative_copy: ResearchAndDevelopmentExpense at 2020-12-31: shown copy 11143000000.0000 (0000014272-21-000066), later face-column print 10048000000.0000 (0000014272-23-000046); MyoKardiaAssetAcquisitionIPRDCharge at 2020-12-31: shown copy 11438000000.0000 (0000014272-21-000066), later face-column print 12533000000.0000 (0000014272-23-000046)
- **FAIL** restate operating_expenses 2021: shown_is_not_the_authoritative_copy: ResearchAndDevelopmentExpense at 2021-12-31: shown copy 11354000000.0000 (0000014272-22-000051), later face-column print 10195000000.0000 (0000014272-24-000044); MyoKardiaAssetAcquisitionIPRDCharge at 2021-12-31: shown copy 0.0000 (0000014272-22-000051), later face-column print 1159000000.0000 (0000014272-23-000046)
- **LOCATOR** accounts_receivable FY2015: served 2948000000, filing None. text-stated value located by its quote (R4.htm (face) + R81.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-16-000288, read FY2015 10-K of 0000014272-16-000288), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2024: served 9012000000, filing None. text-stated value located by its quote (R5.htm (face) + Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: trade receivables, net)) of 0000014272-25-000039, read FY2024 10-K of 0000014272-25-000039), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2021: served 7979000000, filing None. text-stated value located by its quote (R5.htm (face) + R87.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-22-000051, read FY2021 10-K of 0000014272-22-000051), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2025: served 9592000000, filing None. text-stated value located by its quote (R5.htm (face) + R98.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-26-000004, read FY2025 10-K of 0000014272-26-000004), no tag: approver reads the quote

## Hidden rows evidenced

- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
