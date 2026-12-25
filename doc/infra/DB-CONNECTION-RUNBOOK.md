# Runbook: database connections exhausted / unreachable

Written 2026-12-25 after the 2026-12-22 01:20Z to 2026-12-24 19:07Z outage (Supabase project yaqvssrpkieutdklmdjr).

## Symptoms

- Every client fails with `FATAL: (EAUTHQUERY) authentication query failed: connection to database not available` or
  `Failed to connect to database: {:error, :timeout}` (Supavisor, port 5432 or 6543).
- Postgres itself may look alive in its logs. `max_connections` is 90, 3 are superuser-reserved; the pooler's own
  auth query needs a free slot, so a full `pg_stat_activity` locks out everyone.
- Alarms: the GitHub issue "DB connection saturation / unreachable" (workflow `db-watchdog.yml`, every 15 min) and the
  health check issue "Scheduled workflow failing", which now quotes the connection error on the first occurrence.

## Check

Supabase dashboard SQL editor or any session that still connects (read only):

```sql
select application_name, state, count(*), max(now() - state_change) as oldest
from pg_stat_activity group by 1, 2 order by 3 desc;
```

Look for many `idle in transaction` or very old `idle` sessions of role `postgres`. Do not print `query` text into issues.

## Fix

1. Supabase dashboard, Database, Restart (what ended the 2026-12 outage). Cancels every running job's connection; tell the owners.
2. Less drastic, only with the owning session's OK (CLAUDE.md: killing another session's process needs confirmation):
   `select pg_terminate_backend(pid) from pg_stat_activity where usename = 'postgres' and state = 'idle in transaction' and now() - state_change > interval '10 minutes' and pid <> pg_backend_pid();`
3. The watchdog never terminates anything.

## Prevention

- Migration 0145 (`pipeline/db/pending/0145_postgres_role_idle_timeouts.sql`): role `postgres` gets
  `idle_in_transaction_session_timeout = 10min` and `idle_session_timeout = 120min`, so leaked sessions end themselves.
  Applying it needs the founder's typed words; until then the guard does not exist.
- `db-watchdog.yml` records the count and holders every 15 min; the daily drill preflight pauses above 80.
- Python clients should connect through `common.config.with_keepalives` (keepalives 60s) so a vanished runner is noticed.
