"""shown_path_dry_run: the read-only comparison harness for serve.shown_cell_path@1 (PIPELINE.md M3 readiness)."""

import csv
import os
from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.mapper import shown_path_dry_run as dr

D = Decimal
RULE = dr.RULE


def _row(label, value, start=date(2025, 1, 1), end=date(2025, 12, 31), reason=None, ids=None, mid=1):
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
    assert [dr.grain_of(x) for x in ("FY", "TTM", "Q1", "Q4")] == ["FY", "TTM", "Q", "Q"]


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
    assert c.lost == 1 and c.on == 0 and c.on_null_rows == 1 and c.lost_examples[0]["on_reason"] == "input_not_served:x"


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
    assert dr.classify_input("FY", ("HIDDEN_ROW", "pre_filing"), None, True) == "not_shown:HIDDEN_ROW/pre_filing"
    assert dr.classify_input("FY", ("SHOWN_VALUE", None), "DISAGREE", True) == "not_proven:DISAGREE"
    assert dr.classify_input("FY", ("SHOWN_VALUE", None), None, True) == "not_proven:no_proof"


class _FakeReal:
    def __init__(self):
        self.executed = []

    def cursor(self):
        return _FakeCur(self)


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
            "insert into analytics.metric_value (a) values (%(a)s)", [{"a": 1}, {"a": 2}]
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
    assert not rule_flags.rule_enabled(RULE) and rule_flags.rule_enabled("ttm.age_guard@1")
    monkeypatch.delenv(rule_flags.ENV_ENABLED)
    dr.set_flag(True)
    dr.set_flag(False)
    assert rule_flags.ENV_ENABLED not in os.environ


@pytest.mark.unit
def test_sample_companies_top_plus_seeded_random(tmp_path):
    p = tmp_path / "u.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "company_id", "cik", "ticker", "name", "rank_basis", "mcap_bn", "excluded", "flags"])
        for r in range(1, 1501):
            w.writerow([r, 1000 + r, f"{r:010d}", "T", "N", "", "", "x" if r == 5 else "", ""])
    a = dr.sample_companies(str(p), 10, 5, 1)
    assert [t[2] for t in a[:9]] == [1, 2, 3, 4, 6, 7, 8, 9, 10]  # excluded rank 5 skipped
    tail = [t[2] for t in a[9:]]
    assert len(tail) == 5 and all(10 < r <= 1000 for r in tail)
    assert a == dr.sample_companies(str(p), 10, 5, 1)
    assert tail != [t[2] for t in dr.sample_companies(str(p), 10, 5, 2)[9:]]
