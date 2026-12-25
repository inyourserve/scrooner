"""shown_path_dry_run: the read-only comparison harness for serve.shown_cell_path@1 (PIPELINE.md M3 readiness)."""

import csv
import json
import os
from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.mapper import shown_path_dry_run as dr

D = Decimal
RULE = dr.RULE


def _row(
    label,
    value,
    start=date(2025, 1, 1),
    end=date(2025, 12, 31),
    reason=None,
    ids=None,
    mid=1,
):
    return {
        "company_id": 7,
        "metric_definition_id": mid,
        "period_start": start,
        "period_end": end,
        "period_label": label,
        "value": value,
        "is_null_reason": reason,
        "source_fact_ids": ids,
    }


@pytest.mark.unit
def test_grain_of():
    assert [dr.grain_of(x) for x in ("FY", "TTM", "Q1", "Q4")] == [
        "FY",
        "TTM",
        "Q",
        "Q",
    ]


@pytest.mark.unit
def test_compare_counts_lost_gained_and_decimal_diffs():
    off = {
        "calculate": [
            _row("FY", D("0.10")),
            _row("Q1", D("1"), end=date(2025, 3, 31)),
            _row("Q2", D("2"), end=date(2025, 6, 30)),
            _row("Q3", None, end=date(2025, 9, 30)),
        ]
    }
    on = {
        "calculate": [
            _row("FY", D("0.1000")),  # equal Decimal: no diff
            _row("Q2", D("2.5"), end=date(2025, 6, 30)),  # diff
            _row("Q3", D("3"), end=date(2025, 9, 30)),  # gained
        ]
    }
    table, lost = dr.compare(off, on, {1: "m"})
    fy, q = table[("calculate", "m", "FY")], table[("calculate", "m", "Q")]
    assert (fy.off, fy.on, fy.lost, fy.gained, fy.diffs) == (1, 1, 0, 0, 0)
    assert (q.off, q.on, q.lost, q.gained, q.diffs) == (2, 2, 1, 1, 1)
    assert q.examples[0]["off"] == "2" and q.examples[0]["on"] == "2.5"
    assert len(lost) == 1 and lost[0][5] == "Q1"


@pytest.mark.unit
def test_lost_row_with_null_on_row_counts_as_lost():
    off = {"s": [_row("TTM", D("5"))]}
    on = {"s": [_row("TTM", None, reason="input_not_served:x")]}
    table, lost = dr.compare(off, on, {1: "m"})
    c = table[("s", "m", "TTM")]
    assert (
        c.lost == 1
        and c.on == 0
        and c.on_null_rows == 1
        and c.lost_examples[0]["on_reason"] == "input_not_served:x"
    )


@pytest.mark.unit
def test_span_grain_and_classify_input():
    assert dr.span_grain(None, date(2025, 3, 31), "instant") == "I"
    assert dr.span_grain(date(2025, 1, 1), date(2025, 12, 31), "duration") == "FY"
    assert dr.span_grain(date(2025, 1, 1), date(2025, 9, 30), "duration") == "YTD"
    assert dr.span_grain(date(2025, 7, 1), date(2025, 9, 30), "duration") == "Q"
    assert dr.classify_input("YTD", None, None, True) == "grain_missing:YTD_span"
    assert dr.classify_input("Q", None, None, False) == "grain_missing:Q"
    assert dr.classify_input("Q", None, None, True) == "no_display_state_row"
    assert dr.classify_input("FY", ("OPEN", None), None, True) == "not_shown:OPEN"
    assert (
        dr.classify_input("FY", ("HIDDEN_ROW", "pre_filing"), None, True)
        == "not_shown:HIDDEN_ROW/pre_filing"
    )
    assert (
        dr.classify_input("FY", ("SHOWN_VALUE", None), "DISAGREE", True)
        == "not_proven:DISAGREE"
    )
    assert (
        dr.classify_input("FY", ("SHOWN_VALUE", None), None, True)
        == "not_proven:no_proof"
    )


