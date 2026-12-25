-- 0155: ops.work_item gets the statuses 'refused' and 'superseded'. Claimed in doc 53.
-- NOT applied: needs the founder's typed words (doc 53, "Applying a migration").
-- Why: 'dead' held both failures and rows where nothing failed. 2026-12-25, 263 dead rows: 62 were companies the rank
-- source excludes or cannot name (cohort_excluded, cohort_no_ticker) and 8 were items folded into another queued item.
-- What changes: the status check admits the two values, and existing rows of those three error classes move from 'dead'
-- to them (about 70 rows on 2026-12-25). No dead-letter or exception-queue row changes.
-- The code writes 'dead' until this is applied (orchestrator.store.closed_status), so either order is safe.
-- ROLLBACK: update ops.work_item set status = 'dead' where status in ('refused', 'superseded'); then drop and re-add
--   work_item_status_check without the two values.
alter table ops.work_item drop constraint work_item_status_check;
alter table ops.work_item add constraint work_item_status_check check (status in
    ('pending', 'running', 'retry_wait', 'done', 'dead', 'blocked_on_ingest', 'blocked_on_resolver', 'refused', 'superseded'));
update ops.work_item set status = 'refused' where status = 'dead' and error_class in ('cohort_excluded', 'cohort_no_ticker');
update ops.work_item set status = 'superseded' where status = 'dead' and error_class = 'superseded';
