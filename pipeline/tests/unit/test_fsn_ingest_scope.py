"""FSN ingest scope does not stop at the rank source (fsn_store/scope.py). 2026-12-27: NXT Energy (20-F) and Recon
Technology (10-K, then 20-F) had no FSN filing because neither is in universe_5000.csv."""

from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from scrooner_pipeline.fsn_store import scope
from scrooner_pipeline.jobs import fsn

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        for cik, status, form, period in (
            ("0000000001", "active", "20-F", "2025-12-31"),  # uncovered
            ("0000000002", "active", "40-F", "2025-12-31"),  # uncovered
            ("0000000003", "active", "10-Q", "2015-03-31"),  # held in fsn
            ("0000000004", "delisted", "20-F", "2025-12-31"),  # not active
            ("0000000005", "active", "8-K", "2025-12-31"),  # no periodic filing
            ("0000000006", "active", "10-K", "2013-12-31"),  # before the floor
        ):
            cid = c.execute(
                "insert into core.company (cik, company_name, status) values (%s, 'x', %s) returning id",
                (cik, status),
            ).fetchone()[0]
            c.execute(
                "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report)"
                " values (%s, %s, %s, %s, %s)",
                (cid, f"acc-{cik}", form, period, period),
            )
            if cik == "0000000003":
                c.execute(
                    "insert into fsn.filing (company_id, accession, cik, form, period, filed, fsn_set)"
                    " values (%s, 'held', %s, '10-Q', '2015-03-31', '2015-05-01', '2015q2')",
                    (cid, cik),
                )
                c.execute(
                    "insert into fsn.company_load (company_id, cik, input_sha256, loader_commit, row_counts)"
                    " values (%s, %s, 's', 'c', '{}')",
                    (cid, cik),
                )
        yield c


def test_uncovered_takes_foreign_filers_whatever_their_rank(db):
    assert scope.uncovered_ciks(db) == ["0000000001", "0000000002"]


def test_nightly_adds_only_companies_with_a_loaded_history(db):
    assert scope.nightly_ciks(db, ["0000000009"]) == ["0000000003", "0000000009"]


def test_uncovered_command_writes_one_cik_per_line(db, monkeypatch, tmp_path):
    monkeypatch.setattr(
        "scrooner_pipeline.db.connection.get_connection",
        lambda: psycopg.connect(db.info.dsn),
    )
    out = tmp_path / "uncovered.txt"
    res = CliRunner().invoke(fsn.app, ["uncovered", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert out.read_text() == "0000000001\n0000000002\n"


def test_nightly_command_asks_for_the_history_loaded_company(db, monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(
        "scrooner_pipeline.db.connection.get_connection",
        lambda: psycopg.connect(db.info.dsn),
    )
    monkeypatch.setattr(
        "scrooner_pipeline.fsn_store.increment.candidates",
        lambda conn, ciks, since: seen.extend(ciks) or [],
    )
    cohort = tmp_path / "cohort.csv"
    cohort.write_text("cik\n9\n")
    args = ["nightly", "--cohort", str(cohort), "--out", str(tmp_path / "out")]
    res = CliRunner().invoke(fsn.app, [*args, "--report", str(tmp_path / "r.json")])
    assert res.exit_code == 0, res.output
    assert seen == ["0000000003", "0000000009"]


def test_workflows_extract_and_load_the_uncovered_companies():
    flows = ROOT / ".github" / "workflows"
    extract = (flows / "pipeline-fsn-extract-predecessors.yml").read_text()
    load = (flows / "pipeline-fsn-load-bulk.yml").read_text()
    assert "scrooner-fsn uncovered --out uncovered.txt" in extract
    assert "scrooner-fsn uncovered --out uncovered.txt" in load
    # the bulk load reads the folder the extract for these companies uploads to
    prefixes = load.split("FSN_EXTRA_PREFIX:")[1].splitlines()[0]
    assert "uncovered/" in prefixes.strip().split(",")