class _FakeReal:
    def __init__(self):
        self.executed = []

    def cursor(self):
        return _FakeCur(self)

    def rollback(self):
        pass


class _FakeCur:
    def __init__(self, real):
        self.real = real

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None, **kw):
        self.real.executed.append(sql)

    def executemany(self, sql, rows, **kw):
        self.real.executed.append(sql)


@pytest.mark.unit
def test_capture_conn_records_metric_value_writes_and_passes_reads():
    real = _FakeReal()
    conn = dr.CaptureConn(real)
    with conn.cursor() as cur:
        cur.execute("select 1")
        cur.execute("delete from analytics.metric_value where company_id = %s", (1,))
        cur.executemany(
            "insert into analytics.metric_value (a) values (%(a)s)",
            [{"a": 1}, {"a": 2}],
        )
    conn.commit()
    assert real.executed == ["select 1"]  # nothing written reached the database
    assert conn.rows == [{"a": 1}, {"a": 2}] and conn.deletes == 1


@pytest.mark.unit
def test_set_flag_toggles_only_its_rule(monkeypatch):
    monkeypatch.setenv(rule_flags.ENV_ENABLED, "ttm.age_guard@1")
    dr.set_flag(True)
    assert rule_flags.rule_enabled(RULE) and rule_flags.rule_enabled("ttm.age_guard@1")
    dr.set_flag(False)
    assert not rule_flags.rule_enabled(RULE) and rule_flags.rule_enabled(
        "ttm.age_guard@1"
    )
    monkeypatch.delenv(rule_flags.ENV_ENABLED)
    dr.set_flag(True)
    dr.set_flag(False)
    assert rule_flags.ENV_ENABLED not in os.environ


@pytest.mark.unit
def test_sample_companies_top_plus_seeded_random(tmp_path):
    p = tmp_path / "u.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "rank",
                "company_id",
                "cik",
                "ticker",
                "name",
                "rank_basis",
                "mcap_bn",
                "excluded",
                "flags",
            ]
        )
        for r in range(1, 1501):
            w.writerow(
                [r, 1000 + r, f"{r:010d}", "T", "N", "", "", "x" if r == 5 else "", ""]
            )
    a = dr.sample_companies(str(p), 10, 5, 1)
    assert [t[2] for t in a[:9]] == [
        1,
        2,
        3,
        4,
        6,
        7,
        8,
        9,
        10,
    ]  # excluded rank 5 skipped
    tail = [t[2] for t in a[9:]]
    assert len(tail) == 5 and all(10 < r <= 1000 for r in tail)
    assert a == dr.sample_companies(str(p), 10, 5, 1)
    assert tail != [t[2] for t in dr.sample_companies(str(p), 10, 5, 2)[9:]]


class _RbReal:
    def __init__(self):
        self.executed = []
        self.rollbacks = 0

    def cursor(self, *a, **kw):
        return _FakeCur(self)

    def rollback(self):
        self.rollbacks += 1


@pytest.mark.unit
def test_per_company_error_is_recorded_and_reconnect_returns_same_conn(monkeypatch):
    """A QueryCanceled-style error in expanded makes the calculator 'reconnect'; the shim hands back the SAME
    capture connection (after a rollback) instead of raising, the error is recorded, the run goes on."""
    import psycopg
    from scrooner_pipeline.mapper import calculate, expanded_metrics, price_metrics, ttm

    real = _RbReal()
    conn = dr.CaptureConn(real)
    seen = {}

    def fake_expanded(c, ciks):
        c2 = expanded_metrics.psycopg.connect(
            "ignored"
        )  # what calculate_expanded_metrics does on OperationalError
        seen["same"] = c2 is c
        expanded_metrics.log_error(
            c2,
            "t",
            "0000000607",
            "expanded_metrics",
            psycopg.errors.QueryCanceled("120s"),
        )
        c.rows.append({"company_id": 1})
        return {}

    ran = []
    monkeypatch.setattr(expanded_metrics, "calculate_expanded_metrics", fake_expanded)
    monkeypatch.setattr(calculate, "calculate", lambda c, k: ran.append("calculate"))
    monkeypatch.setattr(ttm, "compute_growth", lambda c, k: ran.append("growth"))
    monkeypatch.setattr(
        price_metrics, "calculate_price_metrics", lambda c, k: ran.append("price")
    )
    errors = []
    out = dr.run_stages(conn, {"0000000607"}, errors, ["calculate", "expanded"], "off")
    assert seen["same"] is True and real.rollbacks == 1
    assert ran == ["calculate"]  # subset honoured: growth, price not run
    assert set(out) == {"calculate", "expanded"}
    assert errors == [
        {
            "stage": "expanded",
            "cik": "0000000607",
            "error_class": "QueryCanceled",
            "pass": "off",
            "message": "120s",
        }
    ]
    assert expanded_metrics.psycopg is psycopg  # restored


