"""Reviewer Desk feedback loop (migration 0151 + scrooner_pipeline.review). Pure decisions run everywhere; the database
tests run against a throwaway copy of the Postgres test database (CI: Postgres 16) and are skipped without
SCROONER_TEST_DATABASE_URL. No live database is touched."""

from __future__ import annotations

import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.review import decide as D
from scrooner_pipeline.review import review_intake as RV
from scrooner_pipeline.review import rules_inbox as RI
from scrooner_pipeline.review.backtest_gate import BacktestResult, parse_summary

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "db"
    / "pending"
    / "0151_review_desk_feedback_loop.sql"
)
ACC = "0000000001-26-000001"
PERIOD = date(2025, 12, 31)


def structure(
    value="4374000000", dcml=-6, negating=False, tag="CashAndCashEquivalents"
) -> FilingStructure:
    s = FilingStructure(ACC, "0000000001", "10-K", date(2026, 2, 1), PERIOD, 2025, "FY")
    s.pre.append(
        PreLine(2, 5, "BS", tag, "us-gaap/2025", "Cash and equivalents", negating)
    )
    s.num[(tag, PERIOD, 0)].append(
        NumValue(tag, "us-gaap/2025", PERIOD, 0, "USD", Decimal(value), dcml)
    )
    return s


# ---------- pure decisions (no database) ----------
def vw(proposed, served, **kw):
    s = structure(**kw)
    line = D.find_line(s, 2, 5, None)
    return D.decide_value_wrong(
        line=line,
        values=D.filing_values(s, line.tag, PERIOD, "I"),
        proposed=proposed,
        served=served,
        where="cash 2025-12-31",
    )


@pytest.mark.unit
def test_value_wrong_confirmed_when_filing_equals_reviewer_and_differs_from_served():
    d = vw(Decimal("4374000000"), Decimal("4000000000"))
    assert (
        d.status == "confirmed_wrong"
        and d.new_value == Decimal("4374000000")
        and "4,374,000,000" in d.detail
    )


@pytest.mark.unit
def test_value_wrong_proof_failed_when_filing_prints_something_else_or_the_served_value():
    other = vw(Decimal("9999000000"), Decimal("4000000000"))
    assert other.status == "proof_failed" and other.filing_value == Decimal(
        "4374000000"
    )
    same = vw(Decimal("4374000000"), Decimal("4374000000"))
    assert same.status == "proof_failed" and "value we serve" in same.detail


@pytest.mark.unit
def test_value_wrong_reads_at_the_filers_rounding_and_sign():
    # the filing is in millions (dcml -6): the reviewer's 4,374,000,000 equals the stored 4,374,123,000 within half a million
    assert (
        vw(Decimal("4374000000"), Decimal("1"), value="4374123000").status
        == "confirmed_wrong"
    )
    assert (
        vw(Decimal("4374000000"), Decimal("1"), value="4375000000").status
        == "proof_failed"
    )
    # a negating line prints the opposite sign of the stored value; the reviewer's printed reading is -4,374,000,000
    d = vw(Decimal("-4374000000"), Decimal("1"), value="4374000000", negating=True)
    assert d.status == "confirmed_wrong" and d.new_value == Decimal("-4374000000")


@pytest.mark.unit
def test_value_wrong_needs_a_human_when_the_machine_cannot_place_the_cell():
    assert vw(None, Decimal(1)).status == "needs_human"
    assert (
        D.decide_value_wrong(
            line=None, values=[], proposed=Decimal(1), served=None, where="x"
        ).status
        == "needs_human"
    )
    s = structure()
    line = s.pre[0]
    assert (
        D.decide_value_wrong(
            line=line, values=[], proposed=Decimal(1), served=None, where="x"
        ).status
        == "needs_human"
    )
    s.num[(line.tag, PERIOD, 0)].append(
        NumValue(line.tag, "v", PERIOD, 0, "USD", Decimal(5), -6)
    )
    two = D.filing_values(s, line.tag, PERIOD, "I")
    assert (
        D.decide_value_wrong(
            line=line, values=two, proposed=Decimal(1), served=None, where="x"
        ).status
        == "needs_human"
    )


