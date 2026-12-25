-- 0153: partial index behind the orchestrator's display_contract producer (orchestrator/producers.py DISPLAY_LAG_SQL).
-- The rows it covers (a SHOWN_VALUE cell without a badge) are a small set; without the index each company probe reads all
-- of the company's rows from a 944 MB table, and the single DISTINCT over 5,000 companies hit its statement timeout
-- (2026-12-25), so no badge re-prove was planned. CONCURRENTLY: run outside a transaction. NOT applied.
-- Rollback: drop index concurrently if exists analytics.idx_cell_display_state_badge_lag;
create index concurrently if not exists idx_cell_display_state_badge_lag
  on analytics.cell_display_state (company_id)
  where display = 'SHOWN_VALUE' and badge is null;
