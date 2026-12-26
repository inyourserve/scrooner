"""Exceptions queue (0135, PIPELINE.md M5): loader sources, idempotency, close constraint, reopen, report.

Pure tests build the sources in a tmp tree; DB tests apply the migration as written to an isolated Postgres clone
(CI: postgres:16) and drive the loader/close/report functions and the CLI the way a human runs them."""

import csv
import re
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.certification import exception_queue as eq

ROOT = Path(__file__).resolve().parents[3]
SQL = next(iter((ROOT / "pipeline" / "db").glob("*/0135_*.sql"))).read_text()

COV_HEAD = "rank,ticker,company_id,data_point,fiscal_year,period_end,class,reason_code,reason,shown_value,proof_verdict,verdict,accession,r_page,locator_source,evidence,tag,value_source,docmap_status,parts,display,hide_class,stated_zero,text_stated\n"


def _cov(display, cls, code, dp="revenue", fy="2020", ticker="AAA", cid="7", val=""):
    return f"1,{ticker},{cid},{dp},{fy},{fy}-12-31,{cls},{code},,{val},,,0001-20-1,R4.htm,,,,,,,{display},,,\n"


def _tree(
    tmp_path,
    cov_rows,
    registry=None,
    reads=None,
    drill=None,
    status=None,
    failures=None,
):
    def w(rel, text):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    # an open-shown file holds only the company's OPEN cells
    w(
        f"{eq.OPEN_SHOWN}/AAA.csv",
        COV_HEAD + "".join(x for x in cov_rows if ",OPEN," in x),
    )
    w(
        eq.REGISTRY,
        registry
        or "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n",
    )
    w(eq.STATUS, status or "proposal_file,rule_id,status,backtest_delta,date,note\n")
    w(
        eq.DRILL,
        drill
        or "rule_id,version,namespace,data_point,scope,era,kind,when,then,precedence,evidence,author,date,note,proposed_by,finding\n",
    )
    (tmp_path / eq.READS).mkdir(parents=True, exist_ok=True)
    for name, text in (reads or {}).items():
        w(f"{eq.READS}/{name}", text)
    (tmp_path / eq.FAILURES).mkdir(parents=True, exist_ok=True)
    for name, text in (failures or {}).items():
        w(f"{eq.FAILURES}/{name}", text)
    return tmp_path


def test_sources_map_to_kinds_families_owners_and_keys(tmp_path):
    reg = (
        "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"
        "QQQ,2026-11-01,FAIL,aaa,s1,32,0,0.089368,r\n"
        "XYZ,2026-11-01,FAIL,zzz,s0,32,0,0.089368,r\n"
        "XYZ,2026-11-05,PASS,bbb,s2,199,0,0.0149,r\n"  # a later PASS: no exception
        "WWW,2026-11-02,FAIL,ccc,s3,32,2,0.2,r\n"
    )
    reads = {
        "AAA-0123456789ab.csv": "data_point,fiscal_year,verdict,reader,evidence\nrevenue,2020,MATCH,x,e\ncapex,2021,NEEDS_READ,x,note fact\nsbc,2021,MISMATCH,x,e2\n",
        "AAA-0123456789ab-audit.csv": "data_point,fiscal_year,verdict,reader,evidence\nfoo,2020,NEEDS_READ,x,e\n",
    }
    drill = (
        "rule_id,version,namespace,data_point,scope,era,kind,when,then,precedence,evidence,author,date,note,proposed_by,finding\n"
        "drill.ap.1,,drill,ap,all,,proposal_open,,,,drills:f,a,d,rule_gap|proof_disagree element=AccountsPayableCurrent companies=2 cells=8 days=1,a,f\n"
        "drill.ap.2,,drill,ap,all,,proposal_open,,,,drills:f,a,d,rule_gap|x element=E cells=2,a,f\n"
    )
    status = "proposal_file,rule_id,status,backtest_delta,date,note\nf,drill.ap.1,open,,d,\nf,drill.ap.2,accepted v1,,d,\n"
    fail = {
        "2026-11-22-run1.md": "# Resolver data refresh refused\n\n- line_map tests failed\n\nScope: BMY, LLY\n\nCompanies whose rows would change: BMY, LLY; values that would change: 10.\n"
    }
    cov = [
        _cov("OPEN", "UNCHECKED", "no_proof_row"),
        _cov("OPEN", "DISAGREE", "identity_break", dp="cogs", val="1500.50"),
        _cov("SHOWN_VALUE", "PROVEN", "", dp="ok"),
        _cov("HIDDEN_ROW", "REASON", "structural_not_presented", dp="hid"),
    ]
    rows = eq.build(_tree(tmp_path, cov, reg, reads, drill, status, fail))
    by = {r.idempotency_key: r for r in rows}
    assert len(rows) == len(by) == 8
    o = by["OPEN|7|revenue|2020|2020-12-31"]
    assert (o.kind, o.owner_lane, o.root_cause_family, o.ticker, o.company_id) == (
        "OPEN",
        "resolver",
        "UNCHECKED:no_proof_row",
        "AAA",
        7,
    )
    d = by["DISAGREE|7|cogs|2020|2020-12-31"]
    assert (d.owner_lane, d.root_cause_family) == (
        "proof",
        "identity_break",
    ) and "shown_value=1500.50" in d.detail
    s = by["SAMPLE_FAIL|QQQ|aaa|unrecorded"]
    assert (s.owner_lane, s.root_cause_family, s.judge_version, s.source_sha) == (
        "verifier",
        "bound_above_1.5pct",
        "unrecorded",
        "aaa",
    )
    assert by["SAMPLE_FAIL|WWW|ccc|unrecorded"].root_cause_family == "sampled_errors"
    assert not any(k.startswith("SAMPLE_FAIL|XYZ") for k in by)
    nr = by["NEEDS_READ|AAA|0123456789ab|unrecorded|capex|2021"]
    assert nr.owner_lane == "approver" and nr.judge_version == "unrecorded"
    assert (
        by["SAMPLE_FAIL|AAA|0123456789ab|unrecorded|sbc|2021"].root_cause_family
        == "read_mismatch"
    )
    dm = by["DRILL_MISS|drill.ap.1"]
    assert (dm.cells_affected, dm.owner_lane, dm.root_cause_family) == (
        8,
        "tag_expert",
        "rule_gap|proof_disagree:AccountsPayableCurrent",
    )
    assert "DRILL_MISS|drill.ap.2" not in by  # accepted
    dl = by["DEAD_LETTER|refresh|2026-11-22-run1.md"]
    assert (dl.cells_affected, dl.ticker, dl.owner_lane) == (10, "BMY", "data_engineer")
    assert "refresh_refused:line_map tests failed" == dl.root_cause_family
    text = eq.format_counts(rows)
    assert "kind OPEN: 1" in text and "DISAGREE | identity_break | 1 | 1" in text


