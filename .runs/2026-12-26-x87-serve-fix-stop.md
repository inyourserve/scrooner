# X87 serve fix: STOPPED before building (2026-12-26)

Stop condition met: the 10-Q value is right in most of the sample. No code, DB write, rule id or re-diff. Base origin/main a7a305a5c.

## Sample
Population 1,181 = status "differs*" minus shares_outstanding, sorted (company_id, data_point, period_end), random.Random(20261226).sample(20). Rows: 2026-12-26-x87-serve-fix-sample20.csv (same order as below).
The K column of the input CSV is the resolver value, not a re-read of the 10-K; here each verdict is against the latest 10-K family column that prints the date (10-K/A or later 10-K where one exists).

| # | co | data point, date | verdict | evidence (FILING-CHECKED) |
|---|---|---|---|---|
|1|2386|AR 2026-03-31|10-Q differs, no later 10-K; cause not located (filer has a revision note R10)|10-K 0001140361-26-023171 667,831; 10-Q 0001140361-26-042128 650,021|
|2|2005|ppe_net 2025-12-31|10-Q right: discontinued-ops recast (R13)|0001193125-26-447364 72,815 vs 73,926|
|3|4763|equity 2025-12-31|10-Q right: equals 10-K/A 0001702780-26-000071 R3|-1,882,377K vs original -2,314,156K|
|4|3411|current_assets 2025-12-31|10-Q differs; cause not located|0001193125-26-460950 14,848 vs 15,170|
|5|5548|AP 2026-01-31|10-Q right: GK segment discontinued ops (R8)|0001437749-26-029981 15,170 vs 21,309|
|6|4448|total_assets 2025-12-31|10-Q right: retrospective common-control adjustment (R9, note states it)|0001104659-26-123904 332.7M vs 333,415K|
|7|1664|ppe_net 2016-12-31|10-K right: FY2017 10-K recast 9,563; 10-Q/A shows the old 10,116|0001683168-18-001663 R2|
|8|2672|AP 2025-12-31|10-Q differs; only a general reclassification policy sentence (R12)|0001493152-26-050535 288,271 vs 216,768|
|9|1843|total_liabilities 2025-12-31|10-Q right: stated 77.3M derivative netting reclassification (R9)|0001104659-26-123710 8,385,883 vs 8,463,159|
|10|4175|total_assets 2025-12-31|10-Q right: reverse recapitalization, accounting acquirer's history (R8)|0002017526-26-000027 507,053K vs shell 92.8M|
|11|1336|loans_net 2025-12-31|10-Q differs; cause not located|0000726854-26-000194 4,484,002 vs 4,487,143|
|12|4957|cash 2020-12-31|10-Q right: FY2021 10-K 0001493152-22-008438 R2 prints 194,214 (10-K/A shows 49,202)|reverse recapitalization|
|13|4466|AR 2024-03-31|10-Q right: own 10-K and FY2025 10-K print 9; resolver 5,000 is a note receivable|0001640334-25-001202 R2|
|14|4806|cash 2022-06-30|10-K right (1,202,587); served 1,574,699 is a mistag. FY2023 10-K tags the total the same way, so the new rule may not fix it|0001299709-23-000198 R3|
|15|608|cash 2017-12-31|perimeter conflict: FY2018 10-K and 10-Q print cash+restricted 43,967; own 10-K cash 43,299. The new rule would serve 43,967|0000040545-19-000014 R4|
|16|4567|AP 2025-12-31|10-Q differs; cause not located|0001213900-26-120594 20,527 vs 130,241|
|17|5849|loans_net 2019-12-31|10-Q right: equals own and FY2020 10-K face net 1,696,493; resolver 1,714,361 is before allowance|0001436425-21-000008 R2|
|18|1942|total_debt 2018-12-31|not determined (no debt face line; 1,000,000 vs 24,600,000)|0001564590-19-005179|
|19|1664|inventory 2016-12-31|10-K right: FY2017 10-K recast 1,119|0001683168-18-001663 R2|
|20|5806|equity 2017-12-31|10-Q right (rounding only): FY2018 10-K prints -4,542K|0001213900-19-006353 R2|

Tally: 10-Q value right or equal to the latest 10-K family print 15 (#1-6,8-13,16,17,20; of these #1,4,8,11,16 are printed differences with the cause not read); 10-K right 3 (#7,14,19); perimeter 1 (#15); not determined 1 (#18).
Real restatements with a stated note and no 10-K yet: #2,5,6,9,10.

## Rule conflict to rule on
Doc 02 Locked data decisions item 12: the cell shows the latest PERIODIC filing that prints the period as a face column (10-Q included). The serve path does that. X87 (RULEBOOK) takes later 10-Ks only. The requested 10-K-first rule would revert cells like #2,5,6,9,10 to pre-restatement figures.

## Other findings
- 279 of 1,181 differing cells (116 companies) have a 10-K/A for that year-end in fsn.filing (query on fsn.filing). DATA-INFERRED: the input CSV's "differs" overstates.
- shares_outstanding, 266 cells at 259 companies (ratio of served to resolver value, DATA-INFERRED, no filing opened): 118 whole or 3-for-2 split ratios (consistent with X92 split-adjusted latest print), 38 within 0.1%, 21 0.1-2%, 1 power of 1000, 88 over 2%.

## Not done
Implementation, proof form check, fixtures, mutation checks, 9,200 re-diff, merge check. DCO was not re-opened.

## Next action
Dhairya: rule whether decision 12 (10-Q restatements serve) stands. If it does, do not build the 10-K-first rule; instead separate the mistag/wrong-line cells (#14 type) and make the resolver side read 10-K/A and 10-Q restatements. If a 10-K-first rule is still wanted, it needs a decision 12 amendment.
