"""scripts/ci/changed_areas.py decides which CI suites run (audit 2026-12-25 row 20)."""

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ci" / "changed_areas.py"


def _git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def _run(tmp_path, event, ref, last_green="base"):
    """A repo whose last push changed only the app; the run is invoked as ci.yml invokes it."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "apps" / "app").mkdir(parents=True)
    (tmp_path / "apps" / "app" / "x.ts").write_text("1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "app only")
    pushed = _git(tmp_path, "rev-parse", "HEAD")
    if event == "push" and ref == "refs/heads/main":
        # the app push's own run was cancelled by this one, which changes no app file
        (tmp_path / "a.py").write_text("2\n")
        _git(tmp_path, "commit", "-qam", "python only")
    env = dict(os.environ, EVENT=event, GITHUB_REF=ref, PR_BASE=base,
               BEFORE=pushed if ref == "refs/heads/main" else base,
               LAST_GREEN={"base": base, "pushed": pushed}.get(last_green, last_green))
    out = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, env=env, check=True, capture_output=True,
                         text=True).stdout
    return dict(line.split("=") for line in out.split())


def test_a_push_to_main_always_runs_python(tmp_path):
    assert _run(tmp_path, "push", "refs/heads/main") == {"python": "true", "app": "true"}


def test_a_push_to_main_skips_the_app_only_when_the_last_green_run_had_it(tmp_path):
    assert _run(tmp_path, "push", "refs/heads/main", "pushed") == {"python": "true", "app": "false"}


def test_a_push_to_main_without_a_readable_green_run_tests_everything(tmp_path):
    assert _run(tmp_path, "push", "refs/heads/main", "") == {"python": "true", "app": "true"}


def test_a_branch_push_may_still_skip_python(tmp_path):
    assert _run(tmp_path, "push", "refs/heads/work/x")["python"] == "false"


def test_a_pull_request_may_still_skip_python(tmp_path):
    assert _run(tmp_path, "pull_request", "refs/pull/1/merge")["python"] == "false"
