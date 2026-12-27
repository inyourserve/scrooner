"""scrooner-incremental takes every published SEC index date not yet indexed, oldest first (audit 2026-12-25 row 2:
one date per run left 8 of the last 17 business days never indexed). SEC is a stand-in serving the quarter listings
and master.idx files; the database is Postgres."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import psycopg
import pytest
from typer.testing import CliRunner

from scrooner_pipeline.collector import filings
from scrooner_pipeline.common import sec_client
from scrooner_pipeline.jobs import incremental

CIK = "0000000041"


@pytest.fixture(autouse=True)
def _switches_on(monkeypatch):
    for name in ("NIGHTLY_NEW_FORMS", "NIGHTLY_LIVE_REFETCH", "NIGHTLY_QUEUE_SCALING", "NIGHTLY_STATUS_NULL_INGEST"):
        monkeypatch.setenv(name, "on")


def _published(n: int) -> list[date]:
    days, d = [], date.today() - timedelta(days=1)
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return sorted(days)


def _acc(d: date) -> str:
    return f"{CIK}-{d:%y}-{d:%m%d}00"


class FakeSEC:
    published: list[date] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def _missing(self, url: str):
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "403", request=request, response=httpx.Response(403, request=request)
        )

    def get_json(self, url: str) -> dict:
        year, quarter = url.split("/daily-index/")[1].split("/")[:2]
        names = [
            {"name": f"master.{d:%Y%m%d}.idx"}
            for d in self.published
            if str(d.year) == year and quarter == f"QTR{(d.month - 1) // 3 + 1}"
        ]
        return {"directory": {"item": names + [{"name": "company.20260101.idx"}]}}

    def get(self, url: str):
        for d in self.published:
            if url.endswith(f"master.{d:%Y%m%d}.idx"):
                body = f"header\n-----\n{int(CIK)}|CO|10-Q|{d:%Y%m%d}|edgar/data/41/{_acc(d)}.txt\n"
                return httpx.Response(200, text=body)
        self._missing(url)


@pytest.fixture
def run(isolated_database_url, monkeypatch):
    published = _published(8)
    FakeSEC.published = published
    monkeypatch.setattr(sec_client, "SECClient", FakeSEC)
    monkeypatch.setattr(filings, "SECClient", FakeSEC)
    monkeypatch.setattr(
        incremental, "get_connection", lambda: psycopg.connect(isolated_database_url)
    )
    monkeypatch.setattr(incremental, "get_all_ciks", lambda conn: [CIK])
    refreshed: list[set[str]] = []
    monkeypatch.setattr(
        incremental,
        "bootstrap_companyfacts",
        lambda conn, **kw: refreshed.append(kw["only_ciks"]) or {},
    )
    monkeypatch.setattr(incremental, "bootstrap_submissions", lambda conn, **kw: {})
    # never the real live refetch here: it would call data.sec.gov (its own tests: test_submissions_live.py)
    monkeypatch.setattr(
        incremental,
        "refetch_missing_submissions",
        lambda conn, **kw: refreshed.append("live") or {},
    )

    def indexed() -> list[date]:
        with psycopg.connect(isolated_database_url) as conn:
            return [
                r[0]
                for r in conn.execute(
                    "select filing_date from raw.sec_filing_documents where cik = %s order by 1",
                    (CIK,),
                ).fetchall()
            ]

    # the newest date was indexed before; the seven older published dates were missed
    first = CliRunner().invoke(incremental.app, ["--date", published[-1].isoformat()])
    assert first.exit_code == 0, first.output
    return published, indexed, refreshed


def _invoke(*args: str):
    return CliRunner().invoke(incremental.app, list(args))


@pytest.mark.integration
def test_missed_dates_are_processed_oldest_first_and_the_run_fails_while_any_remain(
    run,
):
    published, indexed, refreshed = run
    out = _invoke("--max-dates", "3")
    assert indexed() == published[:3] + published[-1:]
    assert out.exit_code == 1 and "still not indexed" in out.output
    assert refreshed[-2:] == [{CIK}, "live"]  # the live refetch comes after the bulk refresh

    out = _invoke()
    assert indexed() == published
    assert out.exit_code == 0, out.output
    assert _invoke().exit_code == 0  # nothing left: a clean no-op


@pytest.mark.integration
def test_a_date_is_not_indexed_until_its_filers_were_refreshed(run, monkeypatch):
    published, indexed, refreshed = run

    def broken(conn, **kw):
        raise RuntimeError("bulk archive unavailable")

    monkeypatch.setattr(incremental, "bootstrap_companyfacts", broken)
    assert _invoke("--max-dates", "2").exit_code != 0
    monkeypatch.setattr(
        incremental,
        "bootstrap_companyfacts",
        lambda conn, **kw: refreshed.append(kw["only_ciks"]) or {},
    )
    out = _invoke("--max-dates", "2")
    assert "target_dates=['%s', '%s']" % (published[0], published[1]) in out.output


@pytest.mark.integration
def test_the_live_refetch_is_off_without_its_switch(run, monkeypatch):
    published, indexed, refreshed = run
    monkeypatch.setenv("NIGHTLY_LIVE_REFETCH", "off")
    before = refreshed.count("live")
    out = _invoke("--max-dates", "1")
    assert refreshed.count("live") == before and "live refetch: off" in out.output
