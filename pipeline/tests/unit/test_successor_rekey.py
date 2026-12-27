"""Re-key to a successor registrant (onboarding/rekey.py), Navient shape: old CIK 0001593538 becomes a predecessor to
2026-09-30, and what the old LLC files for itself afterwards never loads under the company."""

from __future__ import annotations

import json
from datetime import date

import psycopg
import pytest

from scrooner_pipeline.company_master import status as st
from scrooner_pipeline.fsn_store import load
from scrooner_pipeline.jobs.fsn import _db_predecessors
from scrooner_pipeline.normalizer import identity
from scrooner_pipeline.onboarding import rekey
from tests.unit.test_fsn_store import ACC, _company_dir

OLD, NEW = "0001593538", "0009999999"
WINDOW = (date(2014, 1, 1), date(2026, 9, 30))


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        yield c


def _navient(conn) -> int:
    cid = conn.execute(
        "insert into core.company (cik, company_name) values (%s, 'Navient LLC') returning id",
        (OLD,),
    ).fetchone()[0]
    concept = conn.execute(
        "select id from analytics.canonical_concept limit 1"
    ).fetchone()[0]
    conn.execute(
        "insert into analytics.company_tag_map (company_id, cik, taxonomy, tag, stmt, decision, canonical_concept_id, "
        "era_from, decided_by, rule_id) values (%s, %s, 'us-gaap', 'Assets', 'BS', 'concept', %s, '2015-01-01', "
        "'structure', 'company_tag_map.library@1')",
        (cid, OLD, concept),
    )
    return cid


def _rekey(conn, cid: int, tmp_path) -> None:
    rekey.apply(
        conn,
        rekey.plan(conn, cid, NEW, "Navient Holdings, Inc.", *WINDOW, "8-K"),
        tmp_path,
    )


@pytest.mark.integration
def test_plan_writes_nothing_and_apply_keeps_the_company_id(conn, tmp_path):
    cid = _navient(conn)
    report = rekey.plan(conn, cid, NEW, "Navient Holdings, Inc.", *WINDOW, "8-K")
    assert report["rows_to_rekey"] == {"analytics.company_tag_map": 1}
    assert conn.execute("select cik from core.company").fetchall() == [(OLD,)]
    assert not conn.execute("select 1 from core.company_history_source").fetchall()
    rekey.apply(conn, report, tmp_path)
    assert conn.execute(
        "select id, cik, company_name from core.company"
    ).fetchall() == [(cid, NEW, "Navient Holdings, Inc.")]
    assert conn.execute(
        "select company_id, source_cik, relation, valid_to from core.company_history_source"
    ).fetchall() == [(cid, OLD, "predecessor", WINDOW[1])]
    assert conn.execute("select cik from analytics.company_tag_map").fetchall() == [
        (NEW,)
    ]
    saved = json.loads((tmp_path / f"rekey_before_{cid}.json").read_text())
    assert saved["core.company"]["cik"] == [OLD, NEW]


@pytest.mark.integration
def test_refusals(conn, tmp_path):
    cid = _navient(conn)
    args = ("Navient Holdings, Inc.", *WINDOW, "8-K")
    pending = rekey.plan(conn, cid, rekey.PENDING, *args)
    with pytest.raises(rekey.Refused, match="real CIK"):
        rekey.apply(conn, pending, tmp_path)
    with pytest.raises(rekey.Refused, match="10 digits"):
        rekey.plan(conn, cid, "123", *args)
    other = conn.execute(
        "insert into core.company (cik, company_name) values (%s, 'dup') returning id",
        (NEW,),
    ).fetchone()[0]
    with pytest.raises(rekey.Refused, match="two companies"):
        rekey.plan(conn, cid, NEW, *args)
    conn.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, valid_to, "
        "reason) values (%s, %s, 'predecessor', 'x', '2014-01-01', '2015-01-01', 't')",
        (other, OLD),
    )
    with pytest.raises(rekey.Refused, match="already is a predecessor"):
        rekey.plan(conn, cid, "0008888888", *args)


