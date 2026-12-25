"""USD layer conversion (reporting-currency decision 2026-12-25; design note data-team/strategy/reporting-currency-design.md).

The native value, as printed in the filing's own currency, is the fact. The USD value is DERIVED here, for screening and
cross-company comparison, and is always shown with the badge `converted:<CCY>→USD@<rate> (<source> <date or range>)`.

Rules (Federal Reserve H.10 daily rates, stored raw in raw.fx_rate_h10):
- instant (balance sheet): the rate on the period-end date, or on the nearest PRIOR day with a rate (weekend, holiday), at most
  MAX_INSTANT_GAP_DAYS back; else the cell is unavailable with a reason, never a stale rate.
- duration (income, cash flow): the arithmetic mean of the daily rates over [period_start, period_end], taken as quoted (the Fed's own
  convention), then inverted once when the quote is currency-per-USD. Needs MIN_DURATION_COVERAGE of the weekdays of the period
  and an observation within MAX_INSTANT_GAP_DAYS of both ends; else unavailable with a reason.
- per-share values (EPS, DPS) convert the same way (the period's own rule); share counts never convert.
- growth rates and margins are computed in the native currency, never across converted values (caller's rule: only
  money / per-share data points come through here, ratios do not).
Money is Decimal end to end; the applied rate is rounded to RATE_PLACES once and that exact rate is the one in the badge, so
every USD value is reproducible from its badge.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Iterable

SOURCE = "Federal Reserve H.10"
RATE_PLACES = Decimal("1e-10")
MAX_INSTANT_GAP_DAYS = 7
MIN_DURATION_COVERAGE = Decimal("0.5")
INSTANT, DURATION = "instant", "duration"
USD_PER_CCY, CCY_PER_USD = "usd_per_ccy", "ccy_per_usd"
_ONE = Decimal(1)


class FxUnavailable(Exception):
    """No defensible USD value: the message is the visible reason."""


@dataclass(frozen=True)
class Rate:
    rate_date: date
    currency: str
    rate: Decimal  # as published
    quote_basis: str
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class Converted:
    usd_value: Decimal
    rate: Decimal  # USD per one unit of the native currency, the exact factor applied
    badge: str


FxTable = dict[
    str, list[Rate]
]  # currency -> rates sorted by date, one per date (the latest fetch wins)


def build_table(rates: Iterable[Rate]) -> FxTable:
    best: dict[tuple[str, date], Rate] = {}
    for r in rates:
        k = (r.currency, r.rate_date)
        old = best.get(k)
        if old is None or (r.fetched_at or datetime.min) >= (
            old.fetched_at or datetime.min
        ):
            best[k] = r
    out: FxTable = defaultdict(list)
    for (ccy, _), r in best.items():
        out[ccy].append(r)
    for v in out.values():
        v.sort(key=lambda r: r.rate_date)
    return dict(out)


def usd_per_unit(rate: Decimal, quote_basis: str) -> Decimal:
    if quote_basis == USD_PER_CCY:
        u = rate
    elif quote_basis == CCY_PER_USD:
        u = _ONE / rate
    else:
        raise ValueError(f"unknown quote basis {quote_basis!r}")
    return u.quantize(RATE_PLACES, rounding=ROUND_HALF_EVEN)


def _fmt(rate: Decimal) -> str:
    s = format(rate.normalize(), "f")
    return s


def instant_rate(table: FxTable, ccy: str, on: date) -> tuple[Decimal, date]:
    """(USD per unit, the date of the rate used): the latest rate on or before `on`, within MAX_INSTANT_GAP_DAYS."""
    prior = [r for r in table.get(ccy, ()) if r.rate_date <= on]
    if not prior:
        raise FxUnavailable(f"no H.10 rate for {ccy} on or before {on}")
    r = prior[-1]
    if (on - r.rate_date).days > MAX_INSTANT_GAP_DAYS:
        raise FxUnavailable(
            f"no H.10 rate for {ccy} within {MAX_INSTANT_GAP_DAYS} days before {on} (latest {r.rate_date})"
        )
    return usd_per_unit(r.rate, r.quote_basis), r.rate_date


def _weekdays(start: date, end: date) -> int:
    n, d = 0, start
    while d <= end:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def duration_rate(
    table: FxTable, ccy: str, start: date, end: date
) -> tuple[Decimal, int]:
    """(USD per unit, number of daily rates averaged): the mean of the quoted rates over [start, end], inverted once."""
    if end < start:
        raise ValueError("period end before start")
    inside = [r for r in table.get(ccy, ()) if start <= r.rate_date <= end]
    if not inside:
        raise FxUnavailable(f"no H.10 rate for {ccy} between {start} and {end}")
    gap = timedelta(days=MAX_INSTANT_GAP_DAYS)
    if inside[0].rate_date - start > gap or end - inside[-1].rate_date > gap:
        raise FxUnavailable(
            f"H.10 rates for {ccy} do not reach both ends of {start}..{end}"
        )
    need = Decimal(_weekdays(start, end)) * MIN_DURATION_COVERAGE
    if Decimal(len(inside)) < need:
        raise FxUnavailable(
            f"only {len(inside)} H.10 rates for {ccy} over {start}..{end} (need {need})"
        )
    bases = {r.quote_basis for r in inside}
    if len(bases) != 1:
        raise FxUnavailable(
            f"H.10 quote direction for {ccy} changes inside {start}..{end}"
        )
    mean = sum((r.rate for r in inside), Decimal(0)) / Decimal(len(inside))
    return usd_per_unit(mean, bases.pop()), len(inside)


def convert(
    value: Decimal,
    ccy: str,
    unit_class: str,
    kind: str,
    table: FxTable,
    period_end: date,
    period_start: date | None = None,
) -> Converted:
    """The USD layer of one cell. `unit_class` is the proof's (money, per_share, shares); shares never convert. A USD cell is returned
    unchanged with rate 1 and an empty badge. Raises FxUnavailable (the reason) when no defensible rate exists."""
    if unit_class == "shares":
        raise ValueError("share counts are not monetary and never convert")
    if not isinstance(value, Decimal):
        raise TypeError("money is Decimal end to end")
    if ccy == "USD":
        return Converted(value, _ONE, "")
    if kind == INSTANT:
        rate, d = instant_rate(table, ccy, period_end)
        where = f"{d.isoformat()}"
    elif kind == DURATION:
        if period_start is None:
            raise ValueError("a duration needs period_start")
        rate, n = duration_rate(table, ccy, period_start, period_end)
        where = f"avg of {n} daily rates {period_start.isoformat()}..{period_end.isoformat()}"
    else:
        raise ValueError(f"kind must be {INSTANT!r} or {DURATION!r}")
    return Converted(
        value * rate, rate, f"converted:{ccy}→USD@{_fmt(rate)} ({SOURCE} {where})"
    )
