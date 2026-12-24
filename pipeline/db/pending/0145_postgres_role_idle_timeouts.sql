-- 0145_postgres_role_idle_timeouts
-- Why: 2026-12-22 01:20Z to 2026-12-24 19:07Z every client got Supavisor "EAUTHQUERY ... connection to database not
-- available" because pg_stat_activity sat above max_connections (90) and the pooler's auth_query had no slot. Both
-- idle timeouts were 0 (never), so sessions left by cancelled or killed runners lived until a restart.
-- Scope: role postgres only (every CI job and pipeline script connects as it). Not authenticator or any supabase_* role.
-- idle_in_transaction_session_timeout 10min: no legitimate job holds a transaction idle that long (proof runner sets
--   2min, db_evidence 1min); a longer one is a leak and also blocks migrations (see proof/runner.py 2026-11-01 note).
-- idle_session_timeout 120min: the longest legitimate gap is a long-lived connection waiting on local compute or the
--   2/sec-limited SEC fetch between batches (minutes); CI jobs end at 360 min. 120min is far above any such gap and
--   far below "forever", so a leaked session is gone within 2 hours instead of never.
-- Applies to NEW sessions only. ROLLBACK: alter role postgres reset idle_in_transaction_session_timeout;
--   alter role postgres reset idle_session_timeout;
-- The role guard keeps clean CI databases (no role "postgres") applying this file.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'postgres') then
        execute $sql$alter role postgres set idle_in_transaction_session_timeout = '10min'$sql$;
        execute $sql$alter role postgres set idle_session_timeout = '120min'$sql$;
    end if;
end
$$;
