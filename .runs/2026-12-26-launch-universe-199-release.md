# Release review: work/de/launch-universe-199 @ 5a49f8e354 -> main 431253939

Verdict PASS. Merge commit 431253939 (parent b40c0b130), no conflicts; pushed with the pre-push hook. No migrations, no DB writes in the branch (diff: universe_5000.csv, 4 orchestrator files, 2 test files). Runtime writes added (first_loads dead letter) run only in the plan job.

## Tests (own local Postgres 16, every migration, handoff hydrated)
- branch on a7a305a5c: pytest pipeline/tests = 5351 passed, 3 skipped, 2 deselected, 0 failed (27 min). top100_coverage_ranks cases passed.
- merge with 6af70ae5f (planner stale() change): test_orchestrator*.py + resolver-rules test = 156 passed. e49c4973d/b40c0b130 (test_blocked_writes, csv) landed after; covered by CI only.
- apps/backend: 96 passed, 2 skipped (DB tests not configured). ruff format/check, mypy (418 files), check_migrations: clean.
- Mutations: planner stage-1 delete removed -> caught; awaiting filter never re-admits -> caught; match on cik instead of company_id -> NOT caught (author claimed caught). Cause: the lake fixture's default row (1,'111','a-1') is already an annual for AAA. Fix: make that row irrelevant in the test (e.g. update it to form '10-Q' before the assert).

## Denominator (live DB, read-only, ranks 1-5000)
5,000 rows; 81 excluded (68 new + 13 earlier; one more row is 'excluded:keep', planned); 0 non-excluded rows without ticker; 4,919 planned; 122 awaiting_first_annual; launch 4,797 (EXCLUDES the 122).
launch_members()/excluded_by_reason() have no production caller: the plan JSON only prints the awaiting count.

## OTC verdicts
AAGH (CIK 1098009), AVNI (1113313), MCOM (1788841): data.sec.gov submissions shows tickers [] and exchanges []. No exchange listing: confirmed. The OTC quote and symbol: not confirmed (10-Q/10-K cover fetch on www.sec.gov returned 403 to the generic User-Agent).

## Reason wording (SEC tickers for the other new exclusions: 2026-12-26-launch-universe-199-sec-tickers.txt)
- no_listed_ticker includes filers with listed securities: ProShares Trust II, US Commodity Index Funds Trust, iShares GSCI, Teucrium, Amplify, VS Trust (commodity pools), Ellington Credit (EARN common on NYSE, now a closed-end fund); others list only preferred/notes. None was planned before this merge (no ticker in the rank source).
- delisted_no_ticker: several trade OTC; Anebulo and SWK have Form 25 + 15 on file although SEC still shows a Nasdaq symbol.

## Overlap with planner stale() work
96d1bd7b2 changed ProofRuleUsage; this branch changed _plan_one. No shared hunks; order did not matter for planner.py. test_orchestrator.py conflicts when merging the two branch tips directly (both append), but auto-merged onto main.

## CI
Run 51863539984 on 431253939: success; "Python tests and correctness lint" success. Advisory job fails at "Audit frontend dependencies" only (non-blocking; same job fails on the preceding main runs). Run 51858925952 on 6af70ae5f had failed on test_blocked_writes, fixed by e49c4973d before this merge. The author's base-branch top100 rank failures do not reproduce (all passed locally and in CI).
Temporary worktrees removed; no workflow dispatched.
