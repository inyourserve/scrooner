# Top-100 coverage report (work queue)

> **What the hourly export refreshes on main:** only `top100-coverage-summary.csv` (per-company rows, each with its own `as_of`; merged atomically by `scripts/ci/top100_coverage_merge.py --summary-only`).
>
> **Headline DISAGREE = `disagree_grid` in the summary** (display grid: FY plus FY-end instant, 2015 onward, display not HIDDEN_ROW / HIDDEN_YEAR / OUT; see the `top100_coverage.py` docstring and `data-team/PIPELINE.md` section 4). The `DISAGREE` column there is the wider class count and is not a headline.

The one source of the per-cell state is the live table `analytics.cell_display_state` (with the latest `analytics.cell_proof`
verdict). The committed per-cell `top100-coverage.csv` was deleted on 2026-12-25 (last rebuilt into git 2026-11-16).

- Committed: `top100-coverage-summary.csv` (one row per company: cells, count per class, `pct_proven_plus_reason`, `note`,
  `as_of`).
- Readers of cell rows: `pipeline/src/scrooner_pipeline/certification/live_export.py` (`live_rows`, same column names) feeds
  `pattern_detectors.py`, `error_injection.py` and `redcells.py`; `certification/exception_queue.py` reads the two tables
  (only the companies whose display state changed since its last run; `load --apply --sync-closed --full` reads all).
  `locator_source` and `docmap_status` are not stored and are empty there.
- Per-cell file: `PYTHONPATH=pipeline/src python3 pipeline/scripts/top100_coverage.py <out_dir>` (read-only) writes one to a
  scratch or artifact directory (git-ignored in `data-team/strategy/`); logic in
  `pipeline/src/scrooner_pipeline/mapper/top100_coverage.py`, test `pipeline/tests/test_top100_coverage.py`.

## 1. Where the values and proofs come from (live DB, read-only)
- Companies: ranks 1-100 of `doc/data-moat/team/top1000/shards.csv` by default; `--ranks N-M`, `--company-ids` (any rank) or `--company-ids-csv` widen it (Stage 4 Prove, M6). A company with no docmap (AKTX, TBLA, SPCX, RPAY in the top 100; every rank 101+) takes the registry template (`metrics/registry/data_points.csv`, sector applied) and its unexplained cells are BLANK `no_docmap` (OPEN); the summary note says `TEMPLATE_FROM_REGISTRY`.
- Cells (template): the company's latest FILING-CHECKED docmap `data-team/companies/reads/<TICKER>-docmap-*.csv`, every data point whose status is not `OUT`. `analytics.company_data_point_template` (0120) has 0 rows live and `SECTOR-TEMPLATES-2026-11-01.md` is an unsigned proposal, so neither defines cells yet.
- Fiscal years: `core.period` rows with `fiscal_period='FY'`, FY2015 to the latest FY ending on or before the as-of date (flow data points: the duration of at least 300 days; balance-sheet and share data points: the FY-end instant, `INSTANT_DPS` in the module).
- Served value: `analytics.canonical_fact` joined to `core.period` and `analytics.canonical_concept`; for a data point `x` the resolved concept `x_resolved` is tried first (revenue: `revenue_sanity_resolved`), then `x`.
- Proof: `analytics.cell_proof`, `basis='latest'`, `period_grain` FY (flows) or I (instants), latest `proved_at` per (company, concept, period).
- Reasons: `analytics.cell_blank_reason` (latest `created_at` per cell, grain FY or I) and `analytics.company_tag_map` decisions `not_presented` / `not_in_template` whose era covers the FY end.
- Not used: `analytics.company_data_point_template`, `metric_value` (the docmap data points are all concepts).

## 2. Class rules (first match wins; see `classify`)
1. proof PROVEN and the served value equals the proof's shown value: PROVEN. PROVEN with a different or missing served value: UNCHECKED `proof_is_for_another_value` / BLANK `proof_proven_but_no_served_value`.
2. proof DISAGREE: DISAGREE. proof UNCHECKED: UNCHECKED.
3. served value with no proof row: UNCHECKED `no_proof_row`.
4. no served value, proof NOT_PRESENTED, or a `cell_blank_reason` state in (not_presented, not_in_template, evidenced_zero, undefined_by_math, history_horizon), or a defect code starting `held_`/`hold_` (assumption: held counts as an evidenced reason), or a tag-map not_presented/not_in_template: REASON.
5. otherwise BLANK; `reason_code` is the stored defect code, or `docmap_<status>_not_loaded` when the docmap read decided the cell (not_presented, combined, component sum, ...) but nothing is loaded yet, else `no_value_no_reason`.

## 3. Cell counts per company
In `top100-coverage-summary.csv`.

## 4. Evidence fields per cell (columns of the generated per-cell file)
`accession` and `r_page` always come from ONE filing (`locator_source` says how): a proven cell uses `cell_proof.shown_accession` and that filing's fsn report for the cell's line or tag (`proof_line` / `proof_tag` / `proof_stmt`; a note-only fact with no stored report keeps the accession and a blank page, `note_fact_report_not_stored`); a REASON cell uses the covering company_tag_map row's `evidence_adsh` and `evidence_report` (`evidence_report` / `evidence_stmt`); a cell with neither uses the year's own 10-K (`own_year`). `reason_code`/`reason` are empty on PROVEN cells; a combined reason quotes the printed label of its evidence. Class DERIVED: a served `company_tag_map:derived_not_printed` value whose inputs (`evidence` column, `dp=value@accession`) are all PROVEN against the same filing; otherwise UNCHECKED `derived_inputs_unproven`; DERIVED counts in `pct_proven_plus_reason`. `tag` = `cell_proof.shown_tag`; `value_source` = `cell_proof.position_source` (slot_record / fsn_pre_calc / face_total), else `canonical_fact` when only a served value exists; `proof_verdict` and `verdict` = latest `cell_proof.verdict` (same value); `reason_code` / `reason` = proof or blank-reason code and text (or tag-map reason); `docmap_status` = the docmap decision for the data point. Evidence columns are empty where no proof row exists.
