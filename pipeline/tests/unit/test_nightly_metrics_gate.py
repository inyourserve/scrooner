"""NIGHTLY_METRICS=off and NIGHTLY_MAPPER=off each skip their own nightly writers and nothing else. Runs the real scripts with a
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


def _run(tmp_path, script: str, value: str | None, mapper: str | None = None):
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
    env.pop("NIGHTLY_MAPPER", None)
    if mapper is not None:
        env["NIGHTLY_MAPPER"] = mapper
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


MAPPER_GATED = "mapper gated by NIGHTLY_MAPPER=off"
MAPPER_STAGES = {"resolve-facts", "split-rebase", "resolve-concept-fallbacks"}
NORMALIZE_STAGES = {
    "identity", "periods", "units", "facts", "dedupe", "restatements", "conflict-latest-filed",
    "derive-interim-quarters", "derive-q4",
}


@pytest.mark.unit
def test_mapper_off_skips_only_the_canonical_fact_writers(tmp_path):
    normal, out, summary = _run(tmp_path, "reprocess_recent_filers.sh", None)
    assert {f"scrooner-map {s}" for s in MAPPER_STAGES} <= normal
    assert MAPPER_GATED not in out + summary
    gated, stdout, summary = _run(tmp_path, "reprocess_recent_filers.sh", None, mapper="off")
    assert normal - gated == {f"scrooner-map {s}" for s in MAPPER_STAGES}
    assert gated <= normal
    assert {f"scrooner-normalize {s}" for s in NORMALIZE_STAGES} <= gated
    assert MAPPER_GATED in stdout and MAPPER_GATED in summary


@pytest.mark.unit
@pytest.mark.parametrize("value", ["", "on"])
def test_any_other_mapper_value_runs_the_mapper(tmp_path, value):
    calls, stdout, summary = _run(tmp_path, "reprocess_recent_filers.sh", None, mapper=value)
    assert {f"scrooner-map {s}" for s in MAPPER_STAGES} <= calls
    assert MAPPER_GATED not in stdout + summary


@pytest.mark.unit
def test_both_gates_off_leaves_no_mapper_stage_but_the_tag_library(tmp_path):
    calls, _, _ = _run(tmp_path, "reprocess_recent_filers.sh", "off", mapper="off")
    assert {c for c in calls if c.startswith("scrooner-map ")} == {"scrooner-map build-tag-library"}


@pytest.mark.unit
def test_the_workflow_passes_the_mapper_variable_to_the_reprocess_step():
    text = (ROOT / ".github" / "workflows" / "pipeline-refresh.yml").read_text()
    step = text.split("NIGHTLY_MAPPER: ${{ vars.NIGHTLY_MAPPER }}")
    assert len(step) == 2
    assert step[1].lstrip().startswith("run: pipeline/scripts/reprocess_recent_filers.sh")
