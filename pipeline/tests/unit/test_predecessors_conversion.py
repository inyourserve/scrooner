"""onboarding/predecessors: a Form 15 from a registrant converted to an LLC is queued for a reader (Navient shape),
from the SEC submissions or, with --from-db, from stored data with no SEC request."""

from __future__ import annotations

import csv

import psycopg
import pytest

from scrooner_pipeline.onboarding import predecessors as p

NAVI = "0001593538"


def _f(form, filed, acc=None, period=""):
    return {
        "accessionNumber": acc or f"{form}-{filed}",
        "form": form,
        "filingDate": filed,
        "reportDate": period,
    }


FILINGS = [
    _f("10-Q", "2026-08-07", period="2026-06-30"),
    _f("POSASR", "2026-10-29", "a"),
    _f("S-8 POS", "2026-10-29", "b"),
    _f("15-12G", "2026-10-29", "0001193125-26-437020"),
    # the converted subsidiary goes on filing for its debt
    _f("10-Q", "2026-10-30", period="2026-09-30"),
]


@pytest.mark.unit
def test_navient_is_queued_and_nothing_is_proposed():
    rows, queue = p.detect_company(
        3388,
        NAVI,
        lambda c: FILINGS,
        lambda c, a: "",
        ["NAVIENT CORP"],
        current_name="Navient LLC",
    )
    assert rows == []
    (item,) = queue
    assert item["reason"] == "form15_converted_entity" and item["company_id"] == 3388
    assert (
        "0001193125-26-437020" in item["detail"]
        and "2 registration withdrawals" in item["detail"]
    )


@pytest.mark.unit
def test_not_queued_without_each_part_of_the_shape():
    navi = ["NAVIENT CORP"]
    no_form15 = [f for f in FILINGS if f["form"] != "15-12G"]
    assert p.converted_entity(no_form15, "Navient LLC", navi) is None
    assert p.converted_entity(FILINGS, "Navient Corp", navi) is None  # not converted
    assert (
        p.converted_entity(FILINGS, "DyTb, LLC", ["DyTb Partners, L.P."]) is None
    )  # was never a corporation
    assert p.converted_entity(FILINGS, "Navient LLC", []) is None
    assert p.converted_entity(FILINGS, "Old Partners, L.P.", navi)


@pytest.mark.integration
def test_from_db_reads_stored_data_only(isolated_database_url, tmp_path, monkeypatch):
    with psycopg.connect(isolated_database_url) as conn:
        cid = conn.execute(
            "insert into core.company (cik, company_name) values (%s, 'Navient LLC') returning id",
            (NAVI,),
        ).fetchone()[0]
        conn.execute(
            "insert into raw.company_universe (cik, ticker, company_name) values (%s, 'NAVI', 'NAVIENT CORP'), "
            "('0002111860', 'XTND', 'Xtend AI Robotics, Inc.')",
            (NAVI,),
        )
        conn.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment) "
            "values (%s, 'f15', '15-12G', '2026-10-29', false)",
            (cid,),
        )
        conn.execute(
            "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url) values "
            "(%s, 'sp', 'S-8 POS', '2026-10-29', 'u'), ('0002111860', 'n', '8-K12B', '2026-09-03', 'u')",
            (NAVI,),
        )
    monkeypatch.setenv("SCROONER_DATABASE_URL", isolated_database_url)

    def no_sec(*a, **k):
        raise AssertionError("SEC client built in --from-db mode")

    from scrooner_pipeline.fsn_store import edgar_fetch

    monkeypatch.setattr(edgar_fetch, "EdgarClient", no_sec)
    assert (
        p.main(
            ["--from-db", "--ciks", f"{NAVI},0002111860", "--out-dir", str(tmp_path)]
        )
        == 0
    )
    queue = list(csv.DictReader((tmp_path / "review_queue.csv").open()))
    assert [(q["cik"], q["company_id"], q["reason"]) for q in queue] == [
        (NAVI, str(cid), "form15_converted_entity"),
        ("0002111860", "", "successor_notice_without_predecessor_cik"),
    ]
    assert "1 registration withdrawals" in queue[0]["detail"]


@pytest.mark.unit
def test_cli_needs_one_input_mode(tmp_path):
    for argv in (
        [],
        ["--from-db"],
        ["--ciks", "1"],
        ["--from-db", "--ciks", "1", "--company-ids", "1"],
    ):
        with pytest.raises(SystemExit):
            p.main(argv + ["--out-dir", str(tmp_path)])
