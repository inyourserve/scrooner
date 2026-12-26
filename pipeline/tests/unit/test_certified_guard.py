"""certified-guard (pure + CLI exit code) and restore-before-image (DB-backed, CI: Postgres 16)."""

from __future__ import annotations

import csv
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from typer.testing import CliRunner

from scrooner_pipeline.jobs import map as map_job
from scrooner_pipeline.mapper import certified_guard as cg
from scrooner_pipeline.mapper import company_tag_map_plan as plan
from tests.unit.test_company_tag_map_db import _one, _seed

COLS = ["company_id", "data_point", "fiscal_year", "class", "reason_code", "reason",
        "shown_value", "proof_verdict", "verdict", "evidence"]


def _csv(path, rows):
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow({"company_id": 7, "reason_code": "", "reason": "", "proof_verdict": "", "verdict": "", "evidence": "", **r})
    return path


def _row(dp, fy, cls, val):
    return {"data_point": dp, "fiscal_year": fy, "class": cls, "shown_value": val}


CERT = [_row("revenue", 2024, "PROVEN", "100"), _row("cash", 2024, "REASON", ""), _row("x", 2024, "BLANK", "")]


@pytest.fixture
def all_held(monkeypatch):
    """The pure comparison: every certified key still stands (the database rule is tested below)."""

    @contextmanager
    def no_db():
        yield None

    keys = frozenset((r["data_point"], str(r["fiscal_year"])) for r in CERT)
    monkeypatch.setattr(map_job, "get_connection", no_db)
    monkeypatch.setattr(cg, "held_cells", lambda conn, company_id: keys)


def _run(tmp_path, new_rows):
    cert = _csv(tmp_path / "cert.csv", CERT)
    new = _csv(tmp_path / "new.csv", new_rows)
    rep = tmp_path / "rep.csv"
    res = CliRunner().invoke(map_job.app, ["certified-guard", "--company-id", "7", "--certified-csv", str(cert), "--coverage-csv", str(new), "--report", str(rep)])
    return res, rep


@pytest.mark.unit
def test_guard_passes_when_certified_cells_hold_and_numeric_equal_value(tmp_path, all_held):
    res, rep = _run(tmp_path, [_row("revenue", 2024, "PROVEN", "100.0"), _row("cash", 2024, "REASON", ""), _row("x", 2024, "DISAGREE", "5"), _row("new_dp", 2024, "BLANK", "")])
    assert res.exit_code == 0, res.output
    assert not rep.exists()


@pytest.mark.unit
@pytest.mark.parametrize("new_rows,kind", [
    ([_row("revenue", 2024, "PROVEN", "101"), _row("cash", 2024, "REASON", "")], "value_changed"),
    ([dict(_row("revenue", 2024, "DISAGREE", "100"), reason_code="rc"), _row("cash", 2024, "REASON", "")], "class_left_ok"),
    ([_row("cash", 2024, "REASON", "")], "missing"),
])
def test_guard_fails_and_reports_cause(tmp_path, all_held, new_rows, kind):
    res, rep = _run(tmp_path, new_rows)
    assert res.exit_code == 1, res.output
    got = list(csv.DictReader(rep.open()))
    assert [(g["data_point"], g["regression"]) for g in got] == [("revenue", kind)]
    if kind == "class_left_ok":
        assert got[0]["reason_code"] == "rc" and got[0]["new_class"] == "DISAGREE"


@pytest.mark.unit
def test_guard_ignores_other_companies_rows(tmp_path, all_held):
    other = dict(_row("revenue", 2024, "PROVEN", "1"), company_id=8)
    res, _ = _run(tmp_path, [_row("revenue", 2024, "PROVEN", "100"), _row("cash", 2024, "REASON", ""), other])
    assert res.exit_code == 0


def _state(conn, co):
    out = {}
    for t, order in (("canonical_fact", "canonical_concept_id, period_id"), ("cell_blank_reason", "data_point_name, period_end"), ("slot_protected_cell", "canonical_concept_id, period_id")):
        out[t] = conn.execute(f"select * from analytics.{t} where company_id = %s order by {order}", (co,)).fetchall()
    return out


