# TTM four-consecutive-quarter window, PR 33 approver review: PASS for merge with the flag OFF, 2026-12-27

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 35808fbb7, CI green, nothing written, no flag changed. Rule: doc 02 b638ff2c1 (Dhairya, 2026-12-27).

What it does, behind `ttm.consecutive_window@1` (OFF):
- Every TTM input (expanded_metrics, price_metrics, ttm.py margins and returns) goes through ttm_guards.contiguous_ttm_window. The window is four consecutive quarters ending at the latest filed quarter, and it holds if one is missing or held.
- The YTD route is kept only when every input is one vintage, printed, authoritative and not held.
- A held buyback or dividend window holds total shareholder yield instead of counting 0.
- A quarter stored under two near-identical start dates counts once if the values match, and holds if they differ.

The approver checked the flag-off claim specifically:
- main's own test files (15: ttm, ttm_guards, ttm_ytd_fallback, expanded_metrics, price_metrics, usd_layer_metrics, shown_source and others) were run against PR 33's code with the flag off: 147 passed, 1 failed.
- The one failure is test_shown_source_loaders' fake quarter row. The PR adds `start_date` to the loader's query row (the tuple grows by one field), so it is an interface change of the fake, not a value change. The PR updates that fixture.
- No value or reason assertion of main's tests changed. That supports "with the flag off no value or reason changes".
- PR's own suite plus those files: 245 passed. Preparer: 26 mutants killed.

Counts with the flag on (DATA-INFERRED, pre-backfill): 18,593 cells → held (top 1,000: 5,850); 336 values change; of 75 YTD-route cells, 44 hold. About 97% of the holds trace to the newest filed quarter missing from canonical_fact (tag-map eras end at the last 10-K), so the counts are re-measured after that fix and backfill.

Conditions before the flag is turned ON:
1. Re-measure after the tag-map fix and quarter backfill.
2. A full calculator run with the flag on (dry, no write), compared with off.
3. Filing-check the seeded 10 changed cells (3 from the 0/blank stratum) plus a 0/blank stratum of 10 from the post-backfill holds. More than 1 wrong stops it.
4. Turning the flag on changes served values, so it needs the founder's typed words, carried by Dhairya as a metric-stage step.

Verdict: PASS for merge with the flag OFF.
