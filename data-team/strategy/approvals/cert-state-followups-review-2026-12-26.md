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
