"""Delisted flag (2026-12-27): a Form 15 followed by a successor-issuer notice or by continued periodic reporting
under the same CIK is not a delisting. Runs `update_status` on real SQL with the Form 15 cover page served by a fake
SEC client, and the script's own status-recheck selection."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.company_master import status as st
from scrooner_pipeline.jobs import company_master as job
from typer.testing import CliRunner

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reprocess_recent_filers.sh"
AS_OF = date(2026, 12, 27)

COVER = {
    "common": "Common Stock, par value $0.01 (Title of each class of securities covered by this Form)",
    "debt": "7.67% Capital Securities, Series A (Title of each class of securities covered by this Form)",
    "unparsed": "Your Request Originates from an Undeclared Automated Tool",
}


class _FakeSEC:
    cover = "common"
    by_accession: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url):
        # per-accession override; "down" is a failed fetch
        cover = next((v for k, v in self.by_accession.items() if k in url), self.cover)
        if cover == "down":
            raise RuntimeError("503 from SEC")
        return type("R", (), {"text": COVER[cover]})()


def _company(conn, cik: str, core=(), index=(), status: str = "active") -> None:
    """`core` and `index` are (form, filing_date) pairs for core.filing and raw.sec_filing_documents."""
    company_id = conn.execute(
        "insert into core.company (cik, company_name, status) values (%s, %s, %s) returning id",
        (cik, f"CO {cik}", status),
    ).fetchone()[0]
    for n, (form, filed) in enumerate(core):
        conn.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment) "
            "values (%s, %s, %s, %s, false)",
            (company_id, f"{cik}-c-{n}", form, filed),
        )
    for n, (form, filed) in enumerate(index):
        conn.execute(
            "insert into raw.sec_filing_documents (cik, accession_number, form, filing_date, source_url) "
            "values (%s, %s, %s, %s, 'u')",
            (cik, f"{cik}-r-{n}", form, filed),
        )


def _run(url: str, monkeypatch, cover: str = "common"):
    monkeypatch.setattr(_FakeSEC, "cover", cover)
    monkeypatch.setattr(st, "SECClient", _FakeSEC)
    with psycopg.connect(url) as conn:
        ciks = {r[0] for r in conn.execute("select cik from core.company").fetchall()}
        stats = st.update_status(conn, ciks, as_of=AS_OF)
        rows = conn.execute("select cik, status, status_reason from core.company")
        return stats, {cik: (s, reason) for cik, s, reason in rows.fetchall()}


D = date

INR, RHINO, ELLINGTON, GONE, RECENT, OLD_NOTICE, ONLY_10K_BEFORE = (
    f"{n:010d}" for n in range(1, 8)
)


@pytest.mark.integration
def test_successor_notice_and_continued_reporting_are_not_delisted(
    isolated_database_url, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        # INR: notice 13 days BEFORE the Form 15, held only by the filing index
        _company(
            conn,
            INR,
            core=[("10-Q", D(2026, 11, 9)), ("15-12G", D(2026, 12, 14))],
            index=[("8-K12B", D(2026, 12, 1))],
        )
        # Rhino: the later 10-Q is in the index only
        _company(
            conn,
            RHINO,
            core=[("10-Q", D(2024, 11, 1)), ("15-15D", D(2026, 2, 12))],
            index=[("10-Q", D(2026, 12, 23))],
            status="delisted",
        )
        _company(
            conn,
            GONE,
            core=[("10-Q", D(2026, 5, 1)), ("15-12G", D(2026, 8, 10))],
        )
        # weak evidence, current behaviour: a Form 15 filed 13 days ago is already 'delisted'
        _company(
            conn,
            RECENT,
            core=[("10-Q", D(2026, 11, 9)), ("15-12G", D(2026, 12, 14))],
        )
        # a successor notice years before the Form 15 says nothing about it
        _company(
            conn,
            OLD_NOTICE,
            core=[("10-Q", D(2026, 5, 1)), ("15-12G", D(2026, 8, 10))],
            index=[("8-K12B", D(2023, 1, 5))],
        )
    stats, got = _run(isolated_database_url, monkeypatch)
    assert got[INR] == ("active", "successor_notice:2026-12-01;filed:2026-11-09")
    assert got[RHINO] == ("active", "filed:2026-12-23")
    for cik in (GONE, RECENT, OLD_NOTICE):
        assert got[cik] == ("delisted", "form_15_common_stock_confirmed"), cik
    assert stats["delisting_signal_overridden_by_successor_notice"] == 1
    assert stats["delisting_signal_overridden_by_later_filing"] == 1


@pytest.mark.integration
def test_registered_fund_reports_are_not_an_active_operating_company(
    isolated_database_url, monkeypatch
):
    with psycopg.connect(isolated_database_url) as conn:
        # Ellington: 10-K inside 18 months, N-CSRS after it
        _company(
            conn,
            ELLINGTON,
            core=[("10-K", D(2025, 9, 23))],
            index=[("N-CSRS", D(2026, 11, 20))],
        )
        # an operating company whose periodic report is newer than a fund report stays active
        _company(
            conn,
            ONLY_10K_BEFORE,
            core=[("10-K", D(2026, 9, 23))],
            index=[("N-CSR", D(2026, 8, 20))],
        )
    _, got = _run(isolated_database_url, monkeypatch)
    assert got[ELLINGTON] == ("stale", "registered_fund_report:2026-11-20")
    assert got[ONLY_10K_BEFORE] == ("active", "filed:2026-09-23")


@pytest.mark.integration
def test_the_nightly_rechecks_a_delisted_company_that_files_again(
    isolated_database_url,
):
    recent = date.today() - timedelta(days=2)
    with psycopg.connect(isolated_database_url) as conn:
        _company(conn, RHINO, index=[("10-Q", recent)], status="delisted")
        _company(conn, INR, index=[("8-K12B", recent)], status="delisted")
        _company(conn, ELLINGTON, index=[("N-CSRS", recent)])
        _company(conn, GONE, index=[("8-K", recent)], status="delisted")
        _company(conn, RECENT, index=[("10-Q", recent)])  # active: the 10-Q branch
    block = re.search(
        r"\nDELISTING_CIKS=\$\(.*?<<'PY'\n(.*?)\nPY\n", SCRIPT.read_text(), re.S
    )
    assert block, "DELISTING_CIKS heredoc not found"
    out = subprocess.run(
        [sys.executable, "-c", block.group(1)],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "DATABASE_URL": isolated_database_url,
            "LOOKBACK_DAYS": "10",
        },
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert set(out.stdout.strip().split(",")) == {RHINO, INR, ELLINGTON}


A, B, C, E, F = (f"{n:010d}" for n in range(11, 16))


def _unread_population(url: str) -> None:
    """A: active, fetch fails. B: delisted, unparseable page. C: fetch fails but a later 10-Q settles it.
    E: one page fails, another confirms common stock. F: one page fails, the other covers debt only."""
    with psycopg.connect(url) as conn:
        gone = [("10-Q", D(2026, 5, 1)), ("15-12G", D(2026, 8, 10))]
        two = gone + [("15-15D", D(2026, 8, 11))]
        _company(conn, A, core=gone)
        _company(conn, B, core=gone, status="delisted")
        _company(conn, C, core=[("15-12G", D(2026, 2, 1)), ("10-Q", D(2026, 8, 1))])
        _company(conn, E, core=two)
        _company(conn, F, core=two, status="stale")


def _fail(monkeypatch) -> None:
    acc = lambda cik, n: f"{cik}-c-{n}".replace("-", "")
    monkeypatch.setattr(
        _FakeSEC,
        "by_accession",
        {
            acc(A, 1): "down",
            acc(B, 1): "unparsed",
            acc(C, 0): "down",
            acc(E, 1): "down",
            acc(E, 2): "common",
            acc(F, 1): "down",
            acc(F, 2): "debt",
        },
    )


@pytest.mark.integration
def test_an_unread_cover_page_leaves_the_status_unchanged(
    isolated_database_url, monkeypatch
):
    _unread_population(isolated_database_url)
    _fail(monkeypatch)
    stats, got = _run(isolated_database_url, monkeypatch)
    assert got[A] == ("active", None)
    assert got[B] == ("delisted", None)
    assert got[F] == ("stale", None)
    assert got[C] == ("active", "filed:2026-08-01")
    assert got[E] == ("delisted", "form_15_common_stock_confirmed")
    assert stats["cover_page_unread"] == [A, B, F]


@pytest.mark.integration
def test_dry_run_prints_the_rows_and_writes_nothing(isolated_database_url, monkeypatch):
    _unread_population(isolated_database_url)
    _fail(monkeypatch)
    monkeypatch.setattr(st, "SECClient", _FakeSEC)
    monkeypatch.setattr(
        job, "get_connection", lambda: psycopg.connect(isolated_database_url)
    )
    result = CliRunner().invoke(
        job.app, ["update-status", "--ciks", f"{A},{E}", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert f"would write {E} " in result.output
    assert "active -> delisted (form_15_common_stock_confirmed)" in result.output
    assert f"cover_page_unread, status left unchanged: {A}" in result.output
    with psycopg.connect(isolated_database_url) as conn:
        written = conn.execute(
            "select count(*) from core.company where status_reason is not null or status_as_of is not null"
        ).fetchone()[0]
    assert written == 0
