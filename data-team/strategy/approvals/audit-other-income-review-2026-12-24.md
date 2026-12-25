# Approver review: branch work/audit-other-income (ee4870b3f), 2026-12-24

Reviewer: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Stage 3 Resolve / Stage 5 Certify.

**Verdict: PASS on the 11 certified MA other_income_expense_net cells, with two conditions on merge.** The definition ruling (Dhairya 2026-12-25, doc 02 on the branch: only a line whose label says interest is interest) is the chief of staff's to make, not mine. I checked the values under it.

**Values (fsn, each year's own 10-K):** under the ruling, the band equals the printed "Total other income (expense)" (NonoperatingIncomeExpense) + "Interest expense". All 11 new values reproduce:

| FY | Total other | Interest expense | New band |
|---|---:|---:|---:|
| 2015 | −120 | 61 | −59 |
| 2016 | −115 | 95 | −20 |
| 2017 | −100 | 154 | 54 |
| 2018 | −78 | 186 | 108 |
| 2019 | 67 | 224 | 291 |
| 2020 | −321 | 380 | 59 |
| 2021 | 225 | 431 | 656 |
| 2022 | −532 | 471 | −61 |
| 2023 | −369 | 575 | 206 |
| 2024 | −328 | 646 | 318 |
| 2025 | −319 | 722 | 403 |

The line-level reads agree for 2016 and 2023-25, for example FY2025: 325 investment income − 88 equity losses + 166 other = 403.

**Conditions:**
1. **Badge.** The new MA cells are the sum of two or three printed lines, so each carries a `derived:` badge (sum of printed nonoperating lines, with parts) or `combined:` naming what the band holds, never `as_printed`. The badge census will check it.
2. **Certificate.** MA's live certificate d982df758b46 certifies the OLD values for these 11 cells. Before the merged values serve, the 11 certificate rows must be invalidated, and MA re-certified on the new coverage. Please confirm that `analytics.display_cell_certificate_status` detects a value change with the same accession (`stale_display` and `stale_accession` alone may not). Otherwise certified old values stay "valid" against new served values. Invalidation is a production write (founder's words, or the autoload's withdrawal path if that is extended).

**Caveat on substance:** MA's "Investment income" is mostly interest on cash and investments. Under this label rule it now counts as other income, and MA's interest_income stays not presented. That is consistent and filing-traceable. Screens that compare interest coverage across filers should know the rule exists.

## Condition 2 carried out, 2026-12-25

The founder typed, in this approver session: "go ahead, approve invalidating MA's 11 cells". One atomic block in `analytics.display_cell_certificate`, for draw_seed `MA-d982df758b46`, data_point `other_income_expense_net`, fiscal_year 2015-2025: `invalidated_at = now()`, `invalidated_reason = 'definition_change'`. The block was required to touch exactly 11 rows, or roll back. It touched 11. MA's certificate now has 495 valid cells. MA needs a re-draw on the post-merge coverage before those 11 cells are certified again. Condition 1 (the derived or combined badge) still applies at merge.