@pytest.mark.unit
def test_drop_errored_excludes_company_stage_in_both_passes():
    off = {
        "calculate": [{"company_id": 1}, {"company_id": 2}],
        "expanded": [{"company_id": 1}],
    }
    on = {"calculate": [{"company_id": 1}], "expanded": []}
    bad = {("calculate", 1)}
    assert dr.drop_errored(off, bad) == {
        "calculate": [{"company_id": 2}],
        "expanded": [{"company_id": 1}],
    }
    assert dr.drop_errored(on, bad) == {"calculate": [], "expanded": []}


@pytest.mark.unit
def test_parse_stages_and_shard():
    assert dr.parse_stages(None) == list(dr.STAGE_NAMES)
    assert dr.parse_stages("ttm_returns,calculate") == ["calculate", "ttm_returns"]
    with pytest.raises(ValueError):
        dr.parse_stages("calculate,nope")
    assert dr.parse_shard("2/4") == (2, 4) and dr.parse_shard(None) is None
    with pytest.raises(ValueError):
        dr.parse_shard("4/4")
    sample = [(cid, str(cid), cid) for cid in range(1, 21)]
    parts = [dr.shard_sample(sample, (i, 4)) for i in range(4)]
    assert all(c % 4 == i for i, p in enumerate(parts) for c, _k, _r in p)
    assert sorted(t for p in parts for t in p) == sample  # disjoint and complete


@pytest.mark.unit
def test_merge_reports_adds_company_disjoint_shards():
    def rep(n, lost, reason, err):
        return {
            "meta": {
                "companies": n,
                "seconds": n,
                "shard": f"{n}/2",
                "stages": ["calculate"],
            },
            "errors": err,
            "cells": [
                {
                    "stage": "calculate",
                    "metric": "m",
                    "grain": "FY",
                    "off": 10,
                    "on": 9,
                    "lost": lost,
                    "gained": 0,
                    "diffs": 1,
                    "diff_examples": [{"a": n}],
                    "lost_examples": [],
                    "lost_reasons": {reason: lost},
                }
            ],
        }

    m = dr.merge_reports([rep(1, 1, "r", [{"e": 1}]), rep(2, 2, "r", [])])
    c = m["cells"][0]
    assert (c["off"], c["on"], c["lost"], c["diffs"]) == (20, 18, 3, 2)
    assert c["lost_reasons"] == {"r": 3} and m["lost_reasons"] == {"r": 3}
    assert (
        m["meta"]["companies"] == 3
        and m["errors"] == [{"e": 1}]
        and len(c["diff_examples"]) == 2
    )


@pytest.mark.unit
def test_captured_commit_rolls_back_the_real_connection():
    real = _RbReal()
    dr.CaptureConn(real).commit()
    assert real.rollbacks == 1


@pytest.mark.integration
def test_captured_commit_leaves_no_open_transaction(isolated_database_url):
    """After a read and a captured commit the session is IDLE, not INTRANS (idle_in_transaction timeout target)."""
    import psycopg
    from psycopg.pq import TransactionStatus

    with psycopg.connect(
        isolated_database_url
    ) as real:  # non-autocommit: a read opens a transaction
        conn = dr.CaptureConn(real)
        with conn.cursor() as cur:
            cur.execute("select 1")
            cur.fetchone()
        assert real.info.transaction_status == TransactionStatus.INTRANS
        conn.commit()
        assert real.info.transaction_status == TransactionStatus.IDLE