@pytest.mark.unit
def test_parse_backtest_summary():
    out = "tickers 1; hand rows 9; compared 9; baseline 80%; candidate 90%; r->w 0; w->r 1; net +1; BS 9 rows 90%\nreport: x"
    r = parse_summary(out, 0)
    assert (r.ok, r.compared, r.regressions, r.gains) == (True, 9, 0, 1)
    assert (
        parse_summary(out.replace("r->w 0", "r->w 2") + "\nFAIL class x", 1).ok is False
    )
    assert parse_summary("nothing", 0).ok is False


# ---------- database ----------
class FakeBacktester:
    def __init__(self, ok=True, applied=True):
        self.ok, self.applied, self.calls = ok, applied, []

    def run(self, rule_row, ticker):
        self.calls.append((rule_row["rule_id"], ticker))
        return BacktestResult(
            self.ok,
            12,
            0 if self.ok else 3,
            2,
            "backtest graded 12 key rows of this company: 2 fixed, "
            + ("0" if self.ok else "3")
            + " regressions",
            applied=self.applied,
            applied_detail="the engine now maps x" if self.applied else "with the rule the engine still predicts x as combined",
        )


@pytest.mark.unit
def test_rule_applied_needs_the_proposed_tag_mapped(tmp_path):
    from scrooner_pipeline.review.backtest_gate import rule_applied

    row = {"data_point": "dividends_paid", "when": '{"cik":"0000320193","tag":"PaymentsOfDividends","stmt":"CF"}'}
    pred = tmp_path / "AAPL-prediction.csv"
    header = "ticker,data_point,status,tags,rule\n"
    pred.write_text(header + "AAPL,dividends_paid,mapped,us-gaap:Other;us-gaap:PaymentsOfDividends,override\n")
    assert rule_applied(pred, row)[0] is True
    pred.write_text(header + "AAPL,dividends_paid,combined,us-gaap:PaymentsOfDividends,label demote\n")
    ok, why = rule_applied(pred, row)
    assert ok is False and "combined" in why and "label demote" in why
    pred.write_text(header + "AAPL,dividends_paid,mapped,us-gaap:PaymentsOfDividendsCommonStock,lib\n")
    assert rule_applied(pred, row)[0] is False  # another tag picked: the rule changed nothing
    assert rule_applied(tmp_path / "missing.csv", row)[0] is False