def test_extra_csv_carries_census_fail_and_rejects_bad_rows(tmp_path):
    p = tmp_path / "x.csv"
    head = ",".join(eq.COLUMNS)
    good = {c: "" for c in eq.COLUMNS}
    good.update(
        idempotency_key="CENSUS_FAIL|AAA|sha|j1|badge",
        kind="CENSUS_FAIL",
        cell_key="AAA:sha:j1:badge",
        root_cause_family="badge",
        owner_lane="resolver",
        ticker="AAA",
        source_sha="sha",
        judge_version="j1",
        cells_affected="4",
    )
    with p.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=eq.COLUMNS)
        w.writeheader()
        w.writerow(good)
    (r,) = eq.extra_rows(p)
    assert (r.kind, r.cells_affected, r.company_id) == ("CENSUS_FAIL", 4, None)
    p.write_text(
        head
        + "\n"
        + ",".join(["k", "BOGUS", "c", "f", "resolver"] + [""] * (len(eq.COLUMNS) - 5))
        + "\n"
    )
    with pytest.raises(ValueError):
        eq.extra_rows(p)


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute("drop schema if exists ops cascade")
        c.execute(SQL)
        c.commit()
    with psycopg.connect(isolated_database_url) as c:
        yield c


def _row(**kw):
    base = dict(
        idempotency_key="OPEN|1|a|2020|2020-12-31",
        kind="OPEN",
        cell_key="a|2020|2020-12-31",
        root_cause_family="UNCHECKED:x",
        owner_lane="resolver",
        ticker="AAA",
        company_id=1,
    )
    base.update(kw)
    return eq.Row(**base)


def _count(c, where="true"):
    return c.execute(
        f"select count(*) from ops.exception_queue where {where}"
    ).fetchone()[0]


def test_load_is_idempotent_and_dry_run_writes_nothing(db):
    rows = [
        _row(),
        _row(
            idempotency_key="DISAGREE|1|b|2020|2020-12-31",
            kind="DISAGREE",
            cell_key="b",
            owner_lane="proof",
        ),
    ]
    assert eq.load(db, rows, apply=False) == {"rows": 2, "new": 2, "existing": 0}
    assert _count(db) == 0
    assert eq.load(db, rows, apply=True)["new"] == 2
    assert eq.load(db, rows, apply=True) == {"rows": 2, "new": 0, "existing": 2}
    assert _count(db) == 2
    # a reload updates the evidence in place, same row
    eq.load(db, [_row(source_sha="new", cells_affected=3)], apply=True)
    assert db.execute(
        "select source_sha, cells_affected from ops.exception_queue where kind='OPEN'"
    ).fetchone() == ("new", 3)


def test_batches_more_than_one_chunk(db):
    rows = [
        _row(idempotency_key=f"OPEN|1|c{i}", cell_key=f"c{i}")
        for i in range(eq.CHUNK + 5)
    ]
    eq.load(db, rows, apply=True)
    assert _count(db) == eq.CHUNK + 5


