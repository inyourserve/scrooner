"""NIGHTLY_METRICS=off skips the nightly's metric writers and nothing else. Runs the real scripts with a
stand-in `uv`, so no database or network is involved."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "pipeline" / "scripts"
GATED = "metrics gated by NIGHTLY_METRICS=off"
METRIC_STAGES = {
    "calculate", "growth", "ttm-returns", "ttm-margins", "calculate-expanded-metrics", "calculate-piotroski",
    "calculate-quality-flags", "calculate-reconciliation", "calculate-tax-reconciliation", "calculate-fcf-growth",
    "calculate-dividend-streak",
}

# the selection heredocs (`uv run python3 -`) get one company; every other call is only recorded
FAKE_UV = """#!/usr/bin/env bash
if [ "$2" = python3 ]; then cat >/dev/null; echo 0000000001; exit 0; fi
echo "$2 $3" >> "$FAKE_LOG"
"""


def _run(tmp_path, script: str, value: str | None):
    uv = tmp_path / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(0o755)
    log, summary = tmp_path / "calls.log", tmp_path / "summary.md"
    log.write_text("")
    summary.write_text("")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "REPROCESS_PATH_PREFIX": str(tmp_path),
        "REPROCESS_SHARDS": "1",
        "STAGE_TIMEOUT_SECS": "0",  # no 2s barrier poll per stage
        "FAKE_LOG": str(log),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    env.pop("NIGHTLY_METRICS", None)
    if value is not None:
        env["NIGHTLY_METRICS"] = value
    out = subprocess.run(
        ["bash", str(SCRIPTS / script)], capture_output=True, text=True, env=env, timeout=120
    )
    assert out.returncode == 0, out.stdout + out.stderr
    return set(log.read_text().splitlines()), out.stdout, summary.read_text()


@pytest.mark.unit
def test_off_skips_only_the_reprocess_metric_stages(tmp_path):
    normal, _, _ = _run(tmp_path, "reprocess_recent_filers.sh", None)
    gated, stdout, summary = _run(tmp_path, "reprocess_recent_filers.sh", "off")
    assert normal - gated == {f"scrooner-map {s}" for s in METRIC_STAGES}
    assert gated <= normal
    assert GATED in stdout and GATED in summary


@pytest.mark.unit
def test_off_skips_price_metrics_and_snapshot(tmp_path):
    calls, stdout, summary = _run(tmp_path, "refresh_valuations.sh", "off")
    assert calls == set()
    assert GATED in stdout and GATED in summary


@pytest.mark.unit
@pytest.mark.parametrize("value", [None, "", "on"])
def test_unset_or_any_other_value_runs_everything(tmp_path, value):
    calls, stdout, summary = _run(tmp_path, "refresh_valuations.sh", value)
    assert calls == {"scrooner-map calculate-price-metrics", "scrooner-screen build-snapshot"}
    calls, out, reprocess_summary = _run(tmp_path, "reprocess_recent_filers.sh", value)
    assert {f"scrooner-map {s}" for s in METRIC_STAGES} <= calls
    assert GATED not in stdout + summary + out + reprocess_summary


@pytest.mark.unit
def test_the_workflow_passes_the_variable_to_both_steps():
    text = (ROOT / ".github" / "workflows" / "pipeline-refresh.yml").read_text()
    assert text.count("NIGHTLY_METRICS: ${{ vars.NIGHTLY_METRICS }}") == 2
