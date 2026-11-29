# Restatement = latest face-column print: judge census, loader view, live effect (2026-11-30)

Rule (doc 02 decision 12): the latest filing printing the period as a face column wins. Face-column test: the later filing holds the face
statement's own total undimensioned at that date and duration (Assets / LiabilitiesAndStockholdersEquity for instants; Revenues, net income,
operating cash flow for flows). A difference below the coarser XBRL precision of the two copies is rounding.

- Judge: `display_cert.restate_findings` (census over every shown cell, FAIL `shown_is_not_the_authoritative_copy`), data: `RESTATE_PRINTS_SQL`.
- Loader: view and function in pending migration 0139 (NOT applied, waits for approval); parity test runs both on the same fixtures.
- Read-only live run of the rule over the 19 distinct certificate cells now stamped `restated` (undimensioned keys):
  - would flip back to valid (7): company 1182 MRK goodwill and ppe_net FY2019 (note-only 18,069 / 14,297; face BS has 2020-21 only); 207 BA total_debt FY2020, FY2021 (later 10-Q prints 1.7B / 1.3B for 1,693M / 1,296M: rounding); 1263 cash_paid_for_income_taxes and goodwill FY2024 (rounding); 1413 total_debt FY2018 (rounding).
  - stay restated (12): BMY (215) operating_expenses FY2020 and FY2021 are real face-column recasts: the FY2022 10-K (0000014272-23-000046) prints R&D 10,048 (shown copy 11,143) and the MyoKardia charge 12,533 (11,438) for FY2020; R&D 10,195 (11,354) for FY2021. Also 207 comprehensive_income FY2016-17, 1413 operating_expenses FY2016-18 and FY2020, 1732 operating_expenses FY2020-21, 3932 sga_expense FY2016-17.
- No certificate row was changed. Un-invalidating the 7 waits for approval of 0139 and an approver decision.
