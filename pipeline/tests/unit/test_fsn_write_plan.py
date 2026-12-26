"""`scrooner-cells load --plan` rolls back: no analytics.canonical_fact, cell_blank_reason or slot_protected_cell row
changes (release approver ruling 2026-11-10, item 4)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

@pytest.fixture
def conn(isolated_database_url):
    import psycopg

    c = psycopg.connect(isolated_database_url)
    if (
        c.execute(
            "select count(*) from information_schema.tables where (table_schema, table_name) in "
            "(('analytics','canonical_fact'), ('analytics','cell_blank_reason'), ('analytics','slot_protected_cell'))"
        ).fetchone()[0]
        != 3
    ):
        c.close()
        pytest.skip("needs the migrated schema")
    yield c
    c.close()


TABLES = (
    "analytics.canonical_fact",
    "analytics.cell_blank_reason",
    "analytics.slot_protected_cell",
    "core.period",
)


def _snapshot(conn) -> dict[str, list[tuple]]:
    return {
        t: conn.execute(f"select * from {t} order by 1, 2, 3").fetchall()
        for t in TABLES
    }


def _cell(cid, **over):
    row = {
        "company_id": cid,
        "data_point_name": "capex_resolved",
        "period_grain": "Q",
        "period_start": "2024-01-01",
        "period_end": "2024-04-02",
        "basis": "latest",
        "state": "value",
        "value": "100",
        "unit": "USD",
        "source_fact_ids": [],
        "accession": "0000000001-24-000001",
        "tag": "PaymentsToAcquirePropertyPlantAndEquipment",
        "rule_id": "fsn.select_printed@1",
        "evidence_level": "DATA-INFERRED",
    }
    row.update(over)
    return row


def _file(tmp_path: Path, name: str, rows: list[dict]) -> Path:
    d = tmp_path / name
    d.mkdir()
    p = d / "cells.jsonl.gz"
    p.write_bytes(gzip.compress("\n".join(json.dumps(r) for r in rows).encode()))
    return p


@pytest.mark.integration
def test_the_plan_stage_load_leaves_canonical_fact_reasons_and_protection_unchanged(
    conn, isolated_database_url, tmp_path, monkeypatch
):
    from typer.testing import CliRunner

    from scrooner_pipeline.common.config import settings
    from scrooner_pipeline.jobs import cells as cells_job
    from scrooner_pipeline.normalizer import cell_loader as cl

    one = lambda sql, p=(): conn.execute(sql, p).fetchone()[0]  # noqa: E731
    cid = one(
        "insert into core.company (cik, company_name) values ('0000000001', 'PLAN TEST') returning id"
    )
    conn.execute(
        "insert into core.unit (unit_name) values ('usd') on conflict do nothing"
    )
    uid = one("select id from core.unit where unit_name = 'usd'")
    conn.execute(
        "insert into analytics.canonical_concept (name, statement, combination_mode) "
        "values ('capex_resolved', 'cash_flow', 'first_match') on conflict (name) do nothing"
    )
    pid = one(
        "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
        "values (%s, '2024-01-01', '2024-04-02', 'duration', 2024, 'Q1') returning id",
        (cid,),
    )
    fid = one(
        "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) "
        "values (%s, '0000000001-24-000001', '10-Q', '2024-05-01', '2024-04-02') returning id",
        (cid,),
    )
    conn.execute(
        "insert into core.concept (taxonomy, tag) values ('us-gaap', 'PaymentsToAcquirePropertyPlantAndEquipment') "
        "on conflict do nothing"
    )
    coid = one(
        "select id from core.concept where tag = 'PaymentsToAcquirePropertyPlantAndEquipment'"
    )
    raw = one(
        "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status, fetched_at) "
        "values ('0000000001', 'test://x', 'abc', 'test/x', 200, now()) returning id"
    )
    conn.execute(
        "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_derived, "
        "is_authoritative, raw_object_id) values (%s, %s, %s, %s, %s, 100, false, true, %s)",
        (cid, coid, uid, pid, fid, raw),
    )
    conn.commit()
    blank = {"state": "defect", "value": None, "unit": None, "accession": None, "tag": None,
             "reason_code": "hybrid_gap_unresolved", "reason_text": "not printed", "defect_class": "period",
             "owner": "period_engineer"}  # fmt: skip
    # an earlier applied, protected write: rows in all three tables
    first = _file(tmp_path, "first", [
        _cell(cid),
        _cell(cid, period_start="2024-04-03", period_end="2024-07-02", **blank),
    ])  # fmt: skip
    cl.load(conn, "capex_da_cash_debt", [first], apply=True, protect=True)
    before = _snapshot(conn)
    assert all(before[t] for t in TABLES[:3]), before
    # the plan: a changed value, a new valued key with a new period, a new TP blank, the old blank now valued
    second = _file(tmp_path, "second", [
        _cell(cid, value="250"),
        _cell(cid, period_start="2024-04-03", period_end="2024-07-02", value="7", source_fact_ids=[]),
        _cell(cid, period_start="2023-10-01", period_end="2023-12-31", value="5"),
        _cell(cid, period_grain="TP", period_start="2024-01-01", period_end="2024-07-02", **blank),
    ])  # fmt: skip
    conn.commit()
    monkeypatch.setattr(settings, "database_url", isolated_database_url)
    monkeypatch.delenv("SCROONER_LOAD_DATABASE_URL", raising=False)
    flags = ["--plan", "--protect"]
    res = CliRunner().invoke(
        cells_job.app,
        [
            "load",
            str(second),
            "--family",
            "capex_da_cash_debt",
            *flags,
            "--statement-timeout",
            "10min",
            "--report",
            str(tmp_path / "write-capex_da_cash_debt.json"),
        ],  # fmt: skip
    )
    assert res.exit_code == 0, res.output + repr(res.exception)
    report = json.loads((tmp_path / "write-capex_da_cash_debt.json").read_text())
    assert (
        report["companies"] == 1
    )  # the company was planned (bound, resolved, written, rolled back)
    conn.rollback()
    assert _snapshot(conn) == before
