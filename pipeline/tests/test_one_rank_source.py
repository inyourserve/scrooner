"""Every caller of the coverage export ranks from ONE file (orchestrator/cohort.rank_source_path).

The export defaulted to the 1,000-company shards.csv while the orchestrator ranked from universe_5000.csv, so the flow
(run 51832376152) and the certified re-check (run 51832930946) refused companies already resolved, proven and certified."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import pytest

from scrooner_pipeline.certification import live_export
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.orchestrator import certify_queue, cohort

ROOT = Path(__file__).resolve().parents[2]


def _script():
    spec = importlib.util.spec_from_file_location(
        "top100_coverage_cli", ROOT / "pipeline/scripts/top100_coverage.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_export_default_is_the_orchestrators_rank_source(monkeypatch):
    monkeypatch.delenv("TOP100_RANK_SOURCE", raising=False)
    source = _script().parse_args([])[4]
    assert source == Path(cohort.SUMMARY)
    # ids the two failed runs refused: ranks 1,728 to 4,797
    ids = [2310, 1781, 4782, 5345, 4606, 4638, 4943, 5208]
    everyone = t100.universe(ROOT / source, company_ids=ids)
    assert {c.company_id for c in t100.select_companies(everyone, ids)} == set(ids)


def test_the_hourly_default_still_exports_ranks_1_to_100(monkeypatch):
    monkeypatch.delenv("TOP100_RANK_SOURCE", raising=False)
    got = t100.universe(ROOT / _script().parse_args([])[4])
    assert [c.rank for c in got] == list(range(1, 101))
    assert not [c for c in got if c.excluded.startswith("excluded:")]


def test_a_universe_file_of_the_run_reaches_every_reader(tmp_path, monkeypatch):
    src = tmp_path / "u.csv"
    with src.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "company_id", "cik", "ticker", "excluded"])
        w.writerow([1, 424242, "0000000001", "ZZZ", ""])
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(src))
    assert _script().parse_args([])[4] == src
    assert cohort.summary_members() == [(1, "ZZZ", 424242)]
    assert certify_queue.rank_source() == ({"ZZZ": 1}, {424242: 1})
    assert live_export.top_company_ids() == [424242]


def test_an_unknown_company_id_is_refused_naming_the_list_that_was_read(tmp_path):
    with pytest.raises(SystemExit, match=r"not in .*universe_5000\.csv.*999999999"):
        t100.select_companies(
            t100.universe(ROOT / cohort.SUMMARY, company_ids=[999999999]),
            [999999999],
            cohort.SUMMARY,
        )
