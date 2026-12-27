"""Universe membership is sticky; retirement is the one way out (orchestrator/universe.py, retirement.py, 2026-12-27)."""

import csv
import hashlib
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import recheck as rc
from scrooner_pipeline.certification import registry_check
from scrooner_pipeline.orchestrator import retirement, universe

TODAY = date(2026, 12, 27)
CO = {i: universe.Company(i, f"c{i}", f"T{i}", f"Co {i}") for i in range(1, 6)}


def prev(cid, mcap="1.000", excluded=""):
    return {"company_id": str(cid), "cik": f"c{cid}", "ticker": f"T{cid}", "name": f"Co {cid}",
            "mcap_bn": mcap, "excluded": excluded, "flags": ""}  # fmt: skip


def rank(previous, caps=None, counts=None, companies=CO, retired=()):
    return universe.rank_universe(
        [], companies, caps or {}, counts or {}, [], previous, retired
    )


def test_a_member_without_a_market_cap_keeps_membership_and_place():
    """BYSI shape: the market_cap value is gone and it has few reports, so the old rule cut it at the tail."""
    rows = rank(
        [prev(1, "5.000"), prev(2, "")],
        caps={3: (Decimal(10**9), TODAY)},
        counts={3: 40, 4: 30},
    )
    assert [r["company_id"] for r in rows] == [1, 3, 4, 2]  # 2 stays, last
    assert rows[0]["mcap_bn"] == "5.000"  # its last known one, so it keeps its place
    assert "previous one kept" in rows[0]["rank_basis"]


def test_a_newcomer_is_added_beyond_five_thousand_and_a_retired_company_stays_out():
    previous = [prev(i) for i in range(1, 5001)]
    rows = rank(
        previous,
        counts={5001: 1},
        companies={5001: universe.Company(5001, "c", "NEW", "New")},
    )
    assert len(rows) == 5001 and rows[-1]["company_id"] == 5001
    assert universe.dropped_members(previous, rows, set()) == []
    assert [r["company_id"] for r in rank([prev(1), prev(2)], retired={2})] == [1]


@pytest.mark.parametrize("size,warns", [(5500, False), (5501, True)])
def test_the_generator_warns_above_the_soft_cap_and_still_writes(
    monkeypatch, tmp_path, capsys, size, warns
):
    companies = {
        i: universe.Company(i, f"c{i}", f"T{i}", "x") for i in range(1, size + 1)
    }
    inputs = {
        "companies": companies,
        "market_caps": {},
        "report_counts": dict.fromkeys(companies, 1),
        "loaded": [],
    }
    args = generator(monkeypatch, tmp_path, inputs)
    universe.main(args)
    got = capsys.readouterr()
    assert (
        len(universe.read_csv(tmp_path / "out.csv")) == size
        and f"{size} rows" in got.out
    )
    assert ("WARNING" in got.err) is warns


def test_a_member_gone_from_the_company_master_is_carried():
    rows = rank([prev(9, "")], companies={})
    assert [(r["company_id"], r["ticker"]) for r in rows] == [(9, "T9")]


def generator(monkeypatch, tmp_path, inputs):
    """universe.main's arguments, with previous members 1 and 2, no database and no shards."""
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
    monkeypatch.setattr(universe, "read_inputs", lambda conn: inputs)
    args = ["--out", str(tmp_path / "out.csv"), "--retired", str(tmp_path / "none.csv")]
    args += ["--shards", str(tmp_path / "shards.csv")]
    return [*args, "--previous", str(tmp_path / "previous.csv")]


def test_the_generator_refuses_to_drop_a_member(monkeypatch, tmp_path):
    args = generator(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        universe, "rank_universe", lambda *a, **k: [{"company_id": 1}]
    )  # whatever the ranking does, the file must not lose T2
    with pytest.raises(SystemExit) as stop:
        universe.main(args)
    assert "T2 (2)" in str(stop.value) and not (tmp_path / "out.csv").exists()
    with pytest.raises(SystemExit, match="not found"):
        universe.main([*args[:-1], str(tmp_path / "absent.csv")])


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


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "recheck_certified.py"


def weekly(root, registry, *extra):
    """recheck_certified.py as certified-recheck-weekly.yml runs it. The summary has no row for LEAVER: it is what a list
    regenerated without the retired company gives."""
    summary = root / "summary.csv"
    summary.write_text("ticker,company_id\nLIVE,1\n")
    args = [sys.executable, str(SCRIPT), "--registry", str(registry), "--summary", str(summary),
            "--ledger", str(root / retirement.LEDGER), *extra]  # fmt: skip
    env = {**os.environ, "SEC_USER_AGENT": "x", "SUPABASE_URL": "http://x", "SUPABASE_SERVICE_ROLE_KEY": "x",
           "DATABASE_URL": "postgresql://unused@127.0.0.1:9/unused"}  # fmt: skip
    return subprocess.run(args, capture_output=True, text=True, env=env, timeout=120)


def rows(conn, sql):
    got = conn.execute(sql).fetchall()
    conn.rollback()
    return got


