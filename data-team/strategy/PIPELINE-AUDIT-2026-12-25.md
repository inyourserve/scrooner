# Pipeline audit, 2026-12-25: findings register

Read-only audit of the six-stage pipeline (PIPELINE.md) at origin/main 60d8e1680 to 8e71aaff0, against the live database and GitHub Actions. Seven lanes (orchestrator, ingest, resolve/prove, certify, serve, workflows/migrations, scale/shortcuts). Each row was read or measured by the lane named; rows marked S are suspected, not reproduced. Owners per PIPELINE.md section 8. Close a row with a fix plus a test that fails without it, then delete the row.

The pattern: the stages exist, but changes do not flow through to every company and failures do not stop anything.

## Fixed on main 2026-12-25

| What | Commit |
|---|---|
| CI Python tests red on every main run since 2026-12-06 (6 tests): green at run 51753381045 | 127ce0aec |
| Any non-database exception in a producer killed the full plan (no full plan 2026-12-21 to 12-25) | 44635b4cd |
| Queue sync and reprove steps reported green while their program crashed (pipe with no pipefail) | 44635b4cd |
| Tickers and reprove plans consumed all-company rule events as `unscoped` (9 of 9 proof-rule bumps lost) | e7d50dba1 |

## Open, ranked by effect on running 5,000 companies unattended