@pytest.fixture
def rules_dir(tmp_path):
    d = tmp_path / "rules"
    (d / "inbox").mkdir(parents=True)
    with open(d / "company.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(RI.STORE_COLUMNS)
        w.writerow(
            [
                "company.AAA.Receivables",
                "1",
                "company",
                "accounts_receivable",
                "AAA",
                "",
                "override",
                json.dumps({"cik": "0000000001", "tag": "Receivables", "stmt": "BS"}),
                json.dumps({"concept": "accounts_receivable"}),
                "company",
                "ev",
                "x",
                "2026-01-01",
                "",
            ]
        )
        w.writerow(["company.BBB.Cash", "1", "company", "cash_and_equivalents", "BBB", "", "override",
                    json.dumps({"cik": "0000000002", "tag": "Cash", "stmt": "BS"}),
                    json.dumps({"concept": "cash_and_equivalents"}), "company", "ev", "x", "2026-01-01", ""])  # fmt: skip
    (d / "inbox" / "STATUS.csv").write_text(
        "proposal_file,rule_id,status,backtest_delta,date,note\n"
    )
    return d


@pytest.fixture
def conn(isolated_database_url):
    import psycopg

    with psycopg.connect(isolated_database_url) as c:
        c.execute("create schema if not exists analytics")
        c.execute("drop view if exists analytics.shown_cell")
        c.execute("drop table if exists analytics.shown_cell")
        c.execute("create table analytics.shown_cell (company_id bigint, data_point text, period_end date, grain text,"
                  " cell_state text, value numeric, proof_id bigint, verdict text)")  # fmt: skip
        c.execute(MIGRATION.read_text())
        c.commit()
        yield c


def add(conn, desk, kind="value_wrong", **kw):
    row = dict(company_id=7, cik="0000000001", ticker="AAA", data_point="cash_and_equivalents", grain="I", period_end=PERIOD,
               accession=ACC, fsn_report=2, fsn_line=5, tag=None, proposed_value=Decimal("4374000000"), served_value=Decimal("4000000000"),
               reviewer="cfa1")  # fmt: skip
    row.update(kw)
    row.update(desk_item_id=desk, kind=kind)
    names = ", ".join(row)
    cur = conn.execute(
        f"insert into review.change ({names}) values ({', '.join(['%s'] * len(row))}) returning id",
        list(row.values()),
    )
    conn.commit()
    return cur.fetchone()[0]


def statuses(conn, cid):
    return [
        r[0]
        for r in conn.execute(
            "select status from review.change_status where change_id = %s order by id",
            (cid,),
        )
    ]


def intake(conn, rules_dir, bt=None, structs=None, **kw):
    kw.setdefault("dry_run", False)
    return RV.run_intake(conn, since_id=0, company_ids=None, max_seconds=60, backtester=bt or FakeBacktester(), rules_dir=rules_dir,
                         today="2026-12-25", loader=lambda c, accs: structs if structs is not None else {ACC: structure()}, **kw)  # fmt: skip


@pytest.mark.integration
def test_migration_is_idempotent_append_only_and_grants_exactly_the_desk_role(conn):
    conn.execute(MIGRATION.read_text())  # second apply is a no-op
    conn.commit()
    cid = add(conn, "verdict:1")
    RV.insert_status(conn, [RV.Out(cid, "received", "seen")])
    conn.commit()
    import psycopg

    for sql in ("update review.change set note = 'x'", "delete from review.change", "truncate review.change cascade",
                "update review.change_status set detail = 'x'", "delete from review.change_status", "truncate review.change_status"):  # fmt: skip
        with pytest.raises(psycopg.errors.Error, match="append-only"):
            conn.execute(sql)
        conn.rollback()
    assert (
        conn.execute(
            "select status from review.change_current where change_id = %s", (cid,)
        ).fetchone()[0]
        == "received"
    )
    # the desk writer: insert + select on change, select on status and current, nothing else
    conn.execute("set role review_desk_writer")
    conn.execute(
        "insert into review.change (desk_item_id, kind, company_id, reviewer) values ('verdict:2', 'withdraw', 7, 'cfa1')"
    )
    conn.execute("select count(*) from review.change")
    conn.execute("select count(*) from review.change_status")
    conn.execute("select count(*) from review.change_current")
    for sql in ("insert into review.change_status (change_id, status, detail, produced_by) values (1, 'live', 'x', 'desk')",
                "select 1 from analytics.shown_cell limit 1", "select 1 from core.company limit 1"):  # fmt: skip
        with pytest.raises(psycopg.errors.Error):
            conn.execute(sql)
        conn.rollback()
        conn.execute("set role review_desk_writer")
    conn.rollback()
    conn.execute("reset role")

    def priv(role, obj, p):
        return conn.execute(
            "select has_table_privilege(%s, %s, %s)", (role, obj, p)
        ).fetchone()[0]

    tables = ("review.change", "review.change_status", "review.change_current")
    got = {
        (o, p)
        for o in tables
        for p in ("select", "insert", "update", "delete", "truncate")
        if priv("review_desk_writer", o, p)
    }
    assert got == {("review.change", "select"), ("review.change", "insert"), ("review.change_status", "select"), ("review.change_current", "select")}  # fmt: skip
    seq = "select has_sequence_privilege('review_desk_writer', %s, 'usage')"
    assert conn.execute(seq, ("review.change_id_seq",)).fetchone()[0]
    assert not conn.execute(seq, ("review.change_status_id_seq",)).fetchone()[0]
    # nobody else (public) gets anything: a fresh role sees none of it
    conn.execute("drop role if exists review_probe")
    conn.execute("create role review_probe nologin")
    assert not any(priv("review_probe", o, "select") for o in tables)
    assert not conn.execute(
        "select has_schema_privilege('review_probe', 'review', 'usage')"
    ).fetchone()[0]
    conn.execute("drop role review_probe")
    conn.commit()
    row = conn.execute(
        "select rolcanlogin, rolconnlimit from pg_roles where rolname = 'review_desk_writer'"
    ).fetchone()
    assert row == (False, 3)


@pytest.mark.integration
def test_value_wrong_is_confirmed_or_failed_against_the_filing_and_a_rerun_writes_nothing(
    conn, rules_dir
):
    good = add(conn, "verdict:10")
    bad = add(conn, "verdict:11", proposed_value=Decimal("1234"))
    counts = intake(conn, rules_dir)
    assert statuses(conn, good) == ["received", "confirmed_wrong"] and statuses(
        conn, bad
    ) == ["received", "proof_failed"]
    assert counts["confirmed_wrong"] == 1 and counts["proof_failed"] == 1
    cur = conn.execute(
        "select filing_value, new_value, versions->>'intake' from review.change_current where change_id = %s",
        (good,),
    ).fetchone()
    assert cur == (Decimal("4374000000"), Decimal("4374000000"), D.INTAKE_VERSION)
    before = conn.execute("select count(*) from review.change_status").fetchone()[0]
    assert intake(conn, rules_dir) == {}
    assert (
        conn.execute("select count(*) from review.change_status").fetchone()[0]
        == before
    )


@pytest.mark.integration
def test_dry_run_writes_nothing_and_new_field_and_withdraw_are_routed(conn, rules_dir):
    v = add(conn, "verdict:20")
    intake(conn, rules_dir, dry_run=True)
    assert statuses(conn, v) == []
    nf = add(
        conn,
        "addition:1",
        kind="new_field",
        proposed_data_point="widget_count",
        proposed_value=None,
    )
    first = add(
        conn,
        "proposal:1",
        kind="mapping_change",
        proposed_data_point="accounts_receivable",
        tag="CashAndCashEquivalents",
        fsn_report=None,
        fsn_line=None,
    )
    wd = add(conn, "proposal:1:w", kind="withdraw", supersedes=first)
    intake(conn, rules_dir)
    assert statuses(conn, nf)[-1] == "needs_human"
    assert statuses(conn, wd)[-1] == "withdrawn"
    assert statuses(conn, first)[-1] == "withdrawn"
    assert (
        not (rules_dir / "inbox" / RI.INBOX_FILE).read_text().count("proposal:1\n")
        if (rules_dir / "inbox" / RI.INBOX_FILE).exists()
        else True
    )


@pytest.mark.integration
def test_mapping_change_becomes_a_rule_row_only_when_the_backtest_passes(
    conn, rules_dir
):
    kw = dict(
        kind="mapping_change",
        proposed_data_point="cash_and_equivalents",
        proposed_value=None,
        served_value=None,
    )
    ok = add(conn, "proposal:30", **kw)
    bt = FakeBacktester(True)
    intake(conn, rules_dir, bt)
    assert statuses(conn, ok) == ["received", "checking", "rule_proposed"]
    rows = list(csv.DictReader(open(rules_dir / "inbox" / RI.INBOX_FILE)))
    assert [r["rule_id"] for r in rows] == [
        "company.AAA.CashAndCashEquivalents"
    ] and rows[0]["proposed_by"] == "review:proposal:30"
    assert (
        json.loads(rows[0]["then"])["concept"] == "cash_and_equivalents"
        and json.loads(rows[0]["when"])["cik"] == "0000000001"
    )
    cur = conn.execute(
        "select rule_id, new_value, versions->'cell' from review.change_current where change_id = %s",
        (ok,),
    ).fetchone()
    assert (
        cur[0] == "company.AAA.CashAndCashEquivalents"
        and cur[1] == Decimal("4374000000")
        and cur[2]["grain"] == "I"
    )

    bad = add(conn, "proposal:31", kind="mapping_change", proposed_data_point="cash_and_equivalents", proposed_value=None, served_value=None, tag="CashAndCashEquivalents", fsn_report=None, fsn_line=None, ticker="AAA")  # fmt: skip
    intake(conn, rules_dir, FakeBacktester(False))
    assert statuses(conn, bad)[-1] == "proof_failed"
    assert (
        len(list(csv.DictReader(open(rules_dir / "inbox" / RI.INBOX_FILE)))) == 1
    )  # the failed one wrote no rule row

    inert = add(conn, "proposal:39", kind="mapping_change", proposed_data_point="cash_and_equivalents", proposed_value=None, served_value=None, tag="CashAndCashEquivalents", fsn_report=None, fsn_line=None, ticker="AAA")  # fmt: skip
    intake(conn, rules_dir, FakeBacktester(True, applied=False))
    assert statuses(conn, inert)[-1] == "needs_human"  # a clean backtest of a rule that changes nothing is no pass
    assert len(list(csv.DictReader(open(rules_dir / "inbox" / RI.INBOX_FILE)))) == 1  # and it wrote no rule row

    unknown = add(
        conn,
        "proposal:32",
        kind="mapping_change",
        proposed_data_point="not_a_data_point",
        proposed_value=None,
        served_value=None,
    )
    unmap = add(
        conn,
        "proposal:33",
        kind="mapping_change",
        proposed_data_point=None,
        proposed_value=None,
        served_value=None,
    )
    intake(conn, rules_dir)
    assert (
        statuses(conn, unknown)[-1] == "needs_human"
        and statuses(conn, unmap)[-1] == "needs_human"
    )


@pytest.mark.integration
def test_revision_supersedes_the_earlier_change_and_drops_its_unaccepted_rule_row(
    conn, rules_dir
):
    kw = dict(
        kind="mapping_change",
        proposed_data_point="cash_and_equivalents",
        proposed_value=None,
        served_value=None,
    )
    a = add(conn, "proposal:40", **kw)
    intake(conn, rules_dir)
    assert statuses(conn, a)[-1] == "rule_proposed"
    b = add(conn, "proposal:40:r2", supersedes=a, kind="value_wrong")
    intake(conn, rules_dir)
    assert (
        statuses(conn, a)[-1] == "superseded"
        and statuses(conn, b)[-1] == "confirmed_wrong"
    )
    assert list(csv.DictReader(open(rules_dir / "inbox" / RI.INBOX_FILE))) == []


@pytest.mark.integration
def test_sync_writes_live_only_when_the_cell_is_proven_with_the_expected_value(
    conn, rules_dir
):
    cid = add(conn, "verdict:50")
    intake(conn, rules_dir)
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "not_yet": 1
    }  # nothing served yet
    conn.execute(
        "insert into analytics.shown_cell values (7, 'cash_and_equivalents', %s, 'I', 'value', 4000000000, 9, 'PROVEN')",
        (PERIOD,),
    )
    conn.commit()
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "not_yet": 1
    }  # still the old value
    conn.execute(
        "update analytics.shown_cell set value = 4374000000, proof_id = 10, verdict = 'DISAGREE'"
    )
    conn.commit()
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "not_yet": 1
    }  # right value, not PROVEN
    conn.execute("update analytics.shown_cell set verdict = 'PROVEN'")
    conn.commit()
    assert RV.run_sync(conn, company_ids=None, dry_run=True, rules_dir=rules_dir) == {
        "live": 1
    }
    assert statuses(conn, cid)[-1] == "confirmed_wrong"  # a dry run writes nothing
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "live": 1
    }
    row = conn.execute(
        "select status, new_value, proof_id, cell_state from review.change_current where change_id = %s",
        (cid,),
    ).fetchone()
    assert row == ("live", Decimal("4374000000"), 10, "value")
    assert (
        RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {}
    )  # live is final


