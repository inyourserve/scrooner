"""No non-USD amount may be read as USD (live defect found 2026-12-25: CP ebitda 7.9B and ENB 16.6B in metric_value and the
screener were CAD; CP ev_ebitda divided a USD price by CAD EBITDA).

Rule: for a non-USD reporter a metric is kept only when its result does not depend on the currency of the filing:
ratios, growth, margins, days, scores and flags of native over native, plus market_cap (share count x USD listing price).
Every amount (registry value_type `currency`, per-share amounts included) and every metric that needs a price (USD price over a
native amount) is blanked with reason `non_usd_reporting`. A metric the registry does not know is blanked too (fail closed).
Until the USD layer supplies converted inputs there is no exception.

Inputs in two currencies (X269): every reporter's derived value whose inputs mix currencies is held with
`mixed_currency_inputs` (MLGO fcf: CNY cfo less USD capex; Enbridge fcf: CAD and USD). A company read as a USD reporter can
still have a period whose figure is only in another currency (a convenience translation beside a CNY statement: MLGO FY2021,
SJ FY2019); an amount or price ratio computed from it is held with `printed_currency_mismatch`.

A ratio with no source_fact_ids inherits the currency of its inputs. It is kept when the company's calculation inputs are all
in one currency (USD price included for a price ratio), or when every input is a metric of the same period_end with lineage in
one currency. Else it is held: `mixed_currency_inputs` when two currencies are seen among its input metrics, else
`input_currency_unproven`. There is no exemption list and no other release: such a row leaves the hold only when the ratio
gains source_fact_ids. Share and pure units carry no currency.
Not another currency: a fact with an equal USD copy in the same filing (a filer's unit-tag slip, UNM EPS "AUD"), and
the unit "USN" (next-day US dollar, SMTK).

`enforce` is called by every writer of analytics.metric_value inside its own transaction, so a withheld value is never
committed; it covers every stored row of the company, including rows a calculator keeps or does not rewrite. The screener applies
the same rule on read (screener/resolve.py), so rows written before the guard stop being served at the next snapshot rebuild.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date
from functools import lru_cache
from typing import Any, NamedTuple
from weakref import WeakKeyDictionary

import structlog

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.metrics import expr
from scrooner_pipeline.metrics.registry import get_registry, load_registry

logger = structlog.get_logger()

FOREIGN_INPUT_REASON = "not yet verified: printed_currency_mismatch"
MIXED_INPUTS_REASON = "not yet verified: mixed_currency_inputs"
UNPROVEN_INPUTS_REASON = "not yet verified: input_currency_unproven"
# registry of this guard's holds on metric_value: stored reason -> badge text
HOLD_REASONS = {
    FOREIGN_INPUT_REASON: "not yet verified: input in another currency",
    MIXED_INPUTS_REASON: "not yet verified: input currencies are mixed",
    UNPROVEN_INPUTS_REASON: "not yet verified: input currency not proven",
}
# metrics whose inputs are share counts only (13F holdings, share counts): no currency to prove
CURRENCY_FREE_METRICS = frozenset(
    {
        "share_dilution_trend",
        "institutional_ownership_pct",
        "diluted_shares_growth_yoy",
        "diluted_shares_growth_3y_cagr",
        "diluted_shares_growth_5y_cagr",
    }
)

# one row per source fact of each stored value of the companies (source_fact_ids are core.fact ids): its unit, and whether
# the same filing states the same figure for the same element and period in US dollars. A value without a resolvable source
# fact gives one row with a null unit.
_USD_TWIN = """exists (
    select 1 from core.fact t
    join core.unit tu on tu.id = t.unit_id
    where t.company_id = f.company_id and t.filing_id = f.filing_id and t.concept_id = f.concept_id
      and t.period_id = f.period_id and t.value = f.value
      and lower(tu.unit_name) = 'usd' || substr(lower(u.unit_name), length(split_part(u.unit_name, '/', 1)) + 1)
)"""
SOURCE_UNITS_SQL = f"""
select v.company_id, v.id, d.metric_name, v.period_end, v.period_label, u.unit_name,
       case when lower(u.unit_name) like 'usd%%' then true else {_USD_TWIN} end
from analytics.metric_value v
join analytics.metric_definition d on d.id = v.metric_definition_id
left join lateral unnest(v.source_fact_ids) s(fact_id) on true
left join core.fact f on f.id = s.fact_id
left join core.unit u on u.id = f.unit_id
where v.company_id = any(%s) and v.value is not null
"""
# every unit the calculators' inputs (analytics.canonical_fact) were read in, with the same USD-copy test
INPUT_UNITS_SQL = f"""
select distinct cf.company_id, u.unit_name,
       case when lower(u.unit_name) like 'usd%%' then true else {_USD_TWIN} end
