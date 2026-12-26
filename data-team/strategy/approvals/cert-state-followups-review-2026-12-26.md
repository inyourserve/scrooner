# Cert-state follow-ups approver review: PASS with one condition, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 12895059c (work/cert/cert-state-followups). No migration, no DB write.

1. One rule of "certified": PASS. The headline, the coverage-summary verifier_certified, the daily-drill pick and the canary all read certification/cert_state.py. The drill's CLI test still runs the script the way the workflow invokes it (test_cert_state_consumers::test_the_daily_drill_pick_skips_only_certified_companies, plus the workflow string assert). After merge, run top100-coverage-hourly once.

2. Cell-scoped restore, with a fall back to the whole company when a regressed cell still regresses: the fallback is ACCEPTED. The guard exists to keep a certified value from changing. A cell whose value comes from rows outside its own must be held by restoring those rows; holding it "open" would itself change a certified cell. No certificate is ever restored.
   - Condition, required before the first company is re-certified (no company holds a valid certificate today, so the guard holds nothing yet):
     (a) After the company-wide restore, the guard runs a THIRD time. If the cell still regresses, the company is GUARD_ERROR (fail closed), never HELD_CERTIFIED.
     (b) The fallback carries its own flow status, HELD_CERTIFIED_COMPANY, so it can be counted and seen.
     (c) A test covers each: cell restore enough; fallback enough; fallback not enough means GUARD_ERROR. Each is mutation-checked.

3. Reinstate (recert) request, per the approver's conditions a-e: PASS. Merging arms it under CERT_WITHDRAWAL_APPLY = true for the next weekly re-check. That is intended: it only opens requests, never restores, and a FAIL-latest company gets none.

Evidence: CI green (the advisory job fails only on the npm audit); preparer mutation check of 10 planted mutants and 13 failing tests, which also caught a missing pipefail, now fixed. The approver read the flow, guard and drill diffs.

Verdict: PASS for merge. Condition 2(a-c) lands before the first re-certified company is guarded.

## Follow-ups 2: d2ef307e0 (approver, 2026-12-26): condition 2(a-c) MET, PASS

Branch work/cert/cert-state-followups-2, CI run 51966874110 green. No migration, DB write or dispatch.
- (a) A third guard run after the company-wide restore. If the cell still regresses, the result is GUARD_ERROR (fail closed).
- (b) A distinct flow status, HELD_CERTIFIED_COMPANY.
- (c) Tests for all three paths. Preparer: 10 of 10 mutants killed (5 census, 5 flow).
- Also in this commit: hide_class and listed-census tests; a union re-census, where any whole-company withdrawal censuses every current cell; and a restore that puts back only rows this run changed and nobody changed since (a read-only rows-image snapshot).
- Approver run on local PG16 (bootstrap plus every migration), test_certified_guard.py: 22 passed. The two Postgres-only mutants the preparer had not run were both caught: ignore after_dir (2 failed) and drop `k.ours` (2 failed).
- Known limits, accepted:
  - another writer's row written inside the run's own write window cannot be told apart;
  - if the snapshot fails, the restore falls back to replacing the company's rows, and logs it.
  - The fallback must show in the flow line (as HELD_CERTIFIED_COMPANY, or a note on it), not only in the log.

## Flow-line ask: f35008985 (approver, 2026-12-26): PASS

work/cert/cert-state-flowline on d2ef307e0, CI 51969779935 green. When the rows-image snapshot failed and the company restore ran, the flow line now carries `restore=whole_company_fallback company=<cik>` (FALLBACK, printed beside HELD). The approver read the diff. The preparer reports 3 of 3 mutants in test_flow_never_blank.py caught.

Note, not blocking: without the snapshot the cell-scoped restore also overwrites newer rows for its own cells, and only the company restore is flagged. That is acceptable, because the "rows-image failed" message is printed once per run.