| # | Stage | Finding | Evidence | Fix (existing module) | Gate |
|---|---|---|---|---|---|
| 1 | 3 | Rule releases do not reach most companies: 4,402 of 4,797 resolver files at rules .97, rules at .104 | `git grep` of resolver files; `orchestrator/versions.py` ignores `resolver_version` | producer queues files below the current rules version into the resolver-data-refresh drain | code |
| 2 | 1 | Skipped SEC index days never recovered: 8 of the last 17 business days never indexed (WMT Q3 10-Q absent) | `jobs/incremental.py:63-102` takes one date per run | process every published date after the last indexed one; freshness gate fails on a missing business day | code |
| 3 | 1 | Nightly refresh red 17 nights: `fsn_store/new_path.py:41` 15 s timeout fails six stages; metric stages still run | runs 50353013341, 51648607181 | index-served or once-per-run read; stop metric stages after an upstream failure | code (+index migration) |
| 4 | 1 | A normalizer outage over 4 days loses filings: 215 of 223 filings indexed 2026-11-10 never reached `core.filing` | `reprocess_recent_filers.sh:151` | select raw-index accessions absent from core, no date window | code |
| 5 | 1 | Stage 1 records done when nothing was built: 1,484 of 3,891 rows `built=0` | `stages.py:226-274` checks only the exit code | compare the item's accessions with `fsn.filing`; a miss is transient or an exception row | code |
| 6 | 5 | The 39 cells read as wrong in the 2026-12-21 audit are still served PROVEN; no re-draw since. Pooled 39/2,400, 95% upper 2.12% vs the 1.5% bar | join of the audit keys to `shown_cell_store` | `population_audit.py --recheck`; re-resolve; fresh-seed draw | code, then production write |
| 7 | 5 | Quarter cells (about half of shown cells in the top 100) are outside the certificate and the draw checker | `draw_check.py:631` `qtrs in (0, 4)`; 0132 CHECK | carry grain through the audit and checker | code + migration |
| 8 | 6 | Calculators key on base concept names; rebuilt companies hold `*_resolved`: P/E, P/S, P/B null for almost all companies | `price_metrics.py:72-80`; snapshot v84 | one name resolution in `shown_source.py` | code, then recompute |
| 9 | 6 | Page API serves raw `canonical_fact`: OPEN and hidden cells show | `apps/backend/company_page.py:126-402` | read `analytics.shown_cell` | code |
| 10 | 6 | Stage 6 is an unconditional skip; a changed cell never recomputes metrics (86 of 96 top-100: facts newer than metrics) | `orchestrator/stages.py:416-422` | stage 6 runs the metric stages for the company | code |
| 11 | 6 | Unproven reads with the flag on: market-cap shares, five side writers, quick ratio (missing inventory as zero), EV without debt or cash | `price_metrics.py:303-338`; `expanded_metrics.py:456,891` | route through `shown_source.fact_relation()`; withhold with a reason | code |
| 12 | 3 | One failed calc check quarantines the whole filing: 1,466 filings, 593 companies, about 34,800 valued rows | `structural_loader.quarantined()` | scope to the failing check's statement | code (S on the fix) |
| 13 | 3-4 | `era_unmapped` (106k) and `no_docmap` (15k) are catch-all labels over at least eight causes | 1,043-cell sample | reason code from the resolver row in `era_gap_blanks` | code |
| 14 | 3 | Loader and writer versions are untracked: a loader fix re-runs no company | `versions.current()` | add a loader version and the push paths | code |
| 15 | M5 | Queue sync cannot finish: `LIVE_DISAGREE_SQL` scans all 6M `cell_proof` rows (20 companies took 10 s) | `exception_queue.py:320` | per-company batches or start from DISAGREE rows | code |
| 16 | M4 | Dead and deferred items are never re-planned; `db_transient` missing from the retry list; lease has no owner check | `planner.py:385-456`; `worker.py:138,361-508` | sweep re-queues transient dead letters; `locked_by` in finish | code |
| 17 | M4 | Programs' `PGOPTIONS` timeouts are ignored by the pooler (effective 2 min): dead-letter storms | `show statement_timeout` probe | issue `set statement_timeout` in-session | code |
| 18 | M4 | Throughput: 17-20 Python processes per company, plan and proof run twice; a full pass is about 11 nightly runs | `scripts/top100_flow.sh` | one process per company in `orchestrator/stages.py` | code |
| 19 | CI | No merge gate and no production writer checks CI; one orchestrator run checks out `main` in 8 jobs separately | branch protection 404; `pipeline-orchestrator.yml` | `heavy_job_guard.sh require-green`, one sha per run | code |
| 20 | CI | `changed_areas.py` skips the Python job on main when the diff base is a cancelled push (the 12-21 "green" run skipped Python) | runs 43818626812, 50738283862 | python=true on main | code |
| 21 | CI | CI database is 19 migrations behind production: 0130-0148 applied and sha-matched but in `pending/`; 0129 blocks contiguity | `ci.yml:93-95`; `ops.migration_ledger` | apply 0129, move 0129-0148 to `migrations/` | founder's typed words |
| 22 | CI | Pending replay red: 0147 `create index concurrently` inside `--single-transaction` | run 51746194023 | replay such files without the flag | code |
| 23 | CI | The health alarm is always on and ignores `cancelled`; refresh red 17 nights, sanity red since 11-01, certified re-check red 4 weeks with nothing consuming it | `check_workflow_health.py:49,63`; issue #19 | judge ci.yml, count plan-crash cancels, regressions as a queue source | code |
| 24 | 5 | A failed weekly re-check changes nothing: BMY, GILD, LRCX, MA, MRK regressed three weeks while the registry says PASS | `recheck.py:172`; nothing reads `regressions/` | per-ticker rollback; CERT_WITHDRAWAL queue rows | code |
| 25 | 5 | Audit headline excludes NEEDS_READ from n (1.03% became 2.21% after reads); bound overflows at n = 14,002; pooled SLO pools PASS rows only | `population_audit.py`; `clopper_pearson_upper` | conservative bound until reads load; log-space bound | code |
| 26 | 5 | Approver is not preparer by convention only: `--approver` defaults to the approver's name | `certify_display.py:111` | required argument; autoload refuses author = preparer | code |
| 27 | 4 | `text_stated`, `stated_zero` and prose-regex hides are proven from the claim's own fields, not the filing (677 + 77 + 192 rows) | `prove.py:1272-1346` | proof locates the quote in stored filing text | code (S on feasibility) |
| 28 | all | Git is the hand-off store: resolver CSVs 1,035 MB in 4,797 files; 436 of 805 commits in 30 days are bot commits | `git ls-tree` | resolver output and open-shown to DB/Storage (`common/repo_archive.py` pattern) | migration |
| 29 | DB | `analytics.cell_blank_reason` grows about 10 GB per full pass (10 GB now, 129 of 200 GB used) | `common/cell_store.py:317,329` | delete a company's older runs in the write transaction | code + one-time delete |
| 30 | 1 | SEC 2 req/s is a hand split across runners (S on magnitude) | `common/sec_rate.py` is per machine | one SEC-fetching job per run | code |
| 31 | all | Per-company literals: `normalizer/facts.py:58` drops TSM and ENB; `sector_bucket.py:139-149` forces 9 CIKs | grep | rule rows | code |
| 32 | 5 | Stage 5 judge is hand-dispatched (`display-certify-auto` last ran 2026-11-29: a GITHUB_TOKEN push triggers nothing) | workflow `on:` blocks | publish job dispatches the judge | code |

## Doc drift
PIPELINE.md section 8's queue query names columns `owner` and `status` (the table has `owner_lane`, `closed_at`). SYSTEMS.md still says `FSN_NIGHTLY_STAGE` is off (it is `write`) and that the nightly cohort is `cohort_v1_1` (it is `universe_5000.csv`). Doc 53 marks 0131, 0132, 0135, 0136, 0145, 0147, 0148 as not applied; all are applied. PIPELINE.md's "all five canonical_fact reads are switched" is not true (row 11).

## Needs a review
GOOG `DepreciationAndImpairmentOnDispositionOfPropertyAndEquipment` FY2015-2022: resolver .103 serves the combined line as depreciation_and_amortization with a combined badge. Recorded in `map_conflicts_reviewed.csv` after the RTX and COST precedents to restore CI; the approver should confirm.
