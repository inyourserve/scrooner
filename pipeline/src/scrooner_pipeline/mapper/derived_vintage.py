"""Derived cash-flow cells follow their inputs' source columns (Ritwik 2026-12-26). The resolver reads the filings and
writes flags on the input cells (resolve_all.apply_derived_holds); this module reads them for the metric stages and the
quarter rules:
  derived_hold:<metric>:<code>          the metric is not verified for that year: no value, with the reason
  restated_year=<own print>             the year's figure is not the own filing's print (empty: no own print), so a Q4
                                        cut from it and the own-year 9M mixes vintages
  printed_net_change=<value>|<sum>|<R page:line@accession>
                                        net_change_in_cash is the figure on that FSN face line, given the sections sum
                                        to <sum>; the served row cites the line and no core.fact row
  printed_net_change_hold=<code>        the year's latest eligible face print states another figure: held
Without resolver files nothing can be checked: every such cell is held (fail closed).

net_change_in_cash always includes the FX effect: the column's printed line, else the authoritative printed line in
core.fact (including-FX; or excluding-FX, plus FX when that filing prints an FX line). A printed line that cannot be
used holds the cell. The sum of the sections is served only without one, badged when an FX line is printed.
Non-authoritative facts are never a value: they only show that a line was printed.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from scrooner_pipeline.mapper import cell_rules
from scrooner_pipeline.mapper import resolver_files as rf

NOT_VERIFIED = "not yet verified"
HOLD_FLAG = "derived_hold:"
PRINTED_FLAG = "printed_net_change="
PRINTED_HOLD_FLAG = "printed_net_change_hold="
CITED_BADGE = "as_printed:net change as printed, "  # + R<page>.htm:<line>@<accession>
NOT_AUTHORITATIVE_CODE = "printed_line_not_authoritative"
FX_NOT_AUTHORITATIVE_CODE = "printed_fx_not_authoritative"
RESTATED_FLAG = "restated_year="
MISSING_CODE = "resolver_files_missing"
MIXED_CODE = "mixed_vintage_inputs"
EXCLUDES_FX_BADGE = "perimeter:excludes FX effect"
RULE_ID = "serve.source_vintage@1"
# the metrics and the data points these rules cover (resolve_all.DERIVED_INPUTS)
METRIC_INPUTS = {
    "net_change_in_cash": ("cfo", "cash_flow_investing", "cash_flow_financing"),
    "fcf": ("cfo", "capex"),
    "fcf_margin": ("cfo", "capex", "revenue"),
    "fcf_gt_net_income": ("cfo", "capex", "net_income"),
    "ocf_to_net_income": ("cfo", "net_income"),
    "capex_pct_revenue": ("capex", "revenue"),
}
# a cash-flow Q4 is always FY less nine months; an income-statement Q4 may be printed
ALWAYS_SUBTRACTED = frozenset(
    {"cfo", "cash_flow_investing", "cash_flow_financing", "capex"}
)
Q4_DATA_POINTS = ALWAYS_SUBTRACTED | {"revenue", "net_income"}


def base_name(concept: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if concept.endswith(suffix):
            return concept[: -len(suffix)]
    return concept


@dataclass
class Source:
    """One company's resolver flags. missing: the resolver files could not be found."""

    holds: dict = field(default_factory=dict)  # (metric, period_end) -> code
    printed: dict = field(default_factory=dict)  # period_end -> (value, sum, line)
    printed_hold: dict = field(default_factory=dict)  # period_end -> code
    restated: dict = field(default_factory=dict)  # (data point, period_end) -> own print
    missing: bool = False


def _near(end: date, other: date) -> bool:
    return abs((other - end).days) <= 7


def _rounding(value: Decimal) -> Decimal:
    """The coarsest unit (up to millions) the figure can have been rounded to."""
    unit = Decimal(1)
    while value and unit < 10**6 and value % (unit * 10) == 0:
        unit *= 10
    return unit


def from_rows(rows: Iterable[dict]) -> Source:
    out = Source()
    for r in rows:
        flags = r.get("flags") or ""
        if not any(
            f in flags
            for f in (HOLD_FLAG, PRINTED_FLAG, PRINTED_HOLD_FLAG, RESTATED_FLAG)
        ):
            continue
        end = date.fromisoformat(r["period_end"])
        for f in flags.split(";"):
            if f.startswith(HOLD_FLAG):
                _, metric, code = f.split(":")
                out.holds[(metric, end)] = code
            elif f.startswith(PRINTED_FLAG):
                value, total, line = f[len(PRINTED_FLAG) :].split("|")
                out.printed[end] = (Decimal(value), Decimal(total), line)
            elif f.startswith(PRINTED_HOLD_FLAG):
                out.printed_hold[end] = f[len(PRINTED_HOLD_FLAG) :]
            elif f.startswith(RESTATED_FLAG):
                own = f[len(RESTATED_FLAG) :]
                out.restated[(r["data_point"], end)] = Decimal(own) if own else None
    return out


