-- 0144_cell_display_state_quarter_grain (rendered by cell_display_state.proposed_0144_sql(); depends on 0130)
-- Launch item: the app shows proven quarterly figures. analytics.cell_display_state gains grain 'Q' (one row per company,
-- template duration data point and fiscal quarter, written by top100_coverage.build_quarter_rows through the display
-- writer). Until this is applied the writer drops its Q rows (quarter_grain_allowed), so FY and I writes are unaffected.
-- After apply, the next display-state write of a company (top100_flow.sh, --write-display-state) fills its Q rows and
-- its analytics.shown_cell_store rows (0143, grain-generic).
-- ROLLBACK: delete from analytics.cell_display_state where grain = 'Q';
--           alter table analytics.cell_display_state drop constraint cell_display_state_grain_check,
--               add constraint cell_display_state_grain_check check (grain in ('FY', 'I'));
set lock_timeout = '10s';
alter table analytics.cell_display_state
    drop constraint if exists cell_display_state_grain_check,
    add constraint cell_display_state_grain_check check (grain in ('FY', 'I', 'Q'));
