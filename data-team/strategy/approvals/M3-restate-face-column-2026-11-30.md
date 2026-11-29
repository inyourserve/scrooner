# Restatement = latest face-column print: judge census, loader view, live effect (2026-11-30)

Rule (doc 02 decision 12): the latest filing printing the period as a face column wins. Face-column test: the later filing holds the face
statement's own total undimensioned at that date and duration (Assets / LiabilitiesAndStockholdersEquity for instants; Revenues, net income,
operating cash flow for flows). A difference below the coarser XBRL precision of the two copies is rounding.

Revised 2026-11-30 after Ritwik's review (8c12bdad2):
- (a) a multi-part cell is rebuilt as the signed sum of the same parts in the latest face-column filing and compared with the shown value at the coarser precision (a single tag: magnitude). Signs come from the certificate parts and are now stored in `restate_keys.sign` (loader); rows loaded earlier carry no sign, so the view skips their multi-part cells until a sign backfill (a certificate-row metadata write, needs approval). A face filing lacking one of the parts cannot rebuild the cell: judge INFO (approver read), the view does not flag it.
- (b) `iprx` is no longer compared across filings (a later face copy with iprx 1 is found).
- (c) the face test is bounded to the later filing's face window (10-K: instants own and prior year-end, flows own and two prior years; 10-Q: instants own date and prior fiscal year-end, no whole-year flow), on top of the face total at that date.
- Judge: `display_cert.restate_findings`; loader view: pending 0139 (NOT applied); `test_restate_sql_in_0139_is_this_template` ties the view text to the judge's SQL templates.

Revision 3 (Ritwik 2026-11-30, bb5c23c31): a part tag missing in the latest face-column filing rebuilds the cell's TOTAL by an identity
(`display_cert.RESTATE_IDENTITIES`, operating_expenses: own total; gross profit - operating income; revenue - cost of sales - operating
income; CostsAndExpenses - cost of sales + other non-operating income); no identity possible is REVIEW, never INFO. Pending 0139 holds the
same alternatives (parity test). The CostsAndExpenses alternative is arithmetic for BMY, which prints no operating income; an approver
should confirm it before it is extended to other filers.

Read-only live run over the 19 distinct cells stamped `restated` (signs from the certificate JSON):
- would be valid (14): BMY opex FY2020, FY2021; MO opex FY2020; GILD opex FY2020, FY2021; MRK goodwill, ppe_net FY2019; BA total_debt FY2020, FY2021; LRCX cash_paid_for_income_taxes, goodwill FY2024; MO total_debt FY2018; MA sga_expense FY2016, FY2017.
- remain restated, FAIL (5): MO (1413) operating_expenses FY2016 (2,829 vs 2,811), FY2017, FY2018; BA (207) comprehensive_income FY2016 (4,020 vs 4,159), FY2017 (8,444 vs 8,705).
- REVIEW: none.
Queue: `exception_queue.live_restated_rows` files an owned OPEN row (family `RESTATED:face_column`, owner resolver) for each stamped cell the corrected rule still FAILS, so the resolver serves the latest face-column values; stamps the older rule set are filtered out.
No certificate row was changed. Un-invalidating waits for 0139 and the approver.

Revision 4 (Ritwik 2026-11-30): self-calibration. An identity is used on a later filing only if the same alternative, on the BASE filing the shown
copy came from, reproduces the shown value at precision; otherwise REVIEW (a filer whose total also carries interest or other items). Judge:
`_identity_total`; pending 0139: `bidn` / `it` laterals, parity test fails if the calibration is removed. Re-list unchanged: 14 valid, 5 restated,
0 REVIEW (the BMY, GILD and MO identities all reproduce on their base filings).
