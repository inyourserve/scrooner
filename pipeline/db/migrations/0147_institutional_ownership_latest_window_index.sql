-- 0147: index for the latest-13F-window lookup in mapper/expanded_metrics.py::_institutional_ownership_shares.
-- Draft 2026-12-25 (Data Engineer, M3 readiness). Written, NOT applied.
--
-- Why: the lookup `select source_zip ... where company_id = %s group by source_zip order by max(filing_date) desc
-- nulls last limit 1` needs filing_date, which none of the (company_id, ...) indexes carry, so it read every heap row of
-- a large company and hit the 120 s statement timeout (company_id 607, shown-path dry run 2026-12-24). The query is
-- now `order by filing_date desc nulls last limit 1`, which this index serves as one index-only probe.
-- core.institutional_ownership is 2,032 MB.
--
-- Apply note: CREATE INDEX CONCURRENTLY cannot run inside a transaction, so this file does NOT go through the
-- single-transaction ledger path. Run detached, outside any transaction (see pipeline/CLAUDE.md, Database):
--   psql -f this-file  (the SET below is the first statement; never `psql -c`, never --single-transaction)
-- then insert the ledger row separately. An interrupted build leaves an invalid index; then
--   drop index concurrently if exists core.idx_institutional_ownership_company_filing_date;
-- and rerun. Check pg_stat_activity < 50 first; run `get_advisors` afterwards.
-- Rollback: drop index concurrently if exists core.idx_institutional_ownership_company_filing_date;

set statement_timeout = 0;

create index concurrently if not exists idx_institutional_ownership_company_filing_date
  on core.institutional_ownership (company_id, filing_date desc nulls last) include (source_zip);
