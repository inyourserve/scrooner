"""Universe membership is sticky; retirement is the one way out (orchestrator/universe.py, retirement.py, 2026-12-27)."""

import csv
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import registry_check
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.orchestrator import retirement, universe

TODAY = date(2026, 12, 27)
CO = {i: universe.Company(i, f"c{i}", f"T{i}", f"Co {i}") for i in range(1, 6)}


def prev(cid, mcap="1.000", excluded=""):
    return {"company_id": str(cid), "cik": f"c{cid}", "ticker": f"T{cid}", "name": f"Co {cid}",
            "mcap_bn": mcap, "excluded": excluded, "flags": ""}  # fmt: skip


def rank(previous, caps=None, counts=None, companies=CO, size=5000, retired=()):
    return universe.rank_universe(
        [], companies, caps or {}, counts or {}, [], previous, size, retired
    )


def test_a_member_without_a_market_cap_keeps_membership_and_place():
    """BYSI shape: the market_cap value is gone and it has few reports, so the old rule cut it at the tail."""
    rows = rank(
        [prev(1, "5.000"), prev(2, "")],
        caps={3: (Decimal(10**9), TODAY)},
        counts={3: 40, 4: 30},
        size=2,
    )
    assert [r["company_id"] for r in rows] == [1, 2]
    assert rows[0]["mcap_bn"] == "5.000"  # its last known one, so it keeps its place
    assert "previous one kept" in rows[0]["rank_basis"]


def test_newcomers_take_only_the_free_slots_and_a_retired_company_stays_out():
    previous = [prev(1), prev(2)]
    caps = {i: (Decimal(i * 10**9), TODAY) for i in (1, 2, 3, 4)}
    counts = {i: 1 for i in caps}
    full = rank(previous, caps, counts, size=2)
    assert {r["company_id"] for r in full} == {1, 2}
    freed = rank(previous, caps, counts, size=2, retired={2})
    assert {r["company_id"] for r in freed} == {1, 4}
    assert universe.dropped_members(previous, freed, {2}) == []


def test_a_member_gone_from_the_company_master_is_carried():
    rows = rank([prev(9, "")], companies={})
    assert [(r["company_id"], r["ticker"]) for r in rows] == [(9, "T9")]


def test_the_generator_refuses_to_drop_a_member(monkeypatch, tmp_path):
    for name, rows in (("previous", [prev(1), prev(2)]), ("shards", [])):
        with (tmp_path / f"{name}.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, ["rank", *prev(1)])
            w.writeheader()
            w.writerows(rows)

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            return self

    monkeypatch.setattr(
        "scrooner_pipeline.db.connection.get_connection", lambda: Conn()
    )
    monkeypatch.setattr(universe, "read_inputs", lambda conn: {})
    monkeypatch.setattr(
        universe, "rank_universe", lambda *a, **k: [{"company_id": 1}]
    )  # whatever the ranking does, the file must not lose T2
    out = tmp_path / "out.csv"
    args = ["--out", str(out), "--retired", str(tmp_path / "none.csv")]
    args += ["--shards", str(tmp_path / "shards.csv")]
    with pytest.raises(SystemExit) as stop:
        universe.main([*args, "--previous", str(tmp_path / "previous.csv")])
    assert "T2 (2)" in str(stop.value) and not out.exists()
    with pytest.raises(SystemExit, match="not found"):
        universe.main([*args, "--previous", str(tmp_path / "absent.csv")])


@pytest.mark.parametrize(
    "status,as_of,latest,want",
    [
        ("active", None, date(2025, 9, 27), None),  # exactly 15 months
        ("active", None, date(2025, 9, 26), "no_periodic_report"),
        ("stale", None, date(2026, 11, 1), None),
        ("delisted", date(2026, 6, 1), date(2026, 3, 1), "delisted"),
        ("delisted", date(2026, 6, 1), date(2026, 8, 1), None),  # filed since
        ("unknown", None, None, None),  # never seen filing
    ],
)
def test_eligibility(status, as_of, latest, want):
    found = retirement.verdict(status, as_of, latest, TODAY)
    assert (found and found[0]) == want


def test_months_before_clamps_to_the_month_end():
    assert retirement.months_before(date(2026, 5, 31), 15) == date(2025, 2, 28)


SHA = hashlib.sha256(b"leaver").hexdigest()


@pytest.fixture
def world(isolated_database_url, tmp_path):
    """Company LEAVER (last 10-K 2025-02-01), certified, with queued work; company LIVE files on."""
    root = tmp_path / "repo"
    ranks = root / retirement.RANK_SOURCE
    ranks.parent.mkdir(parents=True)
    with psycopg.connect(isolated_database_url) as conn:
        one = lambda sql, *p: conn.execute(sql, p).fetchone()[0]  # noqa: E731
        ids = {}
        for cik, ticker, filed in (
            ("0000000001", "LIVE", "2026-12-01"),
            ("0000000002", "LEAVER", "2025-02-01"),
        ):
            ids[ticker] = one(
                "insert into core.company (cik, company_name, primary_ticker, status) values (%s, %s, %s, 'active')"
                " returning id",
                cik,
                ticker,
                ticker,
            )
            conn.execute(
                "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report)"
                " values (%s, %s, '10-K', %s, %s)",
                (ids[ticker], f"acc-{ticker}", filed, filed),
            )
        conn.execute(
            "insert into analytics.display_cell_certificate (company_id, data_point, period_end, grain, display,"
            " shown_value, accession, evidence, result, sample_hash, certificate_path, approver, certified_at)"
            " values (%s, 'revenue', '2024-12-31', 'FY', 'SHOWN_VALUE', 1, '0000000002-25-000001', 'drawn', 'MATCH',"
            " %s, 'c.json', 'a', now())",
            (ids["LEAVER"], SHA),
        )
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status)"
            " values ('0000000002', 1, '{new_filing}', '{}', %s, 'pending')",
            (SHA,),
        )
    ranks.write_text(
        "rank,company_id,cik,ticker,excluded\n"
        f"1,{ids['LIVE']},0000000001,LIVE,\n2,{ids['LEAVER']},0000000002,LEAVER,\n"
    )
    registry = root / "data-team/strategy/approvals/registry.csv"
    registry.parent.mkdir(parents=True)
    dc.record_verdict(
        registry,
        {"ticker": "LEAVER", "date": "2026-12-01", "verdict": "PASS", "coverage_sha256": SHA, "seed": "s",
         "n": "5", "errors": "0", "upper_bound_95": "0.4", "approver": "a"},
    )  # fmt: skip
    with psycopg.connect(isolated_database_url) as conn:
        yield conn, root, ids, registry


