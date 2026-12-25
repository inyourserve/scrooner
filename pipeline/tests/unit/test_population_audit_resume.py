"""Population audit runner: env timeouts, per-company checkpoint and resume (through main), and the frame-gap read."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import population_audit as pa

SCRIPT = Path(__file__).parents[2] / "scripts/population_audit.py"
COMPANIES = (1, 2, 3, 4)


def _load():
    spec = importlib.util.spec_from_file_location("population_audit_script", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if sql == pa.FRAME_SQL:
            return _Rows(
                [(c, "revenue", "2020-12-31", "FY", "as_printed") for c in COMPANIES]
                + [(9, None, None, None, None)] * 2
            )
        if sql == pa.DETAIL_SQL:
            return _Rows(
                [
                    (c, dp, pe, g, "100", "0001", "R4", "as_printed", "Rev", [], [])
                    for c, dp, pe, g in zip(
                        params["cid"],
                        params["dp"],
                        params["pe"],
                        params["g"],
                        strict=True,
                    )
                ]
            )
        if "core.company" in sql:
            return _Rows([(c, f"T{c}") for c in params[0]])
        return _Rows([])


class _Run:
    """main() over a fake database; checks records the company of every checked cell."""

    def __init__(self, monkeypatch, tmp_path):
        self.mod = _load()
        self.checks: list[str] = []
        self.clock = 1000.0
        self.cost = 0.0  # seconds each company's check takes on the fake clock
        self.broken: set[str] = set()
        self.tmp = tmp_path
        monkeypatch.setattr(self.mod, "_connect", _Conn)
        monkeypatch.setattr(self.mod.time, "time", lambda: self.clock)
        monkeypatch.setattr(self.mod.cohort, "summary_members", lambda: [])
        monkeypatch.setattr(
            self.mod.dc,
            "registry_statements",
            lambda: {"revenue": "income_statement"},
        )
        monkeypatch.setattr(self.mod.dc, "SqlFactSource", lambda conn, timeout_ms: None)
        monkeypatch.setattr(self.mod.dc, "auto_check", self._auto_check)
        real_to_cell = self.mod.pa.to_cell
        self.company_of: dict[int, str] = {}

        def to_cell(row):
            cell = real_to_cell(row)
            self.company_of[id(cell)] = str(row[0])
            return cell

        monkeypatch.setattr(self.mod.pa, "to_cell", to_cell)

    def _auto_check(self, cells, src):
        cid = self.company_of[id(cells[0])]
        self.clock += self.cost
        if cid in self.broken:
            raise dc.SourceBroken("no facts")
        self.checks.append(cid)
        return [
            dck.AutoCheck(
                c.data_point, c.fiscal_year, dck.AUTO_MATCH, "family", c.value, ""
            )
            for c in cells
        ]

    def __call__(self, *extra: str, seed: str = "s") -> int:
        return self.mod.main(
            ["--n", "4", "--seed", seed, "--out-dir", str(self.tmp), "--date", "d"]
            + ["--workers", "1", "--frame-cache", str(self.tmp / "frame.csv.gz")]
            + list(extra)
        )

    @property
    def ckpt(self) -> Path:
        return self.tmp / "population-audit-d-shard1of1-checkpoint.jsonl"

    def cells(self) -> list[str]:
        with open(self.tmp / "population-audit-d-cells.csv", newline="") as fh:
            return [r["company_id"] for r in csv.DictReader(fh)]


def test_wall_cap_keeps_finished_companies_and_rerun_checks_only_the_rest(
    monkeypatch, tmp_path
) -> None:
    run = _Run(monkeypatch, tmp_path)
    run.cost = 10
    assert run("--wall-clock-s", "15") == 3
    assert run.checks == ["1", "2"] and run.ckpt.exists()
    assert not (tmp_path / "population-audit-d-cells.csv").exists()
    run.ckpt.write_text(
        run.ckpt.read_text() + '{"company_id": 3, "ro'
    )  # killed mid-write
    run.cost = 0
    assert run() == 1  # completed; 4 cells cannot put the bound under the bar
    assert run.checks == ["1", "2", "3", "4"]  # nothing checked twice
    assert run.cells() == ["1", "2", "3", "4"] and not run.ckpt.exists()
    report = (tmp_path / "population-audit-d.md").read_text()
    assert "Frame gap (not drawn): 2 SHOWN_VALUE rows in 1 companies" in report


def test_checkpoint_of_another_draw_is_refused(monkeypatch, tmp_path) -> None:
    run = _Run(monkeypatch, tmp_path)
    run.cost = 10
    assert run("--wall-clock-s", "5") == 3
    with pytest.raises(ValueError, match="another draw"):
        run(seed="other")


def test_broken_source_company_is_checked_again_on_rerun(monkeypatch, tmp_path) -> None:
    run = _Run(monkeypatch, tmp_path)
    run.cost = 10
    run.broken = {"1"}
    assert run("--wall-clock-s", "15") == 3
    run.broken, run.cost = set(), 0
    assert run() == 1  # completed; 4 cells cannot put the bound under the bar
    assert run.checks == ["2", "1", "3", "4"]


def test_timeouts_come_from_the_environment(monkeypatch) -> None:
    for name in ("FRAME_TIMEOUT_MS", "READ_TIMEOUT_MS", "WALL_CLOCK_S"):
        monkeypatch.delenv(f"AUDIT_{name}", raising=False)
    mod = _load()
    assert (mod.FRAME_TIMEOUT_MS, mod.READ_TIMEOUT_MS, mod.WALL_CLOCK_S) == (
        600000,
        60000,
        3600,
    )
    monkeypatch.setenv("AUDIT_FRAME_TIMEOUT_MS", "11")
    monkeypatch.setenv("AUDIT_READ_TIMEOUT_MS", "22")
    monkeypatch.setenv("AUDIT_WALL_CLOCK_S", "33")
    mod = _load()
    assert (mod.FRAME_TIMEOUT_MS, mod.READ_TIMEOUT_MS, mod.WALL_CLOCK_S) == (11, 22, 33)


def test_one_frame_read_gives_the_frame_and_its_gap(isolated_database_url) -> None:
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("create schema if not exists analytics")
        c.execute("drop table if exists analytics.cell_display_state cascade")
        c.execute(
            "create table analytics.cell_display_state (company_id bigint, data_point text, period_end date, "
            "grain text, badge text, display text, value numeric)"
        )
        c.execute(
            "insert into analytics.cell_display_state select g % 7, 'x' || g, '2020-12-31', 'FY', null, "
            "case when g % 5 = 0 then 'OPEN' else 'SHOWN_VALUE' end, case when g % 2 = 0 then g end "
            "from generate_series(1, 5000) g"
        )
        kept, gap, companies = pa.split_frame(c.execute(pa.FRAME_SQL).fetchall())
        want = c.execute(
            "select count(*) filter (where value is not null), count(*) filter (where value is null), "
            "count(distinct company_id) filter (where value is null) "
            "from analytics.cell_display_state where display = 'SHOWN_VALUE'"
        ).fetchone()
        assert (len(kept), gap, companies) == want
        assert all(r[1] and r[4] == "" for r in kept)
