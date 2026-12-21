-- =====================================================================================================================
-- Reviewer Desk read-only warehouse role: review_desk_reader
--
-- NOT APPLIED. Applying this file creates a login role on the production (Supabase) database. That is a production
-- change: it needs the founder's own typed words in the approver's session. A peer session's relay is not approval.
-- It is not a schema migration (no table/column change), so it does not take a pipeline/db/migrations number.
--
-- Grants: USAGE on core, analytics, fsn; SELECT on exactly the 19 relations apps/admin/review/warehouse.py reads
-- (derived from the SQL in that file, every `from`/`join` target, cross-checked by grep over apps/admin/review/).
-- If warehouse.py starts reading a new table, add it here and in check_readonly_role.sql in the same change.
--
-- Apply (as the database owner, e.g. the Supabase `postgres` role, over a DIRECT or SESSION connection), never with
-- psql -a / -e (they would echo the password):
--   export READER_PW="$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-40)"   # URL-safe characters only
--   psql "$OWNER_DATABASE_URL" -v ON_ERROR_STOP=1 -v reader_password="$READER_PW" \
--        -f apps/admin/deploy/warehouse_readonly_role.sql
-- Put "$READER_PW" straight into the host's secret store inside WAREHOUSE_DATABASE_URL, then `unset READER_PW`.
-- The password lives only in the psql variable and the secret store, never in this file or the repo.
-- Caveat: `PASSWORD '...'` travels as SQL text and is logged if the server logs DDL statements. To avoid that, omit
-- -v reader_password and the script stops before creating anything; instead run it with -v reader_password=NONE and
-- then `\password review_desk_reader` in psql, which hashes the password (SCRAM) on the client.
-- Rotation: as owner run `\password review_desk_reader`, update WAREHOUSE_DATABASE_URL, rerun check_readonly_role.sql.
--
-- Supabase pooler note: through Supavisor the user name is `review_desk_reader.<project-ref>`; a direct connection
-- uses `review_desk_reader`.
-- =====================================================================================================================
\set ON_ERROR_STOP on
\if :{?reader_password}
\else
  \echo 'ERROR: pass -v reader_password=<secret> (or NONE, then \\password review_desk_reader). Nothing was changed.'
  select 1 / 0 as reader_password_missing;
\endif

begin;

create role review_desk_reader
    login
    noinherit
    nosuperuser nocreatedb nocreaterole noreplication nobypassrls
    connection limit 3;

\if :{?reader_password}
  select :'reader_password' <> 'NONE' as set_password_now \gset
  \if :set_password_now
    alter role review_desk_reader password :'reader_password';
  \endif
\endif

-- Defaults for every session of this role. default_transaction_read_only is a second fence, not the boundary
-- (a session can override it); the boundary is the SELECT-only grant list below.
alter role review_desk_reader set default_transaction_read_only = on;
alter role review_desk_reader set statement_timeout = '30s';
alter role review_desk_reader set idle_in_transaction_session_timeout = '60s';
alter role review_desk_reader set lock_timeout = '5s';

-- Start from nothing on the pipeline schemas (no-ops on a new role; keeps the file safe to re-read as the spec).
revoke all on all tables    in schema core, analytics, fsn, raw from review_desk_reader;
revoke all on all sequences in schema core, analytics, fsn, raw from review_desk_reader;
revoke all on all functions in schema core, analytics, fsn, raw from review_desk_reader;
revoke all on schema core, analytics, fsn, raw from review_desk_reader;
revoke all on all tables    in schema public from review_desk_reader;
revoke all on schema public from review_desk_reader;

grant usage on schema core, analytics, fsn to review_desk_reader;

grant select on table
    -- analytics: served state, proof, concepts, statement lines, certificates, company tag map
    analytics.cell_display_state,
    analytics.cell_proof,
    analytics.canonical_concept,
    analytics.statement_line,
    analytics.display_cell_certificate,
    analytics.company_tag_map,
    -- core: company search + SEC company-API values for a filing
    core.company,
    core.fact,
    core.concept,
    core.unit,
    core.period,
    core.filing,
    -- fsn: the filing's own statements
    fsn.filing,
    fsn.report,
    fsn.line,
    fsn.tag,
    fsn.value,
    fsn.dim,
    fsn.calc_arc
to review_desk_reader;

-- No ALTER DEFAULT PRIVILEGES: tables created later are NOT readable until granted here explicitly.

commit;

\echo 'review_desk_reader created. Now run apps/admin/deploy/check_readonly_role.sql AS that role.'
