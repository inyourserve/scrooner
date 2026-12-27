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

## PR 34 head 3101eeba6 (approver, 2026-12-27): the change is MET, PASS

- reporting_currency_unverified is a distinct reason with its own label; non_usd_reporting stays for anchors with no USD.
- Better than asked: CECO's and PTN's filings were read (FILING-READ, 4 requests). Both print USD. The EUR facts are a tax-note threshold (CECO, 0001193125-26-085815) and a contract amount in Note 4 (PTN, 0001493152-26-044572), not face statement figures.
- The anchor test now counts only facts PRESENTED on a face statement (one predicate, reporting_currency.face_line_sql). That is the correct fix: deciding by element let a note figure decide a company's currency. CECO and PTN are negative fixtures.
- Newly hidden: 125 cells (MLGO, HOLO, SJ), all with the truthful unverified reason. CHNR, SIFY and RCON are unverified too. 11 mutations caught, CI green.

## PR 36 (head 3cc089437, stacked on 34): universe membership and retirement. Certificate step: CHANGES REQUESTED

Sticky membership is accepted: a missing market cap never drops a company, and the generator refuses to drop a non-retired member (tested). It is a function plus a dry-run CLI, runs nothing automatically, and a real run needs the founder's typed words.

The retirement certificate step must not reuse the regression path:
- A retirement is not a regression. Writing a regression file and stamping `recheck_regression` would make the CERT_WITHDRAWAL queue, registry_check's WITHDRAWN report and the incident history describe a company that left as a certified value that went wrong.
- Required: retirement withdraws with its own reason, `invalidated_reason = 'company_retired'` (the certificate record's reason column is free text, so no migration). It opens its own queue row (kind CERT_WITHDRAWAL, family `cert_withdrawal:company_retired`) citing the retirement ledger row, and writes no regression file. Reuse the withdraw SQL, not the regression wrapper. registry_check reports `company_retired` as WITHDRAWN, never a failure.
- The registry is NOT written by the retirement step. registry.csv holds approver verdicts (PASS/FAIL); RETIRED is not a verdict, and no automated step writes a registry row. A retired company stays out of the weekly re-check because cert_state shows its certificate fully withdrawn and the retirement ledger excludes it from the universe. The re-check reads the ledger, not a registry verdict. If the approver must close the record, the approver writes it.
- Tests:
  (a) retiring a certified company invalidates its cells with `company_retired`, opens the queue row, and writes no regression file and no registry row;
  (b) the weekly re-check skips it (ledger) and does not crash.
  The existing "recheck survives it" test covers (b) once it no longer relies on a RETIRED registry row.
- The loud-failure-not-crash case for a certified company ABSENT from the CSV: sticky membership makes absence possible only through retirement, so (b) is sufficient.

Before any real run: check the 70 "delisted" members against SEC (status unverified), and claim a migration number for core.company.retired_at / retired_reason in doc 53.

## Post-merge (a60ea2949): the hide class stays non_usd_reporting. Ruling: option (a) satisfies the condition (approver, 2026-12-27)

The finding: the distinct reason `reporting_currency_unverified` and its label are produced (evidence text, metric_value.is_null_reason through usd_guard). But cell_display_state.hide_class stays `non_usd_reporting`, because the table's CHECK limits hide_class to six values.

Why (a) satisfies the condition:
- The condition was about the DISPLAYED reason. A hidden row is not displayed and carries no badge.
- The user-facing reader that explains a missing value, screener/missing_reasons.reason_entry, maps `reporting_currency_unverified` to its own UNVERIFIED_LABEL (checked on main), not the non-USD label.
- After the face-only fix, the affected companies (MLGO, HOLO, SJ; CHNR, SIFY and RCON once in FSN) DO print non-USD figures on their face statements, so grouping them under the non_usd_reporting class is not false. The false-reason risk for US 10-K filers (CECO, PTN) is gone.

Conditions:
1. Any new reader that explains a hidden row (an export, a coverage label shown to users, the company page if it ever lists hidden rows) uses the evidence or null reason, not the hide_class name. Add that to the display contract test.
2. The class migration (adding `reporting_currency_unverified` to the CHECK) is a pre-launch follow-up, not a drain gate. It needs a number claimed in doc 53 and the founder's typed words to apply.

Noted: a dry rebuild of MLGO, HOLO and SJ hides 71 of their 125 shown cells. 42 stay shown (share counts, not money) and 12 turn OPEN for unrelated proof reasons. It lands with the drain.

## PR 36 head f3d16a4ac (approver, 2026-12-27): the certificate-step changes are MET, PASS for merge

The approver read the named hunks:
- recheck.invalidate_cells is the one withdrawal write; withdraw_certificates calls it with recheck_regression exactly as before (refactor only).
- recheck.certified_tickers skips a ticker retired on or after its latest verdict, through the ledger. A later verdict re-includes it.
- registry_check.RETIRED_REASON = 'company_retired', reported WITHDRAWN.
- retirement.retire invalidates with 'company_retired' and opens its own queue row (family cert_withdrawal:company_retired). It writes no regression file and no registry row (RETIRED is removed).
- Preparer: tests (a) and (b) present, 12 mutations caught. CI green.

Explicit ruling on "valid cells without a PASS row are now withdrawn, not refused": ACCEPTED, scoped to retirement only. In retire(), every valid cell of the retiring company is invalidated whatever the registry says. A company leaving the universe must keep no valid certificate cell, and refusing would leave orphan valid cells (registry_check NOT_PASS) behind a retired company. The general certification path is unchanged: withdraw_certificates still requires its standing regression row. If this ever spreads beyond retirement, it comes back for review.

Dhairya's decisions in this head are noted:
- the 5,000 cap is soft (warns above 5,500; never drops a non-retired member);
- the retired_at / retired_reason migration is deferred, named as the switch-on step;
- retirement is dry-run only, and a real run is refused unless SCROONER_RETIREMENT_APPLY=1, which no workflow sets. A real run also writes core.company.status, a production write needing the founder's typed words.

Required before any regenerated CSV lands: cohort.parse_ranks must accept more than 5,000 rows, because certification_count raises today and a regeneration gives 5,283. It needs a test.

## PR 38 (coverage summary split by reason), head df52c93bf: PASS once Ruff format is fixed (approver, 2026-12-27)

A report-only change. The hourly coverage summary groups launch counts by reason and adds the non-USD-reporter and unverified-currency columns. It fixes the merge header mismatch, and it carries the display contract test from condition 1 (preparer: mutations fail as expected). No display rows or certificate state change. Required checks pass; fix the advisory Ruff format job before merge, since it is cheap and keeps main formatted.

Ruling on the reviewer and export readers (condition 1): apps/admin review (templates review/cell.html and review/company/cells.html via warehouse.py) and live_export.py read hide_class, so an unverified-currency company reads as non-USD there.
- Reading the reason from the row's own reason field (evidence / null reason, `reporting_currency_unverified` → UNVERIFIED_LABEL) in those two places is ENOUGH. It does not block reviewers seeing those companies, and it does not wait for the CHECK migration.
- It must land BEFORE the drain writes the MLGO, HOLO and SJ rows, because live_export is a reason code other systems read.
- One test per reader: an unverified row shows the unverified label, and a no-USD row still shows non-USD. Each is mutation-checked.

## PR 44 (readers above 5,000 rows), head 7825226ab: PASS (approver, 2026-12-27). Meets the parse_ranks condition

- One bound, cohort.rank_bound (the highest rank in the rank source), feeds parse_ranks, certification_count, the reprove ranks, the population audit and the orchestrator sweep.
- test_parse_ranks_handles_a_list_above_5000_rows uses a built 5,283-row list. Approver run: passes. Preparer: 10 of 10 mutations caught. CI green. No writes on merge (ORCHESTRATOR_ON=false); no CSV regenerated.

Ruling on the deviation: the workflow passes `--ranks all`, but the stored scope name stays "1-5000" so the watermark and rank_change rows do not reset. ACCEPTED, as a stable key. Two conditions:
- a comment at the scope-name constant says it is a label, not a bound;
- no report or UI shows it as a range. Where a range is shown, it is the resolved 1-rank_bound.

Also accepted: `scrooner-fsn uncovered` skips the 14 rank rows excluded with "annual filings have no XBRL" (royalty trusts, EQS) and prints the count.

Required before a regenerated CSV lands: on the NEW list, check that resolve never fills a rank slot left by excluded tail rows with an excluded company from the screening snapshot. That is a pre-existing path. It needs a test on a list that ends in excluded rows.
