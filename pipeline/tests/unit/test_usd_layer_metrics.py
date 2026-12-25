"""USD layer for metrics (decision 2026-12-25): amounts and price ratios on converted inputs, ratios native, shares never, no
stale rate. Mutation checks: use the end rate for a quarter, convert in the native basis, keep a quarter with no rate, ignore the
switch in price_metrics._usd_context -> a named test fails."""

from datetime import date, timedelta
from decimal import Decimal as D

from scrooner_pipeline.common import fx_convert as fx
from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.mapper import price_metrics as pm
from scrooner_pipeline.metrics import usd_layer as ul


def _table(start, days, rate_of):
    rows, d = [], start
    while d < start + timedelta(days=days):
        if d.weekday() < 5:
            rows.append(fx.Rate(d, "EUR", D(rate_of(d)), "usd_per_ccy"))
        d += timedelta(days=1)
    return fx.build_table(rows)


FLAT = _table(date(2024, 12, 1), 700, lambda d: "1.10")
RAMP = _table(date(2025, 1, 1), 100, lambda d: "1.0" if d < date(2025, 3, 1) else "2.0")


def test_basis_of_metric():
    assert ul.basis_of("percentage", False) == ul.NATIVE  # growth, margins
    assert ul.basis_of("multiple", False) == ul.NATIVE  # a ratio of two native cells
    assert ul.basis_of("multiple", True) == ul.USD  # P/E, P/S: USD price with USD financials
    assert ul.basis_of("currency", True) == ul.USD and ul.basis_of("currency", False) == ul.USD


def test_quarterly_uses_the_period_average_and_keeps_shape():
    q = pm.QuarterFacts({(2025, "Q1"): (D("100"), [1])})
    q.end_dates, q.derived_keys = {(2025, "Q1"): date(2025, 3, 31)}, {(2025, "Q1")}
    out = ul.quarterly_to_usd(q, "EUR", RAMP, "money")
    assert isinstance(out, pm.QuarterFacts) and out.end_dates == {(2025, "Q1"): date(2025, 3, 31)}
    val, fids = out[(2025, "Q1")]
    assert fids == [1] and D("100") < val < D("200")  # mean of 1.0 and 2.0 days, not the 2.0 end rate (would be 200)
    assert out.derived_keys == {(2025, "Q1")}


def test_a_quarter_with_no_rate_is_dropped_not_guessed():
    q = {(2020, "Q1"): (D("100"), [1])}
    q = pm.QuarterFacts(q)
    q.end_dates, q.derived_keys = {(2020, "Q1"): date(2020, 3, 31)}, set()
    assert len(ul.quarterly_to_usd(q, "EUR", FLAT, "money")) == 0


def test_annual_and_instant():
    a = ul.annual_to_usd({2025: (D("2.00"), [3], date(2025, 12, 31))}, "EUR", FLAT, "per_share")
    assert a[2025][0] == D("2.20") and a[2025][1] == [3]
    i = ul.instant_to_usd((D("1000"), [4], date(2025, 12, 31)), "EUR", FLAT)
    assert i[0] == D("1100.0")
    assert ul.instant_to_usd(None, "EUR", FLAT) is None
    assert ul.instant_to_usd((D("1"), [4], date(2019, 1, 1)), "EUR", FLAT) is None


def test_usd_context_is_off_while_the_switch_is_off(monkeypatch):
    class Boom:
        def cursor(self):
            raise AssertionError("no read while the switch is off")

    monkeypatch.setattr(rcur, "USD_LAYER_SERVES", False)
    assert pm._usd_context(Boom(), 1) is None


def test_usd_context_reads_currency_and_rates_when_serving(monkeypatch):
    monkeypatch.setattr(rcur, "USD_LAYER_SERVES", True)
    monkeypatch.setattr(rcur, "reporting_currencies", lambda conn, ids: {1: "EUR"})

    class Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            assert params == ("EUR",) and "raw.fx_rate_h10" in sql

        def fetchall(self):
            return [(date(2025, 12, 31), "EUR", D("1.1"), "usd_per_ccy", None)]

    class Conn:
        def cursor(self):
            return Cur()

    ccy, table = pm._usd_context(Conn(), 1)
    assert ccy == "EUR" and fx.instant_rate(table, "EUR", date(2025, 12, 31))[0] == D("1.1")
    monkeypatch.setattr(rcur, "reporting_currencies", lambda conn, ids: {})
    assert pm._usd_context(Conn(), 1) is None  # a USD reporter: unchanged path
