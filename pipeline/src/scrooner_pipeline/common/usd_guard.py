"""No non-USD amount may be read as USD (live defect found 2026-12-25: CP ebitda 7.9B and ENB 16.6B in metric_value and the
screener were CAD; CP ev_ebitda divided a USD price by CAD EBITDA).

Rule: for a non-USD reporter a metric is kept only when its result does not depend on the currency of the filing:
ratios, growth, margins, days, scores and flags of native over native, plus market_cap (share count x USD listing price).
Every amount (registry value_type `currency`, per-share amounts included) and every metric that needs a price (USD price over a
native amount) is blanked with reason `non_usd_reporting`. A metric the registry does not know is blanked too (fail closed).
Until the USD layer supplies converted inputs there is no exception.

A company read as a USD reporter can still have a period whose figure is only in another currency (a convenience
translation beside a CNY statement: MLGO FY2021, SJ FY2019). A stored value computed from such a fact is held too: an
amount with any input in another currency, a ratio whose inputs mix currencies (MLGO fcf: CNY cfo less USD capex).
Not another currency: a fact with an equal USD copy in the same filing (a filer's unit-tag slip, UNM EPS "AUD"), and
the unit "USN" (next-day US dollar, SMTK).

`enforce` is called by every writer of analytics.metric_value inside its own transaction, so a withheld value is never
committed; it covers every stored row of the company, including rows a calculator keeps or does not rewrite. The screener applies
the same rule on read (screener/resolve.py), so rows written before the guard stop being served at the next snapshot rebuild.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from typing import Any
from weakref import WeakKeyDictionary

import structlog

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.metrics.registry import load_registry

logger = structlog.get_logger()

FOREIGN_INPUT_REASON = "not yet verified: printed_currency_mismatch"

# one row per source fact of each stored value of one company (source_fact_ids are core.fact ids): its unit, and whether
# the same filing states the same figure for the same element and period in US dollars
SOURCE_UNITS_SQL = """
select v.id, d.metric_name, u.unit_name, exists (
    select 1 from core.fact t
    join core.unit tu on tu.id = t.unit_id
    where t.company_id = f.company_id and t.filing_id = f.filing_id and t.concept_id = f.concept_id
      and t.period_id = f.period_id and t.value = f.value
      and lower(tu.unit_name) = 'usd' || substr(lower(u.unit_name), length(split_part(u.unit_name, '/', 1)) + 1)
)
from analytics.metric_value v
join analytics.metric_definition d on d.id = v.metric_definition_id
cross join lateral unnest(v.source_fact_ids) s(fact_id)
join core.fact f on f.id = s.fact_id
join core.unit u on u.id = f.unit_id
where v.company_id = %s and v.value is not null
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
    """Blank this company's stored money and price-based metric values when it reports in a non-USD currency. Call inside the
    writer's transaction, before commit. Returns the number of rows blanked (0 for a USD reporter)."""
    known = _CURRENCY_BY_CONN.setdefault(conn, {})
    if (
        company_id not in known
    ):  # one lookup per company per connection, however many calculators run
        known[company_id] = non_usd_companies(conn, [company_id]).get(company_id)
    ccy = known[company_id]
    if not ccy:
        return _hold_foreign_inputs(conn, company_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            update analytics.metric_value v
            set value = null, is_null_reason = %s, source_fact_ids = null, badge = null
            where v.company_id = %s and v.value is not null
              and v.metric_definition_id in (
                  select d.id from analytics.metric_definition d where d.metric_name <> all(%s))
            """,
            (
                rcur.hold_reasons(conn, [company_id])[company_id],
                company_id,
                sorted(currency_neutral_metrics()),
            ),
        )
        blanked = cur.rowcount
    logger.info("usd_guard.blanked", company_id=company_id, currency=ccy, rows=blanked)
    return blanked


def _hold_foreign_inputs(conn: Any, company_id: int) -> int:
    """Blank a USD reporter's stored values computed from a fact in another currency. Returns the number blanked."""
    neutral = currency_neutral_metrics()
    with conn.cursor() as cur:
        cur.execute(SOURCE_UNITS_SQL, (company_id,))
        inputs: dict[tuple[int, str], set[str]] = {}
        for value_id, metric, unit, usd_twin in cur.fetchall():
            code = rcur.currency_of_uom(unit.split("/")[0])
            if code is not None:
                inputs.setdefault((value_id, metric), set()).add(
                    "USD" if usd_twin or code in USD_UNITS else code
                )
        held = [
            value_id
            for (value_id, metric), found in inputs.items()
            if (len(found) > 1 if metric in neutral else found - {"USD"})
        ]
        if not held:
            return 0
        cur.execute(
            "update analytics.metric_value set value = null, is_null_reason = %s, source_fact_ids = null, "
            "badge = null where id = any(%s)",
            (FOREIGN_INPUT_REASON, held),
        )
    logger.info("usd_guard.foreign_inputs", company_id=company_id, rows=len(held))
    return len(held)