def _seed_state(conn):
    x = _seed(conn)
    co, per, _, _ = x["company"]("0000007001", True)
    co2, per2, _, _ = x["company"]("0000007002", True)
    run = _one(conn, "insert into analytics.rule_run (rule_id, rule_version, mode, flag_name, flag_state) values ('t.r@1',1,'apply','f','on') returning run_id")
    conn.execute("set local scrooner.slot_writer = 'on'")
    for c, p in ((co, per), (co2, per2)):
        conn.execute("insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids, rule_run_id) values (%s,%s,%s,%s,'{}',%s)", (c, x["rev"], p["in"], Decimal("110"), run))
        conn.execute("insert into analytics.cell_blank_reason (run_id, company_id, data_point_name, period_grain, period_start, period_end, state, rule_id, reason_code) values (%s,%s,'tm_opex','FY','2018-01-01','2018-12-31','not_presented','t.r@1','np')", (run, c))
        conn.execute("insert into analytics.slot_protected_cell (company_id, canonical_concept_id, period_id, rule_id, value, run_id, package_sha256) values (%s,%s,%s,'t.r@1',110,'r','s')", (c, x["rev"], p["in"]))
    conn.commit()
    return x, co, co2, per, run


def _damage(conn, x, co, per):
    conn.execute("set local scrooner.writer = 'company_tag_map'")
    conn.execute("set local scrooner.slot_writer = 'on'")
    conn.execute("delete from analytics.cell_blank_reason where company_id = %s", (co,))
    conn.execute("delete from analytics.slot_protected_cell where company_id = %s", (co,))
    conn.execute("update analytics.canonical_fact set value = 999 where company_id = %s", (co,))
    conn.execute("insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) values (%s,%s,%s,5,'{}')", (co, x["opex"], per["out"]))
    conn.commit()


@pytest.mark.integration
def test_restore_puts_exact_rows_back_only_for_that_company_and_is_idempotent(isolated_database_url, tmp_path):
    with psycopg.connect(isolated_database_url) as conn:
        x, co, co2, per, run = _seed_state(conn)
        before, other_before = _state(conn, co), _state(conn, co2)
        plan.write_before_image(conn, [co, co2], tmp_path / "bi")  # the image also holds the other company
        _damage(conn, x, co, per)
        conn.execute("set local scrooner.slot_writer = 'on'")
        conn.execute("update analytics.canonical_fact set value = 5 where company_id = %s", (co2,))
        conn.commit()
        other_damaged = _state(conn, co2)
        assert _state(conn, co) != before
        rep = cg.restore_before_image(conn, co, tmp_path / "bi", apply=False)
        assert rep["mode"] == "dry_run" and _state(conn, co) != before  # dry run changes nothing
        rep = cg.restore_before_image(conn, co, tmp_path / "bi", apply=True)
        assert rep["counts"]["canonical_fact.restored"] == 1
        assert _state(conn, co) == before  # ids, values, run ids: exact
        assert _state(conn, co2) == other_damaged != other_before  # another company untouched
        cg.restore_before_image(conn, co, tmp_path / "bi", apply=True)
        assert _state(conn, co) == before  # idempotent


@pytest.mark.integration
def test_restore_keeps_the_new_source_of_an_unchanged_value_only(isolated_database_url, tmp_path):
    """BMY accounts_receivable: the image says text_stated, the rewrite reads the note fact and gets the same number; a
    certified hold must not bring back a source the resolver dropped. A changed value is restored exactly, and a plain
    rollback (flag off) stays exact. Mutations: drop the value equality (the changed row keeps the new family); drop the
    stated-family filter (the second assert block fails); ignore the flag (the first fails)."""
    with psycopg.connect(isolated_database_url) as conn:
        x, co, _co2, per, _run = _seed_state(conn)

        def set_row(family, value):
            conn.execute("set local scrooner.writer = 'company_tag_map'")
            conn.execute("set local scrooner.slot_writer = 'on'")
            conn.execute(
                "update analytics.canonical_fact set family = %s, value = %s where company_id = %s and canonical_concept_id = %s",
                (family, value, co, x["rev"]),
            )
            conn.commit()

        def family_value():
            return conn.execute(
                "select family, value from analytics.canonical_fact where company_id = %s", (co,)
            ).fetchone()

        def restore(keep):
            return cg.restore_before_image(conn, co, tmp_path / "bi", apply=True, keep_source_kind=keep)

        set_row("company_tag_map:text_stated", 110)
        plan.write_before_image(conn, [co], tmp_path / "bi")
        set_row("company_tag_map", 110)
        restore(False)
        assert family_value() == ("company_tag_map:text_stated", Decimal("110"))
        set_row("company_tag_map", 110)
        assert restore(True)["counts"]["canonical_fact.source_kept"] == 1
        assert family_value() == ("company_tag_map", Decimal("110"))
        set_row("company_tag_map:text_stated", 110)
        plan.write_before_image(conn, [co], tmp_path / "bi")
        set_row("company_tag_map", 111)
        restore(True)
        assert family_value() == ("company_tag_map:text_stated", Decimal("110"))
        set_row("company_tag_map", 110)
        plan.write_before_image(conn, [co], tmp_path / "bi")
        set_row("company_tag_map:fsn_xbrl", 110)
        restore(True)
        assert family_value() == ("company_tag_map", Decimal("110"))


