"""ops.certify_request.status sync (migration 0138) on Postgres 16 (SCROONER_TEST_DATABASE_URL, throwaway copy)."""

import json
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb
from scrooner_pipeline.orchestrator import certify_status

DB = Path(__file__).parents[2] / "db"
A, B, C = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("drop schema if exists ops cascade")
        c.execute((DB / "migrations/0135_exception_queue.sql").read_text())
        c.execute((DB / "migrations/0136_pipeline_event_work_items.sql").read_text())
        c.execute((DB / "migrations/0138_certify_request_status.sql").read_text())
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


def _git(cwd, *args):
    import subprocess

    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _registry_repo(tmp_path):
    """A repo whose registry gained BA (commit 1) then CRAC (commit 2); returns (repo, sha1, sha2)."""
    repo = tmp_path / "repo"
    reg = repo / certify_status.REGISTRY
    reg.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(repo))
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        _git(repo, "config", k, v)
    reg.write_text(f"ticker,date,verdict,coverage_sha256\nBA,2026-11-29,PASS,{A}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "BA")
    s1 = _git(repo, "log", "-1", "--format=%h")
    reg.write_text(reg.read_text() + f"CRAC,2026-12-21,PASS,{B}\n")
    _git(repo, "commit", "-q", "-am", "CRAC")
    return repo, s1, _git(repo, "log", "-1", "--format=%h")


def test_registry_commit_is_the_commit_that_wrote_the_row_and_unknown_in_a_shallow_clone(tmp_path):
    """2026-12-21: the orchestrator report's shallow checkout stamped every verdict_commit with the newest main sha
    (ETS/LKSP read fa0ec252, their row came in b742be713). Full history: the writing commit; shallow: None."""
    repo, s1, s2 = _registry_repo(tmp_path)
    assert certify_status.registry_commit(repo, certify_status.REGISTRY, "BA", "PASS", A) == s1
    assert certify_status.registry_commit(repo, certify_status.REGISTRY, "CRAC", "PASS", B) == s2
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    assert certify_status.is_shallow(shallow) and not certify_status.is_shallow(repo)
    assert certify_status.registry_commit(shallow, certify_status.REGISTRY, "BA", "PASS", A) is None


def test_shallow_sync_keeps_a_known_commit_and_a_full_sync_corrects_it(conn, tmp_path):
    repo, s1, s2 = _registry_repo(tmp_path)
    shallow = tmp_path / "shallow"
    _git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow))
    file_req(conn, "BA", A)
    file_req(conn, "CRAC", B)
    reg = repo / certify_status.REGISTRY
    commits = lambda: dict(conn.execute("select ticker, verdict_commit from ops.certify_request").fetchall())  # noqa: E731
    certify_status.sync(conn, reg, shallow)
    assert status(conn) == {("BA", "a"): "verdict_pass", ("CRAC", "b"): "verdict_pass"}
    assert commits() == {"BA": None, "CRAC": None}  # never the grafted HEAD
    certify_status.sync(conn, reg, repo)
    assert commits() == {"BA": s1, "CRAC": s2}
    certify_status.sync(conn, reg, shallow)  # a later shallow run keeps them
    assert commits() == {"BA": s1, "CRAC": s2}
    # a corrected verdict on the same coverage: the old commit is not carried over to the new verdict
    reg.write_text(reg.read_text() + f"CRAC,2026-12-22,FAIL,{B}\n")
    certify_status.sync(conn, reg, shallow)
    assert status(conn)[("CRAC", "b")] == "verdict_fail" and commits()["CRAC"] is None


def _stage5(conn, sha):
    conn.execute(
        "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, detail) "
        "select min(id), 5, 'certify', 'done', 0, %s from ops.work_item",
        (Jsonb({"decision": "PASS", "coverage_sha256": sha}),),
    )


def _stage5_detail(conn):
    return conn.execute("select detail from ops.work_item_stage where stage = 5").fetchone()[0]


def _verdict_registry(tmp_path, verdict):
    p = tmp_path / "registry.csv"
    p.write_text(
        "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"
        f"BA,2026-11-29,{verdict},{A},s,7,0,0.348164,r\n"
    )
    return p


def test_a_fail_records_the_judges_reasons_on_the_stage_5_detail(conn, tmp_path):
    file_req(conn, "BA", A)
    _stage5(conn, A)
    (tmp_path / "certificates").mkdir()
    (tmp_path / "certificates" / f"BA-{A[:12]}.json").write_text(
        json.dumps(
            {
                "coverage_sha256": A,
                "gate": [
                    {"data_point": "revenue", "fiscal_year": "2020", "severity": "FAIL", "detail": "badge wrong"},
                    {"data_point": "capex", "fiscal_year": "2021", "severity": "INFO", "detail": "fine"},
                ],
                "cells": [
                    {"data_point": "revenue", "fiscal_year": "2020", "result": "MISMATCH", "detail": "same cell"},
                    {"data_point": "goodwill", "fiscal_year": "2019", "result": "MISMATCH", "detail": "filing prints 5"},
                    {"data_point": "inventory", "fiscal_year": "2019", "result": "SAMPLED", "detail": "x"},
                ],
                "draw_check": {
                    "read_cells": [
                        {"data_point": "interest_income", "fiscal_year": "2025", "verdict": "MISMATCH", "evidence": "a net line"}
                    ]
                },
            }
        )
    )
    certify_status.sync(conn, _verdict_registry(tmp_path, "FAIL"))
    detail = _stage5_detail(conn)
    assert detail["decision"] == "PASS"  # the gate's own result stays
    assert detail["judge"] == {
        "verdict": "FAIL",
        "reasons": [
            "interest_income 2025: filing read: a net line",
            "revenue 2020: badge wrong",
            "goodwill 2019: filing prints 5",
        ],
        "total": 3,
        "source": f"certificates/BA-{A[:12]}.json",
    }
    # the approver corrects the verdict: the reasons go
    certify_status.sync(conn, _verdict_registry(tmp_path, "PASS"))
    assert "judge" not in _stage5_detail(conn)


def test_a_fail_without_a_certificate_states_the_registry_numbers(conn, tmp_path):
    file_req(conn, "BA", A)
    _stage5(conn, A)
    certify_status.sync(conn, _verdict_registry(tmp_path, "FAIL"))
    assert _stage5_detail(conn)["judge"]["reasons"] == [
        "no certificate JSON committed; 0 error(s) in 7 drawn cells, 95% upper bound 0.348164"
    ]


def test_reasons_never_land_on_a_stage_run_for_another_coverage_file(conn, tmp_path):
    file_req(conn, "BA", A)
    _stage5(conn, B)
    certify_status.sync(conn, _verdict_registry(tmp_path, "FAIL"))
    assert "judge" not in _stage5_detail(conn)
