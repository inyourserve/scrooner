"""scripts/ci/recalc.py, the recalc admission of heavy_job_guard.sh and the pipeline-recalc.yml write gate."""

import importlib.util
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from scrooner_pipeline.common import sec_rate

ROOT = Path(__file__).resolve().parents[3]
GUARD = ROOT / "scripts" / "ci" / "heavy_job_guard.sh"
WORKFLOW = (ROOT / ".github" / "workflows" / "pipeline-recalc.yml").read_text()
spec = importlib.util.spec_from_file_location(
    "recalc", ROOT / "scripts" / "ci" / "recalc.py"
)
recalc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recalc)

DRY = dict(
    GITHUB_EVENT_NAME="workflow_dispatch",
    GITHUB_REF="refs/heads/main",
    GITHUB_RUN_ATTEMPT="1",
    IN_TASK="proof",
    IN_MODE="dry-run",
    IN_CONFIRM_WRITE="",
    IN_SHARDS="4",
    IN_TIMEOUT_MINUTES="120",
    IN_STATEMENT_TIMEOUT="10min",
    IN_CODE_REF="main",
    IN_EXTRACT_RUN_ID="",
)
WRITE = DRY | dict(IN_MODE="write", IN_CONFIRM_WRITE="yes")


def test_a_dry_run_and_a_confirmed_write_are_accepted():
    recalc.validate(DRY)
    recalc.validate(WRITE)


@pytest.mark.parametrize(
    "env",
    [
        WRITE | dict(IN_CONFIRM_WRITE=""),
        WRITE | dict(IN_CONFIRM_WRITE="true"),
        {k: v for k, v in WRITE.items() if k != "IN_CONFIRM_WRITE"},
        WRITE | dict(GITHUB_RUN_ATTEMPT="2"),
        WRITE | dict(GITHUB_REF="refs/heads/work/x"),
        WRITE | dict(IN_CODE_REF="work/x"),
        WRITE | dict(IN_TASK="drain-plan"),
        WRITE | dict(IN_TASK="resolve"),
        DRY | dict(IN_CONFIRM_WRITE="yes"),
        DRY | dict(IN_SHARDS="5"),
        DRY | dict(IN_STATEMENT_TIMEOUT="0s"),
        DRY | dict(IN_STATEMENT_TIMEOUT="2h"),
        DRY | dict(IN_TIMEOUT_MINUTES="301"),
    ],
)
def test_validation_fails_closed(env):
    with pytest.raises(ValueError):
        recalc.validate(env)


def test_the_write_confirmation_has_no_default_and_is_never_stored():
    block = re.search(
        r"(?ms)^      confirm_write:\n(.*?)^      statement_timeout:", WORKFLOW
    )[1]
    assert "default" not in block
    assert "IN_CONFIRM_WRITE: ${{ inputs.confirm_write }}" in WORKFLOW
    assert not re.search(r"(vars|secrets)\.[A-Za-z_]*CONFIRM", WORKFLOW)
    # re-checked in the job that writes: "re-run failed jobs" skips the first job
    assert "recalc.py validate" in WORKFLOW.split("\n  work:\n", 1)[1]
    drain = WORKFLOW.split("name: Drain plan", 1)[1].split("name: Resolver", 1)[0]
    assert "tagmap-plan" in drain and not re.search(r"(?m)^[^#]*\s--apply", drain)


def test_cohort_parsing_and_shards(tmp_path):
    (tmp_path / "c.csv").write_text(
        "rank,cik,ticker\n1,789019,MSFT\n2,0000354950,HD\n3,789019,MSFT\n"
    )
    assert recalc.parse_ciks(cohort_file="c.csv", root=tmp_path) == [
        "0000789019",
        "0000354950",
    ]
    for bad in (
        {"ciks": "MSFT"},
        {"ciks": ""},
        {"ciks": "1", "cohort_file": "c.csv"},
        {"cohort_file": "../x"},
    ):
        with pytest.raises(ValueError):
            recalc.parse_ciks(root=tmp_path, **bad)
    shards = recalc.matrix([str(i) for i in range(9)], 4)["shard"]
    assert len(shards) == 4 and sorted(
        ",".join(s["ciks"] for s in shards).split(",")
    ) == [str(i) for i in range(9)]
    assert len(recalc.matrix(["1", "2"], 4)["shard"]) == 2


