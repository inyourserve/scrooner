"""scripts/ci/recalc.py, the recalc admission of heavy_job_guard.sh and the pipeline-recalc.yml write gate."""

import importlib.util
import os
import re
import stat
import subprocess
import textwrap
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
        DRY | dict(GITHUB_RUN_ATTEMPT="2"),
        DRY | dict(IN_SHARDS="5"),
        DRY | dict(IN_STATEMENT_TIMEOUT="0s"),
        DRY | dict(IN_STATEMENT_TIMEOUT="2h"),
        DRY | dict(IN_TIMEOUT_MINUTES="301"),
    ],
)
def test_validation_fails_closed(env):
    with pytest.raises(ValueError):
        recalc.validate(env)


LISTED = recalc.parse_ciks(
    cohort_file=recalc.USD_GUARD_ALLOWLIST.name,
    root=recalc.USD_GUARD_ALLOWLIST.parent,
)
GUARD_DRY = DRY | dict(IN_TASK="usd-guard", IN_CIKS=",".join(LISTED))
GUARD_WRITE = GUARD_DRY | dict(IN_MODE="write", IN_CONFIRM_WRITE="yes")


def test_usd_guard_takes_only_the_listed_companies():
    assert len(LISTED) == 16
    recalc.validate(GUARD_DRY)
    recalc.validate(GUARD_WRITE)
    for bad in (
        {"IN_CIKS": "0000789019"},
        {"IN_CIKS": LISTED[0] + ",0000789019"},
        {"IN_CIKS": ""},
        {"IN_COHORT_FILE": "c.csv"},
    ):
        for env in (GUARD_DRY, GUARD_WRITE):
            with pytest.raises(ValueError):
                recalc.validate(env | bad)


@pytest.mark.parametrize(
    "env",
    [
        GUARD_WRITE | dict(IN_CONFIRM_WRITE=""),
        GUARD_WRITE | dict(GITHUB_RUN_ATTEMPT="2"),
        GUARD_WRITE | dict(IN_CODE_REF="work/x"),
        GUARD_DRY,
    ],
)
def test_the_usd_guard_command_refuses_an_unconfirmed_write(monkeypatch, env):
    """Before any connection: reaching the database fails the test."""

    def reached(*args, **kwargs):
        raise AssertionError("connected")

    monkeypatch.setattr("scrooner_pipeline.db.connection.connect", reached)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unreachable.invalid/x")
    monkeypatch.delenv("IN_COHORT_FILE", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError):
        recalc.main(["usd-guard", "--ciks", env["IN_CIKS"], "--out", ".", "--write"])


def guard_step(tmp_path, env):
    """The workflow's own USD guard script with a stub `uv`: (exit code, the uv command lines it ran)."""
    block = re.search(
        r"(?ms)^      - name: USD guard\n.*?^        run: \|\n(.*?)(?=^      - )", WORK
    )[1]
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    (tmp_path / "out").mkdir()
    (tmp_path / ".ci-run").symlink_to(ROOT)
    (bindir / "uv").write_text('#!/usr/bin/env bash\necho "$*" >> calls\n')
    (bindir / "uv").chmod(0o755)
    full = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        CIKS=LISTED[0],
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
        **env,
    )
    r = subprocess.run(
        ["bash", "-e", "-c", textwrap.dedent(block)],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=full,
        timeout=60,
    )
    calls = tmp_path / "calls"
    return r.returncode, calls.read_text() if calls.exists() else ""


def test_the_usd_guard_step_writes_only_a_confirmed_write(tmp_path):
    code, calls = guard_step(tmp_path / "dry", GUARD_DRY)
    assert code == 0 and "recalc.py usd-guard" in calls and "--write" not in calls
    code, calls = guard_step(tmp_path / "write", GUARD_WRITE)
    assert code == 0 and "--write" in calls
    code, calls = guard_step(tmp_path / "bad", GUARD_WRITE | dict(IN_CONFIRM_WRITE=""))
    assert code != 0 and "--write" not in calls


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
        (1, {"pipeline-fsn-load-bulk.yml.in_progress": "1 in_progress u"}, False),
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


WORK = WORKFLOW.split("\n  work:\n", 1)[1]


def test_the_write_gate_steps_cannot_be_softened():
    step = re.search(
        r"(?ms)^      - name: Validate inputs again \(fail closed\)\n(.*?)(?=^      (?:- |#))",
        WORK,
    )[1]
    assert step.strip() == "run: python3 .ci-run/scripts/ci/recalc.py validate"
    assert re.findall(r"(?m)^\s+if: (.*always\(\).*)$", WORK) == ["always()"]
    assert "continue-on-error" not in WORKFLOW
    mode = re.search(r"(?ms)^      mode:\n(.*?)^      confirm_write:", WORKFLOW)[1]
    assert "default: dry-run" in mode
    assert 'ciks="$CIKS"; w=""; refresh=0' in WORK
    # one per writing step (Proof, USD guard), each right after its own confirmation check
    checked = re.findall(
        r'if \[ "\$IN_MODE" = write \]; then\n(?:\s+#.*\n)*\s+python3 \S+recalc\.py validate\n\s+w="--write"',
        WORK,
    )
    assert len(checked) == WORK.count('w="--write"') == 2


def proof_step(tmp_path, env):
    """The workflow's own Proof script with a stub `uv`: (exit code, the uv command lines it ran)."""
    block = re.search(
        r"(?ms)^      - name: Proof\n.*?^        run: \|\n(.*?)(?=^      - )", WORK
    )[1]
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    (tmp_path / "out").mkdir()
    (tmp_path / ".ci-run").symlink_to(ROOT)
    stubs = {
        "zstd": "exit 0",
        "uv": 'echo "$*" >> calls\n'
        'case "$*" in *fsn_store.checks*) echo 0000789019 > out/checked-ciks.txt;; '
        '*"scrooner-proof run"*) echo \'cell-proof: {"errored": 0}\';; esac',
    }
    for name, body in stubs.items():
        (bindir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bindir / name).chmod(0o755)
    full = dict(
        os.environ,
        PATH=f"{bindir}:{os.environ['PATH']}",
        CIKS="0000789019",
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
        **env,
    )
    r = subprocess.run(
        ["bash", "-e", "-c", textwrap.dedent(block)],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=full,
        timeout=60,
    )
    calls = tmp_path / "calls"
    return r.returncode, calls.read_text() if calls.exists() else ""


def test_the_proof_step_writes_only_a_confirmed_write(tmp_path):
    code, calls = proof_step(tmp_path / "dry", DRY)
    assert code == 0 and "scrooner-proof run" in calls
    assert "--write" not in calls and "--apply" not in calls
    code, calls = proof_step(tmp_path / "write", WRITE)
    assert code == 0 and "--write" in calls and "--apply" in calls


@pytest.mark.parametrize(
    "bad",
    [{"IN_CONFIRM_WRITE": ""}, {"GITHUB_RUN_ATTEMPT": "2"}, {"IN_CODE_REF": "work/x"}],
)
def test_the_proof_step_itself_refuses_an_unconfirmed_write(tmp_path, bad):
    """Holds with the validate steps removed: the script alone never writes."""
    code, calls = proof_step(tmp_path / "run", WRITE | bad)
    assert code != 0 and "--write" not in calls and "--apply" not in calls
