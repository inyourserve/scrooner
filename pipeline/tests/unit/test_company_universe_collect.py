"""Weekly company-universe refresh (doc 02, 2026-12-27): no run without the history table, an empty or shrunk list
is stored as rejected and writes no table, and the freshness check goes red after 8 days. One shared SEC budget: the workflow keeps the database secret."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scrooner_pipeline.collector import universe
from scrooner_pipeline.operations import (
    FRESHNESS_TARGETS,
    FreshnessReading,
    OperationalSnapshot,
    snapshot_as_dict,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[3]


def _report(latest_at, row_count):
    target = next(t for t in FRESHNESS_TARGETS if t.source == "company_universe")
    assert "raw.collector_runs" in target.timestamp_sql
    reading = FreshnessReading(
        target.source,
        latest_at,
        row_count,
        target.maximum_age,
        target.warn_until_first,
    )
    return snapshot_as_dict(OperationalSnapshot(NOW, (reading,), {}, ()))


@pytest.mark.parametrize(
    ("age", "rows", "alerts", "warned"),
    [
        (None, 10_000, [], True),  # August rows, no accepted refresh yet
        (None, 0, [], True),
        (timedelta(days=7), 10_000, [], False),
        (timedelta(days=9), 10_000, ["freshness_stale:company_universe"], False),
        (timedelta(days=1), 0, ["freshness_missing:company_universe"], False),
    ],
)
def test_universe_freshness(age, rows, alerts, warned):
    report = _report(None if age is None else NOW - age, rows)
    assert report["alerts"] == alerts
    assert report["warnings"] == (
        [
            "freshness_warn_only:company_universe: no accepted refresh exists yet, so this check cannot fail"
        ]
        if warned
        else []
    )


def test_the_nightly_summary_says_warn_only(monkeypatch, tmp_path):
    from contextlib import nullcontext

    from scrooner_pipeline.jobs import operations as job

    class Conn:
        def execute(self, sql):
            pass

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(job, "get_connection", lambda: nullcontext(Conn()))
    monkeypatch.setattr(job, "load_operational_snapshot", lambda conn, **kw: None)
    report = _report(None, 1)
    monkeypatch.setattr(job, "snapshot_as_dict", lambda snapshot: report)

    job.status(fail_on_alert=True, fsn_freshness_alert=False)

    assert "company_universe: no accepted refresh exists yet" in summary.read_text()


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
        lambda conn, rows, path: calls.append(("upsert", rows, path)) or len(rows),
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
    assert "rejected" not in calls[1][1]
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
def test_an_empty_or_shrunk_list_is_kept_as_rejected_and_writes_no_table(
    monkeypatch, fetched, tickers_each, previous
):
    content = _list(fetched, tickers_each)
    calls = _wire(monkeypatch, content, previous)
    reason = "shrunk" if fetched else "empty"

    with pytest.raises(
        ValueError, match=f"{fetched} distinct CIKs.*list had {previous};"
    ):
        universe.collect_company_universe(None)
    assert [c[0] for c in calls] == ["get", "upload"]
    path, body = calls[1][1:]
    assert path.startswith("sec/company_universe/rejected/")
    assert path.endswith(
        f"/{hashlib.sha256(content).hexdigest()}_{reason}_fetched-{fetched}_previous-{previous}.json"
    )
    assert body == content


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
