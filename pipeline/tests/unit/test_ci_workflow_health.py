""".github/scripts/check_workflow_health.py against a stub `gh` (audit row 23: cancelled runs and ci.yml on main)."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github" / "scripts" / "check_workflow_health.py"


def run(sha, conclusion, event="schedule"):
    return {"headSha": sha, "conclusion": conclusion, "event": event, "createdAt": "t", "databaseId": 1}


def health(tmp_path, workflow, runs) -> int:
    """Invoked as the health workflow invokes it; `gh run view` (the DB-outage probe) returns an empty log."""
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "runs.json").write_text(json.dumps(runs))
    gh = bindir / "gh"
    gh.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{tmp_path}/calls"\n[ "$2" = list ] && cat "{tmp_path}/runs.json"\nexit 0\n')
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
    env.pop("DB_FAILURE_FILE", None)
    return subprocess.run([sys.executable, str(SCRIPT), workflow], env=env, capture_output=True, text=True).returncode


def test_a_cancelled_run_with_no_later_success_is_unhealthy(tmp_path):
    assert health(tmp_path, "w.yml", [run("b", "cancelled")]) == 1


def test_a_cancelled_run_followed_by_a_success_is_neutral(tmp_path):
    assert health(tmp_path, "w.yml", [run("b", "success"), run("a", "cancelled"), run("a", "cancelled")]) == 0


def test_a_push_replaced_by_a_newer_push_is_neutral(tmp_path):
    runs = [run("c", "", "push"), run("b", "cancelled", "push"), run("a", "success", "push")]
    assert health(tmp_path, "ci.yml", runs) == 0


def test_a_cancelled_newest_ci_push_is_unhealthy(tmp_path):
    assert health(tmp_path, "ci.yml", [run("b", "cancelled", "push"), run("a", "success", "push")]) == 1


def test_a_red_ci_on_main_is_flagged(tmp_path):
    assert health(tmp_path, "ci.yml", [run("b", "failure", "push"), run("a", "success", "push")]) == 1
    assert "--branch main" in (tmp_path / "calls").read_text()


def test_one_failed_scheduled_run_after_successes_is_still_tolerated(tmp_path):
    assert health(tmp_path, "w.yml", [run("b", "failure"), run("a", "success"), run("a", "success")]) == 0


def test_the_health_workflow_judges_ci():
    text = (ROOT / ".github" / "workflows" / "workflow-health-check.yml").read_text()
    assert "check_workflow_health.py ci.yml || failed_any=1" in text