@lru_cache(maxsize=1)
def _source_path() -> Path | None:
    return rf.resolver_source()


def load(cik: str) -> Source:
    """The committed resolver rows of one company."""
    src = _source_path()
    if src is None:
        return Source(missing=True)
    cik = str(cik).zfill(10)
    paths = rf.files_for(src, [cik])
    found: list[dict] = []
    for p in [src] if paths is None else paths:
        with p.open(newline="") as fh:
            found += [r for r in csv.DictReader(fh) if r["cik"].zfill(10) == cik]
    return from_rows(found)


def year_is_restated(
    source: Source, data_point: str, end: date, fy_value: Decimal | None
) -> bool:
    """The served year figure is not the own filing's print: a quarter cut from it and the own nine months mixes
    vintages. fy_value None: the year figure is not served, so its vintage cannot be checked."""
    for (dp, year_end), own in source.restated.items():
        if dp != data_point or not _near(year_end, end):
            continue
        if own is None or fy_value is None:
            return True
        return abs(fy_value - own) * 2 > _rounding(own)
    return False


def apply(
    metric: str,
    end: date,
    value: Decimal | None,
    reason: str | None,
    source: Source,
    fiscal_period: str = "FY",
    fy_values: dict[str, Decimal] | None = None,
) -> tuple[Decimal | None, str | None]:
    """One FY or Q4 metric cell after the source-column hold rules. fy_values: data point -> served FY figure."""
    if metric not in METRIC_INPUTS or fiscal_period not in ("FY", "Q4"):
        return value, reason
    if source.missing:
        return None, f"{NOT_VERIFIED}: {MISSING_CODE}"
    code = next(
        (c for (m, e), c in source.holds.items() if m == metric and _near(e, end)), None
    )
    if code is not None:
        return None, f"{NOT_VERIFIED}: {code}"
    if fiscal_period == "Q4" and any(
        year_is_restated(source, dp, end, (fy_values or {}).get(dp))
        for dp in METRIC_INPUTS[metric]
    ):
        return None, f"{NOT_VERIFIED}: {MIXED_CODE}"
    return value, reason


# ---- net change in cash ----
_CASH = "CashAndCashEquivalentsPeriodIncreaseDecrease"
_RESTRICTED = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecrease"
)
INCLUDING_FX_TAGS = (
    f"{_RESTRICTED}IncludingExchangeRateEffect",
    _CASH,
    "CashPeriodIncreaseDecrease",
)
EXCLUDING_FX_TAGS = (
    f"{_RESTRICTED}ExcludingExchangeRateEffect",
    f"{_CASH}BeforeEffectOfExchangeRate",
    f"{_CASH}ExcludingExchangeRateEffect",
)
FX_TAGS = (
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    "EffectOfExchangeRateOnCashAndCashEquivalents",
)
FX_PREFIX = "EffectOfExchangeRateOn"  # every element of the FX line starts so
NET_CHANGE_TAGS = INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS + FX_TAGS


def net_change_from_facts(
    facts: list[tuple], start: date, end: date, summed: Decimal
) -> tuple[Decimal | None, str | None]:
    """(value, badge) for start..end from the filings' facts. value None: a printed line exists that cannot be used,
    and the second element is the hold code.
    facts: (tag, start, end, value, filing, is_authoritative). A period that is not printed is the difference of two
    printed year-to-date figures of the same tag."""
    every = {(t, s, e, f): v for t, s, e, v, f, _ in facts}
    by_key = {(t, s, e): (v, f) for t, s, e, v, f, ok in facts if ok}
    allowed = {(t, s, e, f) for t, s, e, _, f, ok in facts if ok}

    def span(table: dict, tag: str) -> tuple[Decimal, int | None] | None:
        if (tag, start, end) in table:
            return table[(tag, start, end)]
        for (t, s, e), (v, _) in table.items():
            prior = table.get((tag, s, start - timedelta(days=1)))
            if t == tag and e == end and s < start and prior is not None:
                return v - prior[0], None
        return None

    seen = {(t, s, e): (v, f) for (t, s, e, f), v in every.items()}
    fx_tags = sorted(
        {t for t, *_ in every if t.startswith(FX_PREFIX)},
        key=lambda t: (t not in FX_TAGS, FX_TAGS.index(t) if t in FX_TAGS else 0, t),
    )

    def column_fx(filing: int | None) -> tuple[str, Decimal] | None:
        """The FX line printed in that filing's column, any copy (a difference of two prints: in either of them)."""
        for t in fx_tags:
            if filing is None:
                hit = span(seen, t)
                if hit is not None and hit[0]:
                    return t, hit[0]
            elif every.get((t, start, end, filing)):
                return t, every[(t, start, end, filing)]
        return None

    def fx_of(filing: int | None) -> Decimal | None:
        """The authoritative FX figure of that column."""
        for t in FX_TAGS:
            hit = span(by_key, t) if filing is None else None
            if hit is not None and hit[1] is None:
                return hit[0]
            if filing is not None and (t, start, end, filing) in allowed:
                return every[(t, start, end, filing)]
        return None

    for tag in INCLUDING_FX_TAGS:
        hit = span(by_key, tag)
        if hit is None:
            continue
        line = column_fx(hit[1]) if tag == _CASH else None
        # a filer's subtotal before FX under the generic element: it equals the sections, not sections plus FX
        if (
            line is not None
            and abs(hit[0] - summed) <= 10**6
            and abs(hit[0] - summed) < abs(hit[0] - summed - line[1])
        ):
            fx = fx_of(hit[1])
            if fx is None:
                return None, FX_NOT_AUTHORITATIVE_CODE
            return hit[0] + fx, None
        return hit[0], None
    for tag in EXCLUDING_FX_TAGS:
        hit = span(by_key, tag)
        if hit is None:
            continue
        value = cell_rules.full_net_change(
            hit[0], column_fx(hit[1]) is not None, fx_of(hit[1])
        )
        if value is not None:
            return value, None
        break
    if any(span(seen, t) is not None for t in INCLUDING_FX_TAGS):
        return None, NOT_AUTHORITATIVE_CODE
    printed = any(v and t in fx_tags and e == end for (t, _, e, _), v in every.items())
    return summed, EXCLUDES_FX_BADGE if printed else None


