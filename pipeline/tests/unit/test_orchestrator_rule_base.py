"""The orchestrator's plan step, run as the workflow runs it (bash, the real jq filter; gh and uv stubbed): which commit
the rule-change diff starts at. 2026-12-25: it was the last successful run of any kind, so a tickers run (which plans no
rule changes) moved it past other companies' changes."""

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
state = json.load(open(os.environ["FAKE_STATE"]))
a = sys.argv[1:]
opt = lambda k: a[a.index(k) + 1] if k in a else None
def jq(data):
    subprocess.run(["jq", "-r", opt("--jq")], input=json.dumps(data), text=True, check=True)
if a[0] == "api":
    skipped = "name=orchestrator-superseded" in a[1]
    jq({"artifacts": [{"workflow_run": {"id": i}} for i in state["superseded"]] if skipped else state["artifacts"]})
elif a[:2] == ["run", "download"]:
    os.makedirs(opt("-D"), exist_ok=True)
    open(opt("-D") + "/rules-base.txt", "w").write(state["files"][a[2]] + "\\n")
elif a[:2] == ["run", "list"]:
    ev = opt("--event")
    jq([r for r in state["runs"] if ev is None or r["event"] == ev][: int(opt("--limit"))])
"""
FAKE_UV = """#!/bin/sh
echo "$@" > "$UV_ARGS"
echo '{"pending_items": 0, "matrix": {"shard": [0]}, "resolver_batch": 0}'
"""


def _step() -> str:
    text = (ROOT / ".github/workflows/pipeline-orchestrator.yml").read_text()
    body = text.split("      - id: p\n        run: |\n", 1)[1]
    return textwrap.dedent(body.split("      - uses: actions/upload-artifact", 1)[0])


@pytest.fixture
def run(tmp_path):
    if not shutil.which("jq"):
        pytest.skip("jq is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()

    def g(*a):
        return subprocess.run(
            ["git", *a], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    (repo / "scripts/ci").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/ci/heavy_job_guard.sh", repo / "scripts/ci")
    shas = []
    for n in range(3):
        g("commit", "-q", "--allow-empty", "-m", str(n))
        shas.append(g("rev-parse", "HEAD"))
    for name, body in (("gh", FAKE_GH), ("uv", FAKE_UV)):
        p = tmp_path / "bin" / name
        p.parent.mkdir(exist_ok=True)
        p.write_text(body)
        p.chmod(0o755)

    def _run(*, artifacts=(), files=None, runs=(), superseded=(), **env):
        (tmp_path / "state.json").write_text(
            json.dumps(
                {
                    "artifacts": list(artifacts),
                    "files": files or {},
                    "runs": list(runs),
                    "superseded": list(superseded),
                }
            )
        )
        (repo / "rules-base.txt").unlink(missing_ok=True)
        out = tmp_path / "output"
        out.write_text("")
        subprocess.run(
            ["bash", "-c", _step()],
            cwd=repo,
            check=True,
            capture_output=True,
            env={
                **os.environ,
                "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
                "FAKE_STATE": str(tmp_path / "state.json"),
                "UV_ARGS": str(tmp_path / "uv_args"),
                "RUNNER_TEMP": str(tmp_path / f"tmp{len(list(tmp_path.iterdir()))}"),
                "GITHUB_OUTPUT": str(out),
                "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
                "REPO": "o/r",
                "GITHUB_REPOSITORY": "o/r",
                "RANKS": "1-5000",
                "SHARDS_IN": "1",
                "RESOLVER_BATCH": "1",
                "SWEEP": "false",
                "CANARY": "false",
                "DRY": "",
                "TICKERS": "",
                "LABEL": "manual",
                "BEFORE_SHA": "",
                **env,
            },
        )
        args = (tmp_path / "uv_args").read_text().split()
        base = args[args.index("--base") + 1] if "--base" in args else None
        mark = repo / "rules-base.txt"
        marked = mark.read_text().strip() if mark.is_file() else None
        assert ("full_plan=true" in out.read_text()) == (marked is not None)
        return base, marked

    _run.shas = shas
    return _run


def _run_row(sha, event, n):
    return {
        "databaseId": n,
        "headSha": sha,
        "event": event,
        "createdAt": f"2026-12-25T{n:02d}:00:00Z",
    }


def test_a_later_tickers_run_does_not_move_the_base(run):
    full, tickers, head = run.shas
    base, marked = run(
        artifacts=[
            {"expired": False, "created_at": "2026-12-25T07:00:00Z", "workflow_run": {"id": 7}}
        ],
        files={"7": full},
        runs=[_run_row(tickers, "workflow_dispatch", 9), _run_row(full, "push", 7)],
    )
    assert base == full and marked == head


def test_without_an_artifact_only_push_and_scheduled_runs_count(run):
    old, full, tickers = run.shas
    base, _ = run(
        runs=[
            _run_row(tickers, "workflow_dispatch", 9),
            _run_row(old, "push", 5),
            _run_row(full, "schedule", 7),
        ]
    )
    assert base == full


@pytest.mark.parametrize(
    "env", [{"TICKERS": "AAA"}, {"RANKS": "1-100"}, {"DRY": "--dry-run"}]
)
def test_a_partial_or_dry_run_leaves_no_base_behind(run, env):
    assert run(**env)[1] is None


def test_a_superseded_push_run_is_never_the_base(run):
    full, superseded, _ = run.shas
    base, _ = run(
        runs=[_run_row(superseded, "push", 9), _run_row(full, "push", 7)],
        superseded=[9],
    )
    assert base == full
