-- =====================================================================================================================
-- Verify the Reviewer Desk warehouse role. Read-only: every write attempt below is inside a transaction that is
-- rolled back, and each one is expected to FAIL. Run it CONNECTED AS THE ROLE ITSELF (the same URL the desk uses):
--   psql "$WAREHOUSE_DATABASE_URL" -v ON_ERROR_STOP=1 -f apps/admin/deploy/check_readonly_role.sql
-- Every line prints PASS or FAIL; the script exits non-zero on the first FAIL.
-- Nothing is created, not even a temp table (the role's transactions are read-only).
-- =====================================================================================================================
\set ON_ERROR_STOP on
\pset footer off

do $$
declare
  -- The allow-list (keep identical to warehouse_readonly_role.sql).
  allow text[] := array[
    'analytics.cell_display_state', 'analytics.cell_proof', 'analytics.canonical_concept',
    'analytics.statement_line', 'analytics.display_cell_certificate', 'analytics.company_tag_map',
    'core.company', 'core.fact', 'core.concept', 'core.unit', 'core.period', 'core.filing',
    'fsn.filing', 'fsn.report', 'fsn.line', 'fsn.tag', 'fsn.value', 'fsn.dim', 'fsn.calc_arc'];
  rel text;
  r record;
  bad int := 0;
  missing int := 0;
begin
  -- 1. Role attributes and per-role settings.
  select rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolconnlimit
    into r from pg_roles where rolname = current_user;
  if r.rolsuper or r.rolinherit or r.rolcreaterole or r.rolcreatedb or r.rolreplication or r.rolbypassrls then
    raise exception 'FAIL role attributes: super=% inherit=% createrole=% createdb=% replication=% bypassrls=%',
      r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls;
  end if;
  if r.rolconnlimit <> 3 then raise exception 'FAIL connection limit is %, expected 3', r.rolconnlimit; end if;
  raise notice 'PASS role % : NOINHERIT, no superuser/createrole/createdb/replication/bypassrls, connection limit 3', current_user;

  if current_setting('default_transaction_read_only') <> 'on' then
    raise exception 'FAIL default_transaction_read_only = %', current_setting('default_transaction_read_only');
  end if;
  if current_setting('statement_timeout') not in ('30s', '30000ms', '30000') then
    raise exception 'FAIL statement_timeout = %', current_setting('statement_timeout');
  end if;
  raise notice 'PASS session defaults: default_transaction_read_only=on, statement_timeout=%', current_setting('statement_timeout');

  -- 2. SELECT on every allow-listed relation.
  foreach rel in array allow loop
    if to_regclass(rel) is null then
      raise warning 'FAIL % does not exist (or schema USAGE missing)', rel; missing := missing + 1;
    elsif not has_table_privilege(rel, 'SELECT') then
      raise warning 'FAIL no SELECT on %', rel; missing := missing + 1;
    end if;
  end loop;
  if missing > 0 then raise exception 'FAIL % allow-listed relation(s) not readable', missing; end if;
  raise notice 'PASS SELECT on all % allow-listed relations', cardinality(allow);

  -- 3. Nothing else readable, and nothing writable anywhere, outside system catalogs.
  for r in
    select n.nspname || '.' || c.relname as rel, c.relkind,
           has_table_privilege(c.oid, 'SELECT') as can_select,
           has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') as can_write
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('r', 'p', 'v', 'm', 'f')
      and n.nspname not in ('pg_catalog', 'information_schema', 'pg_toast')
      and n.nspname not like 'pg_temp%' and n.nspname not like 'pg_toast_temp%'
      and has_schema_privilege(n.oid, 'USAGE')
  loop
    if r.can_write then
      raise warning 'FAIL write privilege on %', r.rel; bad := bad + 1;
    elsif r.can_select and not (r.rel = any(allow)) then
      -- Usually a grant to PUBLIC by some other schema owner; it must be reviewed, not ignored.
      raise warning 'FAIL extra SELECT on % (relkind %) - not in the allow-list', r.rel, r.relkind; bad := bad + 1;
    end if;
  end loop;
  for r in select nspname from pg_namespace
           where has_schema_privilege(oid, 'CREATE') and nspname not like 'pg_temp%' and nspname not like 'pg_toast_temp%' loop
    raise warning 'FAIL CREATE privilege on schema %', r.nspname; bad := bad + 1;
  end loop;
  if bad > 0 then raise exception 'FAIL % extra privilege(s); see warnings above', bad; end if;
  raise notice 'PASS no other readable relation, no write privilege, no CREATE on any schema';
end $$;

-- 4. Writes fail. a) With the role's default (read-only transaction).
begin;
do $$
begin
  insert into analytics.cell_display_state default values;
  raise exception 'FAIL insert succeeded under the default transaction';
exception
  when read_only_sql_transaction then raise notice 'PASS insert refused: read-only transaction (default)';
end $$;
rollback;

-- b) Even after the session switches its transaction to READ WRITE, the grants refuse every write.
begin;
set transaction read write;
do $$
declare t text;
begin
  foreach t in array array['analytics.cell_display_state', 'core.fact', 'fsn.value'] loop
    begin
      execute format('insert into %s default values', t);
      raise exception 'FAIL insert into % succeeded in a READ WRITE transaction', t;
    exception when insufficient_privilege then
      raise notice 'PASS insert into % refused: permission denied', t;
    end;
  end loop;
  begin
    execute 'create table public._desk_probe (x int)';
    raise exception 'FAIL create table in public succeeded';
  exception when insufficient_privilege then
    raise notice 'PASS create table in public refused: permission denied';
  end;
end $$;
rollback;

\echo 'ALL CHECKS PASSED'
