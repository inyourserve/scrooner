"""FSN ingest scope does not stop at the rank source (fsn_store/scope.py). 2026-12-27: NXT Energy (20-F) and Recon
Technology (10-K, then 20-F) had no FSN filing because neither is in universe_5000.csv."""

from datetime import date
from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from scrooner_pipeline.fsn_store import scope, shard
from scrooner_pipeline.jobs import fsn
from scrooner_pipeline.orchestrator import cohort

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


FIBK_Q1 = "0000860413-22-000134"  # one of the 17 X272 filings: held, with captions


def _add(c, cid, accession, period, form="10-Q", facts=True):
    fid = c.execute(
        "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report)"
        " values (%s, %s, %s, %s, %s) returning id",
        (cid, accession, form, period, period),
    ).fetchone()[0]
    if facts:
        one = lambda sql, *p: c.execute(sql, p).fetchone()[0]  # noqa: E731
        end = date.fromisoformat(period)
        pid = one(
            "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period)"
            " values (%s, %s, %s, 'instant', %s, 'Q1') returning id",
            cid,
            end,
            end,
            end.year,
        )
        raw = one(
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status)"
            " values ('0000000003', 'u', 's', %s, 200) returning id",
            accession,
        )
        concept = one(
            "insert into core.concept (taxonomy, tag) values ('us-gaap', 'Assets')"
            " on conflict (taxonomy, tag) do update set tag = excluded.tag returning id"
        )
        unit = one(
            "insert into core.unit (unit_name) values ('usd')"
            " on conflict (unit_name) do update set unit_name = excluded.unit_name returning id"
        )
        c.execute(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative,"
            " raw_object_id) values (%s, %s, %s, %s, %s, 1, true, %s)",
            (cid, concept, unit, pid, fid, raw),
        )


def test_a_held_companys_missing_xbrl_filing_is_a_gap_and_a_held_one_is_not(db):
    cid = db.execute("select id from core.company where cik = '0000000003'").fetchone()[
        0
    ]
    _add(db, cid, FIBK_Q1, "2022-03-31")
    _add(db, cid, "no-xbrl", "2022-06-30", facts=False)
    _add(db, cid, "too-old", "2014-09-30")
    _add(db, cid, "other-entity", "2016-07-05")  # FSN period 2016-06-30
    db.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, valid_to,"
        " reason) values (%s, '0000000003', 'exclude', 'other', '2016-01-01', '2016-06-30', 'r')",
        (cid,),
    )
    assert scope.filing_gaps(db) == [("0000000003", FIBK_Q1)]
    db.execute(
        "insert into fsn.filing (company_id, accession, cik, form, period, filed, fsn_set)"
        " values (%s, %s, '0000000003', '10-Q', '2022-03-31', '2022-05-09', '2022q2')",
        (cid, FIBK_Q1),
    )
    assert scope.filing_gaps(db) == []


def test_gaps_command_lists_the_company(db, monkeypatch, tmp_path):
    cid = db.execute("select id from core.company where cik = '0000000003'").fetchone()[
        0
    ]
    _add(db, cid, FIBK_Q1, "2022-03-31")
    monkeypatch.setattr(
        "scrooner_pipeline.db.connection.get_connection",
        lambda: psycopg.connect(db.info.dsn),
    )
    out = tmp_path / "gaps.txt"
    res = CliRunner().invoke(fsn.app, ["uncovered", "--gaps", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert out.read_text() == "0000000003\n"


def test_a_filing_in_two_bucket_folders_is_sharded_once(monkeypatch, tmp_path):
    row = {"adsh": "a-1", "cik": "3", "form": "10-Q", "period": "20220331"}
    monkeypatch.setattr(shard, "download", lambda p, t, c, prefix="": t)
    monkeypatch.setattr(shard, "zst_rows", lambda t: iter([row] if t == "sub" else []))
    writer, taken = shard.Writer(tmp_path), set()
    for prefix in ("", "uncovered/"):
        shard.shard_period(
            "2022q2", {"0000000003"}, tmp_path, writer, prefix, taken=taken
        )
    assert writer.counts["0000000003"]["sub"] == 1


def test_workflows_load_gaps_insert_only():
    flows = ROOT / ".github" / "workflows"
    load = (flows / "pipeline-fsn-load-bulk.yml").read_text()
    extract = (flows / "pipeline-fsn-extract-predecessors.yml").read_text()
    assert "uncovered --gaps --out gaps.txt" in extract
    flags = 'if [ "$MODE" = missing ] || [ "$MODE" = gaps ]; then F="--increment --bulk-missing"'
    assert (
        load.count(flags) == 2
    )  # dry run and write: a full load of a held company replaces its filings


SABINE = "0000710752"  # Sabine Royalty Trust, company 1271 (excluded 5a49f8e35)


@pytest.mark.parametrize(
    ("reason", "listed"),
    [
        (
            "excluded:no_statement_template_v1: royalty trust or closed-end fund, annual filings have no XBRL",
            False,
        ),
        ("", True),
        ("excluded:delisted_no_ticker: Form 15, no ticker in the rank source", True),
    ],
)
def test_uncovered_skips_only_an_exclusion_for_no_xbrl(db, monkeypatch, tmp_path, reason, listed):
    cid = db.execute(
        "insert into core.company (cik, company_name, status) values (%s, 'Sabine', 'active') returning id",
        (SABINE,),
    ).fetchone()[0]
    db.execute(
        "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report)"
        " values (%s, 'sbr', '10-K', '2026-03-01', '2025-12-31')",
        (cid,),
    )
    ranks = tmp_path / "ranks.csv"
    ranks.write_text(f'rank,company_id,cik,ticker,excluded\n2113,{cid},{SABINE},SBR,"{reason}"\n')
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(ranks))
    monkeypatch.setattr(
        "scrooner_pipeline.db.connection.get_connection",
        lambda: psycopg.connect(db.info.dsn),
    )
    out = tmp_path / "uncovered.txt"
    res = CliRunner().invoke(fsn.app, ["uncovered", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert (SABINE in out.read_text().split()) is listed
    assert f"no XBRL at SEC: {int(not listed)}" in res.output


def test_the_committed_rank_source_records_sabine_as_having_no_xbrl(monkeypatch):
    monkeypatch.delenv("TOP100_RANK_SOURCE", raising=False)
    assert SABINE in cohort.no_source_data_ciks()