SHA = "a" * 64


# the certificate rows as (data_point, fiscal_year, grain, sample_hash, invalidated)
def _cert(invalid=(), sha=SHA):
    return [(dp, 2024, "FY", sha, dp in invalid) for dp in ("revenue", "cash")]


def _certified_db(url, tmp_path, monkeypatch, rows, registry_line):
    """Company 7xxx with `rows` as certificate rows and one registry line; returns (company_id, run), run() -> the CLI
    result of a coverage export where BOTH certified values moved."""
    reg = tmp_path / "registry.csv"
    reg.write_text("ticker,date,verdict,coverage_sha256\n" + registry_line)
    monkeypatch.setattr(cg, "CERT_REGISTRY", reg)
    with psycopg.connect(url) as conn:
        co = _seed(conn)["company"]("0000007001", True)[0]
        conn.execute("update core.company set primary_ticker = 'AAA' where id = %s", (co,))
        if any(r[2] == "Q" for r in rows):  # quarter grain is pending migration 0152
            conn.execute("alter table analytics.display_cell_certificate drop constraint display_cell_certificate_grain_check")
        for i, (dp, fy, grain, sha, invalid) in enumerate(rows):
            conn.execute(
                "insert into analytics.display_cell_certificate (company_id, data_point, period_end, grain, fiscal_year,"
                " display, shown_value, accession, evidence, result, sample_hash, certificate_path, approver, certified_at,"
                " invalidated_at, invalidated_reason) values (%s,%s,%s,%s,%s,'SHOWN_VALUE',100,'0000000000-24-000001',"
                "'sampled','SAMPLED',%s,'c.json','approver','2026-12-21',case when %s then now() end,"
                "case when %s then 'recheck_regression' end)",
                (co, dp, f"2024-12-{i + 1:02d}", grain, fy, sha, invalid, invalid),
            )
        conn.commit()

    @contextmanager
    def connect():
        with psycopg.connect(url) as conn:
            yield conn

    monkeypatch.setattr(map_job, "get_connection", connect)

    def run(revenue="100", cash="50"):
        cert = _csv(tmp_path / "cert.csv", [dict(_row("revenue", 2024, "PROVEN", "100"), company_id=co),
                                            dict(_row("cash", 2024, "PROVEN", "50"), company_id=co)])
        new = _csv(tmp_path / "new.csv", [dict(_row("revenue", 2024, "PROVEN", revenue), company_id=co),
                                          dict(_row("cash", 2024, "PROVEN", cash), company_id=co)])
        rep = tmp_path / "rep.csv"
        rep.unlink(missing_ok=True)
        res = CliRunner().invoke(map_job.app, ["certified-guard", "--company-id", str(co), "--certified-csv", str(cert),
                                               "--coverage-csv", str(new), "--report", str(rep)])
        regs = [r["data_point"] for r in csv.DictReader(rep.open())] if rep.exists() else []
        return res, regs

    return co, run


def _certified(url, co):
    with psycopg.connect(url) as conn:
        return cg.is_certified(conn, co)


PASS_LINE = f"AAA,2026-12-21,PASS,{SHA}\n"


@pytest.mark.integration
def test_partial_company_holds_its_valid_cell_and_lets_the_withdrawn_one_change(isolated_database_url, tmp_path, monkeypatch):
    """Mutations: hold every certificate cell -> the cash move is reported; hold none -> the revenue move passes."""
    co, run = _certified_db(isolated_database_url, tmp_path, monkeypatch, _cert(invalid=("cash",)), PASS_LINE)
    res, regs = run(cash="51")
    assert res.exit_code == 0 and regs == [] and "(1 held)" in res.output, res.output
    res, regs = run(revenue="101", cash="51")
    assert res.exit_code == 1 and regs == ["revenue"], res.output
    assert _certified(isolated_database_url, co) is True


