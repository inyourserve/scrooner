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

A derived value (ratio or amount) with no source_fact_ids, or with an id that no longer names a core.fact row, is traced
to its inputs in analytics.canonical_fact (source_fact_ids, else source_value_ids; the base and `_resolved` rows together,
which one a calculator read is not recorded) over the periods the formula reads (_TRACE), the USD price added for a price
ratio. Two currencies seen: `mixed_currency_inputs`, also across the periods of a growth ratio. The trace fails (an input
not found or without a source): `input_currency_unproven`. There is no exemption list. One case is proven without the
trace: a USD reporter with no monetary unit other than the US dollar in any authoritative core.fact row, and no input in
another currency in its whole canonical_fact. A non-USD reporter gets no such pass; its amounts with no second currency
are left to the `non_usd_reporting` blank. Share and pure units carry no currency; only ISO 4217 codes are currencies.
Not another currency: a fact with an equal USD copy in the same filing (a filer's unit-tag slip, UNM EPS "AUD"), and
the unit "USN" (next-day US dollar, SMTK). For a non-USD reporter a copy in its reporting currency wins over the USD copy
(NXT, CIK 1009922: Canadian-dollar statements also tagged USD).

`enforce` is called by every writer of analytics.metric_value inside its own transaction, so a withheld value is never
committed; it covers every stored row of the company, including rows a calculator keeps or does not rewrite. The screener applies
the same rule on read (screener/resolve.py), so rows written before the guard stop being served at the next snapshot rebuild.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, NamedTuple
from weakref import WeakKeyDictionary

import structlog

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common.served_names import served_name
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


# the currencies of the copies of a fact in its filing (same element, period, figure and per-unit), itself included.
# Only asked where a copy can change the answer: a unit other than USD, or any unit of a non-USD reporter (param `non`).
def _copies(company: str) -> str:
    return f"""case when lower(u.unit_name) like 'usd%%' and not ({company} = any(%(non)s::bigint[])) then null else (
    select string_agg(distinct split_part(lower(tu.unit_name), '/', 1), ',')
    from core.fact t
    join core.unit tu on tu.id = t.unit_id
    where t.company_id = f.company_id and t.filing_id = f.filing_id and t.concept_id = f.concept_id
      and t.period_id = f.period_id and t.value = f.value
      and substr(lower(tu.unit_name), length(split_part(tu.unit_name, '/', 1)) + 1)
          = substr(lower(u.unit_name), length(split_part(u.unit_name, '/', 1)) + 1)
) end"""


# one row per source fact of each stored value of the companies (source_fact_ids are core.fact ids): its unit and the
# currencies of its copies. A value without a resolvable source fact gives one row with a null unit.
SOURCE_UNITS_SQL = f"""
select v.company_id, v.id, d.metric_name, v.period_end, v.period_label, u.unit_name, {_copies("v.company_id")}
from analytics.metric_value v
join analytics.metric_definition d on d.id = v.metric_definition_id
left join lateral unnest(v.source_fact_ids) s(fact_id) on true
left join core.fact f on f.id = s.fact_id
left join core.unit u on u.id = f.unit_id
where v.company_id = any(%(ids)s) and v.value is not null
"""
# one row per source of each calculator input (analytics.canonical_fact): core.fact, else fsn.value. A row without a
# resolvable source gives one row with a null unit.
INPUT_UNITS_SQL = f"""
select cf.company_id, cc.name, p.end_date, p.fiscal_period, cf.id, u.unit_name, {_copies("cf.company_id")}
from analytics.canonical_fact cf
join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
join core.period p on p.id = cf.period_id
left join lateral unnest(cf.source_fact_ids) s(fact_id) on true
left join core.fact f on f.id = s.fact_id
left join core.unit u on u.id = f.unit_id
where cf.company_id = any(%(ids)s) and cc.name = any(%(names)s)
union all
select cf.company_id, cc.name, p.end_date, p.fiscal_period, cf.id, f.uom,
       case when f.uom like 'USD%%' and not (cf.company_id = any(%(non)s::bigint[])) then null else (
           select string_agg(distinct split_part(lower(t.uom), '/', 1), ',') from fsn.value t
           where t.filing_id = f.filing_id and t.tag_id = f.tag_id and t.ddate = f.ddate and t.qtrs = f.qtrs
             and t.dim_id = f.dim_id and t.value = f.value) end
from analytics.canonical_fact cf
join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
join core.period p on p.id = cf.period_id
cross join lateral unnest(cf.source_value_ids) s(value_id)
join fsn.value f on f.id = s.value_id
where cf.company_id = any(%(ids)s) and cc.name = any(%(names)s) and coalesce(cardinality(cf.source_fact_ids), 0) = 0
"""
# per company with calculator inputs: does any of them name a source in a unit that is not US dollars, shares or pure?
# Read from the company's few such facts, so a company with none costs no lookup per input.
FOREIGN_SOURCE_SQL = """
with other as materialized (
    select array_agg(f.id) as ids from core.fact f
    where f.company_id = any(%(ids)s)
      -- the unit ids as one array: an index condition, so only the matching facts are read from the table
      and f.unit_id = any(array(
          select id from core.unit
          where upper(split_part(unit_name, '/', 1)) ~ '^[A-Z]{3}$'
            and upper(split_part(unit_name, '/', 1)) not in ('USD', 'USN')))
)
select cf.company_id,
       bool_or(coalesce(cf.source_fact_ids && (select ids from other), false)
               or (coalesce(cardinality(cf.source_fact_ids), 0) = 0 and exists (
                       select 1 from fsn.value v where v.id = any(cf.source_value_ids) and v.uom ~ '^[A-Z]{3}(/|$)'
                         and v.uom not like 'USD%%')))
from analytics.canonical_fact cf
where cf.company_id = any(%(ids)s)
group by cf.company_id
"""
# every unit of every calculator input of the companies (USD reporters, so `non` is empty): the full reading, USD copies
# included, for a company the query above flags
ALL_INPUT_UNITS_SQL = f"""
select distinct cf.company_id, u.unit_name, {_copies("cf.company_id")}
from analytics.canonical_fact cf
cross join lateral unnest(cf.source_fact_ids) s(fact_id)
join core.fact f on f.id = s.fact_id
join core.unit u on u.id = f.unit_id
where cf.company_id = any(%(ids)s)
union
select distinct cf.company_id, f.uom,
       case when f.uom like 'USD%%' then null else (
           select string_agg(distinct split_part(lower(t.uom), '/', 1), ',') from fsn.value t
           where t.filing_id = f.filing_id and t.tag_id = f.tag_id and t.ddate = f.ddate and t.qtrs = f.qtrs
             and t.dim_id = f.dim_id and t.value = f.value) end
from analytics.canonical_fact cf
cross join lateral unnest(cf.source_value_ids) s(value_id)
join fsn.value f on f.id = s.value_id
where cf.company_id = any(%(ids)s) and coalesce(cardinality(cf.source_fact_ids), 0) = 0
"""

# the companies of `ids` with an authoritative fact in a currency other than the US dollar: one grouped read per batch.
# The unit ids as one array make it an index condition, so only the foreign-unit facts are read from the table. A rate
# between two currencies ('eur/usd') is not an amount and does not count.
FOREIGN_AUTHORITATIVE_SQL = """
select distinct f.company_id from core.fact f
where f.company_id = any(%(ids)s) and f.is_authoritative
  and f.unit_id = any(array(
      select id from core.unit
      where upper(split_part(unit_name, '/', 1)) = any(%(foreign)s)
        and upper(split_part(unit_name, '/', 2)) <> all(%(currencies)s)))
"""

# ISO 4217 codes (withdrawn ones filers still tag included, and "RMB"). Three letters alone do not make a currency:
# core.unit also holds "bbl", "mcf", "day".
CURRENCIES = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP
    CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HRK HTG HUF IDR
    ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP
    MRO MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RMB RON RSD RUB RWF SAR SBD
    SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYU UZS VED
    VEF VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL""".split()
)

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


def fact_currency(
    unit: str | None, copies: str | None = None, home: str | None = None
) -> str | None:
    """The currency of one input fact: its unit ('CNY/shares' is CNY), None for shares, pure and no unit. `copies`: the
    currencies of the equal-valued copies in the same filing; `home`: a non-USD reporter's reporting currency. A copy in
    `home` wins, else a US dollar copy, and "USN" is USD."""
    code = rcur.currency_of_uom((unit or "").split("/")[0])
    if code is None or code not in CURRENCIES:
        return None
    seen = {code, *(c.upper() for c in (copies or "").split(",") if c)}
    if home and home in seen:
        return home
    return "USD" if seen & set(USD_UNITS) else code


@lru_cache(maxsize=1)
def _price_metrics() -> frozenset[str]:
    return frozenset(m.metric_id for m in get_registry().values() if m.requires_price)


def is_derived_from_amounts(metric: str) -> bool:
    """The metric reads a filing amount: not share counts only, not share count x price."""
    return metric not in CURRENCY_FREE_METRICS | USD_WITHOUT_FILING_AMOUNT


def _base(name: str) -> str:
    """The base concept: total_debt_resolved -> total_debt, revenue_sanity_resolved -> revenue."""
    return re.sub(r"(_sanity)?_resolved$", "", name)


def _at(select: str, *concepts: str) -> tuple[tuple[str, str], ...]:
    return tuple((concept, select) for concept in concepts)


_EBITDA = ("operating_income", "depreciation_and_amortization")
_FCF = ("cfo", "capex")
_MARGIN = ("revenue", "gross_profit|cost_of_revenue")
_SCORE = (
    "net_income",
    "cfo",
    "total_assets",
    "current_assets",
    "current_liabilities",
    "revenue",
    "gross_profit|cost_of_revenue",
    "total_debt",
)
# metric -> (input concept, periods read) for the formulas that read more than the row's own period.
# qN: the last N quarters to the row's end; latest: the newest row to it; all: every row to it; yN: the row of the same kind
# (that quarter, else the fiscal year) ending N years before it. "a|b": either concept.
_TRACE: dict[str, tuple[tuple[str, str], ...]] = {
    **{
        f"{metric}_{suffix}": _at("y0", *concepts) + _at(f"y{years}", *concepts)
        for metric, concepts in (
            ("fcf_growth", _FCF),
            ("revenue_growth", ("revenue",)),
            ("net_income_growth", ("net_income",)),
            ("eps_growth", ("diluted_eps",)),
            ("dps_growth", ("dividends_per_share",)),
        )
        for suffix, years in (
            ("yoy", 1),
            ("3y_cagr", 3),
            ("5y_cagr", 5),
            ("10y_cagr", 10),
        )
    },
    "ebitda_margin": _at("q4", *_EBITDA, "revenue"),
    "net_debt_ebitda": _at("q4", *_EBITDA)
    + _at("latest", "total_debt", "cash_and_equivalents"),
    "debt_to_ebitda": _at("q4", *_EBITDA) + _at("latest", "total_debt"),
    "dividends_pct_fcf": _at("q4", *_FCF, "dividends_paid"),
    "share_repurchases_pct_fcf": _at("q4", *_FCF, "share_buybacks"),
    "fcf_per_share": _at("q4", *_FCF),
    "ev_ebitda": _at("q4", *_EBITDA)
    + _at("latest", "total_debt", "cash_and_equivalents"),
    "ev_sales": _at("q4", "revenue")
    + _at("latest", "total_debt", "cash_and_equivalents"),
    "buyback_yield": _at("q4", "share_buybacks"),
    "total_shareholder_yield": _at("q4", "share_buybacks", "dividends_paid"),
    "trailing_pe": _at("q4", "diluted_eps"),
    "peg_ratio": _at("q8", "diluted_eps"),
    "cash_conversion_cycle": _at(
        "latest",
        "accounts_receivable",
        "revenue",
        "inventory",
        "cost_of_revenue",
        "accounts_payable",
    ),
    "fcf_gt_net_income": _at("period", "net_income", *_FCF),
    "zero_debt": _at("period", "total_debt"),
    "profitable_streak_years": _at("all", "net_income"),
    "margin_expanding_3yr": _at("y0", *_MARGIN)
    + _at("y1", *_MARGIN)
    + _at("y2", *_MARGIN),
    "piotroski_f_score": _at("y0", *_SCORE) + _at("y1", *_SCORE),
    "dividend_growth_streak_years": _at("all", "dividends_per_share"),
    **{
        f"{line}_change_reconciliation_gap": _at("y0", balance, f"cf_{line}_change")
        + _at("y1", balance)
        for line, balance in (
            ("ar", "accounts_receivable"),
            ("inventory", "inventory"),
            ("ap", "accounts_payable"),
        )
    },
}
# a trailing-twelve-months row of a formula that is single-period on its FY and Q rows
_TRACE_TTM = {"ebitda": _at("q4", *_EBITDA)}
# names in a registry expression that are share counts or the price, never a filing amount
_NO_CURRENCY_NAMES = frozenset({"shares_outstanding", "market_cap", "price"})
_EXPANDS = {"ebitda": _EBITDA, "fcf": _FCF}


@lru_cache(maxsize=None)
def _inputs(metric: str) -> tuple[tuple[str, str], ...]:
    """What the metric reads, () when not known: _TRACE, else the names of a single-period registry expression."""
    if metric in _TRACE:
        return _TRACE[metric]
    m = get_registry().get(metric)
    text = m.expression if m else ""
    if not text or re.search(r"[a-z_]+\(", text):
        return ()
    return _at(
        "period",
        *(
            concept
            for name in expr.names(expr.parse(text))
            if name not in _NO_CURRENCY_NAMES
            for concept in _EXPANDS.get(name, (_base(name),))
        ),
    )


def _concept_names(concepts: Iterable[str]) -> list[str]:
    # the served name (common/served_names) and the base one: both can carry a currency the other does not
    return sorted(
        {
            variant
            for concept in concepts
            for base in concept.split("|")
            for variant in (base, served_name(base), f"{base}_resolved")
        }
    )


class _Input(NamedTuple):
    end: date
    fiscal_period: str
    currencies: frozenset[str]
    linked: bool  # every source of this input was read


def _rows(
    rows: list[_Input], select: str, end: date, label: str
) -> tuple[list[_Input], bool]:
    """The input rows a selector reads, and whether they are all there."""
    upto = sorted((r for r in rows if r.end <= end), key=lambda r: r.end)
    if select == "period":
        found = [r for r in rows if r.end == end]
    elif select == "latest":
        found = [r for r in upto if r.end == upto[-1].end]
    elif select == "all":
        found = upto
    elif select.startswith("q"):
        ends = sorted({r.end for r in upto if r.fiscal_period.startswith("Q")})
        ends = ends[-int(select[1:]) :]
        found = [r for r in upto if r.fiscal_period.startswith("Q") and r.end in ends]
        return found, len(ends) == int(select[1:])
    else:
        kind = label if label.startswith("Q") else "FY"
        target = end - timedelta(days=round(365.25 * int(select[1:])))
        found = [
            r
            for r in rows
            if r.fiscal_period == kind and abs((r.end - target).days) <= 20
        ]
    return found, bool(found)


def _trace(
    metric: str, end: date, label: str, inputs: dict[str, list[_Input]]
) -> tuple[set[str], bool]:
    """(currencies of the metric's inputs, whether every input was found and read)."""
    wanted = _TRACE_TTM.get(metric) if label == "TTM" else None
    wanted = wanted or _inputs(metric)
    found: set[str] = set()
    complete = bool(wanted)
    for concept, select in wanted:
        rows = [r for base in concept.split("|") for r in inputs.get(base, ())]
        rows, there = _rows(rows, select, end, label)
        complete &= there and all(r.linked for r in rows)
        found.update(*(r.currencies for r in rows))
    return found, complete


class Hold(NamedTuple):
    company_id: int
    value_id: int
    metric: str
    period_end: date
    period_label: str
    reason: str
    currencies: frozenset[str]  # the currencies seen among the value's inputs


def _company_inputs(
    conn: Any,
    ids: list[int],
    names: list[str],
    non_usd: dict[int, str],
    homes: dict[int, str],
) -> dict[int, dict[str, list[_Input]]]:
    """company_id -> base concept -> the calculator inputs, one per (end, fiscal_period): every variant of the concept
    together."""
    with conn.cursor() as cur:
        cur.execute(
            INPUT_UNITS_SQL, {"ids": ids, "names": names, "non": sorted(non_usd)}
        )
        merged: dict[tuple, list] = {}
        for cid, name, end, fp, _, unit, copies in cur.fetchall():
            row = merged.setdefault((cid, _base(name), end, fp or ""), [set(), False])
            if unit is not None:
                row[1] = True
                if code := fact_currency(unit, copies, homes.get(cid)):
                    row[0].add(code)
    out: dict[int, dict[str, list[_Input]]] = {}
    for (cid, base, end, fp), (found, linked) in merged.items():
        out.setdefault(cid, {}).setdefault(base, []).append(
            _Input(end, fp, frozenset(found), linked)
        )
    return out


def _usd_only(conn: Any, ids: list[int]) -> set[int]:
    """The companies of `ids` with no authoritative fact in another currency, and calculator inputs none of which is in
    one."""
    with conn.cursor() as cur:
        cur.execute(
            FOREIGN_AUTHORITATIVE_SQL,
            {
                "ids": ids,
                "foreign": sorted(CURRENCIES - set(USD_UNITS)),
                "currencies": sorted(CURRENCIES),
            },
        )
        foreign = {row[0] for row in cur.fetchall()}
    ids = [i for i in ids if i not in foreign]
    if not ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(FOREIGN_SOURCE_SQL, {"ids": ids})
        flagged = dict(cur.fetchall())
    usd_only = {cid for cid, other in flagged.items() if not other}
    suspects = sorted(set(flagged) - usd_only)
    if not suspects:
        return usd_only
    found: dict[int, set[str]] = {}
    with conn.cursor() as cur:
        cur.execute(ALL_INPUT_UNITS_SQL, {"ids": suspects, "non": []})
        for cid, unit, copies in cur.fetchall():
            if code := fact_currency(unit, copies):
                found.setdefault(cid, set()).add(code)
    return usd_only | {cid for cid, codes in found.items() if codes == {"USD"}}


def input_currency_holds(
    conn: Any,
    company_ids: Iterable[int],
    non_usd: dict[int, str],
    home_copy_wins: bool = True,
) -> list[Hold]:
    """The stored values to hold for the currency of their inputs. `non_usd`: non_usd_companies of `company_ids`; their
    amounts and price metrics with inputs of one currency are left to the `non_usd_reporting` blank. `home_copy_wins`
    False reads every filing copy as before, the USD one winning (for the dry run's count). Read-only."""
    ids = list(company_ids)
    homes = non_usd if home_copy_wins else {}
    neutral = currency_neutral_metrics()
    values: dict[int, tuple[int, str, date, str]] = {}
    seen: dict[int, set[str]] = {}
    broken: set[int] = set()  # no source_fact_ids, or one that names no core.fact row
    with conn.cursor() as cur:
        cur.execute(SOURCE_UNITS_SQL, {"ids": ids, "non": sorted(non_usd)})
        for cid, value_id, metric, end, label, unit, copies in cur.fetchall():
            values[value_id] = (cid, metric, end, label)
            found = seen.setdefault(value_id, set())
            if unit is None:
                broken.add(value_id)
            elif code := fact_currency(unit, copies, homes.get(cid)):
                found.add(code)

    holds: list[Hold] = []

    def hold(value_id: int, reason: str, currencies: set[str]) -> None:
        cid, metric, end, label = values[value_id]
        holds.append(
            Hold(cid, value_id, metric, end, label, reason, frozenset(currencies))
        )

    unlinked = []
    for value_id, (cid, metric, _, _) in values.items():
        found = seen[value_id]
        if len(found) > 1:
            hold(value_id, MIXED_INPUTS_REASON, found)
        elif cid not in non_usd and metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)
        elif value_id in broken and is_derived_from_amounts(metric):
            unlinked.append(value_id)
    usd = sorted({values[v][0] for v in unlinked} - set(non_usd))
    # a USD reporter with US dollar inputs only: nothing to trace, no second currency exists
    usd_only = _usd_only(conn, usd) if usd else set()
    unlinked = [v for v in unlinked if values[v][0] not in usd_only]
    if not unlinked:
        return holds

    names = _concept_names(c for v in unlinked for c, _ in _inputs(values[v][1]))
    inputs = _company_inputs(
        conn, sorted({values[v][0] for v in unlinked}), names, non_usd, homes
    )
    for value_id in unlinked:
        cid, metric, end, label = values[value_id]
        found, complete = _trace(metric, end, label, inputs.get(cid, {}))
        found |= seen[value_id]
        # a non-USD reporter's amounts and price metrics are blanked anyway: only two filing currencies are said here
        blanked_anyway = cid in non_usd and metric not in neutral
        if metric in _price_metrics() and not blanked_anyway:
            found |= {"USD"}
        if len(found) > 1:
            hold(value_id, MIXED_INPUTS_REASON, found)
        elif blanked_anyway:
            continue
        elif not complete:
            hold(value_id, UNPROVEN_INPUTS_REASON, found)
        elif metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)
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
