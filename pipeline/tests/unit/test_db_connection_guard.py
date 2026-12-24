"""Migration 0145 (idle timeouts on role postgres) and the DB watchdog's decision rule.

The DB test runs the migration file itself in an isolated Postgres clone (CI: postgres:16), the way the pending-replay
job does; the watchdog test runs scripts/ci/db_watchdog.py decide as a subprocess, the way the workflow invokes it."""

import json
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[3]
SQL = next(iter((ROOT / "pipeline" / "db").glob("*/0145_*.sql")))
WATCHDOG = ROOT / "scripts" / "ci" / "db_watchdog.py"


def _rolconfig(conn, role):
    row = conn.execute("select array_to_string(rolconfig, ',')::text from pg_roles where rolname = %s::text", (role,)).fetchone()
    v = row[0] or ""
    return (v.decode() if isinstance(v, bytes) else v,)


def test_migration_sets_both_timeouts_on_postgres_role_only(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as conn:
        created = conn.execute("select not exists (select 1 from pg_roles where rolname = 'postgres')").fetchone()[0]
        if created:
            conn.execute("create role postgres")
        try:
            conn.execute(SQL.read_text())
            conn.execute(SQL.read_text())  # idempotent
            cfg = _rolconfig(conn, "postgres")[0]
            assert "idle_in_transaction_session_timeout=10min" in cfg
            assert "idle_session_timeout=120min" in cfg
            owner = conn.execute("select coalesce(array_to_string(rolconfig, ','), '') from pg_roles where rolname = current_user").fetchone()[0]
            assert "idle_" not in (owner.decode() if isinstance(owner, bytes) else owner)
        finally:
            if created:
                conn.execute("drop role postgres")


def test_migration_applies_when_role_postgres_is_absent(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as conn:
        if conn.execute("select exists (select 1 from pg_roles where rolname = 'postgres')").fetchone()[0]:
            pytest.skip("role postgres exists on this cluster")
        conn.execute(SQL.read_text())


def _decide(tmp_path, prev, now, limit=70):
    p, n = tmp_path / "prev.json", tmp_path / "now.json"
    if prev is not None:
        p.write_text(json.dumps(prev))
    n.write_text(json.dumps(now))
    r = subprocess.run(
        [sys.executable, str(WATCHDOG), "decide", "--previous", str(p), "--current", str(n), "--limit", str(limit)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_watchdog_decision_rule(tmp_path):
    ok = lambda c: {"ok": True, "connections": c}  # noqa: E731
    down = {"ok": False, "error": "FATAL: (EAUTHQUERY) authentication query failed"}
    assert _decide(tmp_path, None, ok(95)) == "quiet"  # first high reading alone is not enough
    assert _decide(tmp_path, ok(20), ok(95)) == "quiet"
    assert _decide(tmp_path, ok(95), ok(20)) == "recovered"
    assert _decide(tmp_path, ok(71), ok(72)) == "alert"
    assert _decide(tmp_path, ok(70), ok(70)) == "quiet"  # > 70, not >= 70
    assert _decide(tmp_path, ok(5), down) == "alert"  # a failed connection alerts on the first occurrence
    assert _decide(tmp_path, None, down) == "alert"
    assert _decide(tmp_path, down, ok(5)) == "recovered"


def _health():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_workflow_health", ROOT / ".github" / "scripts" / "check_workflow_health.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_health_check_recognises_db_unreachable_log_lines():
    h = _health()
    log = "x\n2026-12-22T01:20:00.1Z psycopg.OperationalError: FATAL: (EAUTHQUERY) authentication query failed: connection to database not available\n"
    assert h.db_failure_line(log).startswith("psycopg.OperationalError: FATAL: (EAUTHQUERY)")
    assert "{:error, :timeout}" in h.db_failure_line("Failed to connect to database: {:error, :timeout}")
    assert h.db_failure_line("AssertionError: 3 != 4\nruff failed") is None


def test_health_check_escalates_first_db_failure(tmp_path, monkeypatch):
    h = _health()
    runs = [{"conclusion": "failure", "createdAt": "t", "event": "schedule", "databaseId": 7}] + [
        {"conclusion": "success", "createdAt": "t", "event": "schedule", "databaseId": i} for i in range(4)
    ]
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = json.dumps(runs) if cmd[:3] == ["gh", "run", "list"] else "FATAL: (EAUTHQUERY) authentication query failed\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(h.subprocess, "run", fake_run)
    sink = tmp_path / "db.txt"
    monkeypatch.setenv("DB_FAILURE_FILE", str(sink))
    assert h.main("x.yml") == 1  # one failure of five would otherwise pass
    assert "EAUTHQUERY" in sink.read_text()
    runs[0]["databaseId"] = 0  # no run id -> old rule -> 1 of 5 failing is not flagged
    assert h.main("x.yml") == 0