def test_close_needs_rule_and_test_or_evidenced_hide(db):
    eq.load(db, [_row()], apply=True)
    key = "OPEN|1|a|2020|2020-12-31"
    for kw in (
        {},
        {"rule_id": "r1"},
        {"test_path": "t.py"},
        {"hide_class": "h"},
        {"evidence": "e"},
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            eq.close_item(db, key, "me", **kw)
        db.rollback()
    assert _count(db, "closed_at is not null") == 0
    with pytest.raises(
        psycopg.errors.CheckViolation
    ):  # blank strings are not a rule id
        db.execute(
            "update ops.exception_queue set closed_at=now(), closed_by='x', close_rule_id=' ', close_test_path='t'"
        )
    db.rollback()
    assert eq.close_item(
        db, key, "me", rule_id="rule.x.v1", test_path="pipeline/tests/t.py"
    )
    assert not eq.close_item(
        db, key, "me", rule_id="rule.x.v1", test_path="p"
    )  # already closed
    eq.load(db, [_row(idempotency_key="OPEN|1|b", cell_key="b")], apply=True)
    assert eq.close_item(
        db, "OPEN|1|b", "me", hide_class="not_presented", evidence="0001-20-1 R4.htm"
    )


def test_table_rejects_bad_rows(db):
    def bad(**kw):
        with pytest.raises(psycopg.errors.CheckViolation):
            eq.load(db, [_row(**kw)], apply=True)
        db.rollback()

    bad(kind="BOGUS")
    bad(owner_lane="nobody")
    bad(cells_affected=0)
    bad(ticker=None, company_id=None)
    bad(kind="NEEDS_READ", owner_lane="resolver", judge_version="j", source_sha="s")
    bad(
        kind="SAMPLE_FAIL", owner_lane="verifier", judge_version=None, source_sha="s"
    )  # stage 5 key needs judge + sha
    bad(kind="CENSUS_FAIL", owner_lane="resolver", judge_version="j", source_sha=None)
    eq.load(
        db,
        [
            _row(
                ticker=None,
                company_id=None,
                kind="DRILL_MISS",
                owner_lane="tag_expert",
                idempotency_key="DRILL_MISS|r",
            )
        ],
        apply=True,
    )


def test_reopen_only_for_cell_kinds(db):
    cell, drill = (
        _row(),
        _row(
            kind="DRILL_MISS",
            owner_lane="tag_expert",
            idempotency_key="DRILL_MISS|r",
            ticker=None,
            company_id=None,
        ),
    )
    eq.load(db, [cell, drill], apply=True)
    for k in (cell.idempotency_key, drill.idempotency_key):
        assert eq.close_item(db, k, "me", rule_id="r", test_path="t")
    eq.load(db, [cell, drill], apply=True)
    got = dict(
        db.execute("select kind, closed_at is null from ops.exception_queue").fetchall()
    )
    assert got == {"OPEN": True, "DRILL_MISS": False}
    assert db.execute(
        "select reopened_count, close_rule_id from ops.exception_queue where kind='OPEN'"
    ).fetchone() == (1, None)


def test_report_flow_and_ranking(db):
    rows = [
        _row(
            idempotency_key="D|1",
            kind="DRILL_MISS",
            owner_lane="tag_expert",
            cell_key="1",
            ticker=None,
            root_cause_family="famA",
            cells_affected=9,
        ),
        _row(idempotency_key="O|1", cell_key="1", root_cause_family="famB"),
        _row(
            idempotency_key="O|2",
            cell_key="2",
            root_cause_family="famB",
            ticker="BBB",
            company_id=2,
        ),
        _row(idempotency_key="O|3", cell_key="3", root_cause_family="famC"),
    ]
    eq.load(db, rows, apply=True)
    eq.close_item(db, "O|3", "me", rule_id="r", test_path="t")
    db.execute(
        "update ops.exception_queue set opened_at = now() - interval '2 days' where idempotency_key = 'O|1'"
    )
    db.commit()
    text = eq.report(db, days=3, top=10)
    lines = text.splitlines()
    assert lines[0] == "open items: 3"
    assert "last 3 days: inflow 4, outflow 1 (INFLOW EXCEEDS OUTFLOW)" in text
    fam = lines[
        lines.index("family | kind | owner | items | cells_affected | companies") + 1 :
    ]
    assert fam[0].startswith("famA | DRILL_MISS | tag_expert | 1 | 9") and fam[
        1
    ].startswith("famB | OPEN | resolver | 2 | 2 | 2")
    assert not any(x.startswith("famC") for x in fam)


def test_cli_dry_run_and_apply_like_a_human(db, isolated_database_url, tmp_path):
    root = _tree(
        tmp_path,
        [
            _cov("OPEN", "BLANK", "era_unmapped"),
            _cov("OPEN", "DISAGREE", "identity_break", dp="x"),
        ],
    )
    env = {
        "PYTHONPATH": str(ROOT / "pipeline" / "src"),
        "PATH": "/usr/bin:/bin:/usr/local/bin",
    }
    base = [
        sys.executable,
        "-m",
        "scrooner_pipeline.certification.exception_queue",
        "load",
        "--root",
        str(root),
    ]
    r = subprocess.run(
        base + ["--dry-run"], capture_output=True, text=True, env=env, check=True
    )
    assert (
        "kind OPEN: 1" in r.stdout
        and "kind DISAGREE: 1" in r.stdout
        and "OPEN | BLANK:era_unmapped | 1 | 1" in r.stdout
    )
    assert _count(db) == 0
    subprocess.run(
        base + ["--apply", "--db-url", isolated_database_url],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    subprocess.run(
        base + ["--apply", "--db-url", isolated_database_url],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    db.rollback()
    assert _count(db) == 2
    rep = subprocess.run(
        [
            sys.executable,
            "-m",
            "scrooner_pipeline.certification.exception_queue",
            "report",
            "--db-url",
            isolated_database_url,
        ],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "open items: 2" in rep.stdout


def test_sync_closes_what_the_sources_no_longer_list_and_fails_closed(db, tmp_path):
    head = "rule_id,version,namespace,data_point,scope,era,kind,when,then,precedence,evidence,author,date,note,proposed_by,finding\n"
    drill = head + "".join(
        f"R{i},1,ns,dp,s,e,proposal_open,w,t,p,ev,a,d,cells={i + 1} element=E{i},x,f\n"
        for i in range(3)
    )
    open_status = "proposal_file,rule_id,status,backtest_delta,date,note\n" + "".join(
        f"f,R{i},open,0,d,n\n" for i in range(3)
    )
    root = _tree(
        tmp_path, [_cov("OPEN", "BLANK", "x", dp="a")], drill=drill, status=open_status
    )
    eq.sync(db, root)
    assert _count(db, "kind = 'DRILL_MISS' and closed_at is null") == 3
    # the Tag Expert closes R1 and R2 in the file; one orchestrator sync closes them in the DB, R0 stays open
    closed_status = "proposal_file,rule_id,status,backtest_delta,date,note\nf,R0,open,0,d,n\nf,R1,accepted,0,d,n\nf,R2,rejected,0,d,n\n"
    (root / eq.STATUS).write_text(closed_status)
    out = eq.sync(db, root)
    assert out["closed"]["DRILL_MISS"] == 2
    got = dict(
        db.execute(
            "select cell_key, closed_at is not null from ops.exception_queue where kind = 'DRILL_MISS'"
        ).fetchall()
    )
    assert got == {"R0": False, "R1": True, "R2": True}
    row = db.execute(
        "select close_rule_id, close_test_path, closed_by from ops.exception_queue where cell_key = 'R1'"
    ).fetchone()
    assert row == (eq.SYNC_CLOSE_RULE, eq.SYNC_CLOSE_TEST, "exception_queue.sync")
    # a dead letter (orchestrator-owned) is never closed by the sync
    db.execute(
        "insert into ops.exception_queue (idempotency_key, kind, cell_key, root_cause_family, owner_lane, cik) values ('DEAD_LETTER|1|1','DEAD_LETTER','cik:1','x','data_engineer','1')"
    )
    eq.sync(db, root)
    assert _count(db, "kind = 'DEAD_LETTER' and closed_at is null") == 1
    # fail closed: sources with NO drill row at all (an unreadable or emptied file) never mass-close the kind
    (root / eq.STATUS).write_text(
        "proposal_file,rule_id,status,backtest_delta,date,note\n"
    )
    out = eq.sync(db, root)
    assert (
        out["closed"]["DRILL_MISS"] == -1
        and _count(db, "kind = 'DRILL_MISS' and closed_at is null") == 1
    )


def test_open_cells_come_from_the_per_company_open_shown_files_never_a_full_export(
    tmp_path,
):
    """2026-11-30: every OPEN row was loaded from top100-coverage.csv, two weeks old. The file is deleted (2026-12-25): the
    open-shown files enrich, the live state is the source, and a leftover export on disk is never read."""
    head = "work,rank,ticker,company_id,data_point,fiscal_year,period_end,class,reason_code,reason,shown_value,accession,r_page,parts\n"
    root = _tree(tmp_path, [])
    (root / "data-team/strategy/top100-coverage.csv").write_text(
        COV_HEAD + _cov("OPEN", "BLANK", "no_value_no_reason", dp="stale_dp")
    )
    (root / eq.OPEN_SHOWN / "AAA.csv").write_text(
        head
        + "proof,1,AAA,7,revenue,2020,2020-12-31,UNCHECKED,proof_is_for_another_value,,1500,0001-20-1,R4.htm,\n"
        + "verifier,1,AAA,7,capex,2020,2020-12-31,DISAGREE,identity_break,,20,0001-20-1,R8.htm,\n"
    )
    got = {(r.kind, r.root_cause_family, r.data_point) for r in eq.coverage_rows(root)}
    assert got == {
        ("OPEN", "UNCHECKED:proof_is_for_another_value", "revenue"),
        ("DISAGREE", "identity_break", "capex"),
    }
    for f in (root / eq.OPEN_SHOWN).glob("*.csv"):
        f.unlink()
    assert eq.coverage_rows(root) == []


def _proof_stubs(c):
    """Minimal core/analytics tables with the columns the live DISAGREE source reads (same names as 0114/0130)."""
    c.execute("create schema if not exists core")
    c.execute("create schema if not exists analytics")
    # CI clones a fully migrated database (core.company, analytics.cell_proof and cell_display_state already exist);
    # a dev database may not have them. Drop first so the stub columns below are the ones under test in both.
    c.execute(
        "drop table if exists analytics.cell_display_state, analytics.cell_proof, core.company cascade"
    )
    c.execute(
        "create table core.company (id bigint primary key, cik text, primary_ticker text)"
    )
    c.execute(
        "create table analytics.cell_proof (id bigint generated always as identity primary key, company_id bigint,"
        " data_point_name text, period_grain text, period_end date, verdict text, reason_code text, shown_value numeric,"
        " shown_accession text, proved_at timestamptz default now())"
    )
    c.execute(
        "create table analytics.cell_display_state (company_id bigint, data_point text, period_end date, grain text,"
        " display text)"
    )
    c.execute("insert into core.company values (7, '0000000007', 'AAA')")
    c.commit()


def test_sync_queues_every_template_cell_whose_latest_proof_is_disagree(db, tmp_path):
    """M1 gate 2026-11-29: the sync read only top100-coverage.csv (display OPEN, a stale class), so a cell whose LATEST live proof
    is DISAGREE never got an owned row when the file still said PROVEN or the cell was hidden. Fails without live_disagree_rows."""
    _proof_stubs(db)
    states = {  # dp -> display state of a template cell, each with a latest DISAGREE proof
        "shown": "SHOWN_VALUE",
        "open": "OPEN",
        "hidrow": "HIDDEN_ROW",
        "hidyear": "HIDDEN_YEAR",
    }
    for dp, disp in states.items():
        db.execute(
            "insert into analytics.cell_display_state values (7, %s, '2020-12-31', 'FY', %s)",
            (dp, disp),
        )
        # an older PROVEN then the latest DISAGREE
        db.execute(
            "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code, proved_at)"
            " values (7, %s, 'FY', '2020-12-31', 'PROVEN', null, now() - interval '2 day')",
            (dp,),
        )
        db.execute(
            "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code, shown_value)"
            " values (7, %s, 'FY', '2020-12-31', 'DISAGREE', 'shown_differs_from_printed_line', 12.5)",
            (dp,),
        )
    # most proof rows are named <dp>_resolved (model.base_name) while cell_display_state holds the base name
    db.execute(
        "insert into analytics.cell_display_state values (7, 'equity', '2020-12-31', 'I', 'OPEN')"
    )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'equity_resolved', 'I', '2020-12-31', 'DISAGREE', 'r')"
    )
    # a cell whose latest proof is PROVEN (an older DISAGREE) must not be queued; a proof with no display-state row is outside the template
    db.execute(
        "insert into analytics.cell_display_state values (7, 'fixed', '2020-12-31', 'FY', 'SHOWN_VALUE')"
    )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code, proved_at)"
        " values (7, 'fixed', 'FY', '2020-12-31', 'DISAGREE', 'x', now() - interval '2 day')"
    )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'fixed', 'FY', '2020-12-31', 'PROVEN', null), (7, 'nontemplate', 'FY', '2020-12-31', 'DISAGREE', 'x')"
    )
    db.execute(
        "insert into analytics.cell_display_state values (7, 'revenue', '2020-12-31', 'FY', 'SHOWN_VALUE')"
    )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code, proved_at)"
        " values (7, 'revenue', 'FY', '2020-12-31', 'DISAGREE', 'x', now() - interval '2 day')"
    )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'revenue_sanity_resolved', 'FY', '2020-12-31', 'PROVEN', null)"
    )
    db.commit()
    # the coverage file lists 'open' as OPEN/UNCHECKED (kind OPEN, already owned) and 'shown' as PROVEN (no row)
    root = _tree(
        tmp_path,
        [
            _cov("OPEN", "UNCHECKED", "no_proof_row", dp="open"),
            _cov("SHOWN_VALUE", "PROVEN", "", dp="shown"),
        ],
    )
    eq.sync(db, root)
    got = dict(
        db.execute(
            "select data_point, kind || '/' || owner_lane from ops.exception_queue where closed_at is null"
        ).fetchall()
    )
    assert got == {
        "open": "OPEN/resolver",  # file row wins, no duplicate
        "shown": "DISAGREE/proof",
        "hidrow": "DISAGREE/proof",
        "hidyear": "DISAGREE/proof",
        "equity": "DISAGREE/proof",
    }
    # the cell is later proven: the next sync closes its live row
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'hidrow', 'FY', '2020-12-31', 'PROVEN', null)"
    )
    db.commit()
    out = eq.sync(db, root)
    assert out["closed"]["DISAGREE"] == 1
    assert _count(db, "kind = 'DISAGREE' and closed_at is null") == 3


