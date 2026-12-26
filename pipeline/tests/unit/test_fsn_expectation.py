"""Which missing filings stage 1 is asked for (fsn_store/expectation.py). 2026-12-26: 5,845 accessions named by new_filing
events were not in fsn.filing; SEC's submissions payload marked 5,758 of them isXBRL=0 (nothing to ingest), and the rest
could not be asked for again because their event had already been consumed."""

from datetime import date
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline import operations
from scrooner_pipeline.fsn_store import expectation, increment
from scrooner_pipeline.orchestrator import cohort, producers, stages, store
from scrooner_pipeline.orchestrator.worker import Item

CIK = "0000000111"
PAYLOAD = {
    "base": {
        "filings": {
            "recent": {
                "accessionNumber": ["no-xbrl", "has-xbrl", "excluded"],
                "isXBRL": [0, 1, 1],
            }
        }
    },
    "page": {"accessionNumber": ["old-no-xbrl"], "isXBRL": [0]},
}
MEMBERS = [cohort.Member(1, "AAA", 1, CIK)]


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        cid = c.execute(
            "insert into core.company (cik, company_name) values (%s, 'AAA') returning id",
            (CIK,),
        ).fetchone()[0]
        raw = {}
        for name in PAYLOAD:
            raw[name] = c.execute(
                "insert into raw.sec_submissions (cik, fetched_at, source_url, sha256, storage_path, http_status)"
                " values (%s, '2026-12-01', 'u', %s, %s, 200) returning id",
                (CIK, f"sha-{name}", name),
            ).fetchone()[0]
        for acc, src, period in (
            ("held", "base", "2025-12-31"),
            ("no-xbrl", "base", "2025-09-30"),
            ("has-xbrl", "base", "2025-06-30"),
            ("excluded", "base", "2015-03-31"),
            ("old-no-xbrl", "page", "2016-03-31"),
        ):
            c.execute(
                "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report,"
                " raw_submission_id) values (%s, %s, '10-Q', %s, %s, %s)",
                (cid, acc, period, period, raw[src]),
            )
        c.execute(
            "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from,"
            " valid_to, reason) values (%s, %s, 'exclude', 'other', '2015-01-01', '2015-12-31', 't')",
            (cid, CIK),
        )
        c.execute(
            "insert into fsn.filing (company_id, accession, cik, form, period, filed, fsn_set)"
            " values (%s, 'held', %s, '10-Q', '2025-12-31', '2026-01-31', '2025q4')",
            (cid, CIK),
        )
        yield c


def classify(db, load=PAYLOAD.__getitem__, **kw):
    return expectation.classify(
        db, [CIK], forms=producers.PERIODIC, since=producers.SINCE, load=load, **kw
    )


def asked(db):
    return [
        r[0]["accessions"]
        for r in db.execute(
            "select versions from ops.pipeline_event order by id"
        ).fetchall()
    ]


def test_filings_without_xbrl_are_recorded_with_evidence_and_never_asked_for(db):
    out = classify(db)
    assert (out["no_xbrl"], out["expected"], out["held"]) == (2, 2, set())
    rows = db.execute(
        "select cell_key, close_hide_class, source_sha, source_path, closed_at is not null"
        " from ops.exception_queue order by cell_key"
    ).fetchall()
    assert rows == [
        ("filing:no-xbrl", "no_xbrl_at_source", "sha-base", "base", True),
        ("filing:old-no-xbrl", "no_xbrl_at_source", "sha-page", "page", True),
    ]
    assert producers.new_filings(db, MEMBERS) == 1
    # not the two without XBRL, not the excluded window's
    assert asked(db) == [["has-xbrl"]]
    # asked once under this contract: only 'excluded', which no event asks for, is looked at again
    assert classify(db)["expected"] == 1
    found = increment.candidates(db, [CIK], date(2014, 1, 1))
    assert [c.accession for c in found] == ["has-xbrl"]
    cid = db.execute("select id from core.company").fetchone()[0]
    missing = operations.fetch_fsn_missing_filings(db, [cid], date(2026, 12, 26))
    assert [r[1] for r in missing] == ["has-xbrl"]


def test_an_event_consumed_before_the_current_contract_is_asked_again(db):
    classify(db)
    store.emit_event(
        db,
        cik=CIK,
        cause="new_filing",
        versions={"accessions": ["has-xbrl"], "from_stage": 1},
        source="collector",
    )
    assert producers.new_filings(db, MEMBERS) == 1
    assert producers.new_filings(db, MEMBERS) == 0


def test_a_first_load_tried_before_the_current_contract_is_asked_again(db):
    db.execute("delete from fsn.filing")
    classify(db)
    store.emit_event(
        db,
        cik=CIK,
        cause="new_filing",
        versions={"accessions": ["x"], "from_stage": 1, "first_load": True},
        source="collector",
    )
    assert producers.first_loads(db, MEMBERS) == 1
    assert asked(db)[-1] == ["has-xbrl", "held"]


def test_a_dry_run_records_nothing_and_an_unreadable_payload_holds_the_company(db):
    assert classify(db, write=False)["no_xbrl"] == 2
    assert db.execute("select count(*) from ops.exception_queue").fetchone()[0] == 0

    def broken(path):
        raise OSError("storage 500")

    out = classify(db, load=broken)
    assert out["held"] == {CIK} and out["no_xbrl"] == 0


def test_stage1_does_not_wait_for_a_filing_without_xbrl(db, tmp_path):
    classify(db)
    report = tmp_path / "nightly.json"
    report.write_text('{"filings": []}')
    runner = stages.FlowRunner(db, {}, tmp_path)
    item = Item(
        1,
        CIK,
        1,
        ["new_filing"],
        {"new_filing": [{"accessions": ["no-xbrl", "held"]}]},
        False,
        1,
    )
    assert runner._ingest_result(item, report, 0).status == "done"


