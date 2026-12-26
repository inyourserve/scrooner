"""A program's failure must fail its workflow step (audit 2026-12-25). The first test is the gate over the whole
repo; the others run the real step bodies and scripts/top100_flow.sh with stubbed programs that fail."""

import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import check_masked_failures as cmf  # noqa: E402

SCRIPT = ROOT / "scripts" / "ci" / "check_masked_failures.py"


def test_no_workflow_or_script_hides_a_failure():
    r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def _workflow(body: str, extra: str = "") -> str:
    return "jobs:\n  a:\n    runs-on: x\n" + extra + "    steps:\n" + textwrap.indent(textwrap.dedent(body), "      ")


@pytest.mark.parametrize(
    ("body", "kinds"),
    [
        ("- run: |\n    uv run x | head -5\n", ["pipe"]),
        ("- run: python3 a.py | tee out.txt\n", ["pipe"]),
        ("- run: |\n    uv run x \\\n      --apply || echo \"::warning::failed\"\n", ["swallow"]),
        ("- run: |\n    gh run list || true\n", ["swallow"]),
        ("- run: |\n    psql -c x || { echo oops; }\n", ["swallow"]),
        ("- continue-on-error: true\n  run: echo hi\n", ["continue"]),
        ("- run: |\n    set -euo pipefail\n    uv run x | head -5\n", []),
        ("- shell: bash\n  run: |\n    uv run x | head -5\n", []),
        ("- run: |\n    uv run x > \"$RUNNER_TEMP/o\"\n    head -5 \"$RUNNER_TEMP/o\"\n", []),
        ("- run: |\n    uv run x || { echo bad; exit 1; }\n", []),
        ("- run: |\n    uv run x || rc=$?\n", []),
        ("- run: |\n    # tolerated: report only\n    uv run x || true\n", []),
        ("- run: |\n    echo 'a | b' || true\n", []),
    ],
)
def test_the_scanner_finds_each_pattern(body, kinds):
    assert [k for _, k, _ in cmf.scan_workflow(_workflow(body))] == kinds


def test_job_defaults_shell_bash_is_pipefail_only_for_that_job():
    text = _workflow("- run: |\n    uv run x | head\n", "    defaults:\n      run:\n        shell: bash\n")
    assert list(cmf.scan_workflow(text)) == []
    two = text + "  b:\n    steps:\n      - run: |\n          uv run x | head\n"
    assert [k for _, k, _ in cmf.scan_workflow(two)] == ["pipe"]


def _step_body(workflow: str, name: str, nth: int = 0) -> str:
    lines = (ROOT / ".github" / "workflows" / workflow).read_text().splitlines()
    i = [n for n, x in enumerate(lines) if x.strip().startswith(f"- name: {name}")][nth]
    j = next(n for n in range(i, len(lines)) if lines[n].strip() == "run: |")
    key = lines[j].index("run:")
    body = []
    for x in lines[j + 1 :]:
        if x.strip() and len(x) - len(x.lstrip()) <= key:
            break
        body.append(x)
    return textwrap.dedent("\n".join(body)) + "\n"


def _stub(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _bash_step(tmp_path, body, stubs: dict[str, str], **env):
    """As GitHub runs a step without `shell:`: bash -e."""
    for name, stub in stubs.items():
        _stub(tmp_path / "bin" / name, stub)
    full = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", RUNNER_TEMP=str(tmp_path),
                GITHUB_STEP_SUMMARY=str(tmp_path / "summary"), **env)
    return subprocess.run(["bash", "-e", "-c", body], cwd=tmp_path, env=full, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize(
    ("stub", "failed"),
    [
        ("exit 1\n", True),  # traceback: exit 1 and no certificate
        ("touch cert-out/T-display-cert-2026-01-01.json\nexit 1\n", False),  # a FAIL verdict
        ("touch cert-out/T-display-cert-2026-01-01.json\nexit 124\n", True),
    ],
)
def test_display_certify_fails_when_no_verdict_was_reached(tmp_path, stub, failed):
    reqs = tmp_path / "data-team/strategy/approvals/requests"
    reqs.mkdir(parents=True)
    (reqs / "T-request-2026-01-01.md").write_text("x\n")
    body = _step_body("display-certify.yml", "Certify")
    # `uv` is certify_queue (keeps the request list) and certify_display (the case under test); `timeout` passes through
    uv = 'case "$*" in *certify_queue*) echo "${@: -1}"; exit 0;; esac\n' + stub
    r = _bash_step(tmp_path, body, {"uv": uv, "timeout": 'shift\nexec "$@"\n'}, APPROVER="Ritwik (cloud)",
                   REQUESTS="data-team/strategy/approvals/requests/T-request-2026-01-01.md")
    assert (r.returncode != 0) is failed, r.stdout + r.stderr


@pytest.mark.parametrize("name", ["Write the done (company, data point) pairs", "Load the defect blanks"])
def test_a_failed_production_load_fails_the_step_after_trying_every_family(tmp_path, name):
    for fam in ("bs", "cf"):
        for base in ("out/cells", "out/proof_blank"):
            d = tmp_path / base / fam
            d.mkdir(parents=True)
            (d / "cells.jsonl.gz").write_bytes(b"x")
    stubs = {"uv": f'echo "$@" >> "{tmp_path}/calls"\nexit 1\n', "python3": "touch \"$4\"\n", "zcat": "echo row\n"}
    r = _bash_step(tmp_path, _step_body("pipeline-fsn-write.yml", name), stubs, MAX_BACKENDS="60", DATA_POINTS="x")
    assert r.returncode == 1, r.stdout + r.stderr
    assert len((tmp_path / "calls").read_text().splitlines()) == 2


PYSTUB = r"""
echo "$*" >> "${CALLS:-/dev/null}"
case "$*" in
  *fsn_store.checks*) [ "$FAIL" = checks ] && exit 1;;
  *pg_stat_activity*) echo 1;;
  *"string_agg(cik"*) echo 0000000001;;
  *"string_agg(primary_ticker"*) echo TST;;
  *"select primary_ticker"*) [ "$FAIL" = lookup ] && exit 1; echo TST;;
  *"select cik"*) echo 0000000001;;
  *--preflight*) ;;
  *top100_coverage.py*)
    [ "$FAIL" = export ] && exit 1
    printf 'ticker,company_id,shown_values,shown_cells,pct_shown_values,open_shown,gate_ready,verifier_certified\nTST,1,1,1,100,0,yes,no\n' \
      > "$2/top100-coverage-summary.csv";;
  *certify_display.py*) [ "$FAIL" = selfcheck ] && exit 1; [ "$FAIL" = cannot_run ] && exit 3; exit 0;;
esac
exit 0
"""


def _flow(tmp_path, fail: str):
    assert shutil.which("zsh"), "zsh is required (ci.yml installs it)"
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "top100_flow.sh", tmp_path / "scripts")
    reads = tmp_path / "data-team/companies/reads"
    (reads / "fixes").mkdir(parents=True)
    (reads / "TST-docmap-x.csv").write_text("x\n")
    _stub(tmp_path / "pipeline/.venv/bin/python", PYSTUB)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    env = dict(os.environ, TOP100_CI="1", DATABASE_URL="x", FAIL=fail, CALLS=str(tmp_path / "calls"))
    return subprocess.run(["zsh", str(tmp_path / "scripts/top100_flow.sh"), "1", "t"], env=env, capture_output=True,
                          text=True, timeout=60)