class _RecordingCursor(psycopg.Cursor):
    seen: list = []

    def execute(self, query, params=None, **kw):
        self.seen.append((str(query), params))
        return super().execute(query, params, **kw)


def test_live_proof_reads_run_per_company_batch_and_keep_the_latest_per_cell_result(
    db, monkeypatch
):
    """2026-12-25: one DISTINCT ON over ~6M cell_proof rows was cancelled by the pooler at 2 minutes, so the queue never
    synced. Every statement that reads cell_proof must be restricted to a bounded batch of companies, with the same result
    as the latest row per (company, BASE data point, grain, period end). Fails without the per-company batches."""
    _proof_stubs(db)
    db.execute(
        "insert into core.company values (8, '0000000008', 'BBB'), (9, '0000000009', 'CCC')"
    )
    proof = (
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, proved_at)"
        " values (%s, %s, 'FY', '2020-12-31', %s, now() - make_interval(days => %s))"
    )
    for cid in (7, 8, 9):
        for dp in ("revenue", "capex"):
            db.execute(
                "insert into analytics.cell_display_state values (%s, %s, '2020-12-31', 'FY', 'SHOWN_VALUE')",
                (cid, dp),
            )
    # 7: the latest row of the cell is under another name of the same base data point (PROVEN): not queued
    db.execute(proof, (7, "revenue", "DISAGREE", 2))
    db.execute(proof, (7, "revenue_sanity_resolved", "PROVEN", 1))
    db.execute(proof, (7, "capex_resolved", "DISAGREE", 1))
    # 8: an old PROVEN, the latest DISAGREE comes from the revenue sanity row
    db.execute(proof, (8, "revenue_resolved", "PROVEN", 2))
    db.execute(proof, (8, "revenue_sanity_resolved", "DISAGREE", 1))
    db.execute(proof, (9, "capex", "DISAGREE", 1))
    db.commit()
    monkeypatch.setattr(eq, "COMPANY_BATCH", 2)
    _RecordingCursor.seen = []
    db.cursor_factory = _RecordingCursor
    got = [(r.company_id, r.data_point) for r in eq.live_disagree_rows(db)]
    assert got == [(7, "capex"), (8, "revenue"), (9, "capex")]
    reads = [p for q, p in _RecordingCursor.seen if "from analytics.cell_proof" in q]
    assert [p[0] for p in reads] == [[7, 8], [9]]
    _RecordingCursor.seen = []
    eq.live_open_rows(db)
    reads = [p for q, p in _RecordingCursor.seen if "from analytics.cell_proof" in q]
    assert [p[0] for p in reads] == [[7, 8], [9]]
    # past the wall-clock cap the read fails loudly and syncs nothing
    monkeypatch.setattr(eq, "READ_BUDGET_S", -1)
    with pytest.raises(TimeoutError):
        eq.live_disagree_rows(db)


def test_sql_base_name_matches_model_base_name(db):
    from scrooner_pipeline.certification.model import base_name

    for n in (
        "revenue_sanity_resolved",
        "total_debt_resolved",
        "capex",
        "x_resolved_y",
    ):
        got = db.execute(
            "select " + eq.BASE_NAME_SQL.replace("data_point_name", "%s::text"),
            (n, n),
        ).fetchone()[0]
        assert got == base_name(n)


