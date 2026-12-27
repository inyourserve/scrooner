"""The USD layer for metrics and the screener (reporting-currency decision 2026-12-25; design note
data-team/strategy/reporting-currency-design.md). Pure functions over common/fx_convert.

Basis per metric (`basis_of`): a metric is computed from NATIVE-currency inputs when it is a ratio of two cell values of the same
company and period family (growth, margins, returns, coverage, percentages): native over native, never across converted values.
A metric whose result is an amount (value_type currency) or that needs a price (requires_price, P/E, EV, market cap, yields) is
computed on USD-LAYER inputs with the USD price. Share counts never convert. A period with no defensible rate yields no input
(the metric takes its honest null path), never a stale or invented rate.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Mapping

from scrooner_pipeline.common import fx_convert as fx

NATIVE, USD = "native", "usd"
QUARTER_DAYS, YEAR_DAYS = (
    90,
    363,
)  # period start = end minus this (rates are averaged over [start, end]; 52/53-week years fit the gap rule)


def basis_of(value_type: str, requires_price: bool) -> str:
    """'usd' for an amount or any price-based metric, else 'native' (percentages, ratios, multiples without a price, days)."""
    return USD if requires_price or value_type == "currency" else NATIVE


def _conv(
    value: Decimal,
    ccy: str,
    unit_class: str,
    kind: str,
    end: date,
    table: fx.FxTable,
    days: int = 0,
) -> Decimal | None:
    start = end - timedelta(days=days) if kind == fx.DURATION else None
    try:
        return fx.convert(value, ccy, unit_class, kind, table, end, start).usd_value
    except fx.FxUnavailable:
        return None


def quarterly_to_usd(series: Any, ccy: str, table: fx.FxTable, unit_class: str):
    """(fy, fp) -> (value, fact_ids) quarters in native currency -> USD layer (average rate over the quarter). A quarter with no
    end date or no rate is dropped (missing). Keeps the series' `end_dates` and `derived_keys` when it has them."""
    ends = getattr(series, "end_dates", None) or {}
    out = type(series)()
    kept = {}
    for key, (val, fids) in series.items():
        end = ends.get(key)
        usd = (
            _conv(val, ccy, unit_class, fx.DURATION, end, table, QUARTER_DAYS)
            if end
            else None
        )
        if usd is not None:
            out[key] = (usd, fids)
            kept[key] = end
    if hasattr(series, "end_dates"):
        out.end_dates = kept
        out.derived_keys = {
            k for k in getattr(series, "derived_keys", set()) if k in kept
        }
    if hasattr(series, "rows"):
        converted = (
            (
                key,
                r,
                _conv(
                    r.value, ccy, unit_class, fx.DURATION, r.end, table, QUARTER_DAYS
                ),
            )
            for key, r in series.rows
        )
        out.rows = [
            (key, replace(r, value=usd)) for key, r, usd in converted if usd is not None
        ]
    return out


def annual_to_usd(
    by_year: Mapping[int, tuple], ccy: str, table: fx.FxTable, unit_class: str
) -> dict:
    """fiscal_year -> (value, fact_ids, end) native -> USD layer (average rate over the fiscal year); no rate: dropped."""
    out = {}
    for fy, (val, fids, end) in by_year.items():
        usd = (
            _conv(val, ccy, unit_class, fx.DURATION, end, table, YEAR_DAYS)
            if end
            else None
        )
        if usd is not None:
            out[fy] = (usd, fids, end)
    return out


def instant_to_usd(
    hit: tuple | None, ccy: str, table: fx.FxTable, unit_class: str = "money"
) -> tuple | None:
    """(value, fact_ids, end) native -> USD at the period-end rate; None when absent or no rate."""
    if hit is None or hit[2] is None:
        return None
    usd = _conv(hit[0], ccy, unit_class, fx.INSTANT, hit[2], table)
    return None if usd is None else (usd, hit[1], hit[2])
