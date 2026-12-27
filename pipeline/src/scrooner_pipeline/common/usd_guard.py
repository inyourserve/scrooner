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
not found or without a source): `input_currency_unproven`. There is no exemption list. One case is proven without a
complete trace: a USD reporter with no monetary unit other than the US dollar on the FACE statements (FSN presentation
BS/IS/CF/CI/EQ, parenthetical excluded) of its filings, for the periods the metric reads. A foreign unit on a face, or in a
filing whose structure the FSN store does not hold, breaks the proof; one only in a note or a subsidiary disclosure does
not (counted per company). With no input of the value located at all there are no filings or periods to decide on: not
proven. A non-USD reporter gets no such pass; its amounts with no second currency are left to the
`non_usd_reporting` blank. Share and pure units carry no currency; only ISO 4217 codes are currencies.
The printed currency wins over the tag (common/printed_currency, per filing): an input whose unit its filing does not print,
with no copy in a printed one, holds the value with `unit_tag_conflict` (NXT FY2021: printed CAD, tagged USD), before any
other reason. It never serves as USD. Where the printed currency is not established the tags stand; the unit majority is
not used.

Not another currency: a fact with an equal USD copy in the same filing (a filer's unit-tag slip, UNM EPS "AUD"), and
the unit "USN" (next-day US dollar, SMTK). For a non-USD reporter a copy in its reporting currency wins over the USD copy
(NXT, CIK 1009922: Canadian-dollar statements also tagged USD).

Two rules on what counts, toward "mixed" and toward the proof. A zero-valued fact carries no currency (Ambow FY2017: a
zero capex fact tagged in CNY and USD). Only facts of the periods the formula reads count (Scienjoy: the profit streak
reads fiscal years, all in CNY; the pre-merger SPAC's quarters are in USD).

Every read is one query per batch of companies (`batch_size`).

`enforce` is called by every writer of analytics.metric_value inside its own transaction, so a withheld value is never
committed; it covers every stored row of the company, including rows a calculator keeps or does not rewrite. The screener applies
the same rule on read (screener/resolve.py), so rows written before the guard stop being served at the next snapshot rebuild.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, NamedTuple
from weakref import WeakKeyDictionary

import structlog

from scrooner_pipeline.common import printed_currency
from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common.served_names import served_name
from scrooner_pipeline.metrics import expr
from scrooner_pipeline.metrics.registry import get_registry, load_registry
from scrooner_pipeline.proof.fsn import STATEMENTS as FACE_STATEMENTS

logger = structlog.get_logger()

FOREIGN_INPUT_REASON = "not yet verified: printed_currency_mismatch"
MIXED_INPUTS_REASON = "not yet verified: mixed_currency_inputs"
UNPROVEN_INPUTS_REASON = "not yet verified: input_currency_unproven"
UNIT_TAG_CONFLICT_REASON = "not yet verified: unit_tag_conflict"
# registry of this guard's holds on metric_value: stored reason -> badge text
HOLD_REASONS = {
    FOREIGN_INPUT_REASON: "not yet verified: input in another currency",
    MIXED_INPUTS_REASON: "not yet verified: input currencies are mixed",
    UNPROVEN_INPUTS_REASON: "not yet verified: input currency not proven",
    UNIT_TAG_CONFLICT_REASON: "not yet verified: filing unit tag disagrees with the printed currency",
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
select v.company_id, v.id, d.metric_name, v.period_end, v.period_label, u.unit_name, {_copies("v.company_id")}, f.value = 0,
       fl.accession_number
from analytics.metric_value v
join analytics.metric_definition d on d.id = v.metric_definition_id
left join lateral unnest(v.source_fact_ids) s(fact_id) on true
left join core.fact f on f.id = s.fact_id
left join core.unit u on u.id = f.unit_id
left join core.filing fl on fl.id = f.filing_id
where v.company_id = any(%(ids)s) and v.value is not null
"""
# one row per source of each calculator input (analytics.canonical_fact): core.fact, else fsn.value. A row without a
# resolvable source gives one row with a null unit.
INPUT_UNITS_SQL = f"""
select cf.company_id, cc.name, p.end_date, p.fiscal_period, cf.id, u.unit_name, {_copies("cf.company_id")}, f.value = 0,
       fl.accession_number
from analytics.canonical_fact cf
join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
join core.period p on p.id = cf.period_id
left join lateral unnest(cf.source_fact_ids) s(fact_id) on true
left join core.fact f on f.id = s.fact_id
left join core.unit u on u.id = f.unit_id
left join core.filing fl on fl.id = f.filing_id
where cf.company_id = any(%(ids)s) and cc.name = any(%(names)s)
union all
select cf.company_id, cc.name, p.end_date, p.fiscal_period, cf.id, f.uom,
       case when f.uom like 'USD%%' and not (cf.company_id = any(%(non)s::bigint[])) then null else (
           select string_agg(distinct split_part(lower(t.uom), '/', 1), ',') from fsn.value t
           where t.filing_id = f.filing_id and t.tag_id = f.tag_id and t.ddate = f.ddate and t.qtrs = f.qtrs
             and t.dim_id = f.dim_id and t.value = f.value) end, f.value = 0,
       ff.accession
from analytics.canonical_fact cf
join analytics.canonical_concept cc on cc.id = cf.canonical_concept_id
join core.period p on p.id = cf.period_id
cross join lateral unnest(cf.source_value_ids) s(value_id)
join fsn.value f on f.id = s.value_id
join fsn.filing ff on ff.id = f.filing_id
where cf.company_id = any(%(ids)s) and cc.name = any(%(names)s) and coalesce(cardinality(cf.source_fact_ids), 0) = 0
"""
# The companies' monetary facts in another currency (core.fact, plus the filer's own elements from fsn.value), by period
# end: in a filing with a presentation structure or not, and on one of its face statements or not. A rate between two
# currencies ('eur/usd') is not an amount. The unit ids as one array make it an index condition.
FACE_SCOPE_SQL = """
with facts as materialized (
    select f.company_id, fl.accession_number as accession, c.tag, p.end_date
    from core.fact f
    join core.concept c on c.id = f.concept_id
    join core.period p on p.id = f.period_id
    join core.filing fl on fl.id = f.filing_id
    where f.company_id = any(%(ids)s) and f.value <> 0
      and f.unit_id = any(array(
          select id from core.unit
          where upper(split_part(unit_name, '/', 1)) = any(%(foreign)s)
            and upper(split_part(unit_name, '/', 2)) <> all(%(currencies)s)))
    union
    select v.company_id, x.accession, t.tag, v.ddate
    from fsn.value v
    join fsn.filing x on x.id = v.filing_id
    join fsn.tag t on t.id = v.tag_id
    where v.company_id = any(%(ids)s) and v.dim_id = 0 and v.value <> 0
      and split_part(v.uom, '/', 1) = any(%(foreign)s) and split_part(v.uom, '/', 2) <> all(%(currencies)s)
),
face as materialized (
    select distinct x.accession, t.tag
    from fsn.filing x
    join fsn.line l on l.filing_id = x.id and __FACE__
    join fsn.tag t on t.id = l.tag_id
    where x.accession = any(array(select distinct accession from facts))
),
structured as (select distinct accession from face)
select facts.company_id, facts.end_date, structured.accession is not null, face.tag is not null, count(*)
from facts
left join structured on structured.accession = facts.accession
left join face on face.accession = facts.accession and face.tag = facts.tag
group by 1, 2, 3, 4
""".replace("__FACE__", rcur.face_line_sql("l"))

# the period ends of the companies' filings that print no US dollar at all: their tags cannot prove the input currency
NO_USD_PRINTED_SQL = """
select distinct f.company_id, p.end_date
from core.fact f
join core.filing fl on fl.id = f.filing_id
join core.period p on p.id = f.period_id
where f.company_id = any(%(ids)s) and fl.accession_number = any(%(accessions)s)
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


# companies per guard query
BATCH_SIZE = 50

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
    unit: str | None,
    copies: str | None = None,
    home: str | None = None,
    zero: bool | None = False,
) -> str | None:
    """The currency of one input fact: its unit ('CNY/shares' is CNY), None for shares, pure, no unit and a zero value
    (zero is the same amount in every currency, so a zero tagged in a second one mixes nothing). `copies`: the
    currencies of the equal-valued copies in the same filing; `home`: a non-USD reporter's reporting currency. A copy in
    `home` wins, else a US dollar copy, and "USN" is USD."""
    code = rcur.currency_of_uom((unit or "").split("/")[0])
    if zero or code is None or code not in CURRENCIES:
        return None
    seen = {code, *(c.upper() for c in (copies or "").split(",") if c)}
    if home and home in seen:
        return home
    return "USD" if seen & set(USD_UNITS) else code


@lru_cache(maxsize=1)
def _price_metrics() -> frozenset[str]:
    return frozenset(m.metric_id for m in get_registry().values() if m.requires_price)


def input_currency(
    unit: str | None,
    copies: str | None,
    home: str | None,
    accession: str | None,
    zero: bool | None = False,
) -> str | None:
    """fact_currency, checked against what the fact's filing prints ("!USD": tagged USD, not printed)."""
    code = fact_currency(unit, copies, home, zero)
    return code and printed_currency.reconcile(code, copies, accession)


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
# qN: the last N quarters to the row's end; latest: the newest row to it; fy: every fiscal-year row to it (the streak
# calculators load FY rows only); period: the row of its own end, of its own kind when there is one; yN: the row of the same
# kind (that quarter, else the fiscal year) ending N years before it. "a|b": either concept.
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
    "price_to_sales": _at("q4", "revenue"),
    "dividend_yield": _at("q4", "dividends_per_share"),
    "fcf_yield": _at("q4", *_FCF),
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
    "profitable_streak_years": _at("fy", "net_income"),
    "margin_expanding_3yr": _at("y0", *_MARGIN)
    + _at("y1", *_MARGIN)
    + _at("y2", *_MARGIN),
    "piotroski_f_score": _at("y0", *_SCORE) + _at("y1", *_SCORE),
    "dividend_growth_streak_years": _at("fy", "dividends_per_share"),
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
    """The input rows a selector reads, and whether they are all there. A row of a period the formula does not read
    (an interim row beside a fiscal-year one) says nothing about its inputs."""
    upto = sorted((r for r in rows if r.end <= end), key=lambda r: r.end)
    if select == "period":
        found = [r for r in rows if r.end == end]
        found = [r for r in found if r.fiscal_period == label] or found
    elif select == "latest":
        found = [r for r in upto if r.end == upto[-1].end]
    elif select == "fy":
        found = [r for r in upto if r.fiscal_period == "FY"]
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
    metric: str,
    end: date,
    label: str,
    inputs: dict[str, list[_Input]],
    ends: set[date],
) -> tuple[set[str], bool]:
    """(currencies of the metric's inputs, whether every input was found and read). The period ends of the input rows
    read are added to `ends`."""
    wanted = _TRACE_TTM.get(metric) if label == "TTM" else None
    wanted = wanted or _inputs(metric)
    found: set[str] = set()
    complete = bool(wanted)
    for concept, select in wanted:
        rows = [r for base in concept.split("|") for r in inputs.get(base, ())]
        rows, there = _rows(rows, select, end, label)
        complete &= there and all(r.linked for r in rows)
        found.update(*(r.currencies for r in rows))
        ends.update(r.end for r in rows)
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
        for cid, name, end, fp, _, unit, copies, zero, accession in cur.fetchall():
            row = merged.setdefault((cid, _base(name), end, fp or ""), [set(), False])
            if unit is not None:
                row[1] = True
                if code := input_currency(
                    unit, copies, homes.get(cid), accession, zero
                ):
                    row[0].add(code)
    out: dict[int, dict[str, list[_Input]]] = {}
    for (cid, base, end, fp), (found, linked) in merged.items():
        out.setdefault(cid, {}).setdefault(base, []).append(
            _Input(end, fp, frozenset(found), linked)
        )
    return out


# days either side of a period end that still name it (52/53-week calendars, FSN month-end rounding)
_END_SLACK = timedelta(days=20)


def _windows(
    metric: str, end: date, label: str, input_ends: Iterable[date]
) -> list[tuple[date, date]]:
    """The period ends the metric reads: from its formula, plus the ends of the inputs found. A formula not known reads
    every period to its own."""
    wanted = _TRACE_TTM.get(metric) if label == "TTM" else None
    wanted = wanted or _inputs(metric)
    until = end + _END_SLACK
    out = [(e - _END_SLACK, e + _END_SLACK) for e in {end, *input_ends}]
    if not wanted:
        out.append((date.min, until))
    for select in {s for _, s in wanted}:
        # "fy" adds nothing: the windows are the ends of the fiscal-year inputs found, never an interim period's
        if select == "latest":
            out.append((end - timedelta(days=200), until))
        elif select.startswith("q"):
            # a trailing row is dated as of its run, up to a quarter and a filing lag after its newest quarter
            out.append((end - timedelta(days=92 * int(select[1:]) + 110), until))
        elif select.startswith("y"):
            target = end - timedelta(days=round(365.25 * int(select[1:])))
            out.append((target - _END_SLACK, target + _END_SLACK))
    return out


def _newest_input(
    metric: str, end: date, inputs: dict[str, list[_Input]]
) -> date | None:
    """The end of the newest input row of the metric up to `end`."""
    return max(
        (
            r.end
            for concept, _ in _inputs(metric)
            for base in concept.split("|")
            for r in inputs.get(base, ())
            if r.end <= end + _END_SLACK
        ),
        default=None,
    )


def _face_scope(conn: Any, ids: list[int]) -> dict[int, list[tuple[date, bool, int]]]:
    """company_id -> (period end, breaks the proof, facts) of its monetary facts in another currency: it breaks the proof on
    a face statement or in a filing with no structure to tell."""
    with conn.cursor() as cur:
        cur.execute(
            FACE_SCOPE_SQL,
            {
                "ids": ids,
                "foreign": sorted(CURRENCIES - set(USD_UNITS)),
                "currencies": sorted(CURRENCIES),
                "statements": list(FACE_STATEMENTS),
            },
        )
        out: dict[int, list[tuple[date, bool, int]]] = {}
        for cid, end, structured, face, n in cur.fetchall():
            out.setdefault(cid, []).append((end, face or not structured, n))
    accessions = sorted(
        a for a, shown in printed_currency.printed().items() if "USD" not in shown
    )
    if accessions:
        with conn.cursor() as cur:
            cur.execute(NO_USD_PRINTED_SQL, {"ids": ids, "accessions": accessions})
            for cid, end in cur.fetchall():
                out.setdefault(cid, []).append((end, True, 0))
    return out


def input_currency_holds(
    conn: Any,
    company_ids: Iterable[int],
    non_usd: dict[int, str],
    home_copy_wins: bool = True,
    batch_size: int = BATCH_SIZE,
    report: dict | None = None,
) -> list[Hold]:
    """The stored values to hold for the currency of their inputs. `non_usd`: non_usd_companies of `company_ids`; their
    amounts and price metrics with inputs of one currency are left to the `non_usd_reporting` blank. `home_copy_wins`
    False reads every filing copy as before, the USD one winning (for the dry run's count). `report`, when given, collects
    "kept_by_proof" (value ids), "no_input_face_clean" (held only because no input was located) and "note_only" {company_id: facts in another currency outside the face statements, in the
    periods a proof looked at}. Read-only."""
    ids = list(company_ids)
    out: list[Hold] = []
    for i in range(0, len(ids), batch_size):
        out += _batch_holds(
            conn, ids[i : i + batch_size], non_usd, home_copy_wins, report
        )
    return out


def _batch_holds(
    conn: Any,
    ids: list[int],
    non_usd: dict[int, str],
    home_copy_wins: bool,
    report: dict | None,
) -> list[Hold]:
    """One batch of companies: at most four reads (value sources, calculator inputs, facts in another currency, filings printing no dollar)."""
    homes = non_usd if home_copy_wins else {}
    neutral = currency_neutral_metrics()
    values: dict[int, tuple[int, str, date, str]] = {}
    seen: dict[int, set[str]] = {}
    broken: set[int] = set()  # no source_fact_ids, or one that names no core.fact row
    read: set[int] = (
        set()
    )  # at least one source fact was read (a zero one carries no currency)
    with conn.cursor() as cur:
        cur.execute(SOURCE_UNITS_SQL, {"ids": ids, "non": sorted(non_usd)})
        for (
            cid,
            value_id,
            metric,
            end,
            label,
            unit,
            copies,
            zero,
            accession,
        ) in cur.fetchall():
            values[value_id] = (cid, metric, end, label)
            found = seen.setdefault(value_id, set())
            if unit is None:
                broken.add(value_id)
                continue
            read.add(value_id)
            if code := input_currency(unit, copies, homes.get(cid), accession, zero):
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
        if _conflicted(found):
            hold(value_id, UNIT_TAG_CONFLICT_REASON, found)
        elif len(found) > 1:
            hold(value_id, MIXED_INPUTS_REASON, found)
        elif cid not in non_usd and metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)
        elif value_id in broken and is_derived_from_amounts(metric):
            unlinked.append(value_id)
    if not unlinked:
        return holds

    names = _concept_names(c for v in unlinked for c, _ in _inputs(values[v][1]))
    inputs = _company_inputs(
        conn, sorted({values[v][0] for v in unlinked}), names, non_usd, homes
    )
    unproven: list[tuple[int, set[str], set[date]]] = []
    for value_id in unlinked:
        cid, metric, end, label = values[value_id]
        ends: set[date] = set()
        found, complete = _trace(metric, end, label, inputs.get(cid, {}), ends)
        found |= seen[value_id]
        # a non-USD reporter's amounts and price metrics are blanked anyway: only two filing currencies are said here
        blanked_anyway = cid in non_usd and metric not in neutral
        if metric in _price_metrics() and not blanked_anyway:
            found |= {"USD"}
        if _conflicted(found):
            hold(value_id, UNIT_TAG_CONFLICT_REASON, found)
        elif len(found) > 1:
            hold(value_id, MIXED_INPUTS_REASON, found)
        elif blanked_anyway:
            continue
        elif not complete:
            unproven.append((value_id, found, ends))
        elif metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)

    usd = sorted({values[v][0] for v, _, _ in unproven} - set(non_usd))
    foreign = _face_scope(conn, usd) if usd else {}
    looked: dict[int, set[tuple[date, int]]] = {}
    for value_id, found, ends in unproven:
        cid, metric, end, label = values[value_id]
        broke = cid in non_usd
        if not broke:
            if label == "TTM" and not ends:
                # dated as of its run: the inputs are the newest filed up to it, a year of them
                if newest := _newest_input(metric, end, inputs.get(cid, {})):
                    ends |= {newest, newest - timedelta(days=366)}
            windows = _windows(metric, end, label, ends)
            if label == "TTM" and ends:
                windows.append((min(ends) - _END_SLACK, end + _END_SLACK))
            for fact_end, breaks, n in foreign.get(cid, ()):
                if any(lo <= fact_end <= hi for lo, hi in windows):
                    if breaks:
                        broke = True
                    else:
                        looked.setdefault(cid, set()).add((fact_end, n))
        # no input located at all: no filings or periods to decide the proof on
        if not broke and not ends and value_id not in read:
            broke = True
            if report is not None:
                report.setdefault("no_input_face_clean", []).append(value_id)
        if broke:
            hold(value_id, UNPROVEN_INPUTS_REASON, found)
        elif metric not in neutral and found - {"USD"}:
            hold(value_id, FOREIGN_INPUT_REASON, found)
        elif report is not None:
            report.setdefault("kept_by_proof", []).append(value_id)
    if report is not None:
        for cid, facts in looked.items():
            report.setdefault("note_only", {})[cid] = sum(n for _, n in facts)
    return holds