def test_sync_queues_restated_certified_cells_the_corrected_rule_still_fails(
    db, tmp_path
):
    """MO opex FY2016-18 and BA comprehensive_income FY2016-17: certified cells stamped 'restated' whose latest face-column filing gives a
    different value need an owned resolver row; a stamp the corrected rule clears (rounding, same total) opens nothing."""
    import json
    from decimal import Decimal as D

    from scrooner_pipeline.certification import display_cert as dc

    _proof_stubs(db)
    db.execute(
        "drop table if exists analytics.display_cell_certificate cascade"
    )  # real 0132 table -> narrow stub
    db.execute(
        "create table analytics.display_cell_certificate (company_id bigint, data_point text, period_end date, grain text, "
        "fiscal_year int, display text, accession text, shown_value numeric, restate_keys jsonb, invalidated_reason text, "
        "certificate_path text)"
    )
    cells = [  # (data point, shown, later face value)
        (
            "comprehensive_income",
            "4020000000",
            "4159000000",
        ),  # ASC 606 retrospective: real
        (
            "goodwill",
            "1693000000",
            "1700000000",
        ),  # rounding in a later 10-Q: not a restatement
    ]
    doc = {"cells": []}
    rp = []
    for dp, shown, later in cells:
        doc["cells"].append(
            {
                "data_point": dp,
                "period_end": "2016-12-31",
                "accession": "A-16",
                "tag": f"T{dp}",
                "parts": [],
            }
        )
        db.execute(
            "insert into analytics.display_cell_certificate values (7, %s, '2016-12-31', 'FY', 2016, 'SHOWN_VALUE', 'A-16', %s, %s, 'restated', 'certs/c.json')",
            (dp, shown, json.dumps([{"tag": f"T{dp}", "dims": ""}])),
        )
        dcml = -8 if dp == "goodwill" else -6
        rp.append(
            ("A-16", f"T{dp}", "2016-12-31", 4, "L1", "2019-02-01", D(later), dcml)
        )
    db.commit()
    root = _tree(tmp_path, [_cov("OPEN", "BLANK", "x", dp="zzz")])
    (root / "certs").mkdir()
    (root / "certs/c.json").write_text(json.dumps(doc))
    src = dc.BundleFactSource({"restate_prints": rp})
    eq.sync(db, root, restate_source=src)
    got = db.execute(
        "select data_point, kind, owner_lane, root_cause_family from ops.exception_queue where cell_key like '%|FY|%' and closed_at is null"
    ).fetchall()
    assert got == [("comprehensive_income", "OPEN", "resolver", "RESTATED:face_column")]
    # the cell is served the latest face-column value and its stamp cleared: the next sync closes the row
    db.execute(
        "update analytics.display_cell_certificate set invalidated_reason = null"
    )
    db.commit()
    out = eq.sync(db, root, restate_source=src)
    assert (
        _count(db, "root_cause_family = 'RESTATED:face_column' and closed_at is null")
        == 0
    )
    assert out["closed"]["OPEN"] >= 1


def test_sync_closes_open_rows_whose_cell_is_live_not_open(db, tmp_path):
    """2026-11-30: the committed coverage file is stale (summary-only since 2026-11-21), so an OPEN row whose cell is now
    SHOWN_VALUE or hidden live stayed open and the gate counted it. Fails without live_not_open_cells/drop_stale_open."""
    _proof_stubs(db)
    for dp, disp in (
        ("shown", "SHOWN_VALUE"),
        ("hid", "HIDDEN_YEAR"),
        ("still", "OPEN"),
    ):
        db.execute(
            "insert into analytics.cell_display_state values (7, %s, '2020-12-31', 'FY', %s)",
            (dp, disp),
        )
    db.commit()
    rows = [
        _cov("OPEN", "REASON", "structural_not_presented", dp=dp)
        for dp in ("shown", "hid", "still", "nostate")
    ]
    eq.sync(db, _tree(tmp_path, rows))
    got = {
        r[0]
        for r in db.execute(
            "select data_point from ops.exception_queue where closed_at is null"
        ).fetchall()
    }
    assert got == {
        "still",
        "nostate",
    }  # live OPEN stays; no live row is unknown, not closed


def test_drop_stale_open_is_pure_and_keeps_unknown():
    kw = dict(
        company_id=7,
        data_point="x",
        period_end="2020-12-31",
        source_path=eq.OPEN_SHOWN + "/AAA.csv",
    )
    a = eq.Row("k1", "OPEN", "c", "f", "resolver", **kw)
    b = eq.Row("k2", "DISAGREE", "c", "f", "proof", **kw)
    assert eq.drop_stale_open([a, b], {(7, "x", "2020-12-31")}) == [b]
    assert eq.drop_stale_open([a, b], None) == [a, b]


def test_sync_queues_live_open_cells_without_the_coverage_file(db, tmp_path):
    """2026-11-30 (coordinator): the queue's OPEN source is live cell_display_state, not the stale committed CSV. A live OPEN cell
    the file does not list gets an owned row (family from its latest proof); the file's family wins where it lists the cell; a
    live DISAGREE cell is not queued twice; a non-OPEN cell is not queued. Fails without live_open_rows."""
    _proof_stubs(db)
    for dp, disp in (
        ("nofile", "OPEN"),
        ("infile", "OPEN"),
        ("dis", "OPEN"),
        ("shown", "SHOWN_VALUE"),
    ):
        db.execute(
            "insert into analytics.cell_display_state values (7, %s, '2020-12-31', 'FY', %s)",
            (dp, disp),
        )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'nofile_resolved', 'FY', '2020-12-31', 'NOT_PRESENTED', 'line_not_presented_on_statement'),"
        " (7, 'dis', 'FY', '2020-12-31', 'DISAGREE', 'identity_break')"
    )
    db.commit()
    root = _tree(
        tmp_path,
        [_cov("OPEN", "REASON", "structural_not_presented", dp="infile")],
    )
    eq.sync(db, root)
    got = {
        r[0]: (r[1], r[2])
        for r in db.execute(
            "select data_point, kind, root_cause_family from ops.exception_queue where closed_at is null"
        ).fetchall()
    }
    assert got == {
        "nofile": ("OPEN", "LIVE:NOT_PRESENTED:line_not_presented_on_statement"),
        "infile": ("OPEN", "REASON:structural_not_presented"),
        "dis": ("DISAGREE", "identity_break"),
    }


