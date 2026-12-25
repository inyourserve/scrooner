"""fsn_store/handoff.py: what the nightly did not finish becomes orchestrator events (DB test on Postgres 16:
SCROONER_TEST_DATABASE_URL, throwaway copy; migrations 0135/0136 from db/migrations)."""

import json
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.fsn_store import handoff

DB = Path(__file__).parents[2] / "db"


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute("drop schema if exists ops, fsn cascade")
        c.execute((DB / "migrations/0135_exception_queue.sql").read_text())
        c.execute((DB / "migrations/0136_pipeline_event_work_items.sql").read_text())
        c.execute("create schema fsn; create table fsn.filing (id bigint primary key, cik text, accession text)")
        c.execute("insert into fsn.filing values (1, '0000000001', 'A-LOADED')")
        c.commit()
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        yield c


def report(tmp_path):
    p = tmp_path / "nightly.json"
    p.write_text(
        json.dumps(
            {
                "fsn_set": "edgar-2026-11-29",
                "filings": [
                    {"cik": "0000000001", "accession": "A-LOADED"},  # loaded: not a leftover
                    {"cik": "0000000001", "accession": "A-DEFERRED"},
                    {"cik": "0000000002", "accession": "B-DEFERRED"},
                ],
            }
        )
    )
    return p


def events(conn):
    return conn.execute(
        "select cik, cause, versions from ops.pipeline_event order by cik, id"
    ).fetchall()


def test_unloaded_and_pilot_leftovers_become_events_and_a_rerun_adds_none(conn, tmp_path):
    left = tmp_path / "left.txt"
    left.write_text("0000000003,0000000004")
    r = handoff.run(conn, report(tmp_path), left)
    assert r["unloaded_filings"] == 2 and r["new_events"] == 4
    ev = events(conn)
    assert ("0000000001", "new_filing", {"accessions": ["A-DEFERRED"], "from_stage": 1}) in ev
    assert ("0000000002", "new_filing", {"accessions": ["B-DEFERRED"], "from_stage": 1}) in ev
    assert any(e[0] == "0000000003" and e[2]["from_stage"] == 2 for e in ev)
    assert handoff.run(conn, report(tmp_path), left)["new_events"] == 0  # idempotent
    assert len(events(conn)) == 4


def test_a_fully_loaded_night_emits_nothing(conn, tmp_path):
    p = tmp_path / "n.json"
    p.write_text(json.dumps({"fsn_set": "s", "filings": [{"cik": "0000000001", "accession": "A-LOADED"}]}))
    assert handoff.run(conn, p, None)["new_events"] == 0
    assert events(conn) == []
