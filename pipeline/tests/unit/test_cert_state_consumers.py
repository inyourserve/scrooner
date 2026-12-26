"""The coverage summary (and so the canary) and the daily drill read "certified" from certification/cert_state.py: a PASS
row alone, a partial or a withdrawn certificate is not certified."""

from __future__ import annotations

import csv
import importlib.util
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.certification.cert_state import company_states
from scrooner_pipeline.db import connection
from scrooner_pipeline.mapper import top100_coverage as t100
from tests.unit.test_company_tag_map_db import _seed

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 64
# ticker -> the invalidated flag of each certificate cell; NOPASS has certificate rows and a FAIL registry row
CELLS = {"OK": (False, False), "PART": (False, True), "GONE": (True, True), "UNCOV": (False, False), "NOPASS": (False, False)}


@pytest.fixture
def world(isolated_database_url, tmp_path):
    approvals = tmp_path / "approvals"
    (approvals / "regressions").mkdir(parents=True)
    reg = approvals / "registry.csv"
    reg.write_text(
        "ticker,date,verdict,coverage_sha256\n"
        + "".join(f"{t},2026-12-21,{'FAIL' if t == 'NOPASS' else 'PASS'},{SHA}\n" for t in (*CELLS, "NOCERT"))
    )
    (approvals / "regressions" / "UNCOV-2026-12-25.md").write_text(
        f"- certified coverage sha256: `{SHA}`\n- uncovered cell: `cash|2024-12-31|FY`\n"
    )
    ids = {}
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        for n, t in enumerate((*CELLS, "NOCERT")):
            ids[t] = x["company"](f"{7000 + n:010d}", True)[0]
            for i, invalid in enumerate(CELLS.get(t, ())):
                conn.execute(
                    "insert into analytics.display_cell_certificate (company_id, data_point, period_end, grain, fiscal_year,"
                    " display, shown_value, accession, evidence, result, sample_hash, certificate_path, approver,"
                    " certified_at, invalidated_at, invalidated_reason) values (%s,%s,%s,'FY',2024,'SHOWN_VALUE',1,"
                    "'0000000000-24-000001','sampled','SAMPLED',%s,'c.json','approver','2026-12-21',"
                    "case when %s then now() end, case when %s then 'recheck_regression' end)",
                    (ids[t], f"dp{i}", f"2024-12-{i + 1:02d}", SHA, invalid, invalid),
                )
        conn.commit()

    class W:
        pass

    w = W()
    w.url, w.reg, w.ids, w.approvals = isolated_database_url, reg, ids, approvals
    return w


def test_the_uncovered_cell_text_is_the_one_the_recheck_reads(world):
    with psycopg.connect(world.url) as conn:
        states = company_states(conn, {cid: t for t, cid in world.ids.items()}, world.reg)
    assert {t: states[cid].state for t, cid in world.ids.items() if cid in states} == {
        "OK": "certified", "PART": "partial", "GONE": "withdrawn", "UNCOV": "partial", "NOCERT": "unloaded",
    }


def test_the_coverage_export_marks_only_a_standing_certificate(world, tmp_path, monkeypatch):
    """top100_coverage.main end to end with the row build stubbed. Mutation: mark every PASS ticker."""
    companies = [t100.Company(n + 1, t, cid, "") for n, (t, cid) in enumerate(world.ids.items())]

    @contextmanager
    def connect():
        with psycopg.connect(world.url) as conn:
            yield conn

    monkeypatch.setattr(connection, "get_connection", connect)
    monkeypatch.setattr(t100, "CERT_REGISTRY", world.reg)
    monkeypatch.setattr(t100, "universe", lambda *a: companies)
    monkeypatch.setattr(t100, "build_rows_chunked", lambda *a: ([], {}))
    monkeypatch.setattr(t100, "_display_state", lambda *a: None)
    out = tmp_path / "out"
    out.mkdir()
    t100.main(out, [], tmp_path)
    with (out / "top100-coverage-summary.csv").open(newline="") as fh:
        got = {r["ticker"]: r["verifier_certified"] for r in csv.DictReader(fh)}
    assert got == {"OK": "yes", "PART": "no", "GONE": "no", "UNCOV": "no", "NOPASS": "no", "NOCERT": "no"}


def test_the_daily_drill_pick_skips_only_certified_companies(world, tmp_path):
    """The CLI as CI invokes it (the venv python, one read-only connection from DATABASE_URL)."""
    ranking = tmp_path / "rank.csv"
    ranking.write_text(
        "company_id,cik,ticker,name,source\n"
        + "".join(f"{cid},{7000 + n},{t},{t},cohort_v1 (shards.csv rank {n + 1})\n" for n, (t, cid) in enumerate(world.ids.items()))
    )
    out = tmp_path / "out"
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/daily_drill.py"), "pick", "--ranking", str(ranking), "--approvals",
         str(world.approvals), "--date", "2026-11-17", "--out", str(out), "--n", "20"],
        env={"DATABASE_URL": world.url, "PATH": "/usr/bin:/bin"}, cwd=tmp_path, capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stderr[-3000:]
    assert sorted(x.split(",")[0] for x in (out / "tk.csv").read_text().split()) == ["GONE", "NOCERT", "NOPASS", "PART", "UNCOV"]
    wf = (ROOT / ".github/workflows/pipeline-daily-drill.yml").read_text()
    assert "pipeline/.venv/bin/python scripts/ci/daily_drill.py pick" in wf