def test_live_queue_skips_quarter_cells_but_keeps_year_cells(db, tmp_path):
    """2026-12-25 M3 blockers: 271 OPEN quarter_instant_never_derived total_debt cells (grain I at a quarter end) and every OPEN
    grain Q cell landed in the queue of certified companies. A quarter cell never gets a queue row (OPEN or DISAGREE); an OPEN
    FY cell and an OPEN year-end instant (an I row whose period end is also an FY row's) are unchanged. Fails without
    NOT_QUARTER_CELL_SQL."""
    _proof_stubs(db)
    rows = [
        ("rev", "2020-12-31", "FY"),  # year cell: queued
        ("debt", "2020-12-31", "I"),  # year-end instant (an FY row ends there): queued
        ("debt", "2020-09-30", "I"),  # quarter-end instant: skipped
        ("rev", "2020-09-30", "Q"),  # quarter cell: skipped
        ("rev2", "2020-09-30", "Q"),  # quarter DISAGREE: skipped
    ]
    for dp, pe, g in rows:
        db.execute(
            "insert into analytics.cell_display_state values (7, %s, %s, %s, 'OPEN')",
            (dp, pe, g),
        )
    db.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " values (7, 'rev2', 'Q', '2020-09-30', 'DISAGREE', 'identity_break'),"
        " (7, 'debt', 'I', '2020-09-30', 'OPEN', 'quarter_instant_never_derived')"
    )
    db.commit()
    eq.sync(db, _tree(tmp_path, []))
    got = {
        (r[0], r[1])
        for r in db.execute(
            "select data_point, cell_key from ops.exception_queue where closed_at is null"
        ).fetchall()
    }
    assert got == {("rev", "rev|FY|2020-12-31"), ("debt", "debt|I|2020-12-31")}


def test_a_company_the_resolver_drain_gave_up_on_is_queued_and_closed_when_retried(
    db, tmp_path
):
    """2026-12-25: a refused resolver batch blocked the drain; an exhausted company now waits in the queue instead."""
    from scrooner_pipeline.orchestrator import refusals

    _tree(tmp_path, [_cov("OPEN", "BLANK", "x", dp="a")])
    log = tmp_path / "data-team/tags/line_map/CHANGELOG.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("| .7 | x |\n")
    for run in ("1", "2", "3"):
        refusals.record({"BADCO": "oracle BAD rose"}, run, tmp_path)
    refusals.record({"ONCE": "tests failed"}, "1", tmp_path)
    open_rows = (
        "select ticker, root_cause_family, detail from ops.exception_queue "
        "where closed_at is null and kind = 'DEAD_LETTER'"
    )
    eq.sync(db, tmp_path)
    ((ticker, family, detail),) = db.execute(open_rows).fetchall()
    assert ticker == "BADCO" and family == "refresh_refused:exhausted"
    assert "oracle BAD rose" in detail
    log.write_text("| .7 | x |\n| .8 | y |\n")  # the next rules release retries it
    assert eq.sync(db, tmp_path)["closed"]["DEAD_LETTER"] == 1
    assert db.execute(open_rows).fetchall() == []


def test_a_standing_recheck_regression_is_a_cert_withdrawal_row(tmp_path) -> None:
    a = tmp_path / "data-team/strategy/approvals"
    (a / "regressions").mkdir(parents=True)
    old, new = "a" * 64, "b" * 64
    (a / "registry.csv").write_text(
        "ticker,date,verdict,coverage_sha256,seed,n,errors,upper_bound_95,approver\n"
        f"BMY,2026-11-29,PASS,{old},s,32,0,0.09,r\n"
        f"RECERT,2026-12-22,PASS,{new},s,32,0,0.09,r\n"  # re-certified after its regression: gone
        f"FAILED,2026-12-22,FAIL,{old},s,32,1,0.14,r\n"  # the approver already ruled: gone
    )
    for t, day in (
        ("BMY", "2026-12-14"),
        ("BMY", "2026-12-21"),
        ("RECERT", "2026-12-21"),
        ("FAILED", "2026-12-21"),
    ):
        (a / "regressions" / f"{t}-{day}.md").write_text(
            f"- certified coverage sha256: `{old}`\n"
        )
    rows = eq.regression_rows(tmp_path)
    assert [(r.ticker, r.kind, r.source_path) for r in rows] == [
        (
            "BMY",
            "CENSUS_FAIL",
            "data-team/strategy/approvals/regressions/BMY-2026-12-21.md",
        )
    ]
    assert rows[0].idempotency_key == f"CERT_WITHDRAWAL|BMY|RECHECK_REGRESSION|{old}"
    # the loader reads them: without this nothing consumed approvals/regressions/ (audit row 24)
    for rel, text in (
        (eq.STATUS, "rule_id,status\n"),
        (eq.DRILL, "rule_id,kind,note\n"),
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    assert rows[0] in eq.build(tmp_path)


def _many_companies(c, n):
    """n companies, each with one live OPEN cell and one live DISAGREE cell."""
    _proof_stubs(c)
    c.execute(
        "insert into core.company select g, g::text, 'T' || g from generate_series(100, %s) g",
        (99 + n,),
    )
    c.execute(
        "insert into analytics.cell_display_state select g, dp, '2020-12-31', 'FY', d from generate_series(100, %s) g,"
        " (values ('a', 'OPEN'), ('b', 'SHOWN_VALUE')) v(dp, d)",
        (99 + n,),
    )
    c.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict, reason_code)"
        " select g, 'b', 'FY', '2020-12-31', 'DISAGREE', 'r' from generate_series(100, %s) g",
        (99 + n,),
    )
    c.commit()


def test_sync_reads_the_live_tables_in_company_batches_inside_the_budget(
    db, tmp_path, monkeypatch
):
    """2026-12-25: one statement over every company's proofs passed the statement timeout on every run from 2026-12-21. Every
    read of the display state or the proofs is scoped to at most COMPANY_BATCH companies under its own statement_timeout, and
    the whole sync finishes inside SYNC_BUDGET_S. Fails if a live read goes back to the whole population."""
    _many_companies(db, 60)
    seen: list[tuple[str, int]] = []

    class Spy(psycopg.Cursor):
        def execute(self, query, params=None, **kw):
            q = str(query)
            if "statement_timeout" in q:
                seen.append(("timeout", 0))
            elif (
                "analytics.cell_proof" in q or "analytics.cell_display_state" in q
            ) and "to_regclass" not in q:
                ids = (
                    params["ids"]
                    if isinstance(params, dict)
                    else (params[0] if params else None)
                )
                seen.append(("read", len(set(ids)) if ids else 10**9))
            return super().execute(query, params, **kw)

    db.cursor_factory = Spy
    monkeypatch.setattr(eq, "COMPANY_BATCH", 25)
    listed = _cov("OPEN", "REASON", "structural_not_presented", dp="b", cid="100")
    started = time.monotonic()
    out = eq.sync(db, _tree(tmp_path, [listed]))
    assert time.monotonic() - started < eq.SYNC_BUDGET_S
    assert out["loaded"]["rows"] == 120  # 60 OPEN + 60 DISAGREE
    reads = [n for kind, n in seen if kind == "read"]
    assert len(reads) >= 7 and max(reads) <= 25, reads
    assert seen[0][0] == "timeout"


def test_sync_over_its_wall_clock_budget_writes_nothing(db, tmp_path):
    _many_companies(db, 3)
    with pytest.raises(eq.SyncBudgetExceeded):
        eq.sync(db, _tree(tmp_path, []), budget_s=0)
    db.rollback()
    assert _count(db) == 0


