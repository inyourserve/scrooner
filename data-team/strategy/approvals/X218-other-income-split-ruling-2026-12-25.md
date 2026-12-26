# Ruling packet: other_income_expense_net registry order (X218), for Ritwik sign-off

Authority: Dhairya's ruling, 2026-12-25, decided under delegation. Status: PROPOSED registry change; no verdict row is edited.

## Ruling
- The filing splits interest income out of the printed "Other income, net" (note or face) and pretax - OI + IE - II ties to that split: the formula step goes ahead of the printed combined line. Badge `derived:pretax−OI+IE−II (interest income split per note)`.
- No split printed: the printed line is served. Badge: the ruling's "combined: includes interest income", encoded as `combined:includes interest income` (registry badge grammar, no space).
- Case given: PANW FY2019 (0001327567-21-000029): R4 prints 63.4; R108 interest income 69.8, FX (3.5), other (2.9); value (6.4). The committed resolver row already serves (6.4); only its badge changes.

## Guards added by the preparer (not in the ruling text)
- Line label must say interest or other; the face must not print the interest income itself. Without these, HUM FY2015 (270 -> -204, 'Gain on sale of business') and HUM FY2021 (532 -> 345) would have been wrong: HUM's 'Investment income' is a revenue line (FILING-CHECKED, R4 of 0000049071-16-000117, R5 of 0000049071-22-000017). Both keep the printed line.
- Interest expense present only as a note fact: line kept. Reviewed filing reads: value never overwritten.

## Population (top-1000: 998 companies with resolver rows; committed rows, resolver .95-.105, not a fresh .113 run)
- 13 value changes at 6 companies (table below); median absolute change 17.8M, largest 406M, 1 sign flip (MKC FY2025).
- 264 already-split cells take the split badge, value unchanged. 353 cells keep the printed line with the combined badge.
- 540 other split cells keep their badge: 211 have no interest-income part, 133 no operating income, 196 do not tie or lack a usable input.
- The HUM exclusion was simulated from the R pages (the committed rows carry no face lines); the first CI resolver run must confirm 13, not 15.

| ticker | period | accession (10-K) | served now (M) | proposed (M) | evidence | label |
|---|---|---|---|---|---|---|
| AMAT | 2025-10-31 | 0001628280-25-056742 | 1,251 | 845 | R45 interest income 406; label names interest | FILING-CHECKED |
| CMI | 2020-12-31 | 0000026172-21-000012 | 169 | 148 | Other income, net table: interest income 21, total 169 | FILING-CHECKED |
| CYTK | 2016-12-31 | 0001193125-17-071866 | 0.464 | 0.015 | R42 interest income 449; label names interest | FILING-CHECKED |
| MKC | 2020-11-30 | 0000063754-21-000020 | 17.6 | 9.8 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| MKC | 2021-11-30 | 0000063754-22-000005 | 17.3 | 8 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| MKC | 2022-11-30 | 0000063754-23-000005 | 98.3 | 80.5 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| MKC | 2023-11-30 | 0000063754-24-000027 | 43.9 | 7.3 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| MKC | 2024-11-30 | 0000063754-25-000005 | 47.4 | 1.5 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| MKC | 2025-11-30 | 0000063754-26-000037 | 38.4 | -1.7 | Supplemental note: Other income, net with Interest Income, Other | FILING-CHECKED |
| PPL | 2018-12-31 | 0000922224-19-000015 | 396 | 390 | Other Income (Expense) - net (Details): interest income | FILING-CHECKED |
| PPL | 2021-12-31 | 0000922224-22-000005 | 15 | 3 | Other Income (Expense) - net (Details): interest income | FILING-CHECKED |
| PPL | 2022-12-31 | 0000922224-23-000010 | 54 | 50 | Other Income (Expense) - net (Details): interest income | FILING-CHECKED |
| WMS | 2026-03-31 | 0001604028-26-000019 | 34.455 | 9.455 | R58 'Interest and Other Income' (25,000); label says 'and Other', approver to confirm it is interest income only | DATA-INFERRED |

## Effect on certificates (approver's action)
- Latest verdict PASS in registry.csv: 31 tickers. No value changes in them.
- LRCX: 11 cells carry the old combined badge beside a split and would take the split badge (definition_change). Proposed: the approver invalidates or re-certifies LRCX other_income_expense_net rows, as done for MA d982.
- Registry change for sign-off: `pipeline/src/scrooner_pipeline/metrics/registry/data_points.csv`, other_income_expense_net, all 8 sectors, now 5 steps (new step 3 = split formula, step 4 = printed combined line).

## Audit note (2026-12-26)

The baseline audit does not support X218. Of the 12 wrong `other_income_expense_net` cells in the 2026-12-26 baseline draw, X218 fixed 0 and changed 0; only badge text moved. 6 of the 12 are 10-Q claim-map cells that X218 cannot reach, and EL is already right in current code and needs only a re-serve. X218 therefore stands only on its own filing-checked evidence (PANW FY2019, CMI FY2020 and the 13 committed-row changes above). Ritwik decides whether to sign it off. Evidence: `.runs/2026-12-26-total-debt-and-x218-scope.md` (local, read-only scoping, DATA-INFERRED causes).

## Approver sign-off (Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb), 2026-12-26

- **Registry order change (new step 3 = split formula ahead of the printed combined line): signed off**, with the two HUM guards Dhairya accepted. The line label must say interest or other, and the face must not print the interest income itself. HUM FY2015 and FY2021 show why: there, "Investment income" is revenue.
- **WMS FY2026 (0001604028-26-000019): do NOT apply the split. Keep the printed line 34.455M, badged `combined:includes interest income`.** Checked in fsn:
  - The face line is "Interest income and other, net" (OtherNonoperatingIncomeExpense 34,455,000).
  - The 25,000,000 sits on no statement line. It is tagged twice in the same filing, as `InterestAndOtherIncome` and as `InterestIncomeOther`, under a note label "Interest and Other Income", and it is an exactly round figure, as a text mention would be.
  - So nothing shows that all 25.0M is interest only. Subtracting it could remove "other" income from the band, and the step must not run on an amount whose content is unclear.
  - Proposed guard: the split interest amount must carry an interest-only label or tag, and not also a combined "interest and other" tag for the same fact. Add WMS as a negative fixture.
- **LRCX (c623fcf8ff31), 11 badge-only cells:** the value is unchanged, but the certificate vouches for value and badge together, so those cells need a re-draw after the new badge serves. LRCX's certificate rows have reportedly all been invalidated already (2026-12-25 21:39Z, split rebase), so no separate invalidation is needed. LRCX is re-certified in full once both the split-rebase serve and X218 have merged and been served.
- **Not independently re-checked by me:** the 12 FILING-CHECKED value changes (AMAT, CMI, CYTK, MKC ×6, PPL ×3). The evidence file is on the founder's Mac, which I can't read. They will be re-checked by the draw and census when each affected company next requests certification.
