# NIGHTLY_METRICS switch (work/ops/nightly-metrics-gate) approver read: PASS, 2026-12-27

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 120c59693. Purpose: the approver's decision to gate tonight's metric stages and the valuations snapshot, so no recast value is served before the single FSN gate.

The diff, read in full:
- pipeline-refresh.yml passes `vars.NIGHTLY_METRICS` to the reprocess and valuations steps.
- refresh_valuations.sh exits 0 with a log line and a step-summary line when the value is exactly "off".
- reprocess_recent_filers.sh skips each stage classed `metric_stage` with a "skipped, metrics gated" line, and runs the rest.
- Unset or any other value keeps the old behaviour. The job stays green. Market-price ingest is a separate step and is unaffected.

Note: the stage classifier treats every stage except `normalize:*`, `map:resolve-*` and `map:split-rebase` as a metric stage. So a stage like `map:concept-fallbacks` also skips when off, contrary to the preparer's list. That is harmless tonight: under HYBRID_NEW_PATH=on the old canonical writers already skip.

Caveat accepted: left off for more than 7 days, the derived_metrics freshness check turns the operational gate red. This switch is for one night; turn it back on (unset) once the FSN 5-cell sample has passed and the drain is scheduled.

Verdict: PASS, once the Python tests job is green (it was still running at review).