def test_the_plan_job_can_read_the_stored_payloads():
    """classify_expectations needs the Storage settings in the job that runs `plan`; without them it fails every run."""
    workflow = (
        Path(__file__).parents[3] / ".github/workflows/pipeline-orchestrator.yml"
    ).read_text()
    job = workflow.split("\n  plan:\n", 1)[1].split("\n  resolver:\n", 1)[0]
    env = job.split("\n    steps:\n", 1)[0]
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SEC_USER_AGENT"):
        assert f"{name}: ${{{{ secrets.{name} }}}}" in env


def test_a_company_the_cohort_never_plans_still_gets_a_reason_per_filing(db):
    out = classify(
        db,
        not_planned={CIK: "excluded:no_statement_template"},
        load=PAYLOAD.__getitem__,
    )
    assert (out["no_xbrl"], out["not_planned"], out["expected"]) == (2, 2, 0)
    rows = db.execute(
        "select cell_key, close_evidence from ops.exception_queue where root_cause_family = 'ingest:company_not_planned'"
        " order by cell_key"
    ).fetchall()
    assert [r[0] for r in rows] == ["filing:excluded", "filing:has-xbrl"]
    assert "no_statement_template" in rows[0][1]
    assert classify(db, not_planned={CIK: "x"})["not_planned"] == 0  # read once
    # the exclusion lifted: the filing with XBRL is asked for again
    assert producers.new_filings(db, MEMBERS) == 1
    assert asked(db) == [["has-xbrl"]]


def test_producers_classify_the_retired_companies(db):
    out = producers.classify_expectations(
        db, [], load=PAYLOAD.__getitem__, not_planned={CIK: "r"}
    )
    assert out["no_xbrl"] == 2


def test_older_pages_from_an_earlier_fetch_are_read(db):
    db.execute(
        "insert into raw.sec_submissions (cik, fetched_at, source_url, sha256, storage_path, http_status)"
        " values (%s, '2026-12-20', 'u', 'sha-new', 'later/base', 200)",
        (CIK,),
    )
    payload = {**PAYLOAD, "later/base": PAYLOAD["base"]}
    # the newest fetch holds only the recent file; the page stored before it still counts
    assert classify(db, load=payload.__getitem__)["no_xbrl"] == 2
    assert db.execute(
        "select source_path from ops.exception_queue where cell_key = 'filing:no-xbrl'"
    ).fetchone() == ("later/base",)


def test_a_filing_no_payload_lists_gets_its_own_reason_and_stays_expected(db):
    empty = {"base": {"filings": {"recent": {}}}, "page": {}}
    out = classify(db, load=empty.__getitem__)
    assert (out["not_listed"], out["expected"], out["no_xbrl"]) == (4, 4, 0)
    open_rows = (
        "select count(*) from ops.exception_queue where closed_at is null"
        " and root_cause_family = 'ingest:not_in_submissions'"
    )
    assert db.execute(open_rows).fetchone() == (4,)
    assert producers.new_filings(db, MEMBERS) == 1  # still asked for
    cid = db.execute("select id from core.company").fetchone()[0]
    db.execute(
        "insert into fsn.filing (company_id, accession, cik, form, period, filed, fsn_set)"
        " values (%s, 'has-xbrl', %s, '10-Q', '2025-06-30', '2025-07-31', '2025q3')",
        (cid, CIK),
    )
    classify(db, load=empty.__getitem__)
    assert db.execute(open_rows).fetchone() == (3,)


def _blocked(db, accession_periods):
    """A waiting item and the company's annual reports, each (accession, payload file, period)."""
    cid = db.execute("select id from core.company").fetchone()[0]
    raw = db.execute("select id from raw.sec_submissions limit 1").fetchone()[0]
    for accession, period in accession_periods:
        db.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report,"
            " raw_submission_id) values (%s, %s, '10-K', %s, %s, %s)",
            (cid, accession, period, period, raw),
        )
    db.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, last_error)"
        " values (%s, 3, '{new_filing}', '{}', repeat('a', 64), 'blocked_on_ingest', 'no annual yet')",
        (CIK,),
    )


def _reason(db):
    return db.execute("select last_error from ops.work_item").fetchone()[0]


def test_a_first_annual_without_xbrl_is_the_reason_on_the_waiting_item(db):
    _blocked(db, [("first-10k", "2025-12-31")])
    payload = {
        **PAYLOAD,
        "base": {
            "filings": {"recent": {"accessionNumber": ["first-10k"], "isXBRL": [0]}}
        },
    }
    out = producers.classify_expectations(
        db, MEMBERS, load=payload.__getitem__, not_planned={}
    )
    assert out["blocked_explained"] == 1
    assert "no XBRL" in _reason(db) and "10-K first-10k filed 2025-12-31" in _reason(db)
    again = producers.classify_expectations(
        db, MEMBERS, load=payload.__getitem__, not_planned={}
    )
    assert again["blocked_explained"] == 0


def test_an_annual_that_can_still_land_keeps_the_waiting_reason(db):
    _blocked(db, [("first-10k", "2024-12-31"), ("second-10k", "2025-12-31")])
    payload = {
        **PAYLOAD,
        "base": {
            "filings": {
                "recent": {
                    "accessionNumber": ["first-10k", "second-10k"],
                    "isXBRL": [0, 1],
                }
            }
        },
    }
    out = producers.classify_expectations(
        db, MEMBERS, load=payload.__getitem__, not_planned={}
    )
    assert out["blocked_explained"] == 0 and _reason(db) == "no annual yet"
