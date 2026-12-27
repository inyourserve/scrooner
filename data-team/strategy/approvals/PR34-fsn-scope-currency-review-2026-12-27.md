# PR 34 (FSN ingest scope, fail-closed reporting currency, ranking generator) approver review: CHANGES REQUESTED (one), 2026-12-27

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 0b7638462, CI green. No writes, loads or SEC requests.

1. FSN ingest scope ("uncovered" companies with zero FSN, and filing-level "gaps"): ACCEPTED. The loads are separate and need the founder's typed words.

2. proof/fsn_db.py hunk, read as asked: ACCEPTED.
   - The proof's filing currency now calls `convertible_currency` (the one non-USD currency of anchors that carry no USD, else "USD"). It used to call `reporting_currency`, whose meaning this PR widens to fail-closed.
   - convertible_currency reproduces the old single-currency result, so a proof still never mixes units. The detector pin is re-pinned at the same floor; no proof outcome is intended to change.

3. Fail-closed reporting currency (Dhairya's ruling): the RULE is accepted, but its LABEL is not, and the label must change before merge.
   - A company whose anchors carry ANY non-USD currency, USD beside it or not, is hidden until a printed statement currency proves USD. That is safe side for CHNR, SIFY and RCON (a USD convenience translation beside CNY or INR).
   - But the hidden cells display NON_USD_LABEL, "Reported in a non-USD currency (V1 serves USD only)". For CECO (457 cells) and PTN (389), US registrants whose 10-K has one stray EUR-tagged Revenues fact, that reason is FALSE. A displayed reason must be true and evidenced.
   - REQUIRED: when the anchors carry USD beside another currency and USD is not yet proven, display a distinct reason and label, e.g. `reporting_currency_unverified`: "Reporting currency not yet verified: a non-USD fact sits beside USD figures". `non_usd_reporting` stays for anchors with no USD. Test both, mutation-checked.
   - Better still: read CECO's and PTN's printed statement currency (2 filings, the first of the X269(c) queue) before merge, so they are not hidden at all.
   - Reason: the hourly coverage export rewrites display state, so merging hides these 971 shown cells at once.

4. Ranking generator moved into orchestrator/universe.py; universe_5000.csv NOT regenerated: ACCEPTED.
   - Before any regeneration, a certified company leaving the CSV must not break the weekly recheck (top100_coverage.py:4793-4798). A certified company always stays in scope, or the recheck fails loudly with a named reason, never by crashing. That needs a test.
   - The 30 no-market-cap companies (644 shown cells) need a ruling first.

Approver run: test_non_usd_fail_closed, test_reporting_currency, test_universe_rank, test_usd_layer_metrics and test_detector_version_pin pass. test_fsn_ingest_scope's 4 CLI tests fail locally only because the spawned CLI connects without the local password; CI runs them green. Preparer: 14 mutations caught.

Verdict: merge after item 3's distinct reason (or CECO and PTN proven USD).
