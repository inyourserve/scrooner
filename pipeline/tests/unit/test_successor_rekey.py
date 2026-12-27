"""Re-key to a successor registrant (onboarding/rekey.py), Navient shape: old CIK 0001593538 becomes a predecessor to
2026-09-30, and what the old LLC files for itself afterwards never loads under the company."""

from __future__ import annotations

import json
from datetime import date

import psycopg
import pytest

from scrooner_pipeline.common.replace_guard import ReplaceWouldDropCells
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


UNIVERSE, SHARDS = rekey.COHORT_FILES


def _tree(tmp_path, cid: int, universe=None, shards=None):
    """A working tree holding the two cohort files; the company is in the universe under its old CIK."""
    root = tmp_path / "repo"
    head = "rank,company_id,cik,ticker,name\n"
    mine = f"1,7,0000000007,AAA,A Co\r\n2,{cid},{OLD},NAVI,Navient LLC\r\n"
    for name, body in (
        (UNIVERSE, universe or mine),
        (SHARDS, shards or "1,7,0000000007,AAA,A Co\n"),
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        rekey._write(root / name, head + body)
    return root


def _plan(conn, cid: int, root, new=NEW):
    return rekey.plan(
        conn, cid, new, "Navient Holdings, Inc.", *WINDOW, "8-K", repo_root=root
    )


def _rekey(conn, cid: int, tmp_path) -> None:
    root = _tree(tmp_path, cid)
    rekey.apply(conn, _plan(conn, cid, root), tmp_path, root)


@pytest.mark.integration
def test_plan_writes_nothing_and_apply_keeps_the_company_id(conn, tmp_path):
    cid = _navient(conn)
    root = _tree(tmp_path, cid)
    before_files = [rekey._read(root / f) for f in rekey.COHORT_FILES]
    report = _plan(conn, cid, root)
    assert f"-2,{cid},{OLD},NAVI" in report["files_diff"]
    assert f"+2,{cid},{NEW},NAVI" in report["files_diff"]
    assert [rekey._read(root / f) for f in rekey.COHORT_FILES] == before_files
    assert report["rows_to_rekey"] == {"analytics.company_tag_map": 1}
    assert conn.execute("select cik from core.company").fetchall() == [(OLD,)]
    assert not conn.execute("select 1 from core.company_history_source").fetchall()
    rekey.apply(conn, report, tmp_path, root)
    # only the company's CIK changed, line endings kept, and the old CIK is in neither file
    assert rekey._read(root / UNIVERSE) == before_files[0].replace(OLD, NEW)
    assert rekey._read(root / SHARDS) == before_files[1]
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
    root = _tree(tmp_path, cid)
    args = ("Navient Holdings, Inc.", *WINDOW, "8-K", root)
    pending = rekey.plan(conn, cid, rekey.PENDING, *args)
    with pytest.raises(rekey.Refused, match="real CIK"):
        rekey.apply(conn, pending, tmp_path, root)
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


def _state(conn, root):
    return (
        conn.execute("select cik from core.company order by id").fetchall(),
        conn.execute("select count(*) from core.company_history_source").fetchone()[0],
        [rekey._read(root / f) for f in rekey.COHORT_FILES],
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "files, match",
    [
        # the old CIK would survive the rewrite, so a job run from this tree would still build its directory
        ({"shards": f"9,8,{OLD},NAVI,Navient LLC\n"}, "still carries the old cik"),
        ({"shards": "9,{cid},0000000009,NAVI,x\n"}, "is stale: company"),
        ({"shards": f"9,8,{NEW},NAVI,x\n"}, "listed under company_id 8"),
        ({"universe": "1,7,0000000007,AAA,A Co\n"}, "is not listed"),
    ],
)
def test_apply_refuses_unless_the_old_cik_is_gone_from_the_cohort_files(
    conn, tmp_path, files, match
):
    cid = _navient(conn)
    report = _plan(conn, cid, _tree(tmp_path, cid))
    stale = _tree(
        tmp_path / "stale",
        cid,
        **{k: v.replace("{cid}", str(cid)) for k, v in files.items()},
    )
    before = _state(conn, stale)
    with pytest.raises(rekey.Refused, match=match):
        _plan(conn, cid, stale)
    with pytest.raises(rekey.Refused, match=match):
        rekey.apply(conn, report, tmp_path, stale)  # went stale after the dry run
    assert _state(conn, stale) == before


@pytest.mark.integration
def test_apply_checks_what_is_on_disk_and_puts_the_files_back(
    conn, tmp_path, monkeypatch
):
    cid = _navient(conn)
    root = _tree(tmp_path, cid)
    report = _plan(conn, cid, root)
    before = _state(conn, root)
    with monkeypatch.context() as m:
        m.setattr(rekey, "_write", lambda path, text: None)  # the write does not take
        with pytest.raises(rekey.Refused, match="still carries the old cik"):
            rekey.apply(conn, report, tmp_path, root)
    assert _state(conn, root) == before
    conn.execute("update core.company set cik = '0000000001'")  # the database moved
    with pytest.raises(rekey.Refused, match="changed since the plan"):
        rekey.apply(conn, report, tmp_path, root)
    assert _state(conn, root)[1:] == before[1:]
    with pytest.raises(rekey.Refused, match="not found"):
        _plan(conn, cid, tmp_path / "nowhere")


def _stored(conn, cid: int, *rows) -> None:
    for accession, cik, period in rows:
        conn.execute(
            "insert into fsn.filing (accession, company_id, cik, form, period, fsn_set) "
            "values (%s, %s, %s, '10-Q', %s, 't')",
            (accession, cid, cik, period),
        )


def _full_load(conn, directory):
    return load.load_company(
        conn,
        directory,
        loader_commit="c1",
        force=True,
        predecessors=_db_predecessors(conn),
    )


def _held(conn, cid: int) -> list[str]:
    return [
        a
        for (a,) in conn.execute(
            "select accession from fsn.filing where company_id = %s order by 1", (cid,)
        )
    ]


@pytest.mark.integration
def test_a_full_load_of_the_old_cik_directory_never_deletes_the_successors_filings(
    conn, tmp_path
):
    cid = _navient(conn)
    _rekey(conn, cid, tmp_path)
    # the successor's own filings (one inside the predecessor window), and the predecessor's filings
    _stored(
        conn,
        cid,
        ("new-inside", NEW, "2026-09-30"),
        ("new-after", NEW, "2026-12-31"),
        ("old-later", OLD, "2026-12-31"),  # outside the window: not this load's either
        (ACC, OLD, "2026-06-30"),
    )
    old_dir = _company_dir(tmp_path / "old", cik=OLD, period="20260630")
    for _ in range(2):  # a repeated full reload replaces its own row, never twice
        got = _full_load(conn, old_dir)
        assert got["filings_deleted"] == 1
        assert _held(conn, cid) == sorted([ACC, "new-after", "new-inside", "old-later"])
    assert conn.execute(
        "select count(*) from fsn.value v join fsn.filing f on f.id = v.filing_id "
        "where f.accession = %s",
        (ACC,),
    ).fetchone()[0]


@pytest.mark.integration
def test_a_full_load_of_the_successors_directory_keeps_the_predecessors_filings(
    conn, tmp_path
):
    cid = _navient(conn)
    _rekey(conn, cid, tmp_path)
    _stored(conn, cid, ("old-kept", OLD, "2015-12-31"), (ACC, NEW, "2026-12-31"))
    got = _full_load(conn, _company_dir(tmp_path / "new", cik=NEW, period="20261231"))
    assert got["filings_deleted"] == 1
    assert _held(conn, cid) == sorted([ACC, "old-kept"])


@pytest.mark.integration
@pytest.mark.parametrize("filer", [OLD, NEW])
def test_an_owned_filing_the_directory_no_longer_carries_stops_the_load(
    conn, tmp_path, filer
):
    cid = _navient(conn)
    _rekey(conn, cid, tmp_path)
    _stored(conn, cid, ("gone", filer, "2015-12-31"), ("early", filer, "2014-03-31"))
    directory = _company_dir(tmp_path / "d", cik=filer, period="20260630")
    with pytest.raises(ReplaceWouldDropCells, match="2015-12-31:1, 2014-03-31:1"):
        _full_load(conn, directory)
    assert _held(conn, cid) == ["early", "gone"]
    # no date excuses a loss: the filing before the data window stops the load too
    conn.execute("delete from fsn.filing where accession = 'gone'")
    with pytest.raises(ReplaceWouldDropCells, match="2014-03-31:1"):
        _full_load(conn, directory)
    conn.execute("delete from fsn.filing where accession = 'early'")
    _full_load(conn, directory)
    assert _held(conn, cid) == [ACC]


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
