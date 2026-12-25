# Ruling proposal for Dhairya: a filer's incomplete calc group must not disqualify a filing (AES)

Status: PROPOSED. Nothing here is encoded. Evidence is AES only (company 1696, CIK 874761); how common this is across
the population is not measured.

## Question

The authority pool drops a filing when a calc group containing the cell fails in that column
(`common/authority.authority_pool`), unless an independent tie lifts it (`common/filer_calc_lift`). AES's balance-sheet
group `calc:LiabilitiesAndStockholdersEquity:7` fails because the filer's calc linkbase leaves lines out, not because a
printed value is wrong. Should such a group disqualify the filing?

## Evidence (FILING-CHECKED: R pages of FY2016 10-K 0000874761-17-000003 and FY2017 10-K 0000874761-18-000014)

The group's children are LiabilitiesCurrent + LiabilitiesNoncurrent + StockholdersEquity (parent only). Both 10-Ks
also print, between liabilities and equity, two lines the group omits. USD millions:

| Column | TOTAL L&E printed | group sum | residual | redeemable stock of subsidiaries | noncontrolling interests |
|---|---|---|---|---|---|
| 2016-12-31 (FY2017 10-K) | 36,124 | 32,436 | 3,688 | 782 | 2,906 |
| 2017-12-31 (FY2017 10-K) | 33,112 | 29,895 | 3,217 | 837 | 2,380 |

The residual equals the two omitted printed lines exactly in both columns. In the same columns `calc:LiabilitiesCurrent`,
`calc:StockholdersEquity` and `bs_assets_eq_liabilities_equity` pass (DATA-INFERRED: current checker run over FSN).

## Case 1: current liabilities 2016-12-31 (served 5,277; proof says authoritative copy is 5,272)

| Printed (2016-12-31 column) | FY2016 10-K | FY2017 10-K |
|---|---|---|
| Total current liabilities | 5,272 | 5,277 |
| Total assets and total liabilities and equity | 36,119 | 36,124 |
| Current liabilities of discontinued operations and held-for-sale | 0 | 1,654 |
| Noncurrent liabilities of discontinued operations and held-for-sale | 0 | 2,595 |

The FY2017 10-K is a restatement of the 2016 column: it recasts for discontinued operations and moves both totals by 5.
5,272 also appears in the three 2017 10-Qs, the last being 0000874761-17-000066, which the proof picked (DATA-INFERRED).

Proposed: **5,277 is authoritative.** It is the latest 10-K's printed, restated figure and its own current-liability sum
ties. Today the filing is excluded only by the L&SE group.

## Case 2: stockholders' equity 2017-12-31 (served 2,465; DISAGREE filer_arithmetic_fails)

The FY2017 10-K prints "Total AES Corporation stockholders' equity" 2,465 (2016: 2,794). Its own StockholdersEquity calc
group ties. The only failure is the L&SE group above. Proposed: **2,465 is authoritative and the cell is provable.**

## Case 3: net income FY2017 (served -1,161; check `is_ni_total_minus_nci_eq_parent` gives -1,175)

FY2017 10-K prints net income (loss) -777 and attributable to The AES Corporation -1,161. Its equity statement
footnote 1: net income attributable to noncontrolling interest 398 **and net loss attributable to redeemable stock of
subsidiaries 14**. -777 - 398 + 14 = -1,161. The check leaves out the redeemable-stock share.

FY2016 has the same pattern: the FY2016 10-K prints "Less: Net loss attributable to redeemable stocks of subsidiaries 11",
and the check gives -1,141 against the printed -1,130. FY2016 attributable net income is -1,130 in both 10-Ks.

Proposed: **-1,161 is authoritative.** This one is a checker gap (the identity omits the temporary-equity share), not a
calc-linkbase question.

## Proposed rule

1. Balance sheet: a failed calc group does not disqualify member X of the filing when, in the same column, (a) the
   group's residual equals, within the filer's precision, the sum of lines the balance sheet prints and the group omits,
   and (b) `bs_assets_eq_liabilities_equity` passes. Condition (a) is strict on purpose: a residual no printed line
   explains still disqualifies.
2. Income statement: `is_ni_total_minus_nci_eq_parent` includes the printed share of redeemable (temporary-equity)
   interests in net income when the statement or its footnote tags it.

Alternative for 1, simpler and looser: lift when X's own calc group passes and the balance sheet identity passes. It
covers cases 1 and 2 but would also lift filings whose L&SE group fails for an unexplained reason.

Before encoding: count, over the population, the columns rule 1 would lift and read a sample on the face.