from analytics.canonical_fact cf
cross join lateral unnest(cf.source_fact_ids) s(fact_id)
join core.fact f on f.id = s.fact_id
join core.unit u on u.id = f.unit_id
where cf.company_id = any(%(ids)s)
union
select distinct cf.company_id, f.uom,
       case when f.uom like 'USD%%' then true else exists (
           select 1 from fsn.value t
           where t.filing_id = f.filing_id and t.tag_id = f.tag_id and t.ddate = f.ddate and t.qtrs = f.qtrs
             and t.dim_id = f.dim_id and t.value = f.value and t.uom = 'USD') end
from analytics.canonical_fact cf
cross join lateral unnest(cf.source_value_ids) s(value_id)
join fsn.value f on f.id = s.value_id
where cf.company_id = any(%(ids)s) and coalesce(cardinality(cf.source_fact_ids), 0) = 0
"""

# units that are the US dollar under another code
USD_UNITS = ("USD", "USN")

# USD although price-based: share count x USD price, no amount from the filing.
USD_WITHOUT_FILING_AMOUNT = frozenset({"market_cap"})


_CURRENCY_BY_CONN: WeakKeyDictionary = WeakKeyDictionary()


@lru_cache(maxsize=1)
def currency_neutral_metrics() -> frozenset[str]:
    """The metrics a non-USD reporter may show, from the metric registry."""
    return USD_WITHOUT_FILING_AMOUNT | frozenset(
        m.metric_id
        for m in load_registry().values()
        if m.value_type != "currency" and not m.requires_price
    )


# A registrant with no annual filing in the fsn store (20-F/40-F filers not loaded) has no unit there: read the units of its
# latest balance-sheet / income anchors in core.fact. Fails closed: any non-USD currency at the latest anchor date flags the
# company, a convenience-translation filer included (which unit a stored value came from is not known).
CORE_ANCHOR_TAGS = (*rcur.ANCHOR_TAGS, "Revenue", "ProfitLoss")
CORE_UNITS_SQL = """
with concepts as materialized (select id from core.concept where tag = any(%(tags)s))
select c.cid, u.unit_name
from unnest(%(ids)s::bigint[]) as c(cid)
cross join lateral (
    select f.unit_id, p.end_date, rank() over (order by p.end_date desc) as rn
    from core.fact f
    join core.period p on p.id = f.period_id
    where f.company_id = c.cid and f.is_authoritative and f.concept_id in (select id from concepts)
) l
join core.unit u on u.id = l.unit_id
where l.rn = 1
group by c.cid, u.unit_name
"""


def fact_currency(unit: str | None, usd_twin: bool) -> str | None:
    """The currency of one input fact: its unit ('CNY/shares' is CNY), None for shares, pure and no unit. A unit with an
    equal US dollar copy in the same filing, and "USN", are USD."""
    code = rcur.currency_of_uom((unit or "").split("/")[0])
    if code is None:
        return None
    return "USD" if usd_twin or code in USD_UNITS else code


@lru_cache(maxsize=1)
def _price_metrics() -> frozenset[str]:
    return frozenset(m.metric_id for m in get_registry().values() if m.requires_price)


def is_ratio(metric: str) -> bool:
    """A derived metric that is not an amount and reads an amount (a metric the registry does not know counts)."""
    m = get_registry().get(metric)
    return metric not in CURRENCY_FREE_METRICS and (
        m is None or m.value_type != "currency"
    )


@lru_cache(maxsize=None)
def _input_names(metric: str) -> tuple[str, ...] | None:
    """The names in the registry expression of a single-period formula, else None (no expression, ttm/growth/lag/avg)."""
    m = get_registry().get(metric)
    text = m.expression if m else ""
    if not text or re.search(r"[a-z_]+\(", text):
        return None
    return tuple(expr.names(expr.parse(text)))


class Hold(NamedTuple):
    company_id: int
    value_id: int
    metric: str
    period_end: date
    period_label: str
    reason: str
    currencies: frozenset[str]  # the currencies seen among the value's inputs


def input_currency_holds(
    conn: Any, company_ids: Iterable[int], non_usd: dict[int, str]
) -> list[Hold]:
    """The stored values to hold for the currency of their inputs. `non_usd`: non_usd_companies of `company_ids`; their
    amounts and price metrics with inputs of one currency are left to the `non_usd_reporting` blank. Read-only."""
    ids = list(company_ids)
    neutral = currency_neutral_metrics()
    values: dict[int, tuple[int, str, date, str]] = {}
    seen: dict[int, set[str]] = {}
    linked: set[int] = set()
    with conn.cursor() as cur:
        cur.execute(SOURCE_UNITS_SQL, (ids,))
        for cid, value_id, metric, end, label, unit, twin in cur.fetchall():
            values[value_id] = (cid, metric, end, label)
            found = seen.setdefault(value_id, set())
            if unit is not None:
                linked.add(value_id)
                if (code := fact_currency(unit, twin)) is not None:
                    found.add(code)

    holds: list[Hold] = []

    def hold(value_id: int, reason: str, currencies: set[str]) -> None:
        cid, metric, end, label = values[value_id]
        holds.append(
            Hold(cid, value_id, metric, end, label, reason, frozenset(currencies))
        )

    unlinked = []
    # (company, metric, period_end) -> currencies of that metric's values with lineage
    by_input: dict[tuple[int, str, date], set[str]] = {}
    company_inputs: dict[int, set[str]] = {}
    for value_id, (cid, metric, end, _) in values.items():
        found = seen[value_id]
        if value_id not in linked:
            if is_ratio(metric) and (cid not in non_usd or metric in neutral):
                unlinked.append(value_id)
            continue
        if found:
            by_input.setdefault((cid, metric, end), set()).update(found)
            company_inputs.setdefault(cid, set()).update(found)
        if len(found) > 1:
            hold(value_id, MIXED_INPUTS_REASON, found)
        elif cid not in non_usd and metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)
    if not unlinked:
        return holds

    with conn.cursor() as cur:
        cur.execute(INPUT_UNITS_SQL, {"ids": sorted({values[v][0] for v in unlinked})})
        for cid, unit, twin in cur.fetchall():
            if (code := fact_currency(unit, twin)) is not None:
                company_inputs.setdefault(cid, set()).add(code)
    for value_id in unlinked:
        cid, metric, end, _ = values[value_id]
        price = {"USD"} if metric in _price_metrics() else set()
        if len(company_inputs.get(cid, set()) | price) == 1:
            continue
        names = _input_names(metric)
        inputs = [by_input.get((cid, name, end)) for name in names or ()]
        found = set().union(price, *(i for i in inputs if i))
        if names and all(inputs) and len(found) == 1:
            continue
        # a price alone is one currency: "mixed" needs two seen among the inputs
        hold(
            value_id,
            MIXED_INPUTS_REASON if len(found) > 1 else UNPROVEN_INPUTS_REASON,
            found,
        )
    return holds


def non_usd_companies(
    conn: Any, company_ids: Iterable[int], chunk: int = 40
) -> dict[int, str]:
    """company_id -> currency for every non-USD reporter among `company_ids`. Read-only."""
    ids = sorted(set(company_ids))
    if not ids:
        return {}
    seen = rcur.reporting_currencies(conn, ids, with_units=True, chunk=chunk)
    flagged = [i for i, u in seen.items() if rcur.reporting_currency(u)]
    out = dict(rcur.reporting_currencies(conn, flagged, chunk=chunk)) if flagged else {}
    missing = [i for i in ids if i not in seen]
    units: dict[int, set[str]] = {}
    with conn.cursor() as cur:
        for i in range(0, len(missing), chunk):
            cur.execute(
                CORE_UNITS_SQL,
                {"ids": missing[i : i + chunk], "tags": list(CORE_ANCHOR_TAGS)},
            )
            for cid, unit in cur.fetchall():
                code = rcur.currency_of_uom(unit)
                if code and code != "USD":
                    units.setdefault(cid, set()).add(code)
    out.update({cid: min(codes) for cid, codes in units.items()})
    return out


def enforce(conn: Any, company_id: int) -> int:
    """Hold this company's stored metric values whose inputs' currency is mixed or unproven (HOLD_REASONS), and blank its
    money and price-based values when it reports in a non-USD currency. Call inside the writer's transaction, before commit.
    Returns the number of rows blanked."""
    known = _CURRENCY_BY_CONN.setdefault(conn, {})
    if (
        company_id not in known
    ):  # one lookup per company per connection, however many calculators run
        known[company_id] = non_usd_companies(conn, [company_id]).get(company_id)
    ccy = known[company_id]
    holds = input_currency_holds(conn, [company_id], {company_id: ccy} if ccy else {})
    blanked = len(holds)
    with conn.cursor() as cur:
        for reason in HOLD_REASONS:
            held = [h.value_id for h in holds if h.reason == reason]
            if held:
                cur.execute(
                    "update analytics.metric_value set value = null, is_null_reason = %s, source_fact_ids = null, "
                    "badge = null where id = any(%s)",
                    (reason, held),
                )
        if ccy:
            cur.execute(
                """
                update analytics.metric_value v
                set value = null, is_null_reason = %s, source_fact_ids = null, badge = null
                where v.company_id = %s and v.value is not null
                  and v.metric_definition_id in (
                      select d.id from analytics.metric_definition d where d.metric_name <> all(%s))
                """,
                (rcur.NON_USD_REASON, company_id, sorted(currency_neutral_metrics())),
            )
            blanked += cur.rowcount
    if blanked:
        logger.info(
            "usd_guard.blanked",
            company_id=company_id,
            currency=ccy,
            rows=blanked,
            holds=dict(Counter(h.reason for h in holds)),
        )
    return blanked
