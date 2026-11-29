# Restatement = latest face-column print: judge census, loader view, live effect (2026-11-30)

Rule (doc 02 decision 12): the latest filing printing the period as a face column wins. Face-column test: the later filing holds the face
statement's own total undimensioned at that date and duration (Assets / LiabilitiesAndStockholdersEquity for instants; Revenues, net income,
operating cash flow for flows). A difference below the coarser XBRL precision of the two copies is rounding.

Revised 2026-11-30 after Ritwik's review (8c12bdad2):
- (a) a multi-part cell is rebuilt as the signed sum of the same parts in the latest face-column filing and compared with the shown value at the coarser precision (a single tag: magnitude). Signs come from the certificate parts and are now stored in `restate_keys.sign` (loader); rows loaded earlier carry no sign, so the view skips their multi-part cells until a sign backfill (a certificate-row metadata write, needs approval). A face filing lacking one of the parts cannot rebuild the cell: judge INFO (approver read), the view does not flag it.
- (b) `iprx` is no longer compared across filings (a later face copy with iprx 1 is found).
- (c) the face test is bounded to the later filing's face window (10-K: instants own and prior year-end, flows own and two prior years; 10-Q: instants own date and prior fiscal year-end, no whole-year flow), on top of the face total at that date.
- Judge: `display_cert.restate_findings`; loader view: pending 0139 (NOT applied); `test_restate_sql_in_0139_is_this_template` ties the view text to the judge's SQL templates.

Read-only live run of the corrected rule over the 21 certificate cells now stamped `restated` (signs from the certificate JSON):
- would flip back to valid (11): BMY (215) operating_expenses FY2020 (total 39,930 in both 10-Ks); MRK (1182) goodwill and ppe_net FY2019 (note-only); BA (207) total_debt FY2020, FY2021 (rounding); 1263 cash_paid_for_income_taxes and goodwill FY2024 (rounding); 1413 total_debt FY2018 (rounding); 3932 sga_expense FY2016, FY2017 (same total, recast parts).
- stay restated, real face-column difference (3): 207 comprehensive_income FY2016 and FY2017; 1413 operating_expenses FY2018.
- cannot be rebuilt, the latest face-column filing lacks a part tag (7 cells; the view does not flag them, the judge says INFO, an approver read decides): BMY operating_expenses FY2021 (FY2023 10-K 0000014272-24-000044 has no MyoKardiaAssetAcquisitionIPRDCharge; the FY2022 10-K does), 1413 operating_expenses FY2016, FY2017, FY2020, 1732 operating_expenses FY2020, FY2021.
- No certificate row was changed. Un-invalidating waits for 0139 and the approver.
