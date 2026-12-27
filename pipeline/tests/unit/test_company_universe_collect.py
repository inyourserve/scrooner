"""Weekly company-universe refresh (doc 02, 2026-12-27): no run without the history table, an empty or shrunk list
writes nothing, and the freshness check goes red after 8 days. One shared SEC budget: the workflow keeps the database secret."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scrooner_pipeline.collector import universe
from scrooner_pipeline.operations import FRESHNESS_TARGETS, FreshnessReading

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[3]


def _reading(latest_at, row_count):
    target = next(t for t in FRESHNESS_TARGETS if t.source == "company_universe")
    assert target.timestamp_sql == "select max(collected_at) from raw.company_universe"
    return FreshnessReading(target.source, latest_at, row_count, target.maximum_age)


@pytest.mark.parametrize(
    ("age", "rows", "state"),
    [
        (timedelta(days=7), 10_000, "fresh"),
        (timedelta(days=9), 10_000, "stale"),
        (None, 0, "missing"),
    ],
)
def test_universe_freshness(age, rows, state):
    latest = None if age is None else NOW - age
    assert _reading(latest, rows).state(NOW) == state


class _Response:
    def __init__(self, content):
        self.content = content


def _wire(monkeypatch, content, previous=0):
    calls = []

    class Sec:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def get(self, url):
            calls.append(("get", url))
            return _Response(content)

    class Storage(Sec):
        def upload(self, path, body):
            calls.append(("upload", path, body))
            return f"raw/{path}"

    monkeypatch.setattr(universe, "require_history_table", lambda conn: None)
    monkeypatch.setattr(universe, "last_list_cik_count", lambda conn: previous)
    monkeypatch.setattr(universe, "SECClient", Sec)
    monkeypatch.setattr(universe, "SupabaseStorageClient", Storage)
    monkeypatch.setattr(
        universe,
        "upsert_company_universe",
        lambda conn, rows: calls.append(("upsert", rows)) or len(rows),
    )
    return calls


def test_one_request_payload_kept_byte_for_byte_then_upserted(monkeypatch):
    content = json.dumps(
        {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}
    ).encode()
    calls = _wire(monkeypatch, content)

    assert universe.collect_company_universe(None) == 1
    assert [c[0] for c in calls] == ["get", "upload", "upsert"]
    assert calls[0][1] == universe.COMPANY_TICKERS_URL
    assert calls[1][1].startswith("sec/company_universe/")
    assert calls[1][1].endswith(f"/{hashlib.sha256(content).hexdigest()}.json")
    assert calls[1][2] == content
    assert calls[2][1] == [
        {"cik": "0000320193", "ticker": "AAPL", "company_name": "Apple Inc."}
    ]


def _list(ciks, tickers_each=1):
    entries = [
        {"cik_str": cik, "ticker": f"T{cik}-{n}", "title": "X"}
        for cik in range(1, ciks + 1)
        for n in range(tickers_each)
    ]
    return json.dumps(dict(enumerate(entries))).encode()


@pytest.mark.parametrize(
    ("fetched", "tickers_each", "previous"),
    [
        (0, 1, 0),  # empty, even on the first run
        (96, 1, 100),
        (96, 2, 100),  # CIKs are counted, not rows
    ],
)
def test_an_empty_or_shrunk_list_writes_nothing(
    monkeypatch, fetched, tickers_each, previous
):
    calls = _wire(monkeypatch, _list(fetched, tickers_each), previous)

    with pytest.raises(
        ValueError, match=f"has {fetched} distinct CIKs.*list had {previous}:"
    ):
        universe.collect_company_universe(None)
    assert [c[0] for c in calls] == ["get"]


@pytest.mark.parametrize(("fetched", "previous"), [(97, 100), (110, 100), (5, 0)])
def test_a_list_within_the_floor_or_the_first_one_is_written(
    monkeypatch, fetched, previous
):
    calls = _wire(monkeypatch, _list(fetched), previous)

    assert universe.collect_company_universe(None) == fetched
    assert [c[0] for c in calls] == ["get", "upload", "upsert"]


def test_weekly_workflow_runs_from_main_on_the_shared_sec_budget():
    text = (ROOT / ".github/workflows/company-universe-weekly.yml").read_text()
    assert '- cron: "37 5 * * 0"' in text
    assert "github.ref == 'refs/heads/main'" in text
    assert "vars.COMPANY_UNIVERSE_WEEKLY != 'off'" in text
    assert "DATABASE_URL: ${{ secrets.DATABASE_URL }}" in text
    assert "SCROONER_SEC_RUNNER_RPS" not in text
    assert "scrooner-bootstrap universe" in text
