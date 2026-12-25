# X164 select the tying filing: evidence (2026-12-25)

Rule (narrowed): a later cash-flow column whose sign error alone breaks its own printed totals yields to the latest earlier column that passes it
(flag `latest_column_fails_own_tie`). Merged to main at 04101e293 (2026-12-25). Amends doc 02 decision 12: founder typed approval in the Dhairya session (scrooner-79), 2026-12-25, quoted there.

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
"After" was reproduced end to end for AMD with the first (wider) version of the rule; for the narrowed rule it is covered by the test and the count below, not by a second end-to-end run. No resolver output was committed.

## Population count, narrowed rule (read-only, top 1,000 by universe_5000.csv rank)

The 193 cells of the first version were judged again with `column_tie.sign_error_source`, reading `ties` through the SQL in `extract.sql`.

**4 cells in 3 companies switch. Certified companies affected: 0.** The other 189 stay on decision 12.

| Company | Cell | Period end | Latest column, USD m (accession) | Passing column, USD m (accession) |
|---|---|---|---|---|
| AMD | cash_flow_financing | 2021-12-31 | 1,895.0 (0000002488-24-000012) | -1,895.0 (0000002488-23-000047) |
| AMD | cash_flow_investing | 2021-12-31 | 686.0 (0000002488-24-000012) | -686.0 (0000002488-23-000047) |
| RVTY | cash_flow_financing | 2019-12-31 | -150.1 (0000031791-22-000003) | 150.1 (0000031791-21-000003) |
| HL | cash_flow_investing | 2020-12-31 | 92.9 (0000950170-23-003174) | -92.9 (0001437749-22-004164) |

Why it was narrowed: a Data Verifier sampled 20 of the first version's switches and found 18 wrong (real recasts behind gaps in cf_parts_eq_change:
currency-effect tags, discontinued-operations lines); `.runs/2026-12-25-x164-verify.md`. The check gaps are being fixed on work/cf-check-fx-discops.
Evidence class for the 4: FSN face rows; the rendered pages were not opened. RVTY cf_ar_change and cf_inventory_change FY2019 are also exact negatives in
the later filing but are not terms of the check, so this rule leaves them (not judged).

## Where it lives

`common/column_tie.py` (one definition), called by `resolve_all.apply_latest_print`. `extract.sql` returns `ties`; an older extract has none and the rule
does nothing until the next standard extract. The certificate census is unchanged: it compares a single line by magnitude, so a pure sign flip already
agrees there. The proof already skips a failing copy (`proof/shown.authority_pool`).
