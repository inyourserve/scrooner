"""cell_display_state.resolver_version is the version of the company's OWN resolver file, not of the first file.

A resolver data refresh rewrites only the files whose values changed, so the directory holds .95 and .96.d* files at the
same time. All 54,601 rows were labelled resolver-all110-.95 (the version of AAPL.csv, the first file) although MSFT.csv
was .96.d1: the label hid whether a company had been resolved by the current rules. Each assertion fails with the old
single-version behaviour."""

from __future__ import annotations

from pathlib import Path

from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import resolver_files as rf
from scrooner_pipeline.mapper import top100_coverage as t100

HDR = "cik,ticker,data_point,period_end,grain,decision,value,resolver_version\n"


def _dir(tmp_path: Path) -> Path:
    d = tmp_path / "resolver"
    d.mkdir()
    (d / "AAPL.csv").write_text(HDR + "1,AAPL,revenue,2020-09-30,FY,mapped,1,resolver-all110-.95\n")
    (d / "MSFT.csv").write_text(HDR + "2,MSFT,revenue,2020-06-30,FY,mapped,2,resolver-all110-.96.d1\n")
    return tmp_path


def test_versions_are_per_company_file(tmp_path: Path):
    assert rf.resolver_versions(_dir(tmp_path)) == {
        "AAPL": "resolver-all110-.95",
        "MSFT": "resolver-all110-.96.d1",
    }
    assert rf.resolver_version(tmp_path) == "resolver-all110-.95"  # the first file only


def test_state_rows_carry_each_companys_version(tmp_path: Path):
    versions = cds.resolver_versions(_dir(tmp_path))
    rows = [
        {"company_id": 1, "ticker": "AAPL", "data_point": "revenue", "period_end": "2020-09-30", "display": t100.SHOWN_VALUE},
        {"company_id": 2, "ticker": "MSFT", "data_point": "revenue", "period_end": "2020-06-30", "display": t100.SHOWN_VALUE},
    ]
    out = cds.state_rows(rows, [], "run", versions)
    i = cds.COLUMNS.index("resolver_version")
    assert {t[0]: t[i] for t in out} == {1: "resolver-all110-.95", 2: "resolver-all110-.96.d1"}
    # a plain string still applies to every row
    assert {t[i] for t in cds.state_rows(rows, [], "run", "v")} == {"v"}