@pytest.mark.integration
def test_a_later_filing_of_the_old_registrant_never_loads_under_the_company(
    conn, tmp_path
):
    cid = _navient(conn)
    _rekey(conn, cid, tmp_path)
    # the company's own stored filing must survive a directory that holds nothing of its own
    conn.execute(
        "insert into fsn.filing (accession, company_id, cik, form, period, fsn_set) "
        "values ('kept', %s, %s, '10-Q', '2026-12-31', 't')",
        (cid, NEW),
    )
    after = _company_dir(tmp_path / "after", cik=OLD, period="20261231")
    got = load.load_company(
        conn, after, loader_commit="c1", predecessors=_db_predecessors(conn)
    )
    assert got["skipped"] and got["outside_predecessor_window"] == 1
    assert conn.execute("select accession from fsn.filing").fetchall() == [("kept",)]
    assert not conn.execute("select 1 from fsn.value").fetchall()
    planned = load.plan(conn, after.parent, predecessors=_db_predecessors(conn))
    assert planned["totals"]["outside_predecessor_window"] == 1
    assert planned["companies"][OLD]["insert"] == []
    conn.autocommit = True
    inside = _company_dir(tmp_path / "inside", cik=OLD, period="20260930")
    load.load_company(
        conn, inside, loader_commit="c1", predecessors=_db_predecessors(conn)
    )
    assert conn.execute(
        "select company_id, cik from fsn.filing where accession = %s", (ACC,)
    ).fetchall() == [(cid, OLD)]


@pytest.mark.unit
def test_window_rule():
    w = {OLD: [(NEW, "20140101", "20260930")]}

    def out(period, aciks="", own=(), preds=w):
        sub = {"cik": "1593538", "period": period, "aciks": aciks}
        return load.after_predecessor_windows(preds, sub, set(own))

    assert out("20261031") and out("20131231") and out("")
    assert not out("20260930")
    assert not out(
        "20261231", aciks="9999999"
    )  # filed with the successor as co-registrant
    assert not out("20261231", own=[OLD])  # the old registrant is a company again
    assert not out("20261231", preds={})
    # FSN rounds a 52/53-week period to the month end (Marvell 2021-01-31, window to 01-30)
    assert not out("20210131", preds={OLD: [(NEW, "20140101", "20210130")]})


@pytest.mark.integration
def test_identity_routes_only_in_window_filings(conn, tmp_path, monkeypatch):
    cid = _navient(conn)
    _rekey(conn, cid, tmp_path)
    raw = conn.execute(
        "insert into raw.sec_submissions (cik, source_url, sha256, storage_path, http_status) "
        "values (%s, 'u', 'h', 'p', 200) returning id",
        (OLD,),
    ).fetchone()[0]
    filings = [
        {
            "accession_number": acc,
            "form": form,
            "filing_date": filed,
            "period_of_report": period,
            "is_amendment": False,
            "items": None,
        }
        for acc, form, filed, period in (
            ("in", "10-Q", date(2026, 8, 7), date(2026, 6, 30)),
            ("later", "10-K", date(2027, 2, 26), date(2026, 12, 31)),
            ("f15", "15-12G", date(2026, 10, 29), None),
        )
    ]
    monkeypatch.setattr(
        identity,
        "load_company_identity",
        lambda *a: {
            "cik": OLD,
            "company_name": "Navient LLC",
            "fiscal_year_end": "1231",
            "listings": [],
            "filings": filings,
            "raw_submission_id_by_filing": [(f, raw) for f in filings],
        },
    )
    identity.normalize_identity_for_cik(None, conn, OLD)
    assert conn.execute("select count(*) from core.company").fetchone()[0] == 1
    assert conn.execute("select accession_number from core.filing").fetchall() == [
        ("in",)
    ]


@pytest.mark.integration
def test_a_predecessors_form_15_does_not_delist_the_successor(conn, tmp_path):
    cid = _navient(conn)
    raw = conn.execute(
        "insert into raw.sec_submissions (cik, source_url, sha256, storage_path, http_status) "
        "values (%s, 'u', 'h', 'p', 200) returning id",
        (OLD,),
    ).fetchone()[0]
    conn.execute(
        "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment, raw_submission_id) "
        "values (%s, 'f15', '15-12G', '2026-10-29', false, %s)",
        (cid, raw),
    )
    assert cid in st._load_candidate_deregistrations(conn, [cid])
    _rekey(conn, cid, tmp_path)
    assert st._load_candidate_deregistrations(conn, [cid]) == {}
    assert st._load_latest_form15_dates(conn, [cid]) == {}