def net_change(
    end: date,
    start: date,
    summed: Decimal,
    source: Source,
    facts: list[tuple],
    fiscal_period: str,
) -> tuple[Decimal | None, str | None]:
    """(value, badge) of a net_change_in_cash cell whose three sections sum to `summed`; value None: held, the second
    element the hold code. The resolver's printed line is the filing's own face figure; it stands when its sections are
    the served ones, each rounded at most to the unit of the served sum. Its badge cites the FSN face line."""
    if fiscal_period == "FY":
        for year_end, code in source.printed_hold.items():
            if _near(year_end, end):
                return None, code
        for year_end, (value, sections, line) in source.printed.items():
            if _near(year_end, end) and abs(sections - summed) * 2 <= 3 * _rounding(
                summed
            ):
                return value, CITED_BADGE + line
    return net_change_from_facts(facts, start, end, summed)


# ---- quarters ----
def apply_q4_holds(
    cells: list[dict],
    stats: dict,
    source: Source,
    periods: dict[int, tuple[date, date, str]],
    concept_info: dict[int, tuple[str, str]],
    subtracted_fact_ids: set[int],
) -> int:
    """Drop (with a reason) every Q4 that is a subtraction from a restated year. Returns the number held."""

    def span(c: dict) -> int:
        start, end, kind = periods[c["period_id"]]
        return 0 if kind == "instant" else (end - start).days

    years = {
        (c["canonical_concept_id"], periods[c["period_id"]][1]): c["value"]
        for c in cells
        if 350 <= span(c) <= 380
    }
    year_ends = {
        e
        for b, e, kind in periods.values()
        if kind != "instant" and 350 <= (e - b).days <= 380
    }
    keep: list[dict] = []
    held = 0
    for c in cells:
        cid, pid = c["canonical_concept_id"], c["period_id"]
        start, end, _ = periods[pid]
        name = concept_info[cid][0]
        dp = base_name(name)
        is_q4 = dp in Q4_DATA_POINTS and 80 <= span(c) <= 100 and end in year_ends
        subtracted = (
            dp in ALWAYS_SUBTRACTED
            or c.get("_derived_quarter")
            or bool(subtracted_fact_ids & set(c.get("source_fact_ids") or ()))
        )
        code = None
        if is_q4 and subtracted:
            if source.missing:
                code = MISSING_CODE
            elif year_is_restated(source, dp, end, years.get((cid, end))):
                code = MIXED_CODE
        if code is None:
            keep.append(c)
            continue
        held += 1
        stats["held"].append(
            {"canonical_concept_id": cid, "period_id": pid, "reason": code}
        )
        stats["blanks"] = [
            b
            for b in stats["blanks"]
            if (b.get("canonical_concept_id"), b.get("period_id")) != (cid, pid)
        ] + [
            {
                "canonical_concept_id": cid,
                "concept_name": name,
                "period_id": pid,
                "state": "defect",
                "defect_class": "guard_hidden",
                "owner": "data_engineer_l1",
                "reason_code": code,
                "reason": f"{NOT_VERIFIED}: the fourth quarter would subtract nine months from another vintage of the year ({code})",
                "rule_id": RULE_ID,
                "period_start": start,
                "period_end": end,
                "grain": "Q",
            }
        ]
    cells[:] = keep
    return held