def test_proof_diff_lists_only_differences():
    cell = dict(
        cik="1",
        data_point_name="revenue",
        period_grain="FY",
        period_start="2024-01-01",
        period_end="2024-12-31",
    )
    same = cell | dict(verdict="PROVEN", reason_code=None, shown_value="100.00")
    assert recalc.proof_diff([same], [same | dict(shown_value=100)]) == []
    [row] = recalc.proof_diff(
        [same], [same | dict(verdict="DISAGREE", reason_code="x")]
    )
    assert (row["status"], row["stored_verdict"], row["run_verdict"]) == (
        "changed",
        "PROVEN",
        "DISAGREE",
    )
    assert recalc.proof_diff([], [same])[0]["status"] == "not_stored"
    assert recalc.proof_diff([same], [])[0]["status"] == "not_computed"


def test_the_job_cap_lowers_the_rate_and_keeps_the_shared_gate(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("SCROONER_SEC_LIMITER", raising=False)
    monkeypatch.delenv("SCROONER_SEC_RUNNER_RPS", raising=False)
    monkeypatch.setenv("SCROONER_SEC_JOB_MAX_RPS", "0.5")
    lim = sec_rate.limiter(lock_path=tmp_path / "l")
    assert isinstance(lim, sec_rate.SharedSecLimiter) and lim._min_interval == 2.0
    assert 'SCROONER_SEC_JOB_MAX_RPS: "0.5"' in WORKFLOW


STUB = r"""#!/usr/bin/env bash
wf=""; st=""
while [ $# -gt 0 ]; do case "$1" in --workflow) wf=$2; shift;; --status) st=$2; shift;; esac; shift; done
[ -f "$STATE/$wf.$st" ] && cat "$STATE/$wf.$st"
[ -f "$STATE/fail" ] && exit 1
exit 0
"""


def admit(tmp_path, slots, runs=None, me=500):
    state, bindir = tmp_path / "state", tmp_path / "bin"
    state.mkdir(parents=True)
    bindir.mkdir()
    for name, text in (runs or {}).items():
        (state / name).write_text(text + "\n" if text else "")
    gh = bindir / "gh"
    gh.write_text(STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        STATE=str(state),
        GITHUB_REPOSITORY="o/r",
        GITHUB_RUN_ID=str(me),
        HEAVY_GUARD_POLL_SECONDS="0",
    )
    r = subprocess.run(
        ["bash", str(GUARD), "recalc-admit", str(slots), "0"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    return r.returncode == 0


RECALC = "pipeline-recalc.yml.in_progress"


@pytest.mark.parametrize(
    "slots, runs, admitted",
    [
        (4, {}, True),
        (
            1,
            {"pipeline-refresh.yml.in_progress": "1 in_progress u"},
            False,
        ),  # the nightly
        (
            1,
            {"pipeline-orchestrator-reprove.yml.in_progress": "1 in_progress u"},
            False,
        ),
        (1, {"pipeline-fsn-write.yml.in_progress": "1 in_progress u"}, False),
        (1, {"pipeline-refresh.yml.queued": "1 queued u"}, True),
        (2, {RECALC: "100 recalc proof dry-run slots=2"}, True),
        (3, {RECALC: "100 recalc proof dry-run slots=2"}, False),
        (1, {RECALC: "100 recalc proof write slots=4"}, False),
        (1, {RECALC: "100 unreadable title"}, False),
        (
            4,
            {RECALC: "900 recalc proof dry-run slots=4"},
            True,
        ),  # a later run never blocks
        (1, {"fail": ""}, False),
    ],
)
def test_recalc_admission(tmp_path, slots, runs, admitted):
    assert admit(tmp_path, slots, runs) is admitted


def test_no_workflow_waits_for_idle_on_a_recalc():
    """recalc-admit waits for other workflows to be idle; one of them waiting the same way for recalc is a mutual wait
    (seen 2026-12-26 with a run under a path the orchestrator waits on). The nightly and the orchestrator use the gate."""
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        for line in path.read_text().splitlines():
            if "heavy_job_guard.sh wait-for-idle" in line:
                assert "pipeline-recalc.yml" not in line.split(), path.name
