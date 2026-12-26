"""A failed company flow never leaves a company blank (2026-12-25, run 51832376152: the coverage export refused after the
canonical_fact rewrite; 28 companies had display rows pointing at deleted facts and nothing in analytics.shown_cell).

The real scripts/top100_flow.sh runs with a stub python that keeps two files: `facts` (what canonical_fact holds) and
`display` (the facts the display state was built from). A company is blank when they differ."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

STUB = r"""#!/bin/sh
echo "$*" >> "$W/calls"
case "$*" in
  *pg_stat_activity*) echo 1;;
  *"string_agg(cik"*|*"select cik"*) echo 0000000001;;
  *"string_agg(primary_ticker"*|*"select primary_ticker"*) echo TST;;
  *is_certified*) echo yes;;
  *fsn_store.checks*) ;;
  *tagmap-plan*) [ "$FAIL" = plan ] && exit 1; echo rewritten > "$W/facts"; [ "$FAIL" = kill ] && kill -TERM $PPID;;
  *era-guard*) [ "$FAIL" = era ] && exit 1;;
  *certified-guard*)
    case "$FAIL" in
      reproof_after_restore|cells_not_enough) exit 1;;
      cells_enough) [ -f "$W/guarded" ] || { : > "$W/guarded"; exit 1; };;
    esac;;
  *restore-before-image*) echo restored > "$W/facts";;
  *proof_held*) [ "$FAIL" = reproof_after_restore ] && exit 1;;
  *--preflight*) [ "$FAIL" = preflight ] && { echo "company ids not in the rank set"; exit 1; };;
  *top100_coverage.py*)
    case "$FAIL" in
      export) exit 1;;
      export_once) [ -f "$W/failed_once" ] || { : > "$W/failed_once"; exit 1; };;
    esac
    cp "$W/facts" "$W/display"
    printf 'ticker,company_id,shown_values,shown_cells,pct_shown_values,open_shown,gate_ready,verifier_certified\nTST,1,1,1,100,0,yes,no\n' \
      > "$2/top100-coverage-summary.csv";;
esac
exit 0
"""


def _flow(tmp_path: Path, fail: str, certified: bool = False):
    assert shutil.which("zsh"), "zsh is required (ci.yml installs it)"
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "top100_flow.sh", tmp_path / "scripts")
    reads = tmp_path / "data-team/companies/reads"
    (reads / "fixes").mkdir(parents=True)
    (reads / "TST-docmap-x.csv").write_text("x\n")
    if certified:
        csv = "data-team/strategy/certification/TST-coverage-2026-01-01.csv"
        for f, text in ((csv, "a\n"), ("data-team/strategy/approvals/TST-certificate-2026-01-01.md", csv + "\n")):
            (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / f).write_text(text)
    stub = tmp_path / "pipeline/.venv/bin/python"
    stub.parent.mkdir(parents=True)
    stub.write_text(STUB)
    stub.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "facts").write_text("before\n")
    (tmp_path / "display").write_text("before\n")
    env = dict(os.environ, TOP100_CI="1", DATABASE_URL="x", FAIL=fail, W=str(tmp_path))
    r = subprocess.run(["zsh", str(tmp_path / "scripts/top100_flow.sh"), "1", "t"], env=env, capture_output=True,
                       text=True, timeout=60)
    state = tuple((tmp_path / f).read_text().strip() for f in ("facts", "display"))
    calls = (tmp_path / "calls").read_text().splitlines()
    return r, state, calls


def test_a_coverage_refusal_leaves_facts_and_display_state_unchanged(tmp_path):
    r, state, calls = _flow(tmp_path, "preflight")
    assert r.returncode == 17 and state == ("before", "before"), r.stdout + r.stderr
    # nothing that writes ran at all
    writes = ("--apply", "--write", "tagmap-plan", "docmap-load", "fsn_store.checks", "jobs.proof")
    assert not [c for c in calls if any(w in c for w in writes)], calls


@pytest.mark.parametrize(("fail", "code"), [("export_once", 51), ("era", 41), ("kill", 143)])
def test_a_failure_after_the_rewrite_rebuilds_the_display_state(tmp_path, fail, code):
    r, state, calls = _flow(tmp_path, fail)
    assert r.returncode == code, r.stdout + r.stderr
    assert state == ("rewritten", "rewritten"), r.stdout + r.stderr
    assert not [c for c in calls if "display_rebuild" in c]


def test_a_rebuild_that_also_fails_queues_the_company_for_a_rerun(tmp_path):
    r, state, calls = _flow(tmp_path, "export")
    assert r.returncode == 51 and state == ("rewritten", "before"), r.stdout + r.stderr
    assert [c for c in calls if "orchestrator.display_rebuild --company-ids 1" in c], calls
    assert "DISPLAY_REBUILD_QUEUED 1" in r.stdout


def test_a_failed_reproof_after_a_certified_restore_rebuilds_the_display_state(tmp_path):
    r, state, _ = _flow(tmp_path, "reproof_after_restore", certified=True)
    assert r.returncode == 0 and state == ("restored", "restored"), r.stdout + r.stderr
    assert "REPROOF_FAILED" in r.stdout


@pytest.mark.parametrize(("fail", "restores"), [("cells_enough", [True]), ("cells_not_enough", [True, False])])
def test_a_certified_regression_restores_the_cells_and_the_company_only_if_that_is_not_enough(tmp_path, fail, restores):
    r, state, calls = _flow(tmp_path, fail, certified=True)
    assert r.returncode == 0 and state == ("restored", "restored"), r.stdout + r.stderr
    assert ["--cells-from" in c for c in calls if "restore-before-image" in c] == restores, calls
    assert "HELD_CERTIFIED" in r.stdout and ("was not enough" in r.stdout) is (fail == "cells_not_enough")


def test_a_clean_run_exports_once(tmp_path):
    r, state, calls = _flow(tmp_path, "")
    assert r.returncode == 0 and state == ("rewritten", "rewritten"), r.stdout + r.stderr
    assert len([c for c in calls if "--write-display-state" in c]) == 1


@pytest.mark.parametrize(("ids", "ok"), [("7", True), ("7,999999", False)])
def test_the_real_preflight_refuses_an_id_outside_the_rank_source(tmp_path, ids, ok):
    """The export script as the flow invokes it, with no database behind DATABASE_URL."""
    ranks = tmp_path / "ranks.csv"
    ranks.write_text("rank,ticker,company_id\n1,AAPL,7\n")
    env = dict(os.environ, PYTHONPATH="pipeline/src", DATABASE_URL="postgresql://x:x@127.0.0.1:1/none")
    r = subprocess.run(
        [sys.executable, "pipeline/scripts/top100_coverage.py", str(tmp_path / "o"), "--preflight", "--company-ids", ids,
         "--rank-source", str(ranks)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("preflight ok" in r.stdout) if ok else ("not in" in r.stderr), r.stdout + r.stderr