@pytest.mark.integration
@pytest.mark.parametrize("rows,line", [
    (_cert(invalid=("revenue", "cash")), PASS_LINE),                     # every cell withdrawn
    (_cert(sha="b" * 64), PASS_LINE),                                    # sha mismatch
    (_cert(), "AAA,2026-12-21,PASS,\n"),                                 # PASS row without a sha
    ([], PASS_LINE),                                                     # no certificate
    ([], "AAA,2026-12-21,PASS,\n"),                                      # neither
    (_cert(), PASS_LINE + f"AAA,2026-12-22,FAIL,{SHA}\n"),               # latest verdict FAIL
    ([("revenue", 2024, "Q", SHA, False)], PASS_LINE),                   # only a quarter cell stands
], ids=["all-withdrawn", "sha-mismatch", "empty-sha", "no-certificate", "nothing", "fail", "quarter-only"])
def test_nothing_is_held_without_a_standing_certificate(isolated_database_url, tmp_path, monkeypatch, rows, line):
    """Mutations: ignore invalidated_at; drop the sha match; hold the certified file when no certificate matches; take any
    PASS row; hold an annual cell on its quarter row."""
    co, run = _certified_db(isolated_database_url, tmp_path, monkeypatch, rows, line)
    res, regs = run(revenue="101", cash="51")
    assert res.exit_code == 0 and regs == [] and "(0 held)" in res.output, res.output
    assert _certified(isolated_database_url, co) is False


@pytest.mark.integration
def test_a_replaced_certificate_does_not_hold(isolated_database_url, tmp_path, monkeypatch):
    """The older certificate's valid rows are ignored: only the newest certificate's cells stand."""
    old = [("cash", 2024, "FY", "c" * 64, False)]
    co, run = _certified_db(isolated_database_url, tmp_path, monkeypatch, _cert(invalid=("cash",)), PASS_LINE)
    with psycopg.connect(isolated_database_url) as conn:
        for dp, fy, grain, sha, _ in old:
            conn.execute(
                "insert into analytics.display_cell_certificate (company_id, data_point, period_end, grain, fiscal_year,"
                " display, shown_value, accession, evidence, result, sample_hash, certificate_path, approver, certified_at)"
                " values (%s,%s,'2023-12-31',%s,%s,'SHOWN_VALUE',50,'0000000000-24-000001','sampled','SAMPLED',%s,'c.json',"
                "'approver','2026-11-01')",
                (co, dp, grain, fy, sha),
            )
    res, regs = run(cash="51")
    assert res.exit_code == 0 and "(1 held)" in res.output, res.output


def test_flow_guards_only_registry_certified_companies():
    """top100_flow.sh must ask is_certified before the guard can restore a company holding only a certificate md."""
    from pathlib import Path

    flow = (Path(__file__).resolve().parents[3] / "scripts/top100_flow.sh").read_text()
    guard_at = flow.index("certified-guard --company-id $c")  # the first call; guard_again() is only defined above
    check_at = flow.find("is_certified(k, int(sys.argv[1]))")
    assert 0 <= check_at < guard_at


@pytest.mark.integration
def test_a_cell_restore_leaves_every_other_cell_as_rewritten(isolated_database_url, tmp_path):
    """Only the listed annual cells go back: another data point (a withdrawn cell) and a quarter ending the same day keep
    the new rows. Mutations: ignore `cells` in the delete or the insert; drop the fiscal_period = 'FY' or the end date."""
    with psycopg.connect(isolated_database_url) as conn:
        x, co, _co2, per, run = _seed_state(conn)
        conn.execute("update core.period set fiscal_period = 'FY' where company_id = %s", (co,))
        q4 = _one(conn, "insert into core.period (company_id, start_date, end_date, period_type, fiscal_period) "
                        "values (%s,'2018-10-01','2018-12-31','duration','Q4') returning id", co)
        conn.execute("set local scrooner.writer = 'company_tag_map'")
        conn.execute("set local scrooner.slot_writer = 'on'")
        for concept, period, value in ((x["opex"], per["in"], 7), (x["rev"], q4, 30), (x["rev"], per["out"], 40)):
            conn.execute("insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids, rule_run_id) values (%s,%s,%s,%s,'{}',%s)", (co, concept, period, value, run))
        conn.execute("insert into analytics.cell_blank_reason (run_id, company_id, data_point_name, period_grain, period_start, period_end, state, rule_id, reason_code) values (%s,%s,'tm_rev','FY','2018-01-01','2018-12-31','not_presented','t.r@1','np')", (run, co))
        conn.commit()
        before = _state(conn, co)
        plan.write_before_image(conn, [co], tmp_path / "bi")
        _damage(conn, x, co, per)

        def values():
            return {
                (r[0], r[1]): r[2] for r in conn.execute(
                    "select canonical_concept_id, period_id, value from analytics.canonical_fact where company_id = %s", (co,))
            }

        damaged = values()
        report = tmp_path / "rep.csv"
        report.write_text("data_point,fiscal_year,period_end\ntm_rev,2018,2018-12-31\n")
        rep = cg.restore_before_image(conn, co, tmp_path / "bi", apply=True, cells=cg.report_cells(report))
        assert rep["counts"]["canonical_fact.restored"] == 1 and rep["counts"]["canonical_fact.deleted"] == 1
        assert values() == {**damaged, (x["rev"], per["in"]): Decimal("110")}
        after = _state(conn, co)
        assert [r for r in after["cell_blank_reason"]] == [r for r in before["cell_blank_reason"] if "tm_rev" in r]
        assert after["slot_protected_cell"] == before["slot_protected_cell"]