def test_sync_budget_is_below_every_job_that_runs_the_sync():
    """The queue sync runs in exception-queue-sync.yml and in the orchestrator's plan and report jobs; its own wall clock
    must end it before any of them is killed (with 3 minutes left for checkout and the environment)."""
    wf = ROOT / ".github" / "workflows"

    def minutes(file, job):
        block = (wf / file).read_text().split(f"\n  {job}:\n", 1)[1]
        # `${{ inputs.full && 355 || 45 }}`: a full pass has no budget; the normal sync's limit is the last number
        return int(re.search(r"timeout-minutes: (?:\$\{\{.*\|\| )?(\d+)", block).group(1))

    jobs = [
        ("exception-queue-sync.yml", "sync"),
        ("pipeline-orchestrator.yml", "plan"),
        ("pipeline-orchestrator.yml", "report"),
    ]
    assert eq.SYNC_BUDGET_S + 180 <= min(minutes(*j) for j in jobs) * 60


def _incremental(c):
    """The stubs plus what the incremental sync needs: the display state's updated_at and ops.pipeline_event (0136)."""
    _proof_stubs(c)
    c.execute(
        "alter table analytics.cell_display_state add column updated_at timestamptz not null default now()"
    )
    c.execute(next(iter((ROOT / "pipeline" / "db").glob("*/0136_*.sql"))).read_text())
    c.commit()


def _company(c, cid, age="0 minutes", dps=("a",)):
    """A company whose display rows were written `age` ago, each cell OPEN."""
    c.execute(
        "insert into core.company values (%s, %s, %s) on conflict do nothing",
        (cid, str(cid), f"T{cid}"),
    )
    for dp in dps:
        c.execute(
            "insert into analytics.cell_display_state values (%s, %s, '2020-12-31', 'FY', 'OPEN', now() - %s::interval)",
            (cid, dp, age),
        )
    c.commit()


def _show(c, cid, age="0 minutes"):
    """A rewrite of the company's display state: every cell now shown."""
    c.execute(
        "update analytics.cell_display_state set display = 'SHOWN_VALUE', updated_at = now() - %s::interval"
        " where company_id = %s",
        (age, cid),
    )
    c.commit()


def _queued(c):
    return {
        r[0]
        for r in c.execute(
            "select company_id from ops.exception_queue where closed_at is null and kind = 'OPEN'"
        ).fetchall()
    }


def _marks(c):
    return c.execute(
        "select (versions->>'exception_queue_watermark')::timestamptz, planned_at, plan_outcome from ops.pipeline_event"
        " where source = 'exception_queue.watermark' order by id"
    ).fetchall()


def test_incremental_sync_reads_and_closes_only_the_changed_companies(db, tmp_path):
    """2026-12-25: a full pass took about 47 minutes on a loaded database. A run reads the companies whose display state was
    rewritten since the watermark; it never touches another company's rows. No watermark: the last 24 hours."""
    _incremental(db)
    _company(db, 101)
    _company(db, 102)
    _company(db, 103, age="3 days")
    root = _tree(tmp_path, [])
    out = eq.sync(db, root)
    assert (out["scope"]["no_watermark"], out["scope"]["synced"]) == (True, 2)
    assert _queued(db) == {101, 102}  # 103 is older than the first lookback
    ((mark, planned, outcome),) = _marks(db)
    assert planned is not None and outcome == "no_companies"  # never a planner event
    now = db.execute("select now()").fetchone()[0]
    assert now - mark >= eq.WATERMARK_OVERLAP
    # both are resolved, but only 101 was rewritten after the watermark: 102's row stays; 101 closes although the run found
    # no OPEN cell at all
    db.execute(
        "update analytics.cell_display_state set updated_at = now() - interval '1 hour' where company_id = 102"
    )
    db.execute(
        "update analytics.cell_display_state set display = 'SHOWN_VALUE' where company_id = 102"
    )
    _show(db, 101)
    out = eq.sync(db, root)
    assert (out["scope"]["mode"], out["scope"]["synced"]) == ("incremental", 1)
    assert out["closed"]["OPEN"] == 1 and _queued(db) == {102}
    # a full run reads everything and also moves the watermark
    out = eq.sync(db, root, full=True)
    assert (out["scope"]["mode"], out["scope"]["remaining"]) == ("full", 0)
    assert out["scope"]["failed"] == []
    assert out["closed"]["OPEN"] == 1 and _queued(db) == {103}
    assert len(_marks(db)) == 3


def _stale_three(db, tmp_path, monkeypatch):
    """Three companies queued OPEN and since resolved without a trace an incremental run would see; one company a slice."""
    _incremental(db)
    for cid in (101, 102, 103):
        _company(db, cid)
    root = _tree(tmp_path, [])
    eq.sync(db, root)
    _show(db, 101, age="1 day")
    _show(db, 102, age="1 day")
    _show(db, 103, age="1 day")
    monkeypatch.setattr(eq, "FULL_SLICE", 1)
    return root


def test_full_pass_keeps_the_slices_done_before_a_stop_and_resumes_with_the_rest(
    db, tmp_path, monkeypatch
):
    """2026-12-26: a full pass was one transaction that waited 340 minutes for a quiet database and never started."""
    root = _stale_three(db, tmp_path, monkeypatch)
    # 102 was seen longest ago: it goes first
    db.execute(
        "update ops.exception_queue set last_seen_at = now() - interval '2 days' where company_id = 102"
    )
    db.commit()
    real = eq._sync_closed

    def stops_after_one_company(conn, rows, ids=None):
        if ids and 102 not in ids:
            raise RuntimeError("job killed")
        return real(conn, rows, ids)

    monkeypatch.setattr(eq, "_sync_closed", stops_after_one_company)
    with pytest.raises(RuntimeError):
        eq.sync(db, root, full=True)
    db.rollback()
    assert _queued(db) == {101, 103} and len(_marks(db)) == 1  # no new watermark
    monkeypatch.setattr(eq, "_sync_closed", real)
    eq.sync(db, root, full=True)
    assert _queued(db) == set() and len(_marks(db)) == 2


def test_full_pass_retries_a_cancelled_slice_and_reports_one_that_never_works(
    db, tmp_path, monkeypatch
):
    root = _stale_three(db, tmp_path, monkeypatch)
    real, tries = eq._sync_closed, []

    def cancelled(conn, rows, ids=None):
        if ids in ([101], [102]):
            tries.append(ids[0])
            if ids == [102] or tries.count(101) == 1:
                raise psycopg.errors.QueryCanceled("statement timeout")
        return real(conn, rows, ids)

    monkeypatch.setattr(eq, "_sync_closed", cancelled)
    out = eq.sync(db, root, full=True)
    assert (tries.count(101), tries.count(102)) == (2, eq.FULL_TRIES)
    assert out["scope"]["failed"] == [102] and _queued(db) == {102}
    assert len(_marks(db)) == 1


def test_full_pass_starts_no_slice_after_its_budget(db, tmp_path, monkeypatch):
    root = _stale_three(db, tmp_path, monkeypatch)
    out = eq.sync(db, root, full=True, budget_s=0)
    assert out["scope"]["remaining"] == out["scope"]["companies"] >= 3 and _queued(db) == {101, 102, 103}
    assert len(_marks(db)) == 1


