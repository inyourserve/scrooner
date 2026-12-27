"""The company selection of scripts/reprocess_recent_filers.sh, run from the script's own heredoc against Postgres:
an indexed 10-K/10-Q that never reached core.filing is selected whatever its age (audit 2026-12-25 row 4)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reprocess_recent_filers.sh"


@pytest.fixture(autouse=True)
def _switches_on(monkeypatch):
    for name in ("NIGHTLY_NEW_FORMS", "NIGHTLY_LIVE_REFETCH", "NIGHTLY_QUEUE_SCALING", "NIGHTLY_STATUS_NULL_INGEST"):
        monkeypatch.setenv(name, "on")


def _selection(url: str, **env: str) -> set[str]:
    block = re.search(r"\nCIKS=\$\(.*?<<'PY'\n(.*?)\nPY\n", SCRIPT.read_text(), re.S)
    assert block, "CIKS heredoc not found"
    out = subprocess.run(
        [sys.executable, "-c", block.group(1)],
        capture_output=True,
        text=True,
        env={**os.environ, "DATABASE_URL": url, "LOOKBACK_DAYS": "4", **env},
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return {c for c in out.stdout.strip().split(",") if c}


def _indexed(
    conn, cik: str, form: str = "10-Q", days_ago: int = 45, normalized: bool = False, status: str | None = "active"
) -> None:
    company = conn.execute(
        "insert into core.company (cik, company_name, status) values (%s, %s, %s) returning id",
        (cik, f"CO {cik}", status),
    ).fetchone()[0]
    accession = f"{cik}-26-000001"
    filed = date.today() - timedelta(days=days_ago)
    conn.execute(
        "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url) values (%s, %s, %s, %s, 'u')",
        (cik, accession, form, filed),
    )
    if normalized:
        conn.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment) values (%s, %s, %s, %s, false)",
            (company, accession, form, filed),
        )


@pytest.mark.integration
def test_an_old_indexed_filing_absent_from_core_is_selected_in_bounded_batches(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        _indexed(conn, "0000000031")
        _indexed(conn, "0000000032", form="10-K", days_ago=300)
        _indexed(conn, "0000000033", form="8-K")
        _indexed(conn, "0000000034", normalized=True, days_ago=300)
    # core.filing rows without facts inside 150 days belong to the other backlog branch; 0000000034 is older
    assert _selection(isolated_database_url) == {"0000000031", "0000000032"}
    assert len(_selection(isolated_database_url, UNNORMALIZED_LIMIT="1")) == 1


NEW_FORMS = ("20-F", "20-F/A", "40-F", "40-F/A", "10-KT", "10-KT/A", "10-QT", "10-QT/A")


@pytest.mark.integration
def test_every_periodic_form_is_selected_by_the_recent_window(isolated_database_url):
    """UNNORMALIZED_LIMIT=0 switches the queue off; normalized=True without facts and a 3-day-old filing leave only
    the recent-window branch able to select (no companyfacts row, so not the backlog branch)."""
    with psycopg.connect(isolated_database_url) as conn:
        for n, form in enumerate(NEW_FORMS):
            _indexed(conn, f"00000001{n:02d}", form=form, days_ago=2, normalized=True)
    assert _selection(isolated_database_url, UNNORMALIZED_LIMIT="0") == {f"00000001{n:02d}" for n in range(8)}


@pytest.mark.integration
def test_every_periodic_form_is_selected_by_the_backlog_branch(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        for n, form in enumerate(NEW_FORMS):
            cik = f"00000002{n:02d}"
            _indexed(conn, cik, form=form, days_ago=40, normalized=True)
            conn.execute(
                "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status)"
                " values (%s, 'u', 'h', %s, 200)",
                (cik, f"raw/{cik}"),
            )
    assert _selection(isolated_database_url, UNNORMALIZED_LIMIT="0") == {f"00000002{n:02d}" for n in range(8)}


@pytest.mark.integration
def test_every_periodic_form_is_queued_when_never_normalized(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        for n, form in enumerate(NEW_FORMS):
            _indexed(conn, f"00000003{n:02d}", form=form)
    assert _selection(isolated_database_url) == {f"00000003{n:02d}" for n in range(8)}


@pytest.mark.integration
def test_the_queue_takes_ranked_companies_first_and_reports_what_is_left(isolated_database_url, tmp_path):
    nvda, unranked = "0001045810", "0000000001"
    with psycopg.connect(isolated_database_url) as conn:
        _indexed(conn, nvda)
        _indexed(conn, unranked)
    state, summary = tmp_path / "state.json", tmp_path / "summary.md"
    env = {"QUEUE_STATE_FILE": str(state), "GITHUB_STEP_SUMMARY": str(summary)}
    assert _selection(isolated_database_url, UNNORMALIZED_LIMIT="1", **env) == {nvda}
    assert "queue before: 2 companies" in summary.read_text()
    assert "1 taken (1 by rank, 0 by rotation), 1 left over the cap of 1" in summary.read_text()

    # the run normalizes nothing: the report heredoc of the script says what is left and why
    block = re.search(r"uv run python3 - <<'PY' \|\| echo[^\n]*\n(.*?report_after_run\(\)\n)PY\n", SCRIPT.read_text(), re.S)
    assert block, "queue report heredoc not found"
    out = subprocess.run(
        [sys.executable, "-c", block.group(1)],
        capture_output=True,
        text=True,
        env={**os.environ, "DATABASE_URL": isolated_database_url, **env},
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    line = summary.read_text()
    assert "queue after: 2 companies (was 2); 1 not selected (over the cap of 1, ceiling UNNORMALIZED_LIMIT)" in line
    assert f"1 selected but still absent from core.filing" in line and line.rstrip().endswith(nvda)


@pytest.mark.integration
def test_a_company_with_no_status_is_selected_by_all_three_and_the_others_by_none(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        for n, status in enumerate((None, "delisted", "stale", "unknown")):
            _indexed(conn, f"00000004{n}1", status=status)  # queue
            _indexed(conn, f"00000004{n}2", status=status, days_ago=2, normalized=True)  # recent window
            backlog = f"00000004{n}3"
            _indexed(conn, backlog, status=status, days_ago=40, normalized=True)
            conn.execute(
                "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status)"
                " values (%s, 'u', 'h', %s, 200)",
                (backlog, f"p/{backlog}"),
            )
    assert _selection(isolated_database_url, UNNORMALIZED_LIMIT="0") == {"0000000402", "0000000403"}
    assert _selection(isolated_database_url) == {"0000000401", "0000000402", "0000000403"}


@pytest.mark.integration
def test_a_new_report_sends_only_delisted_companies_to_the_written_status_recheck(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        for n, status in enumerate(("delisted", "stale", "unknown", "active", None)):
            _indexed(conn, f"00000005{n}0", status=status, days_ago=2)
    block = re.search(r"\nDELISTING_CIKS=\$\(.*?<<'PY'\n(.*?)\nPY\n", SCRIPT.read_text(), re.S)
    out = subprocess.run(
        [sys.executable, "-c", block.group(1)],
        capture_output=True,
        text=True,
        env={**os.environ, "DATABASE_URL": isolated_database_url, "LOOKBACK_DAYS": "4"},
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert set(out.stdout.strip().split(",")) == {"0000000500"}


@pytest.mark.integration
def test_with_the_switches_off_the_selection_is_the_old_one(isolated_database_url, monkeypatch):
    for name in ("NIGHTLY_NEW_FORMS", "NIGHTLY_STATUS_NULL_INGEST", "NIGHTLY_QUEUE_SCALING"):
        monkeypatch.setenv(name, "off")
    with psycopg.connect(isolated_database_url) as conn:
        _indexed(conn, "0000000601")
        _indexed(conn, "0000000602", form="20-F")
        _indexed(conn, "0000000603", status=None)
        _indexed(conn, "0000000604", status=None, days_ago=2, normalized=True)
    assert _selection(isolated_database_url) == {"0000000601"}


FAKE_UV = """#!/usr/bin/env bash
# the script's heredocs run for real; every other command is only recorded
if [ "$2" = python3 ]; then shift 2; exec "$REAL_PYTHON" "$@"; fi
echo "${*:2}" >> "$FAKE_LOG"
if [[ "$*" == *--dry-run* ]]; then echo "would write 0000000702"; fi
"""


@pytest.mark.integration
@pytest.mark.parametrize("switch", ["on", "off"])
def test_no_status_is_written_for_null_stale_or_unknown_companies(isolated_database_url, tmp_path, switch):
    active, null, stale, unknown, delisted = (f"000000070{n}" for n in range(1, 6))
    with psycopg.connect(isolated_database_url) as conn:
        for cik, status in ((active, "active"), (null, None), (stale, "stale"), (unknown, "unknown"), (delisted, "delisted")):
            _indexed(conn, cik, status=status, days_ago=2)
    uv = tmp_path / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(0o755)
    log, summary = tmp_path / "calls.log", tmp_path / "summary.md"
    log.write_text("")
    out = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "DATABASE_URL": isolated_database_url,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REPROCESS_PATH_PREFIX": str(tmp_path),
            "REAL_PYTHON": sys.executable,
            "REPROCESS_SHARDS": "1",
            "STAGE_TIMEOUT_SECS": "0",
            "FAKE_LOG": str(log),
            "GITHUB_STEP_SUMMARY": str(summary),
            "NIGHTLY_STATUS_NULL_INGEST": switch,
        },
    )
    assert out.returncode == 0, out.stdout + out.stderr
    calls = log.read_text().splitlines()
    status = [c for c in calls if c.startswith("scrooner-company-master update-status")]
    writes = [c for c in status if "--dry-run" not in c]
    dry = [c for c in status if "--dry-run" in c]
    # active as before; delisted is PR 37's recheck, not this switch's
    assert writes == [f"scrooner-company-master update-status --ciks {active},{delisted}"]
    facts = next(c for c in calls if c.startswith("scrooner-normalize facts"))
    identity = [c for c in calls if c.startswith("scrooner-normalize identity")]
    if switch == "on":
        assert dry == [f"scrooner-company-master update-status --ciks {null},{stale},{unknown} --dry-run"]
        assert null in facts and any(stale in c and unknown in c for c in identity)
        assert "NOT applied" in summary.read_text() and "would write 0000000702" in summary.read_text()
    else:
        assert dry == [] and null not in facts and not any(stale in c or unknown in c for c in identity)
