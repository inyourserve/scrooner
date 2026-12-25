"""scripts/ci/replay_pending_migrations.py: `create index concurrently` cannot run in one transaction (audit row 22)."""

import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "replay_pending_migrations.py"


def _replay(tmp_path, files: dict[str, str]) -> dict[str, list[str]]:
    """Run the script as the workflow does, with a stub psql that records its arguments."""
    pending, migrations, bindir = tmp_path / "pending", tmp_path / "migrations", tmp_path / "bin"
    for d in (pending, migrations, bindir):
        d.mkdir()
    (migrations / "0001_base.sql").write_text("select 1;\n")
    for name, sql in files.items():
        (pending / name).write_text(sql)
    psql = bindir / "psql"
    psql.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{tmp_path}/calls"\n')
    psql.chmod(psql.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    r = subprocess.run([sys.executable, str(SCRIPT), str(pending), str(migrations)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    return {name: next(c.split() for c in calls if f"/{name}" in c) for name in files}


def test_concurrent_index_file_is_applied_outside_a_transaction(tmp_path):
    calls = _replay(tmp_path, {
        "0002_a.sql": "set statement_timeout = 0;\ncreate index concurrently if not exists i on core.t (a);\n",
        "0003_b.sql": "-- create index concurrently is only mentioned here\ncreate table core.u (a int);\n",
    })
    assert "--single-transaction" not in calls["0002_a.sql"]
    assert "--single-transaction" in calls["0003_b.sql"]
    assert "ON_ERROR_STOP=1" in calls["0002_a.sql"]


def test_the_committed_pending_files_with_concurrently_are_detected():
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        from replay_pending_migrations import needs_no_transaction
    finally:
        sys.path.pop(0)
    found = list((ROOT / "pipeline" / "db").glob("*/0147_institutional_ownership_latest_window_index.sql"))
    assert found and needs_no_transaction(found[0].read_text())
    assert not needs_no_transaction("comment on table a.b is 'drop index concurrently';")
    assert needs_no_transaction("drop index concurrently if exists core.i;")
    assert needs_no_transaction("create unique index concurrently i on core.t (a);")