def state(conn, ids):
    got = {
        "work": conn.execute("select status, last_error from ops.work_item").fetchone(),
        "cells": conn.execute(
            "select count(*) from analytics.display_cell_certificate where invalidated_at is null"
        ).fetchone()[0],
        "company": conn.execute(
            "select status from core.company where id = %s", (ids["LEAVER"],)
        ).fetchone()[0],
    }
    conn.rollback()
    return got


def recheck_export_accepts_the_certified(root, registry, leaver_id) -> None:
    """What certified-recheck-weekly.yml does: export the ids of the certified companies from the rank source, here the one
    regenerated without the retired company."""
    ids = [leaver_id] if "LEAVER" in dc.certified_tickers(registry) else []
    ranks = root / "regenerated.csv"
    rows = [r for r in universe.read_csv(root / retirement.RANK_SOURCE) if r["ticker"] == "LIVE"]  # fmt: skip
    with ranks.open("w", newline="") as fh:
        w = csv.DictWriter(fh, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    t100.select_companies(t100.universe(ranks, company_ids=ids), ids or None)


def test_a_dry_run_says_what_and_writes_nothing(world):
    conn, root, ids, registry = world
    before = (state(conn, ids), registry.read_text())
    ranks = (root / retirement.RANK_SOURCE).read_text()
    out = retirement.retire(conn, ids["LEAVER"], as_of=TODAY, root=root)
    assert (out["certified"], out["certificate_cells_withdrawn"]) == (True, 1)
    assert (out["work_items_closed"], out["company_status"]) == (1, "stale")
    assert (state(conn, ids), registry.read_text()) == before
    assert (root / retirement.RANK_SOURCE).read_text() == ranks
    assert not (root / retirement.LEDGER).exists()
    assert not (registry.parent / "regressions").exists()
    assert conn.execute("select count(*) from ops.exception_queue").fetchone()[0] == 0


def test_retirement_is_one_step_and_the_recheck_survives_it(world):
    conn, root, ids, registry = world
    with pytest.raises(SystemExit, match="not in"):  # a certified leaver, today
        recheck_export_accepts_the_certified(root, registry, ids["LEAVER"])
    retirement.retire(
        conn, ids["LEAVER"], as_of=TODAY, root=root, apply=True, approver="Founder"
    )
    recheck_export_accepts_the_certified(root, registry, ids["LEAVER"])
    got = state(conn, ids)
    assert (got["cells"], got["company"]) == (0, "stale")
    assert got["work"][0] in ("refused", "dead")  # planner.closed_status
    assert "retired: no_periodic_report" in got["work"][1]
    assert dc.certified_tickers(registry) == []
    assert dc.registry_problems(registry) == []
    assert registry_check.check(conn, registry, with_stale=False) == []
    assert universe.retired_ids(root / retirement.LEDGER) == {ids["LEAVER"]}
    marked = universe.read_csv(root / retirement.RANK_SOURCE)[1]["excluded"]
    assert marked == "retired: no_periodic_report 2026-12-27"
    with pytest.raises(retirement.Refused, match="not a current member"):
        retirement.retire(conn, ids["LEAVER"], as_of=TODAY, root=root)


def test_an_active_filer_cannot_be_retired_and_apply_needs_a_name(world):
    conn, root, ids, _ = world
    with pytest.raises(retirement.Refused, match="active filer"):
        retirement.retire(conn, ids["LIVE"], as_of=TODAY, root=root)
    conn.rollback()
    with pytest.raises(retirement.Refused, match="approver"):
        retirement.retire(conn, ids["LEAVER"], as_of=TODAY, root=root, apply=True)


def test_a_stalled_ingest_retires_nobody(world):
    conn, root, ids, _ = world
    with pytest.raises(retirement.Refused, match="ingest is behind"):
        retirement.eligible(conn, [{"company_id": str(ids["LIVE"])}], date(2029, 1, 1))


def test_no_workflow_runs_it():
    flows = Path(__file__).resolve().parents[3] / ".github" / "workflows"
    assert not [
        p.name
        for p in flows.glob("*.yml")
        if "orchestrator.retirement" in p.read_text()
    ]