def test_incremental_sync_rereads_a_write_that_committed_behind_the_watermark(
    db, tmp_path
):
    """A writer's updated_at is its transaction start: a row committing after the sync read, stamped before the sync's start,
    must be seen by the next run."""
    _incremental(db)
    _company(db, 101)
    root = _tree(tmp_path, [])
    eq.sync(db, root)
    _company(db, 102, age="10 minutes")
    eq.sync(db, root)
    assert _queued(db) == {101, 102}


def test_incremental_cap_takes_the_oldest_changes_and_loses_none(
    db, tmp_path, monkeypatch
):
    _incremental(db)
    _company(db, 101, age="5 hours")
    _company(db, 102, age="4 hours")
    _company(db, 103, age="3 hours")
    monkeypatch.setattr(eq, "MAX_CHANGED", 1)
    root = _tree(tmp_path, [])
    seen = []
    for _ in range(3):
        out = eq.sync(db, root)
        assert out["scope"]["synced"] == 1
        seen.append(_queued(db))
    assert seen == [{101}, {101, 102}, {101, 102, 103}]


def test_incremental_watermark_does_not_move_when_the_sync_fails(
    db, tmp_path, monkeypatch
):
    _incremental(db)
    _company(db, 101)
    root = _tree(tmp_path, [])

    def boom(*a, **k):
        raise RuntimeError("close failed")

    monkeypatch.setattr(eq, "_sync_closed", boom)
    with pytest.raises(RuntimeError):
        eq.sync(db, root)
    db.rollback()
    assert _marks(db) == []


def test_cli_sync_is_incremental_and_full_is_by_flag(
    db, isolated_database_url, tmp_path, capsys
):
    _incremental(db)
    _company(db, 101)
    _company(db, 103, age="3 days")
    args = ["load", "--apply", "--sync-closed", "--db-url", isolated_database_url]
    args += ["--root", str(_tree(tmp_path, []))]
    assert eq.main(args) == 0
    assert "'mode': 'incremental'" in capsys.readouterr().out
    db.rollback()
    assert _queued(db) == {101}
    assert eq.main(args + ["--full"]) == 0
    assert "'mode': 'full'" in capsys.readouterr().out
    db.rollback()
    assert _queued(db) == {101, 103}


class _FakeProof:
    def __init__(self, company_id, dp, verdict):
        self.fields = {
            "company_id": company_id,
            "data_point_name": dp,
            "verdict": verdict,
            "checks": {},
        }

    def row(self):
        return dict(self.fields)


def test_a_new_or_removed_proof_alone_syncs_its_company(db, tmp_path, monkeypatch):
    """A proof can change a queue row's class, family and value without any rewrite of the display state: the proof writer
    records the company, and the next incremental run reads it."""
    from scrooner_pipeline.proof import runner

    _incremental(db)
    _company(db, 101, age="3 days")
    _company(db, 102, age="3 days")
    root = _tree(tmp_path, [])
    assert eq.sync(db, root)["scope"]["synced"] == 0
    monkeypatch.setattr(
        runner,
        "_UPSERT",
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_end, verdict) "
        "values (%(company_id)s, %(data_point_name)s, 'FY', '2020-12-31', %(verdict)s)",
    )
    runner.write_proofs(db, [_FakeProof(101, "a", "DISAGREE")])
    db.commit()
    out = eq.sync(db, root)
    assert out["scope"]["synced"] == 1
    kinds = "select kind, company_id from ops.exception_queue where closed_at is null"
    assert ("DISAGREE", 101) in db.execute(kinds).fetchall()
    assert 102 not in _queued(db)
    ((planned, outcome, same),) = db.execute(
        "select e.planned_at, e.plan_outcome, e.occurred_at = p.proved_at from ops.pipeline_event e, analytics.cell_proof p"
        " where e.source = 'proof.write'"
    ).fetchall()
    assert planned is not None and outcome == "no_companies"  # never a planner event
    assert same  # one transaction: the event carries the proof's own timestamp
    # a purge that removes a proof is a change too
    db.execute(
        "alter table analytics.cell_proof add column period_start date, add column basis text, add column rule_id text"
    )
    db.execute(
        "update analytics.cell_proof set verdict = 'PROVEN', period_start = '2020-01-01', basis = 'latest', rule_id = %s",
        (runner.RULE_ID,),
    )
    db.execute("delete from ops.pipeline_event where source = 'proof.write'")
    db.commit()
    assert runner.purge_unserved(db, 101, []) == 1
    db.commit()
    assert eq.sync(db, root)["scope"]["synced"] == 1


def test_incremental_change_read_covers_every_page_of_the_display_state(
    db, monkeypatch
):
    """The change read is split into page ranges so no statement scans the whole table: every range, the last one too."""
    _incremental(db)
    db.execute(
        "insert into analytics.cell_display_state select g, 'a', '2020-12-31', 'FY', 'OPEN', now() "
        "from generate_series(1, 2000) g"
    )
    db.commit()
    pages = db.execute(
        "select pg_relation_size('analytics.cell_display_state') / current_setting('block_size')::int"
    ).fetchone()[0]
    assert pages > 3
    start = db.execute("select now()").fetchone()[0]
    for step in (1, 3, pages, pages + 5):
        monkeypatch.setattr(eq, "CHANGED_PAGES", step)
        ids, _, changed = eq.changed_companies(
            db, start - eq.FIRST_LOOKBACK, start, limit=10_000
        )
        assert (changed, sorted(ids)) == (2000, list(range(1, 2001))), step


@pytest.mark.parametrize("fail", [False, True])
def test_sync_on_an_autocommit_connection_uses_real_transactions(
    db, tmp_path, monkeypatch, fail
):
    """The orchestrator's connection is autocommit: SET LOCAL was a no-op (a warning burst at 2026-12-25 21:05Z) and load
    and close committed statement by statement. Mutations: drop either `with _transaction` in sync."""
    url = db.info.dsn
    db.commit()
    with psycopg.connect(url, password=db.info.password, autocommit=True) as conn:
        notices: list[str] = []
        conn.add_notice_handler(lambda d: notices.append(d.message_primary))
        row = eq.Row(
            idempotency_key="DRILL_MISS|autocommit-test",
            cell_key="x|FY|2025-12-31",
            ticker="AAA",
            kind="DRILL_MISS",
            root_cause_family="t",
            owner_lane="proof",
        )
        monkeypatch.setattr(eq, "build", lambda *a, **k: [row])
        # one company, so the display orphan check runs a batch (it sets a local timeout too)
        real = eq.orphan_sync
        monkeypatch.setattr(eq, "orphan_sync", lambda c, ids, d: real(c, [1], d))
        if fail:

            def boom(*a, **k):
                raise RuntimeError("close failed")

            monkeypatch.setattr(eq, "_sync_closed", boom)
            with pytest.raises(RuntimeError):
                eq.sync(conn, tmp_path)
        else:
            eq.sync(conn, tmp_path)
        assert not [n for n in notices if "SET LOCAL" in n]
        stored = conn.execute(
            "select count(*) from ops.exception_queue where idempotency_key = %s",
            (row.idempotency_key,),
        ).fetchone()[0]
        assert stored == (0 if fail else 1)