@pytest.mark.unit
def test_run_stages_logs_timings_and_keeps_partial_rows(monkeypatch):
    from scrooner_pipeline.mapper import calculate, ttm

    conn = dr.CaptureConn(_RbReal())

    def boom(c, k):
        c.rows.append({"company_id": 1})
        raise RuntimeError("closed")

    monkeypatch.setattr(calculate, "calculate", lambda c, k: None)
    monkeypatch.setattr(ttm, "compute_growth", boom)
    out, timings = {}, {}
    with pytest.raises(RuntimeError):
        dr.run_stages(conn, set(), [], ["calculate", "growth"], "off", out, timings)
    assert out["growth"] == [{"company_id": 1}] and set(timings) == {
        "off:calculate",
        "off:growth",
    }


@pytest.mark.unit
def test_report_is_written_before_reasons_and_survives_a_reasons_failure(tmp_path):
    off = {"calculate": [_row("FY", D("1"), ids=[5])]}
    on = {"calculate": []}
    names = {1: "m"}
    table, lost = dr.compare(off, on, names)
    out = tmp_path / "r.json"
    seen = {}

    def boom():
        seen["on_disk_before_reasons"] = json.loads(out.read_text())["meta"][
            "reasons_status"
        ]
        raise RuntimeError("QueryCanceled")

    meta = {"companies": 1}
    dr.finish_report(table, lost, [], meta, str(out), boom, names)
    rep = json.loads(out.read_text())
    assert seen["on_disk_before_reasons"] == "pending"
    assert rep["meta"]["reasons_status"].startswith("failed:RuntimeError")
    c = rep["cells"][0]
    assert (c["stage"], c["metric"], c["grain"], c["off"], c["on"], c["lost"]) == (
        "calculate",
        "m",
        "FY",
        1,
        0,
        1,
    )


@pytest.mark.unit
def test_finish_report_records_reasons_when_ok(tmp_path):
    off = {"calculate": [_row("FY", D("1"), ids=[5])]}
    table, lost = dr.compare(off, {"calculate": []}, {1: "m"})
    out = tmp_path / "r.json"
    meta = {}
    dr.finish_report(
        table,
        lost,
        [],
        meta,
        str(out),
        lambda: {lost[0]: "x:no_display_state_row"},
        {1: "m"},
    )
    rep = json.loads(out.read_text())
    assert rep["meta"]["reasons_status"] == "ok" and rep["lost_reasons"] == {
        "x:no_display_state_row": 1
    }


class _TimeoutConn:
    closed = False

    def __init__(self):
        self.sql = []

    def execute(self, sql, *a):
        self.sql.append(sql)

    def rollback(self):
        pass

    def cursor(self):
        raise AssertionError("replaced by monkeypatch")


@pytest.mark.unit
def test_reasons_timeout_marks_that_batch_unclassified_and_continues(monkeypatch):
    from psycopg import errors as pe

    lost = [
        ("calculate", cid, 1, None, date(2025, 12, 31), "FY") for cid in range(1, 8)
    ]  # 7 companies: 2 batches
    calls = []

    def fake_batch(conn, keys, off, shown):
        calls.append(sorted({k[1] for k in keys}))
        if len(calls) == 1:
            raise pe.QueryCanceled("300s")
        return {k: "ok_reason" for k in keys}

    monkeypatch.setattr(dr, "_reasons_batch", fake_batch)
    conn = _TimeoutConn()
    out = dr.reasons_for_lost(conn, lost, {}, {})
    assert calls == [[1, 2, 3, 4, 5], [6, 7]]
    assert [out[k] for k in lost] == [dr.UNCLASSIFIED] * 5 + ["ok_reason"] * 2
    assert (
        "300s" in conn.sql[0] and dr.STATEMENT_TIMEOUT in conn.sql[-1]
    )  # raised, then restored
