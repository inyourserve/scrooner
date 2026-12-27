"""collector/submissions_live.py on Postgres, with SEC and Storage as stand-ins."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import psycopg
import pytest

from scrooner_pipeline.collector import submissions_live as live
from scrooner_pipeline.normalizer import identity

pytestmark = pytest.mark.integration
TODAY = date(2026, 12, 27)
A, B = "0000000051", "0000000052"


@pytest.fixture(autouse=True)
def _switches_on(monkeypatch):
    for name in ("NIGHTLY_NEW_FORMS", "NIGHTLY_LIVE_REFETCH", "NIGHTLY_QUEUE_SCALING", "NIGHTLY_STATUS_NULL_INGEST"):
        monkeypatch.setenv(name, "on")


def _payload(accessions: list[str], pages: int = 0) -> bytes:
    body = {
        "name": "CO",
        "filings": {
            "recent": {"accessionNumber": accessions},
            "files": [],
        },
    }
    return json.dumps(body).encode()


def _with_pages(cik: str, accessions: list[str], n: int) -> bytes:
    body = json.loads(_payload(accessions))
    body["filings"]["files"] = [{"name": f"CIK{cik}-submissions-{i:03d}.json"} for i in range(1, n + 1)]
    return json.dumps(body).encode()


class Storage:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def upload(self, object_path, content):
        assert f"raw/{object_path}" not in self.objects  # immutable: never written twice
        self.objects[f"raw/{object_path}"] = content
        return f"raw/{object_path}"

    def download(self, object_path):
        return self.objects[f"raw/{object_path}"]


class SEC:
    def __init__(self):
        self.pages: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.rates: list[float] = []

    def __call__(self, max_per_second=None):
        self.rates.append(max_per_second)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def get(self, url):
        self.requests.append(url)
        request = httpx.Request("GET", url)
        if url not in self.pages:
            raise httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))
        return httpx.Response(200, content=self.pages[url])


@pytest.fixture
def world(isolated_database_url, monkeypatch):
    storage, sec = Storage(), SEC()
    monkeypatch.setattr(live, "SupabaseStorageClient", lambda: storage)
    monkeypatch.setattr(live, "SECClient", sec)
    with psycopg.connect(isolated_database_url) as conn:
        yield conn, storage, sec


def _listed(conn, cik: str, accession: str, form="10-Q", filed=date(2026, 12, 1)):
    conn.execute(
        "insert into core.company (cik, company_name, status) values (%s, 'CO', 'active') on conflict (cik) do nothing",
        (cik,),
    )
    conn.execute(
        "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url)"
        " values (%s, %s, %s, %s, 'u')",
        (cik, accession, form, filed),
    )
    conn.commit()


def _bulk(conn, storage, cik: str, payload: bytes):
    path = f"raw/sec/submissions/{cik}/2026-12-20/CIK{cik}.json"
    storage.objects[path] = payload
    conn.execute(
        "insert into raw.sec_submissions (cik, fetched_at, source_url, sha256, storage_path, http_status)"
        " values (%s, %s, 'bulk', 'x', %s, 200)",
        (cik, datetime(2026, 12, 20, tzinfo=timezone.utc), path),
    )
    conn.commit()


def test_a_lacking_stored_payload_is_refetched_whole_hashed_and_becomes_the_newest_version(world):
    conn, storage, sec = world
    _listed(conn, A, "a-1")
    _bulk(conn, storage, A, _payload(["old"]))
    base = _with_pages(A, ["a-1", "old"], 1)
    page = json.dumps({"accessionNumber": ["older"]}).encode()
    sec.pages = {f"{live.LIVE_BASE}CIK{A}.json": base, f"{live.LIVE_BASE}CIK{A}-submissions-001.json": page}
    stats = live.refetch_missing_submissions(conn, today=TODAY)
    assert (stats["refetched"], stats["requests"], stats["errors"]) == (1, 2, 0)
    assert sec.rates == [0.5]
    latest = identity._latest_submission_files(conn, A)
    assert [storage.objects[path] for _, path in latest] == [page, base] or [
        storage.objects[path] for _, path in latest
    ] == [base, page]
    rows = conn.execute(
        "select source_url, sha256, storage_path, run_id from raw.sec_submissions where cik = %s and source_url <> 'bulk'",
        (A,),
    ).fetchall()
    assert len(rows) == 2 and all(r[3] for r in rows)
    for url, sha, path, _ in rows:
        assert storage.objects[path] == sec.pages[url] and sha == hashlib.sha256(sec.pages[url]).hexdigest()
    assert storage.objects[f"raw/sec/submissions/{A}/2026-12-20/CIK{A}.json"] == _payload(["old"])  # untouched
    # the next run finds it held: no further request
    again = live.refetch_missing_submissions(conn, today=TODAY)
    assert (again["already_held"], again["requests"]) == (1, 0)


def test_no_request_when_the_stored_payload_has_the_filing_or_it_is_normalized_or_not_periodic(world):
    conn, storage, sec = world
    _listed(conn, A, "a-1")
    _bulk(conn, storage, A, _payload(["a-1"]))
    _listed(conn, B, "b-8k", form="8-K")
    _listed(conn, B, "b-old", filed=date(2026, 6, 1))
    stats = live.refetch_missing_submissions(conn, today=TODAY)
    assert sec.requests == [] and stats["candidates"] == 1 and stats["already_held"] == 1


def test_a_live_payload_that_also_lacks_the_filing_is_not_stored(world):
    conn, storage, sec = world
    _listed(conn, A, "a-1")
    sec.pages = {f"{live.LIVE_BASE}CIK{A}.json": _with_pages(A, ["old"], 1)}
    stats = live.refetch_missing_submissions(conn, today=TODAY)
    assert (stats["live_also_lacks"], stats["requests"]) == (1, 1)
    assert conn.execute("select count(*) from raw.sec_submissions").fetchone()[0] == 0


def test_the_request_cap_holds_and_a_company_is_never_stored_in_part(world):
    conn, storage, sec = world
    for cik in (A, B):
        _listed(conn, cik, f"{cik}-1")
        sec.pages[f"{live.LIVE_BASE}CIK{cik}.json"] = _with_pages(cik, [f"{cik}-1"], 2)
        for i in (1, 2):
            sec.pages[f"{live.LIVE_BASE}CIK{cik}-submissions-{i:03d}.json"] = b'{"accessionNumber": []}'
    stats = live.refetch_missing_submissions(conn, max_requests=4, today=TODAY)
    assert (stats["refetched"], stats["deferred_over_cap"], stats["requests"]) == (1, 1, 4)
    assert len(sec.requests) == 4
    assert conn.execute("select count(*), count(distinct cik) from raw.sec_submissions").fetchone() == (3, 1)
    stats = live.refetch_missing_submissions(conn, max_requests=0, today=TODAY)
    assert stats["not_tried"] == 1 and len(sec.requests) == 4


def test_one_failing_company_is_recorded_and_the_rest_go_on(world):
    conn, storage, sec = world
    for cik in (A, B):
        _listed(conn, cik, f"{cik}-1")
    sec.pages[f"{live.LIVE_BASE}CIK{B}.json"] = _payload([f"{B}-1"])
    stats = live.refetch_missing_submissions(conn, today=TODAY)
    assert (stats["errors"], stats["refetched"], stats["requests"]) == (1, 1, 2)
    assert conn.execute("select cik, source from raw.collector_errors").fetchall() == [(A, "submissions_live")]


def test_run_stats_carry_no_row_count_words(world):
    """operations.row_count_anomalies compares any stat named like a row count between runs; these vary freely."""
    conn, *_ = world
    from scrooner_pipeline.operations import _row_counts

    assert _row_counts(live.refetch_missing_submissions(conn, today=TODAY)) == {}


def test_only_companies_the_nightly_processes_are_asked(world, monkeypatch):
    conn, _, sec = world
    for cik, status in ((A, "delisted"), (B, None)):
        conn.execute("insert into core.company (cik, company_name, status) values (%s, 'CO', %s)", (cik, status))
        _listed(conn, cik, f"{cik}-1")
    conn.execute(
        "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url)"
        " values ('0000000053', 'z-1', '10-Q', '2026-12-01', 'u')"  # no core.company row
    )
    conn.commit()
    assert live.refetch_missing_submissions(conn, today=TODAY)["candidates"] == 1
    assert sec.requests == [f"{live.LIVE_BASE}CIK{B}.json"]
    monkeypatch.setenv("NIGHTLY_STATUS_NULL_INGEST", "off")
    assert live.refetch_missing_submissions(conn, today=TODAY)["candidates"] == 0


def test_new_forms_are_refetched_only_with_their_switch(world, monkeypatch):
    conn, _, sec = world
    _listed(conn, A, "a-1", form="20-F")
    monkeypatch.setenv("NIGHTLY_NEW_FORMS", "off")
    assert live.refetch_missing_submissions(conn, today=TODAY)["candidates"] == 0


def test_a_failed_request_spends_the_cap_too(world):
    conn, _, sec = world
    for cik in (A, B):
        _listed(conn, cik, f"{cik}-1")
    stats = live.refetch_missing_submissions(conn, max_requests=1, today=TODAY)  # every URL answers 404
    assert (len(sec.requests), stats["errors"], stats["not_tried"]) == (1, 1, 1)
