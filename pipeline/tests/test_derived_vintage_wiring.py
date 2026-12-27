"""Ritwik 2026-12-26: the metric stages write a held derived cell with no value and its reason."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.mapper import (
    calculate,
    company_tag_map,
    derived_vintage,
    fcf_growth,
    quality_flags,
)

END = date(2015, 12, 31)
MIL = 1000000


class Cur:
    def __init__(self, written, results=()):
        self.written, self.results = written, list(results)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        pass

    def executemany(self, _sql, rows):
        self.written.extend(rows)

    def fetchone(self):
        return self.results.pop(0)

    def fetchall(self):
        return self.results.pop(0)


def _conn(written, results=()):
    cur = Cur(written, results)
    return type("Conn", (), {"cursor": lambda self: cur, "commit": lambda self: None})()


def _calculate(monkeypatch, name, source, label="FY", facts_extra=(), rows=False):
    start = date(2015, 1, 1) if label == "FY" else date(2015, 10, 1)
    periods = {1: (start, END, label), 2: (date(2015, 1, 1), END, "FY")}
    by_period = {
        10: {1: (D(120) * MIL, [7]), 2: (D(121) * MIL, [8])},
        11: {1: (D(40) * MIL, [9]), 2: (D(40) * MIL, [9])},
    }
    facts = dict(periods=periods, by_end_date={}, by_period_id=by_period)
    written = []
    monkeypatch.setattr(calculate, "_load_facts", lambda *a: facts)
    monkeypatch.setattr(calculate, "_source_holds", lambda *a: source)
    monkeypatch.setattr(calculate, "_cash_facts", lambda *a: list(facts_extra))
    monkeypatch.setattr(calculate, "metrics_to_keep", lambda *a: set())
    monkeypatch.setattr(calculate.usd_guard, "enforce", lambda *a: None)
    role = "add" if name == "net_change_in_cash" else "subtract"
    target = {
        "id": 1,
        "name": name,
        "inputs": [("cfo", 10, "add", False), ("capex", 11, role, False)],
    }
    calculate.calculate_for_company(_conn(written), 1, [target])
    if rows:
        return {r["period_label"]: r for r in written}
    return {
        r["period_label"]: (r["value"], r["is_null_reason"], r["badge"])
        for r in written
    }


def test_the_metric_stage_applies_the_hold_to_fy_and_q4(monkeypatch):
    held = (None, "not yet verified: mixed_vintage_inputs", None)
    source = derived_vintage.Source(holds={("fcf", END): "mixed_vintage_inputs"})
    assert _calculate(monkeypatch, "fcf", source)["FY"] == held
    restated = derived_vintage.Source(restated={("cfo", END): D(100) * MIL})
    assert _calculate(monkeypatch, "fcf", restated, "Q4")["Q4"] == held
    assert _calculate(monkeypatch, "fcf", restated)["FY"][1] is None


def _cash(change):
    """Cash at the two ends of the year, so the served figure can be tied (X274)."""
    opening, tag = date(2014, 12, 31), "CashAndCashEquivalentsAtCarryingValue"
    return [
        (tag, day, day, value, 1, True, True, True, 1)
        for day, value in ((opening, D(1000) * MIL), (END, D(1000) * MIL + change))
    ]


def test_the_metric_stage_never_serves_net_change_silently_without_fx(monkeypatch):
    got = _calculate(
        monkeypatch,
        "net_change_in_cash",
        derived_vintage.Source(),
        facts_extra=_cash(D(161) * MIL),
    )
    assert got["FY"] == (D(161) * MIL, None, None)
    fx = (
        "EffectOfExchangeRateOnCashAndCashEquivalents",
        date(2015, 1, 1),
        END,
        D(-1) * MIL,
        1,
        False,
        True,
        True,
        1,
    )
    got = _calculate(
        monkeypatch,
        "net_change_in_cash",
        derived_vintage.Source(),
        facts_extra=[fx, *_cash(D(160) * MIL)],
    )
    # the sections without the FX effect do not tie the cash: held, never served with a badge (X274)
    assert got["FY"] == (None, "not yet verified: cash_roll_tie_miss", None)
    line = (
        "CashAndCashEquivalentsPeriodIncreaseDecrease",
        date(2015, 1, 1),
        END,
        D(150) * MIL,
        1,
        True,
        True,
        True,
        1,
    )
    got = _calculate(
        monkeypatch,
        "net_change_in_cash",
        derived_vintage.Source(),
        facts_extra=[line, *_cash(D(150) * MIL)],
    )
    assert got["FY"] == (D(150) * MIL, None, None)
    unusable = line[:5] + (False,) + line[6:]
    got = _calculate(
        monkeypatch,
        "net_change_in_cash",
        derived_vintage.Source(),
        facts_extra=[unusable],
    )
    assert got["FY"] == (None, "not yet verified: printed_line_not_authoritative", None)


def test_the_served_printed_line_cites_the_fsn_face_line_and_no_core_fact(monkeypatch):
    line = "R8.htm:41@0000084748-23-000019"
    source = derived_vintage.Source(printed={END: (D(40511000), D(161) * MIL, line)})
    got = _calculate(
        monkeypatch,
        "net_change_in_cash",
        source,
        rows=True,
        facts_extra=_cash(D(40511000)),
    )["FY"]
    assert got["value"] == D(40511000)
    assert got["badge"] == "as_printed:net change as printed, " + line
    assert got["source_fact_ids"] is None
    # served from core.fact sections instead: their fact ids stay, no FSN citation
    got = _calculate(
        monkeypatch, "net_change_in_cash", derived_vintage.Source(), rows=True
    )["FY"]
    assert got["source_fact_ids"] and got["badge"] is None


def test_cash_facts_reads_every_copy_and_flags_the_authoritative_ones(monkeypatch):
    seen = []

    class Spy(Cur):
        def execute(self, sql, params=()):
            seen.append((sql, params))

    cur = Spy([], [[]])
    conn = type("Conn", (), {"cursor": lambda self: cur})()
    monkeypatch.setattr(calculate.usd_guard, "non_usd_companies", lambda *a: {})
    assert calculate._cash_facts(conn, 1) == []
    sql, params = seen[0]
    select, where = sql.split("where f.company_id")
    assert "f.is_authoritative" in select and "is_authoritative" not in where
    assert "10-Q" not in params[0] and "10-K" in params[0]
    assert params[4] == "EffectOfExchangeRateOn%" and params[1] == ["USD", "USN"]

    tag = "CashAndCashEquivalentsPeriodIncreaseDecrease"

    def row(value, filing, matches, acc, por=END):
        return (
            tag,
            date(2015, 1, 1),
            END,
            value,
            filing,
            True,
            acc,
            True,
            date(2016, 3, 1),
            "20-F",
            por,
            matches,
        )

    stale = row(
        D(9), 3, True, "old", por=date(2018, 12, 31)
    )  # outside the authority window
    facts = [
        row(D(1), 1, True, "a"),
        row(D(7), 1, False, "a"),
        row(D(72), 2, False, "b"),
        row(D(5), 4, True, "c"),
        stale,
    ]
    seen.clear()
    cur = Spy([], [facts, [("a", [tag], [tag]), ("b", [], None)], [], []])
    got = calculate._cash_facts(type("Conn", (), {"cursor": lambda self: cur})(), 1)
    face_sql, face_params = seen[1]
    assert (
        "l.stmt = 'CF'" in face_sql
        and "not l.inpth" in face_sql
        and face_params[-1] == ["a", "b", "c"]
    )
    # (filing, value, authoritative, on the face): the other currency is dropped beside the served one, alone it stays a
    # print with no value; a statement that does not present the element; a statement that is not loaded
    assert [(r[4], r[3], r[5], r[6]) for r in got] == [
        (1, D(1), True, True),
        (2, None, False, False),
        (4, D(5), True, None),
    ]
    assert got.fx_below == {
        (1, tag)
    }  # the net-change line the statement presents above its FX line
    # SJ reports in CNY: its CNY statement is read, never the older USD filing's figure
    monkeypatch.setattr(calculate.usd_guard, "non_usd_companies", lambda *a: {1: "CNY"})
    seen.clear()
    cur = Spy([], [[]])
    calculate._cash_facts(type("Conn", (), {"cursor": lambda self: cur})(), 1)
    assert seen[0][1][1] == ["CNY"] and "u.unit_name" in seen[0][0]


def test_quality_flags_holds_fcf_gt_net_income(monkeypatch):
    written = []
    values = {
        n: {2015: D(v)} for n, v in (("cfo", 100), ("capex", 10), ("net_income", 5))
    }
    monkeypatch.setattr(
        quality_flags,
        "_load_fy_facts",
        lambda *a: {**values, "total_debt_resolved": {}},
    )
    monkeypatch.setattr(
        quality_flags, "_fy_period_dates", lambda *a: (date(2015, 1, 1), END)
    )
    monkeypatch.setattr(quality_flags.usd_guard, "enforce", lambda *a: None)
    monkeypatch.setattr(quality_flags, "metrics_to_keep", lambda *a: set())
    loaded = []
    monkeypatch.setattr(
        derived_vintage,
        "load",
        lambda cik: (
            loaded.append(cik)
            or derived_vintage.Source(
                holds={("fcf_gt_net_income", END): "mixed_perimeter_inputs"}
            )
        ),
    )
    quality_flags.calculate_quality_flags_for_company(
        _conn(written, [("0000000007",)]),
        1,
        {"fcf_gt_net_income": 3},
        {"net_income": 1, "total_debt_resolved": 2},
    )
    assert loaded == ["0000000007"]
    assert [(r["value"], r["is_null_reason"]) for r in written] == [
        (None, "not yet verified: mixed_perimeter_inputs")
    ]


def test_fcf_growth_over_a_held_year_is_held(monkeypatch):
    reason = "not yet verified: mixed_vintage_inputs"
    written = []
    monkeypatch.setattr(
        fcf_growth,
        "_load_fcf_fy_history",
        lambda *a: {2014: D(2000000), 2016: D(3000000)},
    )
    monkeypatch.setattr(fcf_growth, "_load_held_fcf", lambda *a: {2015: reason})
    monkeypatch.setattr(
        fcf_growth,
        "_fy_period_dates",
        lambda c, i, fy: (date(fy, 1, 1), date(fy, 12, 31)),
    )
    monkeypatch.setattr(fcf_growth.usd_guard, "enforce", lambda *a: None)
    fcf_growth.calculate_fcf_growth_for_company(
        _conn(written), 1, {"fcf": 1, "fcf_growth_yoy": 2}
    )
    got = {r["period_end"].year: (r["value"], r["is_null_reason"]) for r in written}
    assert got[2015] == (None, reason) and got[2016] == (None, reason)
    assert got[2014] == (None, "missing:fcf(2013)")


def test_the_tag_map_q4_hook_reads_the_company_and_holds(monkeypatch):
    monkeypatch.setattr(
        derived_vintage,
        "load",
        lambda cik: derived_vintage.Source(restated={("cfo", END): D(100) * MIL}),
    )
    periods = {
        1: (date(2015, 1, 1), END, "duration"),
        2: (date(2015, 10, 1), END, "duration"),
    }
    cells = [
        dict(
            canonical_concept_id=10, period_id=p, value=D(v) * MIL, source_fact_ids=[p]
        )
        for p, v in ((1, 121), (2, 30))
    ]
    stats = {"held": [], "blanks": []}
    company_tag_map._hold_restated_q4(
        _conn([], [[]]), "7", cells, stats, periods, {10: ("cfo_resolved", "cash_flow")}
    )
    assert [c["period_id"] for c in cells] == [1] and stats["restated_q4_held"] == 1
