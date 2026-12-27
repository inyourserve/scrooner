"""scripts/ci/check_docmap_template_subset.py, run the way CI runs it (a subprocess)."""

import csv
import shutil
import subprocess
import sys
from pathlib import Path

from scrooner_pipeline.mapper.top100_coverage import SPECIAL_CANDIDATES

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/ci/check_docmap_template_subset.py"

REGISTRY = "pipeline/src/scrooner_pipeline/metrics/registry/data_points.csv"
DOCMAP = "data-team/companies/reads/AAA-docmap-2026-01-01.csv"
POINTS = "data-team/47-fsn-store/company_tag_map/template_points_x.csv"
BASELINE = "scripts/ci/docmap_template_outside_registry_baseline.csv"


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


def _fixture(
    root: Path, docmap: str = "", points: str = "", baseline: str = ""
) -> None:
    _write(root, REGISTRY, "data_point\nrevenue\ncfo\n")
    _write(root, DOCMAP, "data_point,status\nrevenue,mapped\nold_point,OUT\n" + docmap)
    _write(
        root,
        POINTS,
        "company_id,data_point\n1,cfo\n1,cfo_resolved\n1,revenue_sanity_resolved\n1,market_cap\n"
        + points,
    )
    _write(root, BASELINE, f"data_point,source\nmarket_cap,{POINTS}\n" + baseline)


def _run(root: Path | None = None) -> subprocess.CompletedProcess:
    args = [sys.executable, str(SCRIPT)] + ([str(root)] if root else [])
    return subprocess.run(args, capture_output=True, text=True)


def test_baselined_points_aliases_and_out_rows_pass(tmp_path):
    _fixture(tmp_path)
    res = _run(tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr


def test_a_new_docmap_point_fails(tmp_path):
    _fixture(tmp_path, docmap="net_change_in_cash,mapped\n")
    res = _run(tmp_path)
    assert res.returncode == 1
    assert f"NOT IN REGISTRY: net_change_in_cash ({DOCMAP})" in res.stdout


def test_a_suffixed_docmap_id_is_not_an_alias(tmp_path):
    _fixture(tmp_path, docmap="cfo_resolved,mapped\n")
    assert _run(tmp_path).returncode == 1


def test_a_new_template_point_fails_even_if_baselined_for_another_source(tmp_path):
    _fixture(tmp_path, docmap="market_cap,mapped\n", points="1,roe\n")
    res = _run(tmp_path)
    assert res.returncode == 1
    assert f"NOT IN REGISTRY: market_cap ({DOCMAP})" in res.stdout
    assert f"NOT IN REGISTRY: roe ({POINTS})" in res.stdout


def test_an_entry_no_longer_needed_fails(tmp_path):
    _fixture(tmp_path, baseline=f"gone_point,{POINTS}\n")
    res = _run(tmp_path)
    assert res.returncode == 1
    assert "STALE BASELINE ENTRY: gone_point" in res.stdout


def test_only_the_latest_docmap_of_a_ticker_counts(tmp_path):
    _fixture(tmp_path, docmap="roe,mapped\n")
    _write(
        tmp_path,
        DOCMAP.replace("2026-01-01", "2026-02-01"),
        "data_point,status\nrevenue,mapped\n",
    )
    assert _run(tmp_path).returncode == 0


def test_no_docmaps_is_a_failure_not_a_pass(tmp_path):
    _fixture(tmp_path)
    shutil.rmtree(tmp_path / "data-team/companies/reads")
    assert _run(tmp_path).returncode != 0


def test_this_repository_passes_and_ci_runs_the_check():
    res = _run()
    assert res.returncode == 0, res.stdout + res.stderr
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "run: python3 scripts/ci/check_docmap_template_subset.py\n" in ci


def test_aliases_match_the_coverage_candidates():
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("check_docmap_template_subset", SCRIPT)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    with (ROOT / REGISTRY).open(newline="") as fh:
        registry = {r["data_point"] for r in csv.DictReader(fh)}
    for alias, dp in mod.ALIASES.items():
        assert dp in registry and alias in SPECIAL_CANDIDATES[dp]