@pytest.mark.unit
def test_report_cells_refuses_a_report_it_cannot_scope(tmp_path):
    report = tmp_path / "rep.csv"
    report.write_text("data_point,fiscal_year,period_end\n")
    with pytest.raises(ValueError):
        cg.report_cells(report)
    report.write_text("data_point,fiscal_year,period_end\nrevenue,2024,\n")
    with pytest.raises(ValueError):
        cg.report_cells(report)


@pytest.mark.unit
def test_the_regression_report_carries_the_period_end_the_restore_needs(tmp_path):
    cert = {("revenue", "2024"): {"class": "PROVEN", "shown_value": "1", "period_end": "2024-12-31"}}
    rep = tmp_path / "r.csv"
    with rep.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cg.REPORT_COLUMNS)
        w.writeheader()
        w.writerows(cg.compare(cert, {}))
    assert cg.report_cells(rep) == [("revenue", date(2024, 12, 31))]


@pytest.mark.integration
@pytest.mark.parametrize("scoped", [False, True])
def test_a_restore_keeps_what_another_writer_wrote_after_the_run(isolated_database_url, tmp_path, scoped):
    """Before image, the run's writes, the after image, then another writer: only the run's untouched writes go back.
    Mutations: ignore after_dir; drop `k.ours` (the newer rows are rolled back)."""
    with psycopg.connect(isolated_database_url) as conn:
        x, co, _co2, per, run = _seed_state(conn)
        conn.execute("update core.period set fiscal_period = 'FY' where company_id = %s", (co,))
        conn.commit()
        before = _state(conn, co)
        plan.write_before_image(conn, [co], tmp_path / "bi")
        _damage(conn, x, co, per)  # the run: revenue 999, a new opex row, reason and protection rows deleted
        plan.write_before_image(conn, [co], tmp_path / "ai")
        conn.execute("set local scrooner.writer = 'company_tag_map'")
        conn.execute("set local scrooner.slot_writer = 'on'")
        conn.execute("update analytics.canonical_fact set value = 123 where company_id = %s and canonical_concept_id = %s",
                     (co, x["opex"]))  # another writer on the run's new row
        conn.execute("insert into analytics.cell_blank_reason (run_id, company_id, data_point_name, period_grain, period_start,"
                     " period_end, state, rule_id, reason_code) values (%s,%s,'tm_rev','FY','2018-01-01','2018-12-31',"
                     "'not_presented','t.r@1','new')", (run, co))
        conn.commit()
        newer = _state(conn, co)
        cells = [("tm_rev", date(2018, 12, 31)), ("tm_opex", date(2020, 12, 31))] if scoped else None
        rep = cg.restore_before_image(conn, co, tmp_path / "bi", apply=True, after_dir=tmp_path / "ai", cells=cells)
        after = _state(conn, co)
        values = {(r[2], r[3]): r[4] for r in after["canonical_fact"]}
        assert values == {(x["rev"], per["in"]): Decimal("110"), (x["opex"], per["out"]): Decimal("123")}
        assert rep["counts"]["canonical_fact.kept_newer"] == 1 and rep["counts"]["cell_blank_reason.kept_newer"] == 0
        assert [r for r in newer["cell_blank_reason"] if r not in after["cell_blank_reason"]] == []
        if not scoped:  # the run's deletions are undone; 'tm_opex' is not the data point of the other reason row
            assert after["slot_protected_cell"] == before["slot_protected_cell"]
            assert [r for r in before["cell_blank_reason"] if r not in after["cell_blank_reason"]] == []
