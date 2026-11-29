"""ops.certify_request.status sync (migration 0138) on Postgres 16 (SCROONER_TEST_DATABASE_URL, throwaway copy)."""

from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.orchestrator import certify_status

DB = Path(__file__).parents[2] / "db"
A, B, C = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("drop schema if exists ops cascade")
        c.execute((DB / "pending/0135_exception_queue.sql").read_text())
        c.execute((DB / "pending/0136_pipeline_event_work_items.sql").read_text())
        c.execute((DB / "pending/0138_certify_request_status.sql").read_text())
        c.execute("insert into ops.pipeline_event (cik, cause, versions, versions_hash, source) values ('1','new_filing','{}','" + "0" * 64 + "','t')")
        c.execute("insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) values ('1', 1, '{new_filing}', '{}', '" + "0" * 64 + "')")
        yield c


def file_req(conn, ticker, sha, judge="j"):
    conn.execute(
        "insert into ops.certify_request (work_item_id, ticker, coverage_sha256, judge_version) "
        "select min(id), %s, %s, %s from ops.work_item",
        (ticker, sha, judge),
    )


def registry(tmp_path, *rows):
    p = tmp_path / "registry.csv"
    p.write_text("ticker,date,verdict,coverage_sha256\n" + "".join(f"{t},{d},{v},{s}\n" for t, d, v, s in rows))
    return p


def status(conn):
    return {(t, s[0]): st for t, s, st in conn.execute("select ticker, coverage_sha256, status from ops.certify_request")}


def test_new_request_is_open_and_verdicts_and_supersession_follow_the_registry(conn, tmp_path):
    file_req(conn, "BA", A)
    file_req(conn, "CRWD", B)
    file_req(conn, "MO", A)  # old coverage, never judged
    file_req(conn, "MO", C)  # newer coverage for the same ticker
    file_req(conn, "XX", C)
    reg = registry(tmp_path, ("BA", "2026-11-29", "PASS", A), ("CRWD", "2026-11-29", "FAIL", B), ("MO", "2026-11-22", "PASS", C))
    counts = certify_status.sync(conn, reg)
    assert counts == {"verdict_pass": 2, "verdict_fail": 1, "superseded": 1, "open": 1}
    assert status(conn) == {("BA", "a"): "verdict_pass", ("CRWD", "b"): "verdict_fail", ("MO", "a"): "superseded", ("MO", "c"): "verdict_pass", ("XX", "c"): "open"}
    assert conn.execute("select verdict_at::date::text from ops.certify_request where ticker='CRWD'").fetchone()[0] == "2026-11-29"
    assert certify_status.sync(conn, reg) == counts  # idempotent


def test_verdict_survives_a_newer_request_and_open_row_without_verdict_stays_open(conn, tmp_path):
    file_req(conn, "BA", A)
    file_req(conn, "BA", B)
    reg = registry(tmp_path, ("BA", "2026-11-29", "PASS", A))
    certify_status.sync(conn, reg)
    assert status(conn) == {("BA", "a"): "verdict_pass", ("BA", "b"): "open"}


def test_check_constraint_refuses_a_verdict_without_a_date(conn):
    file_req(conn, "BA", A)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update ops.certify_request set status = 'verdict_pass'")