def test_a_dry_run_says_what_and_writes_nothing(world):
    conn, root, ids, registry = world
    before = (state(conn, ids), registry.read_text())
    ranks = (root / retirement.RANK_SOURCE).read_text()
    out = retirement.retire(conn, ids["LEAVER"], as_of=TODAY, root=root)
    assert out["certificate_cells_withdrawn"] == 1
    assert (out["work_items_closed"], out["company_status"]) == (1, "stale")
    assert (state(conn, ids), registry.read_text()) == before
    assert (root / retirement.RANK_SOURCE).read_text() == ranks
    assert not (root / retirement.LEDGER).exists()
    assert not (registry.parent / "regressions").exists()
    assert conn.execute("select count(*) from ops.exception_queue").fetchone()[0] == 0


def test_retiring_a_certified_company_is_not_a_regression(world, monkeypatch):
    conn, root, ids, registry = world
    monkeypatch.setenv(retirement.APPLY_SWITCH, "1")
    before = registry.read_text()
    history = dc.history_path(registry).read_text()
    retirement.retire(
        conn, ids["LEAVER"], as_of=TODAY, root=root, apply=True, approver="Founder"
    )
    got = state(conn, ids)
    assert (got["cells"], got["company"]) == (0, "stale")
    assert got["work"][0] in ("refused", "dead")  # planner.closed_status
    assert "retired: no_periodic_report" in got["work"][1]
    assert rows(
        conn, "select invalidated_reason from analytics.display_cell_certificate"
    ) == [("company_retired",)]
    [(kind, family, lane, cells, locator)] = rows(
        conn,
        "select kind, root_cause_family, owner_lane, cells_affected, evidence_locator from ops.exception_queue",
    )
    assert (kind, family, lane, cells) == (
        "CENSUS_FAIL",
        "cert_withdrawal:company_retired",
        "approver",
        1,
    )
    assert locator == f"{retirement.LEDGER}#company_id={ids['LEAVER']}"
    assert not (registry.parent / "regressions").exists()
    assert (registry.read_text(), dc.history_path(registry).read_text()) == (
        before,
        history,
    )
    kinds = [
        (t, k) for t, k, _ in registry_check.check(conn, registry, with_stale=False)
    ]
    assert kinds == [("LEAVER", "WITHDRAWN")]
    assert universe.retired_ids(root / retirement.LEDGER) == {ids["LEAVER"]}
    marked = universe.read_csv(root / retirement.RANK_SOURCE)[1]["excluded"]
    assert marked == "retired: no_periodic_report 2026-12-27"
    with pytest.raises(retirement.Refused, match="not a current member"):
        retirement.retire(conn, ids["LEAVER"], as_of=TODAY, root=root)


def test_the_weekly_recheck_skips_a_retired_company(world, monkeypatch, tmp_path):
    conn, root, ids, registry = world
    crash = weekly(
        root, registry, "--list-ids"
    )  # a certified company absent from the list, not retired
    assert crash.returncode != 0 and "LEAVER" in crash.stderr
    monkeypatch.setenv(retirement.APPLY_SWITCH, "1")
    retirement.retire(
        conn, ids["LEAVER"], as_of=TODAY, root=root, apply=True, approver="Founder"
    )
    listed = weekly(root, registry, "--list-ids")
    assert (listed.returncode, listed.stdout.strip()) == (0, ""), listed.stderr
    export = root / "export.csv"
    export.write_text("ticker,data_point\n")
    run = weekly(root, registry, "--coverage", str(export), "--live")
    assert run.returncode == 0 and "nothing to re-check" in run.stdout, run.stderr
    out = rc.recheck(registry, export, {}, lambda _t: None, tmp_path / "work", tmp_path / "reg", "2026-12-28",
                     root=root)  # fmt: skip
    assert out == [] and not (tmp_path / "reg").exists()
    # a verdict recorded after the retirement is a new one (the ticker can be another company's by then)
    row = dc._read_rows(registry)[0]
    dc.record_verdict(registry, {**row, "date": "2027-03-01"})
    assert rc.certified_tickers(registry, root / retirement.LEDGER) == ["LEAVER"]


def test_a_real_run_is_refused_unless_the_switch_is_set(world, monkeypatch):
    conn, root, ids, _ = world
    monkeypatch.delenv(retirement.APPLY_SWITCH, raising=False)
    with pytest.raises(retirement.Refused, match="dry-run only"):
        retirement.retire(
            conn, ids["LEAVER"], as_of=TODAY, root=root, apply=True, approver="Founder"
        )

    def no_connection():
        raise AssertionError("refused before any connection")

    monkeypatch.setattr("scrooner_pipeline.db.connection.get_connection", no_connection)
    argv = [
        "--cik",
        "0000000002",
        "--apply",
        "--approver",
        "Founder",
        "--root",
        str(root),
    ]
    for value in (None, "0", "true"):
        if value:
            monkeypatch.setenv(retirement.APPLY_SWITCH, value)
        with pytest.raises(SystemExit) as stop:
            retirement.main(argv)
        assert stop.value.code == 2
    assert not (root / retirement.LEDGER).exists()


def test_an_active_filer_cannot_be_retired_and_apply_needs_a_name(world, monkeypatch):
    monkeypatch.setenv(retirement.APPLY_SWITCH, "1")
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


def test_no_workflow_or_script_runs_it_or_sets_the_switch():
    repo = Path(__file__).resolve().parents[3]
    files = [*(repo / ".github").rglob("*.y*ml"), *(repo / "scripts").rglob("*.sh")]
    assert files
    for p in files:
        text = p.read_text()
        assert (
            "orchestrator.retirement" not in text
            and retirement.APPLY_SWITCH not in text
        ), p.name