@pytest.mark.integration
def test_sync_waits_for_the_rule_to_land_and_reports_a_rejected_rule(conn, rules_dir):
    cid = add(
        conn,
        "proposal:60",
        kind="mapping_change",
        proposed_data_point="cash_and_equivalents",
        proposed_value=None,
        served_value=None,
    )
    intake(conn, rules_dir)
    conn.execute(
        "insert into analytics.shown_cell values (7, 'cash_and_equivalents', %s, 'I', 'value', 4374000000, 11, 'PROVEN')",
        (PERIOD,),
    )
    conn.commit()
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "waiting_rule_acceptance": 1
    }
    assert (
        statuses(conn, cid)[-1] == "rule_proposed"
    )  # proven value alone is not enough: the rule is not in the store yet
    with open(rules_dir / "company.csv", "a", newline="") as f:
        csv.writer(f, lineterminator="\n").writerow(["company.AAA.CashAndCashEquivalents", "1", "company", "cash_and_equivalents", "AAA", "", "override", "{}", "{}", "company", "e", "x", "d", ""])  # fmt: skip
    assert RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir) == {
        "live": 1
    }
    other = add(conn, "proposal:61", kind="mapping_change", proposed_data_point="cash_and_equivalents", proposed_value=None, served_value=None, tag="CashAndCashEquivalents", fsn_report=None, fsn_line=None)  # fmt: skip
    intake(
        conn, rules_dir
    )  # an existing accepted override for another cik/tag: no clash; own rule v2
    rid = conn.execute(
        "select rule_id from review.change_current where change_id = %s", (other,)
    ).fetchone()[0]
    (rules_dir / "company.csv").write_text(
        (rules_dir / "company.csv")
        .read_text()
        .replace("company.AAA.CashAndCashEquivalents", "zz")
    )
    (rules_dir / "inbox" / "STATUS.csv").write_text(
        f"proposal_file,rule_id,status,backtest_delta,date,note\nreview-desk.csv,{rid},rejected,x,d,breaks MSFT\n"
    )
    assert (
        RV.run_sync(conn, company_ids=None, dry_run=False, rules_dir=rules_dir).get(
            "needs_human"
        )
        == 1
    )
    assert statuses(conn, other)[-1] == "needs_human"


# ---------- the nightly hook: off by default, never fails the stage ----------
@pytest.mark.unit
def test_orchestrator_review_sync_is_off_by_default_and_never_raises(
    monkeypatch, tmp_path
):
    from scrooner_pipeline.orchestrator.stages import FlowRunner

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return (1, "boom") if "fail" in monkeypatch_state else (0, "review sync: {}")

    monkeypatch_state = set()
    r = FlowRunner(None, {}, tmp_path, root=tmp_path, run=fake_run)
    m = type("M", (), {"company_id": 7})()
    monkeypatch.delenv("REVIEW_INTAKE", raising=False)
    assert r.review_sync(m) == "" and calls == []
    monkeypatch.setenv("REVIEW_INTAKE", "on")
    assert r.review_sync(m) == "review sync: {}"
    assert calls[0][-3:] == ["--sync", "--company-ids", "7"]
    monkeypatch_state.add("fail")
    assert r.review_sync(m).startswith("review sync failed (exit 1)")