def _conflicted(currencies: set[str]) -> bool:
    return any(code.startswith("!") for code in currencies)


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
    """enforce_many for one company. Call inside the writer's transaction, before commit. Returns the rows blanked."""
    return enforce_many(conn, [company_id])[company_id]


def enforce_many(
    conn: Any,
    company_ids: Iterable[int],
    batch_size: int = BATCH_SIZE,
    before_write: Callable[[list[int]], None] | None = None,
) -> dict[int, int]:
    """Hold these companies' stored metric values whose inputs' currency is mixed or unproven (HOLD_REASONS), and blank the
    money and price-based values of those reporting in a non-USD currency. One query per step per batch of companies. Call
    inside the writer's transaction, before commit. `before_write` gets the ids of the rows about to be blanked. Returns
    company_id -> rows blanked."""
    ids = list(company_ids)
    known = _CURRENCY_BY_CONN.setdefault(conn, {})
    # one lookup per company per connection, however many calculators run
    missing = [c for c in ids if c not in known]
    if missing:
        found = non_usd_companies(conn, missing, chunk=batch_size)
        known.update({c: found.get(c) for c in missing})
    non_usd = {c: known[c] for c in ids if known[c]}
    safe = sorted(currency_neutral_metrics())
    blanked = dict.fromkeys(ids, 0)
    for i in range(0, len(ids), batch_size):
        batch = ids[i : i + batch_size]
        holds = input_currency_holds(conn, batch, non_usd, batch_size=batch_size)
        flagged = [c for c in batch if c in non_usd]
        for hold in holds:
            blanked[hold.company_id] += 1
        with conn.cursor() as cur:
            if before_write is not None:
                rows = [h.value_id for h in holds]
                if flagged:
                    cur.execute(BLANKET_ROWS_SQL, (flagged, safe))
                    rows += [r[0] for r in cur.fetchall() if r[0] not in set(rows)]
                before_write(rows)
            for reason in HOLD_REASONS:
                held = [h.value_id for h in holds if h.reason == reason]
                if held:
                    cur.execute(
                        "update analytics.metric_value set value = null, is_null_reason = %s, source_fact_ids = null, "
                        "badge = null where id = any(%s)",
                        (reason, held),
                    )
            if flagged:
                # one UPDATE per reason the currency detector gives (non-USD, or not yet verified)
                reasons = rcur.hold_reasons(conn, flagged)
                for reason in sorted(set(reasons.values())):
                    held = [c for c in flagged if reasons[c] == reason]
                    cur.execute(BLANKET_UPDATE_SQL, (reason, held, safe))
                    for (cid,) in cur.fetchall():
                        blanked[cid] += 1
        for cid in batch:
            if blanked[cid]:
                logger.info(
                    "usd_guard.blanked",
                    company_id=cid,
                    currency=non_usd.get(cid),
                    rows=blanked[cid],
                    holds=dict(Counter(h.reason for h in holds if h.company_id == cid)),
                )
    return blanked


_BLANKET = """v.company_id = any(%s) and v.value is not null
  and v.metric_definition_id in (select d.id from analytics.metric_definition d where d.metric_name <> all(%s))"""
BLANKET_ROWS_SQL = f"select v.id from analytics.metric_value v where {_BLANKET}"
BLANKET_UPDATE_SQL = (
    "update analytics.metric_value v set value = null, is_null_reason = %s, source_fact_ids = null, badge = null "
    f"where {_BLANKET} returning v.company_id"
)
