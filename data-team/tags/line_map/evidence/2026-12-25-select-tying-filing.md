# X164 select the tying filing: evidence (2026-12-25)

Rule: a later filing's column that fails its own printed-totals check yields to the latest earlier column that passes it
(flag `latest_column_fails_own_tie`). Not merged. Amends doc 02 decision 12: founder typed approval in the Dhairya session (scrooner-79), 2026-12-25, quoted there.

## AMD FY2021 (cik 2488), before and after

Evidence class: FILING-CHECKED on the FSN face rows (fsn.line / fsn.value / fsn.filing_check); the rendered R pages were not opened.

| Column (10-K) | CFO | Investing (R8 line) | Financing (R8 line) | Change in cash | cf_parts_eq_change |
|---|---|---|---|---|---|
| 0000002488-24-000012 (FY2023) | 3,521 | +686 (30) | +1,895 (38) | 940 | FAILS: 940 vs 6,102 |
| 0000002488-23-000047 (FY2022) | 3,521 | -686 (28) | -1,895 (36) | 940 | passes: 940 vs 940 |
| 0000002488-22-000016 (FY2021, own) | 3,521 | -686 (28) | -1,895 (37) | 940 | passes: 940 vs 940 |

(USD millions.)

| Cell | Before (served source) | After |
|---|---|---|
| cash_flow_investing FY2021 | +686, 0000002488-24-000012 | -686, latest passing filing 0000002488-23-000047 (same value as the own 10-K, which the resolver row keeps citing) |
| cash_flow_financing FY2021 | +1,895, 0000002488-24-000012 | -1,895, same |

The FY2021 Q4 display cells derived from the +686 / +1,895 FY values (investing 1,372, financing 3,063) recompute from the corrected FY at the next display run (not run here).
"After" was also reproduced end to end for AMD only (read-only standard extract, then resolve_all.py): -686 and -1,895 with the flag. No resolver output was committed.

## Population count (read-only, top 1,000 by universe_5000.csv rank)

979 companies have resolver files; 593,554 cells; 26,608 cite a later "latest print" filing; 1,481 of those sit on a failing column.

- **193 cells in 53 companies** leave the failing filing (CF 179, CF/IS 12, BS 2). 82 go back to the cell's own filing, 111 to another later filing.
- **Certified companies affected: 0** (31 companies, 3,884 live certificate cells; none of the 53).
- Of 191 cells whose passing-column value could be rebuilt, 159 differ from the failing column's value; only 8 are pure sign flips like AMD.

Method and limits (DATA-INFERRED): the committed resolver rows were judged with `tying_source` against fsn.filing_check; the resolver was not re-run over the 1,000.
193 is an upper bound on moves to a middle filing (where the recompute there is not possible the cell stays on its own filing).

**Read before merging:** 151 of the differences are not sign flips. Some are likely real recasts whose latest column fails for another reason
(a checker gap, discontinued operations); the rule would then show the pre-recast value. WAB and ET below have not been read in the filings.

| Company | Cell | Period end | Failing column, USD m | Passing column, USD m |
|---|---|---|---|---|
| APH | other_income_expense_net | 2017-12-31 | 17.1 (0001558370-20-000728) | -3.1 (0001558370-18-000871) |
| JCI | cash_flow_financing | 2016-09-30 | -946.0 (0000833444-18-000053) | -933.0 (0000833444-16-000216) |
| SNPS | capex | 2024-10-31 | 139.5 (0000883241-25-000028) | 123.2 (0000883241-24-000024) |
| ET | capex | 2015-12-31 | 9,073.0 (0001276187-18-000011) | 9,386.0 (0001276187-17-000023) |
| AFL | cf_ar_change | 2020-12-31 | -58.0 (0000004977-23-000055) | -52.0 (0000004977-22-000058) |
| PSA | cash_flow_investing | 2017-12-31 | -737.1 (0001393311-20-000008) | -739.9 (0001393311-18-000004) |
| WAB | cash_flow_investing | 2016-12-31 | -233.0 (0001628280-19-002095) | -775.1 (0001628280-18-002245) |
| CARR | capex | 2022-12-31 | 317.0 (0001783180-25-000008) | 353.0 (0001783180-23-000012) |

## Where it lives

`common/column_tie.py` (one definition), called by `resolve_all.apply_latest_print` (served values) and `display_cert.restate_decisions` (certificate census).
`extract.sql` now returns `ties`; an older extract has none and the rule does nothing until the next standard extract. The proof already skips a failing copy (`proof/shown.authority_pool`).
