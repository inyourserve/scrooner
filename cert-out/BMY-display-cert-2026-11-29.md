# BMY display certification (Ritwik (cloud), approver, 2026-11-29): REVIEW

Coverage `/home/runner/work/scrooner/scrooner/data-team/strategy/certification/BMY-coverage-2026-11-29.csv` (sha256 `dc57d7564ac080d7e330909ebbf7f25027fd1bb2a5fd96154320910726d4b2b1`). Cells by display class: HIDDEN_ROW=11, SHOWN_VALUE=495. Seed `BMY-dc57d7564ac0`.
Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.

| Check | Result |
|---|---|
| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | 0 failing |
| 199 random shown cells (stratified, 5 strata of 484 shown) | 194 match, 0 wrong, 5 locator only |
| Automated draw checker (draw_check@6, the filing's own facts) | 195 auto-matched, 0 auto-mismatched, 4 need a read; 0 read, 4 pending |
| total_debt census (11 years) | 11 match, 0 wrong, 0 for review |
| Derived cells census (25 undrawn) | 25 match, 0 wrong, 0 for review |
| Hidden rows and years | 0 failing, 0 for review, 1 evidenced |

**Bound:** 0 error(s) in 199 random shown cells: Clopper-Pearson 95% upper bound **1.49%** for BMY alone (target 1.5%; draw n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 484)). The 0.10% target is pooled across certified companies in registry.csv.

Draw by stratum (statement | badge class: drawn of shown): balance_sheet|as_printed 50/121, balance_sheet|derived 5/11, cash_flow|as_printed 58/143, income_statement|as_printed 72/176, income_statement|derived 14/33

## Drawn cells for a person or agent read (the machine did not settle them)

- **NEEDS_READ** accounts_receivable FY2015 (text): text-stated value (no tagged fact): read the quote at R4.htm (face) + R81.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-16-000288, read FY2015 10-K of 0000014272-16-000288 -- pending read
- **NEEDS_READ** accounts_receivable FY2021 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + R87.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-22-000051, read FY2021 10-K of 0000014272-22-000051 -- pending read
- **NEEDS_READ** accounts_receivable FY2024 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: trade receivables, net)) of 0000014272-25-000039, read FY2024 10-K of 0000014272-25-000039 -- pending read
- **NEEDS_READ** accounts_receivable FY2025 (text): text-stated value (no tagged fact): read the quote at R5.htm (face) + R98.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-26-000004, read FY2025 10-K of 0000014272-26-000004 -- pending read

## Findings

- **LOCATOR** accounts_receivable FY2015: served 2948000000, filing None. text-stated value located by its quote (R4.htm (face) + R81.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-16-000288, read FY2015 10-K of 0000014272-16-000288), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2024: served 9012000000, filing None. text-stated value located by its quote (R5.htm (face) + Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: trade receivables, net)) of 0000014272-25-000039, read FY2024 10-K of 0000014272-25-000039), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2021: served 7979000000, filing None. text-stated value located by its quote (R5.htm (face) + R87.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-22-000051, read FY2021 10-K of 0000014272-22-000051), no tag: approver reads the quote
- **LOCATOR** accounts_receivable FY2025: served 9592000000, filing None. text-stated value located by its quote (R5.htm (face) + R98.htm Receivables note (us-gaap:AccountsReceivableNetCurrent (Receivables note: net trade receivables)) of 0000014272-26-000004, read FY2025 10-K of 0000014272-26-000004), no tag: approver reads the quote
- **LOCATOR** other_income_expense_net FY2021: served 2015000000, filing 2015000000.0000. OtherNonoperatingIncomeExpense=720000000.0000@0000014272-22-000051#R51 (fsn reports R3); InterestExpense=1334000000.0000@0000014272-22-000051#R65 (fsn reports -); -InvestmentIncomeInterest=39000000.0000@0000014272-22-000051#R65 (fsn reports -)

## Hidden rows evidenced

- operating_income: no presented, undimensioned, annual ['OperatingIncomeLoss'] fact at a display-year end in any periodic filing

## Limits

- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).
- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.
