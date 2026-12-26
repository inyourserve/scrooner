"""scripts/ci/heavy_job_guard.sh require-green against a stub `gh`, and every production writer calls it
(audit 2026-12-25 row 19: no writer checked CI; one orchestrator run checked out main in 8 jobs)."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
GUARD = ROOT / "scripts" / "ci" / "heavy_job_guard.sh"
WORKFLOWS = ROOT / ".github" / "workflows"

STUB = r"""#!/usr/bin/env bash
id=$3
case "$1 $2" in
  "api repos/o/r/compare/main..."*) cat "$STATE/compare";;
  "api repos/o/r/commits?"*) cat "$STATE/history";;
  "run list") cat "$STATE/runs";;
  "run view")
    # apply the script's own --jq filter to the job JSON, as gh does
    while [ $# -gt 1 ] && [ "$1" != --jq ]; do shift; done
    [ -f "$STATE/job.$id" ] && jq -r "$2" "$STATE/job.$id";;
  *) echo "unexpected: $*" >&2; exit 1;;
esac
"""


def green(tmp_path, history, runs=(), jobs=None, compare="behind"):
    """runs: (sha, id, run conclusion), newest first; jobs: id -> Python job conclusion, or (conclusion, step
    conclusions); absent = API error."""
    state, bindir = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    bindir.mkdir()
    if compare is not None:
        (state / "compare").write_text(compare + "\n")
    (state / "history").write_text("\n".join(history) + "\n")
    (state / "runs").write_text("".join(f"{s} {i} {c}\n" for s, i, c in runs))
    for i, c in (jobs or {}).items():
        conclusion, steps = c if isinstance(c, tuple) else (c, [])
        job = {"name": "Python tests and correctness lint", "conclusion": conclusion, "steps": [{"conclusion": s} for s in steps]}
        (state / f"job.{i}").write_text(json.dumps({"jobs": [job] if conclusion else []}))
    gh = bindir / "gh"
    gh.write_text(STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STATE=str(state), GITHUB_REPOSITORY="o/r")
    return subprocess.run(["bash", str(GUARD), "require-green", history[0]], capture_output=True, text=True, env=env, timeout=60)


def test_green_on_the_sha_itself(tmp_path):
    assert green(tmp_path, ["c"], [("c", 3, "success")], {3: "success"}).returncode == 0


def test_a_commit_without_a_run_takes_the_nearest_ancestor(tmp_path):
    r = green(tmp_path, ["c", "b", "a"], [("a", 1, "success")], {1: "success"})
    assert r.returncode == 0 and "on a (run 1)" in r.stdout, r.stdout


def test_the_nearest_red_result_wins_over_an_older_green_one(tmp_path):
    r = green(tmp_path, ["c", "b", "a"], [("b", 2, "failure"), ("a", 1, "success")], {2: "failure", 1: "success"})
    assert r.returncode == 1 and "'failure'" in r.stdout, r.stdout


@pytest.mark.parametrize("nothing", ["cancelled", "skipped", ""])
def test_a_python_job_without_a_result_is_passed_over(tmp_path, nothing):
    r = green(tmp_path, ["b", "a"], [("b", 2, "cancelled"), ("a", 1, "success")], {2: nothing, 1: "success"})
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize(
    "kwargs",
    [
        {"history": ["b"], "runs": [("z", 9, "success")], "jobs": {9: "success"}},  # no result for any ancestor
        {"history": ["b"], "runs": [("b", 2, "success")], "jobs": {}},  # API error reading the run
        {"history": ["b"], "runs": [("b", 2, "success")], "jobs": {2: "success"}, "compare": "ahead"},  # not on main
        {"history": ["b"], "runs": [("b", 2, "success")], "jobs": {2: "success"}, "compare": None},  # API error
        {"history": ["b", "a"], "runs": [("b", 2, "startup_failure"), ("a", 1, "success")], "jobs": {2: "", 1: "success"}},
    ],
)
def test_fails_closed(tmp_path, kwargs):
    r = green(tmp_path, **kwargs)
    assert r.returncode == 1 and "no production write" in r.stdout, r.stdout + r.stderr


def test_a_python_job_cut_short_after_it_started_is_not_green(tmp_path):
    """The job timeout reports `cancelled` (run 51767031354, 2026-12-25): an older green result must not cover it."""
    r = green(tmp_path, ["b", "a"], [("b", 2, "cancelled"), ("a", 1, "success")],
              {2: ("cancelled", ["success", "success", "cancelled"]), 1: "success"})
    assert r.returncode == 1 and "cut_short" in r.stdout, r.stdout + r.stderr


def test_the_guard_names_the_python_job_of_ci():
    name = re.search(r'CI_PYTHON_JOB="([^"]+)"', GUARD.read_text()).group(1)
    assert f"  python:\n    name: {name}\n" in (WORKFLOWS / "ci.yml").read_text()


def _jobs(text):
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


WRITERS = {
    "cells-load-stage.yml": ["apply"],
    "certificate-autoload.yml": ["autoload"],
    "exception-queue-sync.yml": ["sync"],
    "onboard-company-filings.yml": ["wait-for-fsn-write"],
    "onboard-company-identity.yml": ["wait-for-fsn-write"],
    "pipeline-cells-proof.yml": ["pilot", "cohort"],
    "pipeline-certify.yml": ["wait-for-fsn-write"],
    "pipeline-fsn-extract-predecessors.yml": ["extract"],
    "pipeline-fsn-load-bulk.yml": ["load"],
    "pipeline-fsn-load-filings.yml": ["load"],
    "pipeline-fsn-write.yml": ["seed", "write", "proof_blank"],
    "pipeline-orchestrator-reprove.yml": ["plan", "work"],
    "pipeline-orchestrator.yml": ["wait-for-fsn-write"],
    "pipeline-recalc.yml": ["wait-for-fsn-write", "work"],
    "pipeline-recompute.yml": ["wait-for-fsn-write"],
    "pipeline-refresh.yml": ["wait-for-fsn-write"],
    "pipeline-sanity.yml": ["wait-for-fsn-write"],
    "pipeline-tag-library.yml": ["wait-for-fsn-write"],
    "pipeline-tag-library-rebuild.yml": ["rebuild"],
    "top100-coverage-hourly.yml": ["export"],
    "top100-flow.yml": ["flow"],
}


@pytest.mark.parametrize(("workflow", "jobs"), sorted(WRITERS.items()))
def test_every_production_writer_requires_green(workflow, jobs):
    text = (WORKFLOWS / workflow).read_text()
    for job in jobs:
        body = _jobs(text)[job]
        assert "heavy_job_guard.sh require-green" in body, job
    assert re.search(r"(?m)^  actions: (read|write)$", text.split("\njobs:\n", 1)[0]), "gh run list needs actions: read"


def test_the_orchestrator_runs_one_sha_in_every_job():
    jobs = _jobs((WORKFLOWS / "pipeline-orchestrator.yml").read_text())
    first = jobs.pop("wait-for-fsn-write")
    assert "require-green \"${{ steps.sha.outputs.sha }}\"" in first
    checkouts = 0
    for name, body in jobs.items():
        n = body.count("actions/checkout@")
        if n:
            checkouts += n
            assert body.count("ref: ${{ needs.wait-for-fsn-write.outputs.sha }}") == n, name
            needs = re.search(r"(?m)^    needs: (.*)$", body).group(1)
            assert "wait-for-fsn-write" in needs, name
    assert checkouts == 8
