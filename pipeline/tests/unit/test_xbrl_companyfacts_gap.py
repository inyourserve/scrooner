"""The standing check: XBRL periodic filings listed by SEC, no companyfacts payload (operations.load_xbrl_gaps)."""

from __future__ import annotations

import psycopg
import pytest

from scrooner_pipeline import operations as ops

pytestmark = pytest.mark.integration
MISS, TRUST, EXCLUDED, OUTSIDE, HELD, NO_PERIODIC = (f"00000000{n}" for n in range(71, 77))
UNIVERSE = {MISS: (900, ""), TRUST: (1, ""), EXCLUDED: (500, "excluded:not_exchange_listed"), HELD: (2, "")}
UNIVERSE[NO_PERIODIC] = (3, "")


@pytest.fixture
def world(isolated_database_url):
    payloads: dict[str, dict] = {}
    with psycopg.connect(isolated_database_url, autocommit=True) as conn:
        for cik, flag, form in (
            (MISS, 1, "10-Q"),
            (TRUST, 0, "10-K"),
            (EXCLUDED, 1, "10-K"),
            (OUTSIDE, 1, "20-F"),
            (HELD, 1, "10-Q"),
            (NO_PERIODIC, 1, "8-K"),
        ):
            company = conn.execute(
                "insert into core.company (cik, company_name) values (%s, 'CO') returning id", (cik,)
            ).fetchone()[0]
            conn.execute(
                "insert into core.filing (company_id, accession_number, form, filing_date, is_amendment)"
                " values (%s, %s, %s, '2026-10-01', false)",
                (company, f"{cik}-1", form),
            )
            path = f"raw/sec/submissions/{cik}/x/CIK{cik}.json"
            conn.execute(
                "insert into raw.sec_submissions (cik, source_url, sha256, storage_path, http_status)"
                " values (%s, 'u', 'h', %s, 200)",
                (cik, path),
            )
            payloads[path] = {
                "filings": {"recent": {"accessionNumber": [f"{cik}-1"], "form": [form], "isXBRL": [flag]}}
            }
        conn.execute(
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status)"
            " values (%s, 'u', 'h', 'p', 200)",
            (HELD,),
        )
        yield conn, payloads


def test_only_xbrl_filers_without_companyfacts_and_excluded_ones_apart(world):
    conn, payloads = world
    read: list[str] = []
    gaps = ops.load_xbrl_gaps(conn, lambda p: read.append(p) or payloads[p], UNIVERSE)
    assert gaps["true_misses"] == [MISS]
    assert gaps["excluded_from_universe"] == [EXCLUDED, OUTSIDE]
    assert (gaps["true_misses_top1000"], gaps["excluded_top1000"]) == (1, 1)
    assert gaps["unreadable"] == [] and gaps["unchecked"] == 0
    # only the companies with a periodic filing and no companyfacts row are read
    assert gaps["candidates"] == len(read) == 4
    text = ops.xbrl_gap_alert(gaps)
    assert text.startswith(f"xbrl_filer_without_companyfacts:1:top1000=1:ciks={MISS}")
    assert "excluded from or outside the launch universe=2" in text


def test_excluded_companies_alone_are_not_red_and_an_unread_payload_is(world):
    conn, payloads = world
    everything_excluded = {cik: (rank, "excluded:x") for cik, (rank, _) in UNIVERSE.items()}
    assert ops.xbrl_gap_alert(ops.load_xbrl_gaps(conn, payloads.__getitem__, everything_excluded)) is None

    def broken(path):
        raise RuntimeError("storage down")

    gaps = ops.load_xbrl_gaps(conn, broken, UNIVERSE)
    assert len(gaps["unreadable"]) == 4 and gaps["not_checked_in_launch_universe"] == 2
    assert "unreadable payload=4" in ops.xbrl_gap_alert(gaps)
    # companies outside the launch universe that cannot be read are listed, not red
    assert ops.xbrl_gap_alert(ops.load_xbrl_gaps(conn, broken, everything_excluded)) is None


def test_the_read_cap_is_reported_and_red(world, monkeypatch):
    conn, payloads = world
    monkeypatch.setattr(ops, "XBRL_GAP_MAX_PAYLOADS", 1)
    gaps = ops.load_xbrl_gaps(conn, payloads.__getitem__, UNIVERSE)
    assert gaps["unchecked"] == 3 and "over the read cap=3" in ops.xbrl_gap_alert(gaps)


def test_the_snapshot_carries_the_check_into_the_alerts(world):
    conn, payloads = world
    snapshot = ops.load_operational_snapshot(conn, fsn_cohort_ids=[], load_payload=payloads.__getitem__)
    report = ops.snapshot_as_dict(snapshot)
    # these ciks are outside the real universe file: listed, not red
    assert len(report["xbrl_gaps"]["excluded_from_universe"]) == 3
    assert not any(a.startswith("xbrl_filer") for a in report["alerts"])
    real = dict(snapshot.xbrl_gaps, true_misses=[MISS])
    from dataclasses import replace

    assert any(a.startswith("xbrl_filer_without_companyfacts:1") for a in ops.evaluate_alerts(replace(snapshot, xbrl_gaps=real)))
