"""One source CIK period belongs to one company (Dow Chemical 0000029915 -> Dow Inc only, ruling 2026-12-25):
the reviewed config, the loader's choice of owner, migration 0154 and the reassign job."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.fsn_store import load
from scrooner_pipeline.onboarding import history_reassign
from scrooner_pipeline.onboarding.history_apply import cross_company_overlaps

from tests.unit.test_fsn_store import ACC, _company_dir

ROOT = Path(__file__).resolve().parents[3]
SOURCES = ROOT / "data-team/47-fsn-store/company_history_sources.csv"
PENDING = ROOT / "pipeline/db/pending/0154_history_source_one_owner.sql"
TDCC, DOW, DD = "0000029915", "0001751788", "0001666700"


def _row(company_id, valid_to):
    return {"company_id": str(company_id), "source_cik": TDCC, "relation": "predecessor",
            "valid_from": "2014-01-01", "valid_to": valid_to}


@pytest.mark.unit
def test_reviewed_config_gives_each_source_period_to_one_company():
    rows = list(csv.DictReader(open(SOURCES)))
    assert cross_company_overlaps(rows) == []
    assert cross_company_overlaps([_row(1, "2017-06-30"), _row(2, "2018-12-31")]) != []


@pytest.mark.unit
def test_owner_follows_the_window_not_the_row_order():
    w = [(DD, "20140101", "20170630"), (DOW, "20170701", "20181231")]
    for order in (w, w[::-1]):
        assert load.history_owner({TDCC: order}, TDCC, "20161231") == DD
        assert load.history_owner({TDCC: order}, TDCC, "20181231") == DOW
    assert load.history_owner({TDCC: w}, TDCC, "20191231") is None
    with pytest.raises(ValueError, match="claimed by"):
        load.history_owner({TDCC: [(DD, "20140101", "20170630"), (DOW, "20140101", "20181231")]}, TDCC, "20161231")


def _companies(conn) -> tuple[int, int]:
    got = [
        conn.execute("insert into core.company (cik, company_name) values (%s, %s) returning id", (c, n)).fetchone()[0]
        for c, n in ((DD, "DD TEST"), (DOW, "DOW TEST"))
    ]
    conn.commit()
    return got[0], got[1]


def _history(conn, company_id: int, valid_to: str) -> None:
    conn.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, "
        "valid_to, reason) values (%s, %s, 'predecessor', 'Dow Chemical Co', '2014-01-01', %s, 'test')",
        (company_id, TDCC, valid_to),
    )


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        for name in ("0130_cell_display_state", "0140_shown_cell_badges"):  # live, not yet in migrations/
            c.execute((ROOT / f"pipeline/db/pending/{name}.sql").read_text())
        c.commit()
        yield c


@pytest.mark.integration
def test_loader_files_a_predecessor_filing_under_the_window_owner(conn, tmp_path):
    from scrooner_pipeline.jobs.fsn import _db_predecessors

    dd, dow = _companies(conn)
    # DuPont's window is inserted first and ends before the filing's period (2026-06-30)
    _history(conn, dd, "2017-06-30")
    conn.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, "
        "valid_to, reason) values (%s, %s, 'predecessor', 'Dow Chemical Co', '2017-07-01', '2026-12-31', 'test')",
        (dow, TDCC),
    )
    conn.commit()
    d = _company_dir(tmp_path, cik=TDCC)
    # loaded from DuPont's directory: the filing still goes to the company whose window holds its period
    d = d.rename(d.parent / DD)
    manifest = (d / "manifest.json").read_text().replace(TDCC, DD)
    (d / "manifest.json").write_text(manifest)
    load.load_company(conn, d, loader_commit="c1", predecessors=_db_predecessors(conn))
    conn.commit()
    assert conn.execute("select company_id from fsn.filing where accession = %s", (ACC,)).fetchone()[0] == dow
    assert conn.execute("select distinct company_id from fsn.value").fetchall() == [(dow,)]


@pytest.mark.integration
def test_0154_refuses_a_stored_and_a_new_cross_company_overlap(conn):
    dd, dow = _companies(conn)
    _history(conn, dd, "2017-06-30")
    _history(conn, dow, "2018-12-31")  # 0121 accepts it
    conn.commit()
    sql = PENDING.read_text()
    with pytest.raises(psycopg.errors.RaiseException, match="fix the rows first"):
        conn.execute(sql)
    conn.rollback()
    conn.execute("delete from core.company_history_source where company_id = %s", (dd,))
    conn.execute(sql)
    conn.commit()
    with pytest.raises(psycopg.errors.RaiseException, match="already belongs to another company"):
        _history(conn, dd, "2017-06-30")
    conn.rollback()


@pytest.mark.integration
def test_reassign_dry_run_writes_nothing_and_apply_moves_the_filing(conn, tmp_path):
    dd, dow = _companies(conn)
    _history(conn, dd, "2017-06-30")
    _history(conn, dow, "2018-12-31")
    fid = conn.execute(
        "insert into fsn.filing (accession, company_id, cik, form, period, fy, fp, fye, filed, accepted, "
        "amendment, prevrpt, aciks, fsn_set, src_sha256) values ('a-1', %s, %s, '10-K', '2016-12-31', 2016, 'FY', "
        "'1231', %s, '2017-02-09', false, false, '{}', '2017q1', 'x') returning id",
        (dd, TDCC, date(2017, 2, 9)),
    ).fetchone()[0]
    tag = conn.execute("insert into fsn.tag (tag, version, custom, abstract) values ('Assets', 'v', false, false) "
                       "returning id").fetchone()[0]
    dim = conn.execute("insert into fsn.dim (dimh, segt) values ('0x00000000', false) "
                       "on conflict (dimh) do update set segt = false returning id").fetchone()[0]
    conn.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, value) "
        "values (%s, %s, %s, '2016-12-31', 0, 'USD', %s, 0, 5)",
        (fid, dd, tag, dim),
    )
    conn.commit()
    rows = [_row(dow, "2018-12-31")]

    conn.read_only = True
    report = history_reassign.plan(conn, rows, TDCC)
    conn.rollback()
    conn.read_only = False
    assert [(m["from"], m["to"]) for m in report["filings_to_move"]] == [(dd, dow)]
    assert report["values_to_move"] == 1 and report["history_rows_to_delete"] == [(dd, "2014-01-01", "2017-06-30")]

    history_reassign.apply(conn, report, tmp_path)
    conn.commit()
    assert conn.execute("select company_id from fsn.filing where id = %s", (fid,)).fetchone()[0] == dow
    assert conn.execute("select company_id from fsn.value where filing_id = %s", (fid,)).fetchone()[0] == dow
    assert conn.execute("select array_agg(company_id) from core.company_history_source").fetchone()[0] == [dow]
    assert (tmp_path / f"history_before_{TDCC}.json").exists()
    assert history_reassign.plan(conn, rows, TDCC)["filings_to_move"] == []