@pytest.mark.parametrize(
    ("fail", "code"), [("", 0), ("export", 51), ("selfcheck", 53), ("cannot_run", 0)]
)
def test_top100_flow_stops_when_a_program_fails(tmp_path, fail, code):
    r = _flow(tmp_path, fail)
    assert r.returncode == code, r.stdout + r.stderr


def test_top100_flow_holds_a_company_whose_guard_lookup_failed(tmp_path):
    r = _flow(tmp_path, "lookup")
    assert "GUARD_ERROR" in r.stdout, r.stdout + r.stderr


def test_top100_flow_proves_nothing_when_the_filing_check_refresh_fails(tmp_path):
    r = _flow(tmp_path, "checks")
    assert r.returncode == 16, r.stdout + r.stderr
    calls = (tmp_path / "calls").read_text()
    assert "fsn_store.checks" in calls and "jobs.proof" not in calls and "tagmap-plan" not in calls


def test_top100_flow_refreshes_checks_before_it_proves(tmp_path):
    assert _flow(tmp_path, "").returncode == 0
    calls = (tmp_path / "calls").read_text()
    assert 0 <= calls.index("fsn_store.checks") < calls.index("jobs.proof")


# `uv` is the refresh (writes the ok list) or the proof (records the CIKs it was given)
_PROOF_UV = r"""
case "$*" in
  *fsn_store.checks*) out="${@: -1}"; for c in $OK; do echo "$c" >> "$out"; done; exit "$REFRESH_RC";;
  *scrooner-proof*) echo "$*" >> "$RUNNER_TEMP/proofs";;
esac
"""


@pytest.mark.parametrize(
    ("write", "ok", "rc", "proved", "failed"),
    [
        ("true", "0000000001 0000000002", "0", "0000000001,0000000002", False),
        ("true", "0000000002", "1", "0000000002", True),  # the failed company is not proved, the step fails
        ("true", "", "1", None, True),
        ("false", "", "1", "0000000001,0000000002", False),  # a dry run writes nothing and refreshes nothing
    ],
)
@pytest.mark.parametrize("step", [0, 1])
def test_cells_proof_proves_only_refreshed_companies(tmp_path, step, write, ok, rc, proved, failed):
    body = _step_body("pipeline-cells-proof.yml", "Prove", step)  # 0 is the pilot job, 1 the cohort shards
    lines = (ROOT / ".github/workflows/pipeline-cells-proof.yml").read_text()
    assert lines.count("fsn_store.checks --ciks") == 2
    body = body.replace("${{ matrix.shard.i }}", "0")
    r = _bash_step(tmp_path, body, {"uv": _PROOF_UV, "timeout": 'shift\nexec "$@"\n'}, WRITE=write, OK=ok,
                   REFRESH_RC=rc, CIKS="0000000001,0000000002", PILOT_CIKS="0000000001,0000000002")
    assert (r.returncode != 0) is failed, r.stdout + r.stderr
    proofs = tmp_path / "proofs"
    if proved is None:
        assert not proofs.exists()
    else:
        assert f"--ciks {proved} " in proofs.read_text()
        assert ("--write" in proofs.read_text()) is (write == "true")


def test_every_cells_proof_step_refreshes_before_it_proves():
    text = (ROOT / ".github/workflows/pipeline-cells-proof.yml").read_text()
    steps = text.split("      - name: Prove\n")[1:]
    assert len(steps) == 2
    for step in steps:
        step = step.split("      - uses:")[0]
        assert 0 <= step.index("fsn_store.checks") < step.index("scrooner-proof run")
        assert 'scrooner-proof run --ciks "$ciks"' in step


def test_the_orchestrator_names_the_refresh_failure():
    from scrooner_pipeline.orchestrator import stages

    assert stages.classify(16, "filing-check refresh FAILED", 3).error_class == "check_refresh_error"
