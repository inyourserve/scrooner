-- 0157 (was 0153, then 0156, until 2026-12-26): covering index behind the orchestrator's stale_proof producer (orchestrator/producers.py STALE_PROOF_SQL).
-- Written 2026-12-25. NOT applied: needs the founder's typed approval.
--
-- Why: the query is already index-driven (idx_cell_proof_company), but each company's ~1,400-2,100 proof rows sit on
-- scattered heap pages of a 6.9 GB table, so ~2 s of a 2.5-3.4 s cold statement is random reads (EXPLAIN ANALYZE,
-- BUFFERS, one company, loaded database). With every referenced column in the index it is an index-only scan.
-- cell_proof had 94% of pages all-visible; a table vacuum keeps the heap fetches low.
-- Cost: one more index on a 6M-row table, roughly 1 GB (estimate from column widths). HOT updates were already rare
-- (88 of 18,881), so the extra write cost is one index entry per insert or update.
--
-- CREATE INDEX CONCURRENTLY cannot run inside a transaction: run detached with psql -f (never --single-transaction), then
-- insert the ledger row. An interrupted build leaves an invalid index: drop it and rerun. Check pg_stat_activity first.
-- Rollback: drop index concurrently if exists analytics.idx_cell_proof_company_stale;

set statement_timeout = 0;

create index concurrently if not exists idx_cell_proof_company_stale
  on analytics.cell_proof (company_id)
  include (id, data_point_name, period_grain, period_start, period_end, basis, rule_id, shown_value, detector_version,
           verdict, reason_code, proved_at);
