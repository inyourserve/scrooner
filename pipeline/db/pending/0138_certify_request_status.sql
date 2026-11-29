-- 0138: ops.certify_request status (Stage 5 Certify support, 2026-11-29).
-- Why: 0136 files a REQUEST per (ticker, coverage_sha256, judge_version) but gives the approver no way to ask "which
-- requests are still open?". status follows the approver's recorded verdict (data-team/strategy/approvals/registry.csv),
-- never a worker's opinion: scrooner_pipeline.orchestrator.certify_status.sync sets it. A newer coverage sha for the same
-- ticker supersedes an old request that never got a verdict.
-- verdict_commit = git commit that put the registry row on main (short sha); verdict_at = the registry row's date.
-- ROLLBACK: alter table ops.certify_request drop constraint certify_request_status_shape, drop column status,
--   drop column verdict_commit, drop column verdict_at;
alter table ops.certify_request
    add column if not exists status text not null default 'open',
    add column if not exists verdict_commit text,
    add column if not exists verdict_at timestamptz;

alter table ops.certify_request
    add constraint certify_request_status_shape check (
        status in ('open', 'verdict_pass', 'verdict_fail', 'superseded')
        and (status in ('verdict_pass', 'verdict_fail') or (verdict_commit is null and verdict_at is null))
        and (status not in ('verdict_pass', 'verdict_fail') or verdict_at is not null)
        and (verdict_commit is null or btrim(verdict_commit) <> ''));

create index if not exists certify_request_status_idx on ops.certify_request (status, ticker);
