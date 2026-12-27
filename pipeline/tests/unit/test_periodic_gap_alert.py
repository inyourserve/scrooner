"""The standing check: indexed periodic reports that never reached core.filing (operations.load_periodic_gaps)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

from scrooner_pipeline.operations import (
    load_operational_snapshot,
    load_periodic_gaps,
    periodic_gap_alert,
    snapshot_as_dict,
)

pytestmark = pytest.mark.integration
TODAY = date(2026, 12, 27)


def _company(conn, cik: str, status: str = "active") -> int:
    return conn.execute(
        "insert into core.company (cik, company_name, status) values (%s, 'CO', %s) returning id", (cik, status)
    ).fetchone()[0]


def _listed(conn, cik: str, n: int = 1, form: str = "10-Q", days_ago: int = 10, today: date = TODAY) -> str:
    accession = f"{cik}-26-{n:06d}"
    conn.execute(
        "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url)"
        " values (%s, %s, %s, %s, 'u')",
        (cik, accession, form, today - timedelta(days=days_ago)),
    )
    return accession


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        yield c


def test_true_misses_alert_and_blind_spot_items_are_listed_apart(conn):
    _company(conn, "0000000061")
    miss = _listed(conn, "0000000061")
    _listed(conn, "0000000061", 2, form="20-F")
    _listed(conn, "0000000061", 3, form="8-K")  # not periodic
    _listed(conn, "0000000061", 4, days_ago=3)  # not older than 3 days
    _listed(conn, "0000000061", 5, days_ago=118)  # before the 2026-09-01 floor
    held = _company(conn, "0000000062")
    accession = _listed(conn, "0000000062")
    conn.execute(
        "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment)"
        " values (%s, %s, '10-Q', %s, false)",
        (held, accession, TODAY),
    )
    _company(conn, "0000000063", status="delisted")
    _listed(conn, "0000000063")
    _listed(conn, "0000000064")  # no core.company row
    _company(conn, "0000000065", status=None)  # never computed: processed, so a miss like any active one
    _listed(conn, "0000000065")

    gaps = load_periodic_gaps(conn, TODAY)
    assert gaps["since"] == "2026-09-01"
    assert (gaps["true_misses"]["filings"], gaps["true_misses"]["companies"]) == (3, 2)
    assert f"0000000061:{miss}" in gaps["true_misses"]["examples"]
    assert gaps["blind_spot_items"]["not_active"]["filings"] == 1
    assert gaps["blind_spot_items"]["no_company_row"]["filings"] == 1
    text = periodic_gap_alert(gaps)
    assert text.startswith("periodic_filings_not_normalized:3:companies=2:since=2026-09-01")
    for named in (
        "blind spots",
        "not active=1",
        "no core.company row=1",
        "raw.company_universe (last collected 2026-08-13)",
        "index dates never collected",
        "older than 2026-09-01",
    ):
        assert named in text


def test_only_blind_spot_items_is_not_red(conn):
    _company(conn, "0000000063", status="delisted")
    _listed(conn, "0000000063")
    assert periodic_gap_alert(load_periodic_gaps(conn, TODAY)) is None


def test_the_window_stays_bounded(conn):
    later = date(2027, 12, 1)
    assert load_periodic_gaps(conn, later)["since"] == (later - timedelta(days=180)).isoformat()


def test_the_snapshot_carries_the_check_into_the_alerts(conn):
    today = datetime.now(timezone.utc).date()
    _company(conn, "0000000061")
    _listed(conn, "0000000061", today=max(today, date(2026, 9, 11)))
    now = datetime.combine(max(today, date(2026, 9, 11)), datetime.min.time(), timezone.utc)
    report = snapshot_as_dict(load_operational_snapshot(conn, now=now, fsn_cohort_ids=[]))
    assert any(a.startswith("periodic_filings_not_normalized:1") for a in report["alerts"])
    assert report["periodic_gaps"]["true_misses"]["filings"] == 1


def test_a_live_refetch_does_not_refresh_the_bulk_submissions_freshness(conn):
    for url, fetched in (
        ("https://www.sec.gov/bulk.zip", "2026-12-01"),
        ("https://data.sec.gov/submissions/CIK1.json", "2026-12-26"),
    ):
        conn.execute(
            "insert into raw.sec_submissions (cik, fetched_at, source_url, sha256, storage_path, http_status)"
            " values ('1', %s, %s, 'h', %s, 200)",
            (fetched, url, url + fetched),
        )
    snapshot = load_operational_snapshot(conn, fsn_cohort_ids=[])
    reading = next(r for r in snapshot.freshness if r.source == "sec_submissions")
    assert reading.latest_at.date() == date(2026, 12, 1)
