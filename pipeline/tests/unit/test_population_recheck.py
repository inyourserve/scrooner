"""population_audit --recheck and --redraw (pipeline audit 2026-12-25 row 6)."""

import csv
import importlib.util
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import population_audit as pa

ROOT = Path(__file__).resolve().parents[3]
AUDIT = ROOT / "data-team/strategy/audit/population-audit-2026-12-21-cells.csv"


def _script():
    spec = importlib.util.spec_from_file_location(
        "population_audit_script", ROOT / "pipeline/scripts/population_audit.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_committed_audit_has_39_wrong_cells():
    with open(AUDIT, newline="") as fh:
        assert len(pa.wrong_cells(csv.DictReader(fh))) == 39


def test_recheck_reports_each_wrong_cell_and_fails_while_one_is_still_served(
    isolated_database_url, tmp_path, monkeypatch, capsys
):
    cols = [
        "company_id",
        "ticker",
        "data_point",
        "period_end",
        "grain",
        "shown_value",
        "filing_value",
        "outcome",
        "read_verdict",
    ]
    cells = [
        (
            1,
            "AAA",
            "revenue",
            "2024-12-31",
            "FY",
            "10",
            "12",
            "NEEDS_READ",
            "MISMATCH",
        ),  # still served
        (
            2,
            "BBB",
            "revenue",
            "2024-12-31",
            "FY",
            "10",
            "12",
            "AUTO_MISMATCH",
            "",
        ),  # changed
        (
            3,
            "CCC",
            "revenue",
            "2024-12-31",
            "FY",
            "10",
            "12",
            "AUTO_MISMATCH",
            "",
        ),  # hidden since
        (
            4,
            "DDD",
            "revenue",
            "2024-12-31",
            "FY",
            "10",
            "10",
            "AUTO_MISMATCH",
            "MATCH",
        ),  # read right: not wrong
    ]
    path = tmp_path / "cells.csv"
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(cells)
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("drop schema if exists analytics cascade; create schema analytics")
        c.execute(
            "create table analytics.cell_display_state (company_id bigint, data_point text, period_end date, grain text, display text)"
        )
        c.execute(
            "create table analytics.shown_cell (company_id bigint, data_point text, period_end date, grain text, value numeric)"
        )
        for cid, display, value in (
            (1, "SHOWN_VALUE", 10),
            (2, "SHOWN_VALUE", 12),
            (3, "OPEN", 10),
        ):
            c.execute(
                "insert into analytics.cell_display_state values (%s, 'revenue', '2024-12-31', 'FY', %s)",
                (cid, display),
            )
            c.execute(
                "insert into analytics.shown_cell values (%s, 'revenue', '2024-12-31', 'FY', %s)",
                (cid, value),
            )
    monkeypatch.setenv("DATABASE_URL", isolated_database_url)
    mod = _script()
    assert (
        mod.main(["--recheck", str(path), "--out-dir", str(tmp_path), "--date", "d"])
        == 1
    )
    assert (
        "wrong cells 3: STILL_SERVED 1, CHANGED 1, NOT_SHOWN 1"
        in capsys.readouterr().out
    )
    with open(tmp_path / "population-recheck-d.csv", newline="") as fh:
        got = {
            r["ticker"]: (
                r["status"],
                r["served_now"],
                r["served_equals_audit_filing_value"],
            )
            for r in csv.DictReader(fh)
        }
    assert got == {
        "AAA": ("STILL_SERVED", "10", ""),
        "BBB": ("CHANGED", "12", "yes"),
        "CCC": ("NOT_SHOWN", "", ""),
    }
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("update analytics.shown_cell set value = 11 where company_id = 1")
    assert mod.main(["--recheck", str(path)]) == 0


def test_a_redraw_never_reuses_an_earlier_seed(tmp_path):
    previous = pa.previous_seeds([ROOT / "data-team/strategy/audit"])
    assert "population-audit-2026-12-21" in previous
    with pytest.raises(ValueError, match="used by an earlier draw"):
        pa.redraw_seed("population-audit-2026-12-21", previous, "2026-12-25")
    a, b = pa.redraw_seed(None, previous, "d"), pa.redraw_seed(None, previous, "d")
    assert a != b and a not in previous
    with pytest.raises(ValueError, match="no earlier population-audit report"):
        pa.redraw_seed("x", pa.previous_seeds([tmp_path]), "d")


def test_the_script_refuses_a_redraw_with_a_used_seed(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        _script().main(
            [
                "--redraw",
                "--seed",
                "population-audit-2026-12-21",
                "--out-dir",
                str(tmp_path),
                "--date",
                "d",
            ]
        )
    assert e.value.code == 2 and "used by an earlier draw" in capsys.readouterr().err
