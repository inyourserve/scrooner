-- 0151_review_desk_feedback_loop (founder "yes build it", 2026-12-25): the Reviewer Desk feedback loop.
-- CFA reviewers (apps/admin/review) publish accepted changes into review.change (append-only); the pipeline's
-- review intake (scrooner_pipeline.review.review_intake) checks each one against the filing through the normal path
-- and appends a status to review.change_status so the reviewer sees what happened. A reviewer's word never becomes a
-- value: the gate is the filing / rule backtest / resolve + prove.
-- Schema, role and grants only; nothing in analytics or core is touched.
-- Roles: review_desk_writer (NOLOGIN placeholder, connection limit 3; the founder attaches a login or a pooler user
--   later): INSERT on review.change, USAGE on its sequence, SELECT on review.change, review.change_status,
--   review.change_current; nothing else. The pipeline (the owner role) reads review.change and inserts change_status.
-- Both tables are append-only: a BEFORE UPDATE/DELETE row trigger and a BEFORE TRUNCATE statement trigger reject.
-- ROLLBACK: drop schema review cascade; drop role if exists review_desk_writer;
set lock_timeout = '10s';

create schema if not exists review;

create table if not exists review.change (
    id                  bigserial primary key,
    desk_item_id        text not null unique,
    kind                text not null check (kind in ('value_wrong', 'mapping_change', 'new_field', 'withdraw')),
    company_id          bigint not null,
    cik                 text,
    ticker              text,
    data_point          text,
    grain               text,
    period_end          date,
    accession           text,
    fsn_report          integer,
    fsn_line            integer,
    tag                 text,
    proposed_data_point text,
    proposed_value      numeric,
    proposed_unit       text,
    served_value        numeric,
    served_proof_id     bigint,
    reason              text,
    note                text,
    reviewer            text not null,
    supersedes          bigint references review.change (id),
    submitted_at        timestamptz not null default now()
);

create table if not exists review.change_status (
    id           bigserial primary key,
    change_id    bigint not null references review.change (id),
    status       text not null check (status in ('received', 'checking', 'confirmed_wrong', 'rule_proposed', 'live',
                                                 'proof_failed', 'needs_human', 'superseded', 'withdrawn')),
    detail       text not null,
    filing_value numeric,
    new_value    numeric,
    rule_id      text,
    proof_id     bigint,
    cell_state   text,
    produced_by  text not null,
    versions     jsonb not null default '{}'::jsonb,
    created_at   timestamptz not null default now()
);

create index if not exists idx_review_change_company on review.change (company_id);
create index if not exists idx_review_change_status_change on review.change_status (change_id, id desc);

create or replace view review.change_current as
select distinct on (change_id) *
from review.change_status
order by change_id, id desc;

create or replace function review.reject_mutation() returns trigger
language plpgsql
set search_path = pg_catalog
as $fn$
begin
    raise exception 'review.% is append-only: % is not allowed', tg_table_name, tg_op using errcode = '55000';
end
$fn$;

drop trigger if exists change_append_only on review.change;
create trigger change_append_only before update or delete on review.change
    for each row execute function review.reject_mutation();
drop trigger if exists change_no_truncate on review.change;
create trigger change_no_truncate before truncate on review.change
    for each statement execute function review.reject_mutation();
drop trigger if exists change_status_append_only on review.change_status;
create trigger change_status_append_only before update or delete on review.change_status
    for each row execute function review.reject_mutation();
drop trigger if exists change_status_no_truncate on review.change_status;
create trigger change_status_no_truncate before truncate on review.change_status
    for each statement execute function review.reject_mutation();

comment on schema review is 'Reviewer Desk feedback loop (0151): review.change is written by the desk, review.change_status by the pipeline; both append-only.';

-- the role guard keeps databases that already hold the role, and managed ones, applying this file unchanged
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'review_desk_writer') then
        create role review_desk_writer nologin connection limit 3;
    end if;
    revoke all on schema review from public;
    revoke all on all tables in schema review from public;
    revoke all on all sequences in schema review from public;
    if exists (select 1 from pg_roles where rolname = 'anon') then
        revoke all on schema review from anon;
        revoke all on all tables in schema review from anon;
        revoke all on all sequences in schema review from anon;
    end if;
    if exists (select 1 from pg_roles where rolname = 'authenticated') then
        revoke all on schema review from authenticated;
        revoke all on all tables in schema review from authenticated;
        revoke all on all sequences in schema review from authenticated;
    end if;
    grant usage on schema review to review_desk_writer;
    grant insert, select on review.change to review_desk_writer;
    grant usage on sequence review.change_id_seq to review_desk_writer;
    grant select on review.change_status to review_desk_writer;
    grant select on review.change_current to review_desk_writer;
end
$$;
