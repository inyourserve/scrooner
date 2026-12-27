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

net_change_in_cash always includes the FX effect: the column's printed line, else the line in core.fact of the LATEST
filing that prints one (decision 12; never an older figure instead). Its line is the including-FX element, else the
excluding-FX element, which without an FX line in that column IS the full change (the ASU 2016-18 element is named so).
The figure needs an authoritative copy, else the cell is held. The sum of the sections is served only when no filing
prints a line, badged when an FX line is printed.

The gate: where the latest column that prints the year also prints beginning and ending cash, a figure is served only
when it equals ending less beginning cash. A printed figure that includes FX (or stands in a column without an FX
figure) comes first when it ties exactly, then within one unit of the column's precision; only when no printed figure
ties at all a built-up one (the line plus an FX figure) that ties exactly. A line before FX beside a nonzero FX figure is
never the change: line plus FX is, within one unit (the line alone only when it ties exactly and no sum with FX ties).
The excluding-FX element is such a line, and the generic element when it equals its column's sections (or an including-FX
one that does, presented above the FX line and missing the roll), unless the
line is the sections plus the FX figure and ties the roll (filer's element wrong). A sum of sections
is built up: exact only.
One element holding several figures in one column (same filing, period): the figure a resolver face line states, else the
one the latest filing holding that element states alone, else none: a cell that needs it is held
ambiguous_element_values. Nothing depends on the order the facts arrive in. Nothing ties: held net_change_does_not_tie_cash_roll. An older finer figure
replaces it only when that figure ties its own column and rounds to the latest print at that statement's scale. Without
the two balances the rules above apply.
Three readings are tried only when nothing plainer ties, each exactly: a beginning balance stated in parts (cash,
restricted cash, held-for-sale cash); the discontinued operations' figure added to a figure that is made of the sections
alone (continuing only); and, when the latest column's own balances tie nothing, the latest earlier filing that ties the
same figure. That earlier filing counts only when the ending cash it ties to is its own balance-sheet cash and every later
filing states it for that date; where the latest column itself ties through a printed held-for-sale or discontinued cash
line, the cell is badged as that instead.
Non-authoritative facts are never a value: they only show that a line was printed. A fact counts only when its filing's
cash-flow statement presents the element (FSN face): an FX or net-change fact that stands in a note or nowhere on the
statement is neither a value nor a printed line. A year's figure is read from annual filings, never from a 10-Q's alone.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import combinations
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from scrooner_pipeline.mapper import cell_rules
from scrooner_pipeline.mapper import resolver_files as rf

NOT_VERIFIED = "not yet verified"
HOLD_FLAG = "derived_hold:"
PRINTED_FLAG = "printed_net_change="
PRINTED_HOLD_FLAG = "printed_net_change_hold="
CITED_BADGE = "as_printed:net change as printed, "  # + R<page>.htm:<line>@<accession>
NOT_AUTHORITATIVE_CODE = "printed_line_not_authoritative"
FX_NOT_AUTHORITATIVE_CODE = "printed_fx_not_authoritative"
FX_UNVERIFIED_CODE = "printed_fx_unverified"  # the filing's face is not loaded
CURRENCY_CODE = "printed_currency_mismatch"
FULL_YEAR_DAYS = 350
RESTATED_FLAG = "restated_year="
MISSING_CODE = "resolver_files_missing"
MIXED_CODE = "mixed_vintage_inputs"
EXCLUDES_FX_BADGE = "perimeter:excludes FX effect"
EARLIER_BADGE = (
    "as_printed:ties the cash of an earlier filing; the latest filing's balances do not"
)
FSN_FX_BADGE = "as_printed:FX as printed on the cash-flow statement, "  # + R<page>.htm:<line>@<accession>
BRIDGE_BADGE = (
    "as_printed:ties cash through the printed held-for-sale or discontinued cash line"
)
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
    restated: dict = field(
        default_factory=dict
    )  # (data point, period_end) -> own print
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
_RESTRICTED = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecrease"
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
SECTION_TAGS = tuple(t for names in cell_rules.SECTION_TOTALS.values() for t in names)
# the statement's beginning and ending balance, one element per perimeter
CASH_BALANCE_TAGS = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    "CashAndCashEquivalentsAtCarryingValue",
    "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations",
    "CashAndDueFromBanks",
    "Cash",
    # the same total under a second element name (VIVK FY2025)
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsDisposalGroupIncludingDiscontinuedOperations",
    # whatever element the statement's own opening and closing cash lines carry (statement_cash)
    "StatementCash",
)
STATEMENT_CASH = "StatementCash"
# a beginning balance printed in parts: one cash element plus what the statement adds beside it (DJCO FY2025, AAMI)
CASH_PARTS = ("CashAndCashEquivalentsAtCarryingValue", "Cash", "CashAndDueFromBanks")
RESTRICTED_PARTS = (
    ("RestrictedCashAndCashEquivalents",),
    ("RestrictedCash",),
    ("RestrictedCashCurrent", "RestrictedCashNoncurrent"),
)
HELD_FOR_SALE_PARTS = (
    "CashAndCashEquivalentsAtCarryingValueHeldForSale",
    "DisposalGroupIncludingDiscontinuedOperationCashAndCashEquivalents",
)
PART_TAGS = tuple(t for names in RESTRICTED_PARTS for t in names) + HELD_FOR_SALE_PARTS
BALANCE_TAGS = CASH_BALANCE_TAGS + PART_TAGS
DISCONTINUED_TOTAL = "NetCashProvidedByUsedInDiscontinuedOperations"
DISCONTINUED_PARTS = tuple(
    f"CashProvidedByUsedIn{k}ActivitiesDiscontinuedOperations"
    for k in ("Operating", "Investing", "Financing")
)
# the discontinued operations' change in cash printed as its own line below the continuing one (THG)
DISCONTINUED_CHANGE_TAGS = tuple(
    f"CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecrease{k}ExchangeRateEffect"
    "DisposalGroupIncludingDiscontinuedOperations"
    for k in ("Including", "Excluding")
)
DISCONTINUED_TAGS = (
    DISCONTINUED_TOTAL,
    *DISCONTINUED_PARTS,
    *DISCONTINUED_CHANGE_TAGS,
)
UNTIED_CODE = "net_change_does_not_tie_cash_roll"
# a sum we add up is one unit or less from the cash roll: not a tie (only a total the filer printed may round)
TIE_MISS_CODE = "cash_roll_tie_miss"
ROUNDING_NOTE = "filer rounding, 1 unit"
# a fourth quarter taken as the year less nine months where one figure includes FX and the other excludes it
Q4_BASIS_CODE = "q4_basis_mismatch"
# the change before the cash set aside as held for sale, printed under a continuing-operations element (QSR FY2025)
CONTINUING_CHANGE_TAGS = tuple(
    f"CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecrease{k}ExchangeRateEffect"
    "ContinuingOperations"
    for k in ("Including", "Excluding")
)
AMBIGUOUS_CODE = "ambiguous_element_values"
# a dimensioned statement's total under the continuing-operations element (ARES Q1 2016)
UNNAMED_TOTAL_TAG = "NetCashProvidedByUsedInContinuingOperations"


# tag -> (value, authoritative, on_face) of one filing's column; value None: another currency than the served one
Column = dict[str, tuple[Decimal | None, bool, bool | None]]


class CashFacts(list):
    """The fact rows of net_change_gated, with what only the statement's face says: fx_below, the (filing, element) of a
    net-change line that the FX line is presented below (so the line stands before FX on that statement); face_fx,
    (filing, value date) -> {FX figure: "R<page>.htm:<line>@<accession>"} of the FX lines on the statement (FSN values),
    read where core.fact marks no copy authoritative."""

    fx_below: frozenset[tuple[int, str]] = frozenset()
    face_fx: dict = {}
    # (filing, element) -> [(caption, "R<page>.htm:<line>@<accession>")] of the held-for-sale and discontinued lines
    captions: dict = {}
    accessions: dict = {}  # filing -> accession number, for the citation of a derived quarter


class ColumnPrint(NamedTuple):
    line: str
    value: (
        Decimal | None
    )  # net change including FX; None: the column's figure cannot be read
    backed: bool  # every fact used is authoritative
    fx: tuple[Decimal, bool] | None  # its FX figure, authoritative


class Printed(NamedTuple):
    value: Decimal | None
    code: str | None
    line: str | None
    fx: tuple[Decimal, bool] | None


def _section_sum(column: Column) -> Decimal | None:
    total = Decimal(0)
    for whole, continuing, discontinued in cell_rules.SECTION_TOTALS.values():
        found = [column[t][0] for t in (whole,) if t in column] or [
            column[t][0] for t in (continuing, discontinued) if t in column
        ]
        values = [v for v in found if v is not None]
        if not found or len(values) != len(found):
            return None
        total += sum(values, Decimal(0))
    return total


def _column_print(
    column: Column,
    authoritative_fx: set[Decimal],
    rolls: list[Decimal],
    summed: Decimal | None,
) -> ColumnPrint | None:
    """What one filing's column prints for a period. authoritative_fx: the FX amounts of the period that have an
    authoritative copy in any filing (the same check as the line's). rolls: ending less beginning cash of this filing;
    summed: the served sections, read only when the column states none. None: no net-change line. Value None: another currency; or an FX
    fact beside an excluding-FX line and the face is not loaded to say whether it is printed."""
    line = next((t for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS if t in column), None)
    if line is None:
        return None
    value, ok, _ = column[line]
    if value is None:
        return ColumnPrint(line, None, False, None)
    found = {
        t: (v, auth, face)
        for t, (v, auth, face) in column.items()
        if t.startswith(FX_PREFIX) and v
    }
    fx_tag = min(
        found,
        key=lambda t: (FX_TAGS.index(t) if t in FX_TAGS else len(FX_TAGS), t),
        default=None,
    )
    fx: tuple[Decimal, bool] | None = None
    unverified = False
    if fx_tag is not None:
        amount, _, face = found[fx_tag]
        fx, unverified = (amount, amount in authoritative_fx), face is None
    own = _section_sum(column)
    sums = [s for s in (summed if own is None else own,) if s is not None]
    if line in INCLUDING_FX_TAGS:
        # a filer's subtotal before FX under the generic element: added only when the column's figures say so
        if line == _CASH and fx and fx_tag in FX_TAGS and not unverified:
            total = cell_rules.full_net_change(value, True, fx[0], rolls, sums)
            if total is not None and not cell_rules.ties(total, value):
                return ColumnPrint(line, total, ok and fx[1], fx)
        return ColumnPrint(line, value, ok, None if unverified else fx)
    if unverified:
        return ColumnPrint(line, None, False, None)
    if fx is not None and fx_tag not in FX_TAGS:  # an FX line of a part only
        return ColumnPrint(line, value, False, fx)
    total = cell_rules.full_net_change(
        value, fx is not None, None if fx is None else fx[0], rolls, sums
    )
    if total is None:
        return ColumnPrint(line, None, False, fx)
    return ColumnPrint(line, total, ok and (total == value or fx is None or fx[1]), fx)


def _scale(values: Iterable[Decimal]) -> Decimal:
    """The unit a statement prints in: the finest rounding among its money figures (up to millions)."""
    return min(
        (
            _rounding(v)
            for v in values
            if v and v == v.to_integral_value() and abs(v) >= 1000
        ),
        default=Decimal(1),
    )


def _one_figure(
    figures: set, cited: frozenset[Decimal], latest: set
) -> tuple[bool, Decimal | None]:
    """(chosen, figure) of the figures one element holds in one column: the cited one, else the one the latest filing
    holding the element states, else not chosen."""
    for narrower in (cited, latest):
        if len(figures) > 1 and figures & narrower:
            figures = figures & narrower
    return (True, next(iter(figures))) if len(figures) == 1 else (False, None)


def _discontinued(column: Column) -> tuple[Decimal, bool] | None:
    """(discontinued operations' net cash, authoritative) of one column: the total element, else its three parts, else
    the discontinued change-in-cash line."""
    tags = [DISCONTINUED_TOTAL] if DISCONTINUED_TOTAL in column else DISCONTINUED_PARTS
    if not any(t in column for t in tags):
        tags = [t for t in DISCONTINUED_CHANGE_TAGS if t in column][:1]
    found = [
        (v, column[t][1])
        for t in tags
        if t in column and (v := column[t][0]) is not None
    ]
    amount = sum((v for v, _ in found), Decimal(0))
    return (amount, all(ok for _, ok in found)) if amount else None


class Proof(NamedTuple):
    value: Decimal
    line: Decimal  # the figure the net-change element holds
    fx: Decimal | None  # the FX figure added to it; None: the value is a printed figure
    built: bool  # our own addition onto a line that already includes FX, or may
    miss: Decimal  # distance from the cash roll
    face: bool  # the roll is from balances the cash-flow statement presents
    discontinued: Decimal | None = None  # the discontinued operations' figure added


def _proofs(
    column: Column,
    rolls: list[Decimal],
    face: bool,
    balances: list[Decimal],
    fx_below: frozenset[str] = frozenset(),
    exact_only: bool = False,
) -> list[Proof]:
    """Every reading of one column that equals ending less beginning cash. net_change_in_cash includes FX. A line that
    includes FX (or a column without an FX figure): the printed figure within rounding, else that figure plus an FX
    figure (one element, or all of them: continuing and discontinued) exactly. A line before FX beside a nonzero FX
    figure (the excluding-FX element; the generic element when it equals the column's sections): the line plus the FX
    figure, exactly; the line stands alone only when it ties exactly and no sum with FX comes within rounding, so the FX
    is already inside it. A sum we add up is never rounded onto the roll. A line that equals the sections plus the FX figure and ties the roll includes FX. fx_below: elements
    whose line the statement presents above the FX line; one that equals the sections and misses the roll is before FX
    too, whatever its element says. exact_only: the roll itself is added up from parts, so nothing rounds onto it."""
    fx = [v for t, (v, _, _) in sorted(column.items()) if t.startswith(FX_PREFIX) and v]
    if len(fx) > 1:
        fx.append(sum(fx, Decimal(0)))
    # the statement's printed precision is read from every figure of the column, both balances included
    figures = [v for v, _, _ in column.values() if v is not None] + balances
    sections = _section_sum(column)

    def proof(value: Decimal, line: Decimal, amount, built: bool, exact: bool):
        misses = [
            abs(value - r)
            for r in rolls
            if (
                value == r
                if exact or exact_only
                else cell_rules.ties(value, r, _scale([*figures, r]))
            )
        ]
        if not misses:
            return None
        return Proof(value, line, amount, built, min(misses), face)

    found: list[Proof] = []
    for tag in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS:
        if tag not in column or (line := column[tag][0]) is None:
            continue
        # a line that is the sections plus the FX figure and ties the roll holds the FX, whatever its element says
        holds_fx = (
            sections is not None
            and line != sections
            and line - sections in fx
            and line in rolls
        )
        # the sections, printed above the FX line: before FX (APOG tags such a line including-FX)
        above_fx = tag in fx_below and line not in rolls
        before_fx = (
            bool(fx)
            and not holds_fx
            and (
                tag in EXCLUDING_FX_TAGS
                or (line == sections and (tag == _CASH or above_fx))
            )
        )
        summed_fx = [
            p
            for amount in fx
            if (p := proof(line + amount, line, amount, not before_fx, True))
        ]
        found += summed_fx
        near = before_fx and any(
            cell_rules.ties(line + amount, r, _scale([*figures, r]))
            for amount in fx
            for r in rolls
        )
        if not (near and not exact_only):
            alone = proof(line, line, None, False, before_fx)
            if alone:
                found.append(alone)
    return found


def _best(proofs: list[Proof]) -> Proof | None:
    """The reading of the first tier that has one: the statement's figure exact, then within rounding, then a built-up
    one (a roll the statement presents before any other in each). None: none ties, or the tier holds two figures that
    differ."""
    if not proofs:
        return None
    tier = lambda p: (p.built, p.miss != 0, not p.face)  # noqa: E731
    first = min(tier(p) for p in proofs)
    chosen = [p for p in proofs if tier(p) == first]
    best = min(chosen, key=lambda p: p.miss)
    return best if all(cell_rules.ties(p.value, best.value) for p in chosen) else None


def _composite_rolls(
    closing: dict[str, tuple[Decimal, bool]], opening: dict[str, tuple[Decimal, bool]]
) -> list[Decimal]:
    """Ending total less a beginning balance the statement states in parts (only parts it presents)."""
    stated = {t: v for t, (v, on_face) in opening.items() if on_face}
    restricted = [
        sum((stated[t] for t in names if t in stated), Decimal(0))
        for names in RESTRICTED_PARTS
        if any(t in stated for t in names)
    ]
    held = [stated[t] for t in HELD_FOR_SALE_PARTS if stated.get(t)]
    starts = set()
    for tag in CASH_BALANCE_TAGS:
        if tag not in stated:
            continue
        base = stated[tag]
        adds = [Decimal(0), *restricted] if tag in CASH_PARTS else [Decimal(0)]
        for add in adds:
            for hfs in [Decimal(0), *held]:
                if add or hfs:
                    starts.add(base + add + hfs)
    ends = [v for t, (v, _) in closing.items() if t in CASH_BALANCE_TAGS]
    return [end - start for end in ends for start in starts]


def _continuing_sum(column: Column) -> Decimal | None:
    values = [
        column[continuing][0] if continuing in column else None
        for _, continuing, _ in cell_rules.SECTION_TOTALS.values()
    ]
    found = [v for v in values if v is not None]
    return sum(found, Decimal(0)) if len(found) == len(values) else None


def _discontinued_proofs(
    column: Column, rolls: list[Decimal], face: bool
) -> list[Proof]:
    """A figure of continuing operations plus the discontinued operations' figure, exactly. Continuing only: the figure
    is made of the column's sections (alone, or plus an FX figure). Any other figure may hold the discontinued already."""
    disc = _discontinued(column)
    if disc is None:
        return []
    fx = [v for t, (v, _, _) in sorted(column.items()) if t.startswith(FX_PREFIX) and v]
    if len(fx) > 1:
        fx.append(sum(fx, Decimal(0)))
    sections = {_section_sum(column), _continuing_sum(column)} - {None}
    found = []
    for tag in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS:
        if tag not in column or (line := column[tag][0]) is None:
            continue
        amounts: list[Decimal | None] = []
        if line in sections:
            amounts = [None, *fx]
        elif any(line - amount in sections for amount in fx):
            amounts = [None]  # the FX figure is inside the line already
        for amount in amounts:
            value = line + (amount or 0) + disc[0]
            if value in rolls:
                found.append(
                    Proof(value, line, amount, True, Decimal(0), face, disc[0])
                )
    return found


def _within_a_unit(value: Decimal, roll: Decimal, figures: list[Decimal]) -> bool:
    """Within one printed unit of the roll without being it."""
    return value != roll and cell_rules.ties(value, roll, _scale([*figures, roll]))


def _continuing_proofs(column: Column, rolls: list[Decimal], face: bool) -> list[Proof]:
    """The continuing-operations change the statement prints after setting aside held-for-sale cash: it is a printed
    figure, taken only when it ties exactly and, with the discontinued change line, makes the column's other total."""
    disc = [column[t][0] for t in DISCONTINUED_CHANGE_TAGS if t in column]
    totals = [
        column[t][0] for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS if t in column
    ]
    found = []
    for tag in CONTINUING_CHANGE_TAGS:
        if tag not in column or (line := column[tag][0]) is None or line not in rolls:
            continue
        if any(
            d is not None and total in (line + d, line - d)
            for d in disc
            for total in totals
            if d
        ):
            found.append(Proof(line, line, None, False, Decimal(0), face))
    return found


def _difference_on_the_roll(
    hit: Printed, balances: dict, filed: dict, start: date, end: date
) -> Printed:
    """A period taken as one year-to-date figure less another is a sum we add up: where the period's own ending and
    beginning cash are stated (each by the latest filing stating it), it serves only when it is exactly their
    difference."""

    def stated(day: date) -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for f in sorted((f for f, d in balances if d == day), key=filed.__getitem__):
            found.update({t: v for t, (v, _) in balances[(f, day)].items()})
        return found

    opening: dict[str, Decimal] = {}
    for back in (1, 0, 2, 3):
        for tag, v in stated(start - timedelta(days=back)).items():
            opening.setdefault(tag, v)
    closing = stated(end)
    rolls = [
        closing[t] - opening[t]
        for t in closing
        if t in opening and t in CASH_BALANCE_TAGS
    ]
    value = hit.value
    if value is None or not rolls or value in rolls:
        return hit
    near = any(_within_a_unit(value, r, [value]) for r in rolls)
    return Printed(None, TIE_MISS_CODE if near else UNTIED_CODE, None, None)


def net_change_from_facts(
    facts: list[tuple], start: date, end: date, summed: Decimal
) -> tuple[Decimal | None, str | None]:
    """net_change_gated without the gate flag."""
    value, badge, _ = net_change_gated(facts, start, end, summed)
    return value, badge


def net_change_gated(
    facts: list[tuple],
    start: date,
    end: date,
    summed: Decimal,
    cited: frozenset[Decimal] = frozenset(),
    margins: list[Decimal] | None = None,
) -> tuple[Decimal | None, str | None, bool]:
    """(value, badge, gated: the cash roll decided). cited: the figures a resolver face line states for start..end.
    margins: receives the distance from the cash roll of a figure served within rounding. (value, badge) for start..end from the filings' facts. value None: a printed line exists that cannot be used,
    and the second element is the hold code. facts: (tag, start, end, value, filing, is_authoritative, on_face,
    is_annual_filing, filed); on_face None: the filing's cash-flow statement is not loaded. A period that is not printed
    is the difference of two printed year-to-date figures. facts may be CashFacts, with fx_below."""
    source_facts = facts
    annual_filings = {row[4] for row in facts if row[7]}
    fx_below: dict[int, set[str]] = {}
    for f, tag in getattr(facts, "fx_below", ()):
        fx_below.setdefault(f, set()).add(tag)
    filed: dict[int, tuple] = {row[4]: (row[8], row[4]) for row in facts}
    stated: dict[tuple[str, date], dict[int, dict[Decimal, bool]]] = {}
    for tag, _, e, v, f, _, face, *_ in facts:
        if tag in BALANCE_TAGS and v is not None:
            held = stated.setdefault((tag, e), {}).setdefault(f, {})
            held[v] = held.get(v, False) or face is True
    balances: dict[tuple[int, date], dict[str, tuple[Decimal, bool]]] = {}
    unclear_balance: set[tuple[int, date]] = set()
    for (tag, e), by_filing in stated.items():
        latest = set(by_filing[max(by_filing, key=filed.__getitem__)])
        for f, held in by_filing.items():
            chosen, figure = _one_figure(set(held), frozenset(), latest)
            if chosen and figure is not None:
                balances.setdefault((f, e), {})[tag] = (figure, held[figure])
            else:
                unclear_balance.add((f, e))
    facts = [r for r in facts if r[6] is not False and r[0] not in BALANCE_TAGS]
    annual = {row[:4] for row in facts if row[7]}
    printed_figures: dict[tuple, dict[int, dict]] = {}
    for tag, s, e, v, f, ok, face, is_annual, _ in facts:
        if (e - s).days >= FULL_YEAR_DAYS and not is_annual:
            if (tag, s, e, v) not in annual:
                continue
        figures = printed_figures.setdefault((tag, s, e), {}).setdefault(f, {})
        figures[v] = (ok or (v in figures and figures[v][0]), face)
    columns: dict[tuple[date, date], dict[int, Column]] = {}
    unclear: dict[tuple[date, date, int], set[str]] = {}
    for (tag, s, e), by_column in printed_figures.items():
        latest_figures = set(by_column[max(by_column, key=filed.__getitem__)])
        for f, figures in by_column.items():
            column = columns.setdefault((s, e), {}).setdefault(f, {})
            face_lines = cited if (s, e) == (start, end) else frozenset()
            if tag not in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS:
                face_lines = frozenset()
            chosen, figure = _one_figure(set(figures), face_lines, latest_figures)
            if chosen:
                authoritative, on_face = figures[figure]
                column[tag] = (figure, authoritative, on_face)
            else:
                unclear.setdefault((s, e, f), set()).add(tag)

    def balances_of(
        s: date, e: date, f: int
    ) -> tuple[dict[str, tuple[Decimal, bool]], dict[str, tuple[Decimal, bool]]]:
        """(ending, beginning) balances filing f states for s..e, per element."""
        opening: dict[str, tuple[Decimal, bool]] = {}
        for back in (1, 0, 2, 3):  # the day before the period starts (52-week filers)
            for tag, v in balances.get((f, s - timedelta(days=back)), {}).items():
                opening.setdefault(tag, v)
        return balances.get((f, e), {}), opening

    def rolls(s: date, e: date, f: int) -> tuple[list[Decimal], list[Decimal]]:
        """Ending less beginning cash of filing f, per balance element: (from the balances its cash-flow statement
        presents, from every balance it states). A reading is tried against the first, then the second."""
        closing, opening = balances_of(s, e, f)
        found = [
            (closing[t][0] - opening[t][0], closing[t][1] and opening[t][1])
            for t in closing
            if t in opening and t in CASH_BALANCE_TAGS
        ]
        return [roll for roll, on_face in found if on_face], [roll for roll, _ in found]

    def face_fx(f: int, e: date) -> dict[Decimal, str]:
        """The FX figures filing f's cash-flow statement prints for the period ending e."""
        found: dict[Decimal, str] = {}
        for (g, day), figures in getattr(source_facts, "face_fx", {}).items():
            if g == f and abs((day - e).days) <= 15:
                found.update(figures)
        return found

    def near_miss(column: Column, s: date, e: date, f: int) -> bool:
        """A sum of the column's line and an FX figure comes within rounding of the roll without tying it."""
        lines = [
            v
            for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
            if t in column and (v := column[t][0]) is not None
        ]
        added = [v for t, (v, _, _) in column.items() if t.startswith(FX_PREFIX) and v]
        figures = [v for v, _, _ in column.values() if v is not None]
        return any(
            _within_a_unit(line + amount, r, figures)
            for line in lines
            for amount in added
            for r in rolls(s, e, f)[1]
        )

    def unsure_balance(s: date, e: date, f: int) -> bool:
        """A beginning or ending balance element of filing f holds figures none of which can be chosen."""
        days = (e, *(s - timedelta(days=back) for back in (1, 0, 2, 3)))
        return any((f, day) in unclear_balance for day in days)

    def readings(column: Column, s: date, e: date, f: int) -> list[Proof]:
        face, every = rolls(s, e, f)
        stated = [
            v
            for day in (e, *(s - timedelta(days=back) for back in (1, 0, 2, 3)))
            for v, _ in balances.get((f, day), {}).values()
        ]
        below = frozenset(fx_below.get(f, ()))
        plain = _proofs(column, face, True, stated, below) + _proofs(
            column, every, False, stated, below
        )
        if plain:
            return plain
        printed_continuing = _continuing_proofs(column, face, True) or (
            _continuing_proofs(column, every, False)
        )
        if printed_continuing:
            return printed_continuing
        parts = _composite_rolls(*balances_of(s, e, f))
        return (
            _proofs(column, parts, False, stated, below, exact_only=True)
            or _discontinued_proofs(column, face, True)
            or _discontinued_proofs(column, every, False)
            or _discontinued_proofs(column, parts, False)
        )

    def ties_through_a_line(value: Decimal, s: date, e: date, f: int) -> str | None:
        """value is ending less beginning cash of filing f once the held-for-sale cash it prints at either end, or the
        discontinued operations' figure, is taken in."""
        closing, opening = balances_of(s, e, f)
        held = [
            next((balance[t][0] for t in HELD_FOR_SALE_PARTS if t in balance), 0)
            for balance in (closing, opening)
        ]
        disc = _discontinued(columns[(s, e)][f])
        tags = [
            (HELD_FOR_SALE_PARTS, held[0] - held[1] if any(held) else None),
            (DISCONTINUED_TAGS, disc[0] if disc else None),
        ]
        for names, bridge in tags:
            if bridge is None or value - bridge not in rolls(s, e, f)[1]:
                continue
            shown = [
                f'"{caption}" {cite}'
                for t in names
                for caption, cite in getattr(source_facts, "captions", {}).get(
                    (f, t), ()
                )
            ]
            if shown:  # a badge that cannot name the line is no proof
                return "; ".join(shown)
        return None

    def misprinted(g: int, day: date, right: Decimal) -> bool:
        """The balance filing g states for day is a misprint of right: a column of g that opens on day does not add up
        with its own figure, and adds up exactly with right (JFIL FY2016)."""
        for (s2, e2), by_filing in columns.items():
            column = by_filing.get(g)
            if column is None or not 0 < (s2 - day).days <= 3:
                continue
            line = next(
                (
                    column[t][0]
                    for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
                    if t in column
                ),
                None,
            )
            change = _section_sum(column) if line is None else line
            opening, closing = balances.get((g, day), {}), balances.get((g, e2), {})
            if change is None:
                continue
            for t in CASH_BALANCE_TAGS:
                if t in opening and t in closing:
                    if not cell_rules.ties(change, closing[t][0] - opening[t][0]):
                        if change == closing[t][0] - right:
                            return True
        return False

    def superseded(g: int, end: Decimal, later: list) -> bool:
        """A later annual filing than g states the earlier ending again: g's figure is not the latest print (REI: a
        10-Q's stray balance between 10-Ks that agree)."""
        return any(
            filed[h] > filed[g] and h in annual_filings and end in stated
            for h, stated in later
        )

    def stands(value: Decimal, s: date, e: date, f: int) -> bool:
        """The ending cash an earlier filing f ties to is its own balance-sheet cash (or a total that holds it and
        restricted cash), and every later filing states it for that date, unless that filing's figure is shown to be a
        misprint by its own column opening on the date."""
        closing, opening = balances_of(s, e, f)
        carrying = closing.get("CashAndCashEquivalentsAtCarryingValue")
        ends = [
            (t, closing[t][0])
            for t in closing
            if t in CASH_BALANCE_TAGS
            and t in opening
            and value == closing[t][0] - opening[t][0]
        ]
        later = [
            (
                g,
                {v for t, (v, _) in balances[(g, e)].items() if t in CASH_BALANCE_TAGS},
            )
            for g, day in balances
            if day == e and filed[g] > filed[f]
        ]
        return any(
            (
                carrying is None
                or end == carrying[0]
                or ("RestrictedCash" in tag and end > carrying[0])
            )
            and all(
                end in stated or misprinted(g, e, end) or superseded(g, end, later)
                for g, stated in later
                if stated
            )
            for tag, end in ends
        )

    def proven(s: date, e: date, order: list[int]) -> Printed | None:
        """The gate. order: the filings that print s..e, latest first. None: the latest column has no cash roll, or it
        states the period only in another currency (the rules without the gate decide)."""
        cols = columns[(s, e)]
        latest = cols[order[0]]
        roll = rolls(s, e, order[0])[1] or _composite_rolls(
            *balances_of(s, e, order[0])
        )
        lined = [t for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS if t in latest]
        if all(latest[t][0] is None for t in lined):
            return None
        unsure = unsure_balance(s, e, order[0])
        if not roll:
            return Printed(None, AMBIGUOUS_CODE, None, None) if unsure else None
        best = _best(readings(latest, s, e, order[0]))
        opening = s - timedelta(days=1)
        scale = _scale(
            [v for v, _, _ in latest.values() if v is not None]
            + [
                v
                for day in (opening, e)
                for v, _ in balances.get((order[0], day), {}).values()
            ]
        )
        badge = None
        source = order[0]  # the filing whose column the figure is read from
        if best is None:
            # the latest column's balances tie nothing: an earlier filing that ties the same figure
            f, older = next(
                (
                    (f, p)
                    for f in order[1:]
                    if (p := _best(readings(cols[f], s, e, f))) and not p.miss
                ),
                (order[0], None),
            )
            printed_now = [
                value
                for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
                if t in latest and (line := latest[t][0]) is not None
                for value in [line]
                + [
                    line + v
                    for x, (v, _, _) in latest.items()
                    if x.startswith(FX_PREFIX) and v is not None
                ]
            ]
            code = AMBIGUOUS_CODE if unsure else UNTIED_CODE
            if not unsure and near_miss(latest, s, e, order[0]):
                code = TIE_MISS_CODE
            if older is None or not any(
                cell_rules.ties(older.value, v, scale) for v in printed_now
            ):
                return Printed(None, code, None, None)
            if through := ties_through_a_line(older.value, s, e, order[0]):
                badge = f"{BRIDGE_BADGE}: {through}"
            elif stands(older.value, s, e, f):
                badge = EARLIER_BADGE
            else:
                return Printed(None, code, None, None)
            best, source = older, f
        else:
            for f in order[1:]:
                older = _best(readings(cols[f], s, e, f))
                if older is None or older.value == best.value:
                    continue
                if (
                    older.fx is not None or older.discontinued is not None
                ) and older.miss:
                    break  # a sum we add up serves only on an exact tie
                finer = _rounding(older.value) < _rounding(best.value)
                if not finer or abs(older.value - best.value) * 2 > scale:
                    break  # restated since, or the same figure no finer
                best, source = older, f
        backed = [
            (t, v)
            for column in cols.values()
            for t, (v, ok, _) in column.items()
            if ok and v is not None
        ]
        lines = {
            v
            for t, v in backed
            if t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS + CONTINUING_CHANGE_TAGS
        }
        fx = {v for t, v in backed if t.startswith(FX_PREFIX)}
        if len(fx) > 1:  # continuing plus discontinued
            fx |= {
                sum(
                    (v for t, (v, ok, _) in c.items() if t.startswith(FX_PREFIX) and v),
                    Decimal(0),
                )
                for c in cols.values()
            }
        # a figure that ties needs no authoritative line of its own when the authoritative sections add to it (BRT
        # FY2022) or a cited face line states it
        held_elsewhere = (s, e) == (start, end) and best.value in cited | {summed}
        if best.value not in lines and not held_elsewhere:
            if best.line not in lines:
                return Printed(None, NOT_AUTHORITATIVE_CODE, None, None)
            if best.discontinued is None:
                cite = face_fx(source, e).get(best.fx or Decimal(0))
                if best.fx is not None and best.fx not in fx and cite:
                    badge = badge or FSN_FX_BADGE + cite
                elif best.fx is None or best.fx not in fx:
                    return Printed(None, FX_NOT_AUTHORITATIVE_CODE, None, None)
            elif best.fx is not None and best.fx not in fx:
                return Printed(None, FX_NOT_AUTHORITATIVE_CODE, None, None)
            elif best.discontinued not in {
                d[0] for c in cols.values() if (d := _discontinued(c)) and d[1]
            }:
                return Printed(None, NOT_AUTHORITATIVE_CODE, None, None)
        if best.miss and margins is not None and (s, e) == (start, end):
            margins.append(best.miss)
        plain = best.fx is None and best.discontinued is None
        return Printed(best.value, badge, "printed" if plain else None, None)

    def printed(s: date, e: date) -> Printed | None:
        """The latest print of s..e; None: no filing prints a line."""
        lines = INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
        lined = sorted(
            (
                f
                for f, column in columns.get((s, e), {}).items()
                if any(t in column or t in unclear.get((s, e, f), ()) for t in lines)
            ),
            key=filed.__getitem__,
            reverse=True,
        )
        if not lined:
            return None
        doubt = unclear.get((s, e, lined[0]), set())
        if doubt & set(lines):
            return Printed(None, AMBIGUOUS_CODE, None, None)
        hit = readable(s, e)
        # an FX element that cannot be chosen: only a printed figure that ties does without it
        if any(t.startswith(FX_PREFIX) for t in doubt):
            if hit is None or hit.value is None or hit.line != "printed":
                return Printed(None, AMBIGUOUS_CODE, None, None)
        return hit

    def readable(s: date, e: date) -> Printed | None:
        prints: list[tuple[Decimal | None, ColumnPrint, list[Decimal]]] = []
        filings: list[int] = []
        authoritative_fx = {
            v
            for column in columns.get((s, e), {}).values()
            for t, (v, ok, _) in column.items()
            if ok and v is not None and t.startswith(FX_PREFIX)
        }
        for f, column in sorted(
            columns.get((s, e), {}).items(), key=lambda kv: filed[kv[0]], reverse=True
        ):
            face, every = rolls(s, e, f)
            hit = _column_print(
                column,
                authoritative_fx,
                face or every,
                summed if (s, e) == (start, end) else None,
            )
            if hit is not None:
                filings.append(f)
                values = [v for v, _, _ in column.values() if v is not None]
                prints.append((hit.value, hit, values))
        if not prints:
            return None
        gate = proven(s, e, filings)
        if gate is not None:
            gates.add((s, e))
            return gate
        if prints[0][0] is None:
            column = columns[(s, e)][filings[0]]
            if column[prints[0][1].line][0] is None:
                code = CURRENCY_CODE
            elif prints[0][1].fx is None:
                code = FX_UNVERIFIED_CODE
            else:
                code = UNTIED_CODE
            return Printed(None, code, None, None)
        best = cell_rules.latest_finest_print([p for p in prints if p[0] is not None])
        assert best is not None
        value, chosen, _ = best
        if not any(p[0] == value and p[1].backed for p in prints):
            # the line has an authoritative copy and the FX figure added to it has none
            if (
                chosen.line == _CASH
                and chosen.fx is not None
                and not chosen.fx[1]
                and any(
                    c.get(_CASH, (None, False))[1] for c in columns[(s, e)].values()
                )
            ):
                return Printed(None, FX_NOT_AUTHORITATIVE_CODE, None, None)
            if chosen.line not in EXCLUDING_FX_TAGS or chosen.fx is None:
                return Printed(None, NOT_AUTHORITATIVE_CODE, None, None)
            if any(t in c for t in INCLUDING_FX_TAGS for c in columns[(s, e)].values()):
                return Printed(None, FX_NOT_AUTHORITATIVE_CODE, None, None)
            return None  # an FX line is printed and cannot be added, and no line includes it: the badged sum
        return Printed(value, None, chosen.line, chosen.fx)

    def fx_basis(value: Decimal, s: date, e: date) -> str | None:
        """Whether the figure taken for s..e includes the FX effect: it ties a column's cash roll or is its sections
        plus its FX figure (includes), or is its sections or its before-FX line beside a nonzero FX figure (excludes).
        None: no column shows which, or no FX figure separates the two."""
        excludes = False
        for f, column in columns.get((s, e), {}).items():
            fx = [v for t, (v, _, _) in column.items() if t.startswith(FX_PREFIX) and v]
            if not fx:
                continue
            total = _section_sum(column)
            added = {*fx, sum(fx, Decimal(0))}
            if value in rolls(s, e, f)[1] or (
                total is not None and value - total in added
            ):
                return "includes"
            excludes = excludes or value == total
            excludes = excludes or any(
                column[t][0] == value for t in EXCLUDING_FX_TAGS if t in column
            )
        return "excludes" if excludes else None

    gates: set[tuple[date, date]] = set()
    hit = printed(start, end)
    gated = (start, end) in gates
    if hit is None:
        for s in sorted({s for s, e in columns if e == end and s < start}):
            prior = (s, start - timedelta(days=1))
            if prior in columns:
                year, nine = printed(s, end), printed(*prior)
                if year is None or nine is None:
                    continue
                if year.value is None or nine.value is None:
                    hit = Printed(None, year.code or nine.code, None, None)
                else:
                    hit = Printed(
                        year.value - nine.value, year.code or nine.code, None, None
                    )
                gated = (s, end) in gates and prior in gates
                if (
                    year.value is not None
                    and nine.value is not None
                    and (end - s).days >= 350  # the year less nine months: a Q4
                    and {fx_basis(year.value, s, end), fx_basis(nine.value, *prior)}
                    == {"includes", "excludes"}
                ):
                    hit = Printed(None, Q4_BASIS_CODE, None, None)
                if gated and hit.value is not None:
                    hit = _difference_on_the_roll(hit, balances, filed, start, end)
                break
    if hit is not None:
        if hit.value is None:
            return None, hit.code, gated
        return hit.value, hit.code, gated  # the code of a served figure is its badge
    shown = any(
        row[3] and row[0].startswith(FX_PREFIX) and row[2] == end for row in facts
    )
    badge = EXCLUDES_FX_BADGE if shown else None
    # no filing prints a line: the sum passes the same gate, against the latest filing that states the period's column
    # and both balances (a later 10-Q's opening and closing balance is no column of the year)
    column_fx = {
        v
        for column in columns.get((start, end), {}).values()
        for t, (v, ok, _) in column.items()
        if ok and v is not None and t.startswith(FX_PREFIX)
    }
    ordered = sorted(
        columns.get((start, end), {}).items(),
        key=lambda kv: filed[kv[0]],
        reverse=True,
    )
    printing_fx = next(
        (f for f, column in ordered if any(t.startswith(FX_PREFIX) for t in column)),
        None,
    )
    for index, (f, column) in enumerate(ordered):
        roll = rolls(start, end, f)[1]
        unsure = unsure_balance(start, end, f) or any(
            t.startswith(FX_PREFIX) for t in unclear.get((start, end, f), ())
        )
        if not roll:
            if unsure_balance(start, end, f):
                return None, AMBIGUOUS_CODE, True
            continue
        if summed in roll:
            return summed, badge, True
        for t, (v, _, _) in column.items():
            if t.startswith(FX_PREFIX) and v and v in column_fx:
                if summed + v in roll:
                    return summed + v, None, True
        # the latest print of the FX line, read from the statement where core.fact marks no copy authoritative (CCI)
        if f == printing_fx:
            for v, cite in face_fx(f, end).items():
                if v and summed + v in roll:
                    return summed + v, FSN_FX_BADGE + cite, True
        # sections of continuing operations only: the discontinued figure completes them (CCI FY2015)
        disc = _discontinued(column)
        if disc and disc[0] in {
            d[0]
            for c in columns[(start, end)].values()
            if (d := _discontinued(c)) and d[1]
        }:
            added = [
                v
                for t, (v, _, _) in column.items()
                if t.startswith(FX_PREFIX) and v and v in column_fx
            ]
            for v in [Decimal(0), *added]:
                if summed + disc[0] + v in roll:
                    return summed + disc[0] + v, None, True
        fx_now = [v for t, (v, _, _) in column.items() if t.startswith(FX_PREFIX)]
        # an earlier filing's column that ties exactly, where the latest one prints the same sections and only its
        # balances miss (JFIL FY2016)
        if not unsure and _section_sum(column) == summed:
            for g, older in ordered[index + 1 :]:
                amounts = [
                    v
                    for t, (v, _, _) in older.items()
                    if t.startswith(FX_PREFIX) and v and v in column_fx
                ]
                if not any(fx_now) and not amounts:
                    amounts = [Decimal(0)]
                for v in amounts:
                    value = summed + v
                    if value in rolls(start, end, g)[1] and stands(
                        value, start, end, g
                    ):
                        return value, EARLIER_BADGE, True
        if unsure:
            return None, AMBIGUOUS_CODE, True
        stated_figures = [v for v, _, _ in column.values() if v is not None]
        near = any(
            _within_a_unit(summed + v, r, stated_figures)
            for v in [Decimal(0), *(v for v in fx_now if v)]
            for r in roll
        )
        return None, TIE_MISS_CODE if near else UNTIED_CODE, True
    return summed, badge, False


# ---- X274: every served net_change_in_cash cell ties the cash it states (doc 02, founder rule) ----
def _month_end(day: date) -> date:
    """FSN states a date as the nearest month end."""
    first = day.replace(day=1)
    if day.day <= 15:
        return first - timedelta(days=1)
    return (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def statement_cash(
    facts: list[tuple],
    lines: dict[int, dict[str, dict[date, set[Decimal]]]],
    dimensioned: dict[int, dict[str, dict[date, set[Decimal]]]] | None = None,
) -> list[tuple]:
    """The statement's own opening and closing cash, read by where it stands, not by its element: instant figures the
    filing's cash-flow statement presents whose change is a figure its column states (bank cash and fed funds, a company
    element, an opening row under another element than the closing one, a discontinued part under the total's element).
    A side printed blank or as a dash is zero where no filing states cash for that date. lines: per filing, per element,
    values by FSN month end. dimensioned: the same for cash lines stated under a dimension (a predecessor's closing cash
    beside the successor's, INV 2024), used only where the plain ones tie nothing. Rows are added only for a company with
    a column no known element ties."""
    columns: dict[int, dict[tuple[date, date], dict[str, set[Decimal]]]] = {}
    known: dict[tuple[int, date], dict[str, Decimal]] = {}
    stated: set[date] = set()
    filed = {r[4]: r[7:9] for r in facts}
    for tag, s, e, v, f, _, face, *_ in facts:
        if v is None:
            continue
        if tag in BALANCE_TAGS:
            known.setdefault((f, e), {})[tag] = v
            if v and tag in CASH_BALANCE_TAGS:
                stated.add(e)
        elif face is not False:
            columns.setdefault(f, {}).setdefault((s, e), {}).setdefault(tag, set()).add(
                v
            )

    def days(s: date) -> list[date]:
        return [s - timedelta(days=b) for b in (1, 0, 2, 3)]

    def figures_at(f: int, day: date) -> list[tuple[str, Decimal]]:
        found = [
            (tag, v)
            for tag, by_month in sorted(lines.get(f, {}).items())
            for v in sorted(by_month.get(_month_end(day), ()))
        ]
        values = sorted({v for _, v in found})
        if 2 <= len(values) <= 4:  # the total printed as its parts (CWCO)
            found += [("+", x + y) for x, y in combinations(values, 2)]
        found += [
            (f"dim:{tag}", v)
            for tag, by_month in sorted((dimensioned or {}).get(f, {}).items())
            for v in sorted(by_month.get(_month_end(day), ()))
            if v not in values
        ]
        return found

    rows: list[tuple] = []
    needed = False
    for f, spans in columns.items():
        taken: dict[date, Decimal] = {}
        for (s, e), column in sorted(spans.items()):
            closings = figures_at(f, e)
            openings = figures_at(f, s - timedelta(days=1))
            if not closings and not openings:
                continue
            if not openings:
                if any(d in stated for d in days(s)):
                    continue
                openings = [("", Decimal(0))]
            if not closings:
                if any(e - timedelta(days=b) in stated for b in range(4)):
                    continue
                closings = [("", Decimal(0))]
            stated_figures = _statement_figures(column)
            ties = [
                (
                    (
                        "dim:" in ct + ot,
                        "+" in (ct, ot),
                        ct.removeprefix("dim:") != ot.removeprefix("dim:"),
                    ),
                    c,
                    o,
                )
                for ct, c in closings
                for ot, o in openings
                if (c or o) and c - o in stated_figures
            ]
            if not ties:
                continue
            _, close, opening = min(ties, key=lambda t: t[0])
            sides = ((e, close), (s - timedelta(days=1), opening))
            if any(taken.get(day, value) != value for day, value in sides):
                continue
            taken.update(sides)
            at_start: dict[str, Decimal] = {}
            for d in days(s):
                for t, v in known.get((f, d), {}).items():
                    at_start.setdefault(t, v)
            needed = needed or not any(
                close - opening == known.get((f, e), {})[t] - at_start[t]
                for t in CASH_BALANCE_TAGS
                if t in at_start and t in known.get((f, e), {})
            )
        rows += [
            (STATEMENT_CASH, day, day, value, f, True, True, *filed[f])
            for day, value in sorted(taken.items())
        ]
    return rows if needed else []


def dimensioned_face(facts: list[tuple], rows: list[tuple]) -> list[tuple]:
    """A statement whose cash lines carry a value only under a dimension (ARES 2016: the parent's statement beside the
    consolidated funds): its net change, FX and cash lines at the one dimension where every column's opening and closing
    cash differ by that column's printed net change. rows: (filing, dimension, element, ddate, qtrs, value)."""
    spans: dict[int, set[tuple[date, date]]] = {}
    printed: dict[tuple[int, date, date], Decimal] = {}
    filed = {r[4]: r[7:9] for r in facts}
    nets = INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS + CONTINUING_CHANGE_TAGS
    nets += (UNNAMED_TOTAL_TAG,)
    for tag, s, e, v, f, *_ in facts:
        if v is not None and s < e and tag not in BALANCE_TAGS:
            spans.setdefault(f, set()).add((s, e))
            if tag in nets:
                printed[(f, s, e)] = v
    by_dim: dict[tuple[int, int], dict[tuple[str, date, int], Decimal]] = {}
    plain: dict[tuple[int, date, int], Decimal] = {}
    for f, dim, tag, day, quarters, value in rows:
        if dim:
            by_dim.setdefault((f, dim), {})[(tag, day, quarters)] = value
        else:  # a total outside any dimension, under an element core.fact is not read for
            plain[(f, day, quarters)] = value
    ties: dict[int, list[list[tuple]]] = {}
    for (f, _), stated in by_dim.items():
        out: list[tuple] = []
        bad = False
        for s, e in sorted(spans.get(f, ())):
            quarters = round((e - s).days / 91.3)
            column = {
                t: v
                for (t, day, q), v in stated.items()
                if day == _month_end(e) and q == quarters
            }
            total = [column[t] for t in nets if t in column]
            if not total and (f, s, e) in printed:
                total = [printed[(f, s, e)]]
            if not total and (f, _month_end(e), quarters) in plain:
                total = [plain[(f, _month_end(e), quarters)]]
                column[_CASH] = total[0]
            start = _month_end(s - timedelta(days=1))
            pairs = [
                (c, stated[(t, start, 0)])
                for (t, day, q), c in stated.items()
                if q == 0 and day == _month_end(e) and (t, start, 0) in stated
            ]
            if not total or not pairs:
                continue
            found = [(c, o) for c, o in pairs if c - o == total[0]]
            if not found:
                bad = True
                continue
            close, opening = found[0]
            out += [
                (STATEMENT_CASH, day, day, value, f, True, True, *filed[f])
                for day, value in ((e, close), (s - timedelta(days=1), opening))
            ]
            out += [
                (
                    _CASH if t == UNNAMED_TOTAL_TAG else t,
                    s,
                    e,
                    v,
                    f,
                    True,
                    True,
                    *filed[f],
                )
                for t, v in sorted(column.items())
                if t in NET_CHANGE_TAGS + CONTINUING_CHANGE_TAGS + (UNNAMED_TOTAL_TAG,)
                or t.startswith(FX_PREFIX)
            ]
        if out and not bad:
            ties.setdefault(f, []).append(out)
    added: list[tuple] = []
    for found_in in ties.values():
        # two dimensions that disagree on a balance show which is the statement in neither
        on_date: dict[tuple, set[Decimal]] = {}
        for out in found_in:
            for r in out:
                on_date.setdefault((r[0], r[1], r[2]), set()).add(r[3])
        if all(len(v) == 1 for v in on_date.values()):
            added += dict.fromkeys(r for out in found_in for r in out)
    return added


def _statement_figures(column: dict[str, set[Decimal]]) -> set[Decimal]:
    """The changes in cash a column states; a total it prints may round one unit."""
    exact = _Cash([])._flows(column)
    printed = [
        v for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS for v in column.get(t, ())
    ]
    figures = [v for vs in column.values() for v in vs]
    unit = _scale(figures)
    return exact | {v + d for v in printed if unit > 1 for d in (unit, -unit)}


def _without_cash_tagged_as_fx(facts: list[tuple]) -> list[tuple]:
    """An "FX" fact that equals the cash balance at its period's end or opening is that balance under the wrong element
    (TKLS, ZIVO 10-Qs of 2024), not an FX effect."""
    on_day: dict[date, set[Decimal]] = {}
    for tag, _, e, v, *_ in facts:
        if tag in CASH_BALANCE_TAGS and v:
            on_day.setdefault(e, set()).add(v)

    def balance(v: Decimal, days: tuple[date, ...]) -> bool:
        # a figure with cents beside a balance in whole units is that balance (NIHK 849.97 and 850)
        near = Decimal("0.5") if v and v != v.to_integral_value() else Decimal(0)
        return bool(v) and any(
            abs(v - c) <= near for d in days for c in on_day.get(d, ())
        )

    sections: dict[tuple, dict[str, Decimal]] = {}
    for tag, start, end, v, f, *_ in facts:
        if tag in SECTION_TAGS and v is not None:
            sections.setdefault((f, start, end), {})[tag] = v
    # a section a statement does not print is zero here (NIHK prints no investing section)
    totals = {
        key: sum(column.values(), Decimal(0))
        for key, column in sections.items()
        if len(column) >= 2
    }
    lines = {
        (f, start, end)
        for tag, start, end, v, f, *_ in facts
        if tag in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS and v is not None
    }
    totals = {key: v for key, v in totals.items() if key not in lines}
    kept = [
        r
        for r in facts
        if not (
            r[0].startswith(FX_PREFIX)
            and r[3]
            and r[3] == totals.get((r[4], r[1], r[2]))
        )
        and not (
            r[0].startswith(FX_PREFIX)
            and balance(r[3], (r[2], *(r[1] - timedelta(days=b) for b in (1, 0, 2, 3))))
        )
    ]
    if not isinstance(facts, CashFacts):
        return kept
    out = CashFacts(kept)
    out.fx_below, out.captions = facts.fx_below, facts.captions
    out.accessions = facts.accessions
    out.face_fx = {
        key: {v: cite for v, cite in found.items() if not balance(v, (key[1],))}
        for key, found in facts.face_fx.items()
    }
    return out


class _Part(NamedTuple):
    """A column whose own flows add exactly to the change in its own cash balances."""

    filed: tuple
    element: str
    value: Decimal
    opening: Decimal
    closing: Decimal
    filing: int
    restricted: bool  # the filing states restricted cash beside it at either end


_TOTAL = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
_PLAIN = "CashAndCashEquivalentsAtCarryingValue"


def _total_name(element: str) -> str:
    """One name for the elements that state the same total."""
    if element.startswith(_TOTAL):
        return _TOTAL
    return _PLAIN if element.startswith(_PLAIN) else element


def _same_total(a: _Part, b: _Part) -> bool:
    """Both parts measure one total of cash: the same element or a second name of it, or the restricted-cash total
    against plain cash where the plain-cash filing states no restricted cash."""
    x, y = _total_name(a.element), _total_name(b.element)
    if x == y:
        return True
    return {x, y} == {_TOTAL, _PLAIN} and not (a if x == _PLAIN else b).restricted


class _Cash:
    """What the facts state about cash and the flows, for the X274 test of a served figure."""

    def __init__(self, facts: list[tuple]) -> None:
        self.filed: dict[int, tuple] = {r[4]: (r[8], r[4]) for r in facts}
        self.balances: dict[tuple[int, date], dict[str, tuple[Decimal, bool]]] = {}
        self.on_day: dict[tuple[str, date], set[Decimal]] = {}
        self.columns: dict[tuple[date, date], dict[int, dict[str, set[Decimal]]]] = {}
        # FX copies core.fact does not hold as authoritative: never part of a figure we build
        self.unmarked: set[tuple] = set()
        marked: set[tuple] = set()
        for tag, s, e, v, f, ok, face, *_ in facts:
            if v is None:
                continue
            if tag.startswith(FX_PREFIX):
                (marked if ok else self.unmarked).add((s, e, v))
            if tag in BALANCE_TAGS:
                self.balances.setdefault((f, e), {})[tag] = (v, face is not False)
                self.on_day.setdefault((tag, e), set()).add(v)
            elif face is not False:
                column = self.columns.setdefault((s, e), {}).setdefault(f, {})
                column.setdefault(tag, set()).add(v)
        self.unmarked -= marked
        self.captions: dict = getattr(facts, "captions", {})
        self.accessions: dict = getattr(facts, "accessions", {})
        self._blank_sides()

    def _blank_sides(self) -> None:
        """A balance printed blank or as a dash is zero where the column's own flows prove it: they state exactly the
        ending cash, or minus the beginning cash; or no change at all where no filing states cash at either end."""
        zeros: list[tuple[int, date, str, bool]] = []
        for (s, e), filings in self.columns.items():
            for f, column in filings.items():
                closing, opening = (
                    {t: v for t, v in side.items() if t in CASH_BALANCE_TAGS}
                    for side in self._sides(s, e, f)
                )
                flows = self._flows(column)
                before = s - timedelta(days=1)
                if not opening:
                    zeros += [
                        (f, before, t, on_face)
                        for t, (v, on_face) in closing.items()
                        if v in flows
                    ]
                if not closing:
                    zeros += [
                        (f, e, t, on_face)
                        for t, (v, on_face) in opening.items()
                        if -v in flows
                    ]
                if (
                    not opening
                    and not closing
                    and 0 in flows
                    and not any(
                        any(self.on_day.get((t, d), ()))
                        for t in CASH_BALANCE_TAGS
                        for d in (e, *self._days(s))
                    )
                ):
                    zeros += [(f, d, STATEMENT_CASH, True) for d in (before, e)]
        for f, day, tag, on_face in zeros:
            self.balances.setdefault((f, day), {}).setdefault(
                tag, (Decimal(0), on_face)
            )
            self.on_day.setdefault((tag, day), set()).add(Decimal(0))

    def _days(self, s: date) -> list[date]:
        return [s - timedelta(days=b) for b in (1, 0, 2, 3)]

    def _sides(self, s: date, e: date, f: int) -> tuple[dict, dict]:
        opening: dict[str, tuple[Decimal, bool]] = {}
        for day in self._days(s):
            for tag, v in self.balances.get((f, day), {}).items():
                opening.setdefault(tag, v)
        return self.balances.get((f, e), {}), opening

    def _flows(self, column: dict[str, set[Decimal]]) -> set[Decimal]:
        """Every figure the column's flows state for its change in cash: a line, or the sections (with the discontinued
        figure), each with or without an FX figure."""
        first: Column = {t: (next(iter(v)), True, True) for t, v in column.items()}
        fx = [v for t, vs in column.items() if t.startswith(FX_PREFIX) for v in vs if v]
        adds = {Decimal(0), *fx, sum(fx, Decimal(0))}
        bases = {
            v
            for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS + CONTINUING_CHANGE_TAGS
            for v in column.get(t, ())
        }
        total = _section_sum(first)
        if total is not None:
            disc = _discontinued(first)
            bases |= {total} | ({total + disc[0]} if disc else set())
        return {b + a for b in bases for a in adds}

    def parts(self, s: date, e: date) -> list[_Part]:
        found = []
        for f, column in self.columns.get((s, e), {}).items():
            closing, opening = self._sides(s, e, f)
            flows = self._flows(column)
            restricted = any(
                side.get(t, (0, False))[0]
                for side in (closing, opening)
                for names in RESTRICTED_PARTS
                for t in names
            )
            for t in CASH_BALANCE_TAGS:
                if t in closing and t in opening:
                    value = closing[t][0] - opening[t][0]
                    if value in flows:
                        found.append(
                            _Part(
                                self.filed[f],
                                t,
                                value,
                                opening[t][0],
                                closing[t][0],
                                f,
                                restricted,
                            )
                        )
        return sorted(found, key=lambda p: (p.filed, p.element))

    def stated_alone(self, start: date, end: date) -> bool:
        """A filing states flows for exactly this period."""
        read = (
            INCLUDING_FX_TAGS
            + EXCLUDING_FX_TAGS
            + tuple(t for names in cell_rules.SECTION_TOTALS.values() for t in names)
        )
        return any(
            t in c for c in self.columns.get((start, end), {}).values() for t in read
        )

    def own_flows_allow(self, value: Decimal, start: date, end: date) -> bool:
        """Where a filing prints a net change total for the period itself, that column's flows must add to value. A
        total that is itself a later year-to-date figure less an earlier-basis one does not count (TKLS Q4 2023)."""
        totals = INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
        printed = [
            c
            for c in self.columns.get((start, end), {}).values()
            if any(
                not self._mixed_difference(v, start, end)
                for t in totals
                for v in c.get(t, ())
            )
        ]
        if not printed or any(value in self._flows(c) for c in printed):
            return True
        # a printed quarter line that lacks exactly the FX between the two year-to-date columns is the line before FX
        short = {
            value - v
            for c in printed
            for t in totals
            for v in c.get(t, ())
            if v != value
        }
        return bool(short & self._fx_between(start, end))

    def _fx_between(self, start: date, end: date) -> set[Decimal]:
        def fx(s: date, e: date) -> set[Decimal]:
            return {
                v
                for c in self.columns.get((s, e), {}).values()
                for t, vs in c.items()
                if t.startswith(FX_PREFIX)
                for v in vs
                if v
            }

        return {
            a - b
            for s, e in self.columns
            if e == end and s < start
            for a in fx(s, end)
            for b in fx(s, start - timedelta(days=1))
        }

    def _mixed_difference(self, value: Decimal, start: date, end: date) -> bool:
        return any(
            y.value - n.value == value and y.opening != n.opening
            for s, e in self.columns
            if e == end and s < start
            for y in self.parts(s, end)
            for n in self.parts(s, start - timedelta(days=1))
        )

    def superseded_calendar(self, value: Decimal, start: date, end: date) -> bool:
        """value is a difference of year-to-date columns from a fiscal year the latest filing no longer states: a later
        filing reports the year to this date from another first day (ELOX 2017, the predecessor's June year beside the
        merged company's calendar year), and the value is not the difference on that basis. A value the latest filing's
        own column for the period gives is never held here (a trailing-twelve-month column is no new calendar)."""
        own = self.columns.get((start, end), {})
        stating = [f for f in own if self._flows(own[f])]
        if stating:
            flows = self._flows(own[max(stating, key=self.filed.__getitem__)])
            unit = _scale(flows)
            if any(abs(value - x) <= unit for x in flows):
                return False
        by_start: dict[date, tuple] = {}
        for (s, e), filings in self.columns.items():
            if e == end and s < start:
                by_start[s] = max(self.filed[f] for f in filings)
        if len(by_start) < 2:
            return False
        newest = max(by_start, key=by_start.__getitem__)
        if own:  # the calendar of the filing that last states the period itself (VIVC's 10-Q beside a later 10-K)
            quarter = max(own, key=self.filed.__getitem__)
            stated = [s for s in by_start if quarter in self.columns[(s, end)]]
            newest = min(stated, default=newest)

        def same(s: date) -> bool:  # a 52/53-week year's first day moves by some days
            return abs((s - newest).days) <= 20

        older = self.pair_values(start, end, lambda s: not same(s))
        if value not in older or value in self.pair_values(start, end, same):
            return False
        # the same entity under two calendars states the same cash at the period's end (VIVC); a predecessor does not
        new_cash = [
            v
            for (s, e), filings in self.columns.items()
            if e == end and same(s)
            for f in filings
            for t, (v, _) in self.balances.get((f, end), {}).items()
            if t in CASH_BALANCE_TAGS
        ]
        old_cash = [
            p.closing
            for s, e in self.columns
            if e == end and s < start and not same(s)
            for p in self.parts(s, end)
        ]
        return bool(new_cash) and not set(new_cash) & set(old_cash)

    def pair_values(self, start: date, end: date, of) -> set[Decimal]:
        return {
            y.value - n.value
            for s, e in self.columns
            if e == end and s < start and of(s)
            for y in self.parts(s, end)
            for n in self.parts(s, start - timedelta(days=1))
            if y.opening == n.opening and _same_total(y, n)
        }

    def printed_total(self, start: date, end: date) -> Decimal | None:
        """The net change the latest filing's column prints: its total within one unit of its balances, or, a year's
        line that misses them, that line plus the column's FX where the two are exactly their difference."""
        columns = self.columns.get((start, end), {})
        if not columns:
            return None
        column = columns[max(columns, key=self.filed.__getitem__)]
        lines = {
            v for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS for v in column.get(t, ())
        }
        if len(lines) != 1:
            return None
        line = lines.pop()
        f = max(columns, key=self.filed.__getitem__)
        closing, opening = self._sides(start, end, f)
        rolls = [
            closing[t][0] - opening[t][0]
            for t in CASH_BALANCE_TAGS
            if t in closing and t in opening
        ]
        unit = _scale([v for vs in column.values() for v in vs])
        fx = sum(
            (
                v
                for t, vs in column.items()
                if t.startswith(FX_PREFIX)
                for v in vs
                if (start, end, v) not in self.unmarked
            ),
            Decimal(0),
        )
        if any(abs(line - r) <= unit for r in rolls):
            return line
        # the line plus the FX figure is a sum we add up: exact only (OMQS FY2025)
        return line + fx if line + fx in rolls else None

    def own_sections(self, start: date, end: date) -> Decimal | None:
        """The latest filing's section-built figure that is exactly the change in its own cash (GLTK Q1 2022)."""
        columns = self.columns.get((start, end), {})
        if not columns:
            return None
        sums = {
            f: _section_sum({t: (next(iter(v)), True, True) for t, v in c.items()})
            for f, c in columns.items()
        }
        newest = max(columns, key=self.filed.__getitem__)
        latest = sums[newest]
        closing, opening = self._sides(start, end, newest)
        rolls = [
            closing[t][0] - opening[t][0]
            for t in CASH_BALANCE_TAGS
            if t in closing and t in opening
        ]
        unit = _scale([v for vs in columns[newest].values() for v in vs])
        for p in sorted(self.parts(start, end), key=lambda p: p.filed, reverse=True):
            total = sums[p.filing]
            # an earlier filing stands for the period only while the latest states the same sections and balances
            # that differ from it by a unit at most (GLTK); a larger gap is a restatement
            if (
                p.filing != newest
                and rolls
                and min(abs(p.value - r) for r in rolls) > unit
            ):
                continue
            if total is None or total != latest or self._contradicted(p, end):
                continue
            fx = [
                v
                for t, vs in columns[p.filing].items()
                if t.startswith(FX_PREFIX)
                for v in vs
                if (start, end, v) not in self.unmarked
            ]
            if p.value in {total + a for a in (Decimal(0), *fx, sum(fx, Decimal(0)))}:
                return p.value
        return None

    def bridged(
        self, got: Decimal | None, start: date, end: date
    ) -> tuple[Decimal, str] | None:
        """A printed net change that is the change in cash once the discontinued-operations or held-for-sale cash line
        the statement itself prints is taken in (CSL Q4 2023, MCD Q4 2016; Dhairya 2026-12-27). A line that stands only
        in a note has no caption on the statement and serves nothing."""
        columns = self.columns.get((start, end), {})
        for f in sorted(columns, key=self.filed.__getitem__, reverse=True):
            column = columns[f]
            lines = {
                v
                for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
                for v in column.get(t, ())
            }
            if got is not None:
                lines &= {got}
            closing, opening = self._sides(start, end, f)
            held = [
                next(
                    (abs(side[t][0]) for t in HELD_FOR_SALE_PARTS if t in side),
                    Decimal(0),
                )
                for side in (closing, opening)
            ]
            disc = _discontinued(
                {t: (next(iter(v)), True, True) for t, v in column.items()}
            )
            bridges = [
                (HELD_FOR_SALE_PARTS, held[0] - held[1]),
                (DISCONTINUED_TAGS, disc[0] if disc else Decimal(0)),
            ]
            for value in sorted(lines):
                for names, amount in bridges:
                    shown = [
                        f'"{caption}" {cite}'
                        for t in names
                        for caption, cite in self.captions.get((f, t), ())
                    ]
                    if amount and shown and self._exact(value - amount, start, end):
                        return value, f"{BRIDGE_BADGE}: {'; '.join(shown)}"
        return None

    def derivation(self, value: Decimal, start: date, end: date) -> str | None:
        """The citation of a quarter figure no filing states for the period itself: the two year-to-date filings it is
        taken from, and whether their figures are the ones first filed. None: the period's own column states it, or no two
        year-to-date figures give it."""
        own = self.columns.get((start, end), {}).values()
        if any(value in self._flows(column) for column in own):
            return None  # the period's own column states the figure
        best: tuple | None = None
        for s, e in sorted(self.columns):
            prior = (s, start - timedelta(days=1))
            if e != end or s >= start or prior not in self.columns:
                continue
            sides = []
            for span in ((s, end), prior):
                found = {
                    f: flows
                    for f, column in self.columns[span].items()
                    if (flows := self._flows(column))
                }
                tied = {(p.filing, p.value) for p in self.parts(*span)}
                sides.append((found, tied))
            (long, long_tied), (short, short_tied) = sides
            if not long or not short:
                continue
            for a in long:
                for b in short:
                    for x in long[a]:
                        y = x - value
                        if y not in short[b]:
                            continue
                        rank = (
                            (a, x) in long_tied and (b, y) in short_tied,
                            -self.filed[a][1],
                            -self.filed[b][1],
                        )
                        if best is None or rank > best[0]:
                            first = x in long[min(long, key=self.filed.__getitem__)]
                            first &= y in short[min(short, key=self.filed.__getitem__)]
                            best = (rank, s, a, b, first)
            if best is None:  # printed totals that differ by the filer's rounding
                a = max(long, key=self.filed.__getitem__)
                b = max(short, key=self.filed.__getitem__)
                first = len(long) == 1 and len(short) == 1
                best = ((False,), s, a, b, first)
        if best is None:
            return None
        _, s, a, b, first = best
        days = (end - s).days
        kind = (
            "fy-9m" if days >= FULL_YEAR_DAYS else "9m-6m" if days >= 260 else "6m-q1"
        )
        basis = "original_basis" if first else "restated_basis"
        long_acc, short_acc = (self.accessions.get(f, f"filing {f}") for f in (a, b))
        return f"derived:{kind}:{basis} ({long_acc} less {short_acc})"

    def rounding_note(self, value: Decimal, start: date, end: date) -> bool:
        """The year-to-date totals printed at both ends differ by one unit from value: the filer's rounding."""
        for s, e in self.columns:
            if e != end or s >= start:
                continue
            long = self.printed_total(s, end)
            short = self.printed_total(s, start - timedelta(days=1))
            if long is None or short is None or long - short == value:
                continue
            unit = _scale([long, short, value])
            if abs(long - short - value) <= unit:
                return True
        return False

    def own_line(self, start: date, end: date) -> Decimal | None:
        """The latest column's net-change line, where it is exactly the change in that filing's own cash (TKLS Q2
        2024: the line ties alone, the FX fact beside it is the change under the wrong element)."""
        columns = self.columns.get((start, end), {})
        if not columns:
            return None
        f = max(columns, key=self.filed.__getitem__)
        lines = {
            v
            for t in INCLUDING_FX_TAGS + EXCLUDING_FX_TAGS
            for v in columns[f].get(t, ())
        }
        fx = [
            v
            for t, vs in columns[f].items()
            if t.startswith(FX_PREFIX)
            for v in vs
            if v
        ]
        for v in sorted(lines):
            if self._printed_exactly(v, start, end, f):
                return v
        for p in self.parts(start, end):
            if p.filing != f or p.value not in lines or self._contradicted(p, end):
                continue
            figures = [v for vs in columns[f].values() for v in vs]
            if any(_within_a_unit(p.value + a, p.value, figures) for a in fx):
                continue  # a line a unit from the line plus FX: which is the total is not shown
            return p.value
        return None

    def one_vintage(self, start: date, end: date) -> tuple[Decimal, None] | None:
        """A quarter as one year-to-date column less the shorter one on the same basis: both add exactly to their own
        balances under one element and open on the same cash. The earliest such pair (the founder's original_basis
        rule)."""
        for s, e in sorted(self.columns):
            prior = (s, start - timedelta(days=1))
            if e != end or s >= start or prior not in self.columns:
                continue
            year, nine = self.parts(s, end), self.parts(*prior)
            for y in year:
                for n in nine:
                    if y.opening != n.opening or not _same_total(y, n):
                        continue
                    return y.closing - n.closing, None
        return None

    def _restricted_on(self, day: date) -> bool:
        return any(
            v
            for names in RESTRICTED_PARTS
            for t in names
            for v in self.on_day.get((t, day), ())
        )

    def _exact(self, value: Decimal, start: date, end: date) -> bool:
        """Ending less beginning cash of one total (an element or its second name), in any filings."""
        for t in CASH_BALANCE_TAGS:
            for u in CASH_BALANCE_TAGS:
                for c in self.on_day.get((t, end), ()):
                    for d in self._days(start):
                        if c - value not in self.on_day.get((u, d), ()):
                            continue
                        x, y = _total_name(t), _total_name(u)
                        if x == y or (
                            {x, y} == {_TOTAL, _PLAIN}
                            and not self._restricted_on(end if x == _PLAIN else d)
                        ):
                            return True
        return False

    def _printed_exactly(self, value: Decimal, start: date, end: date, f: int) -> bool:
        """Filing f prints value as its total and it is exactly the change between two cash balances the same
        statement presents, whatever their elements (LKQ Q1 2020 opens on cash including discontinued)."""
        column = self.columns.get((start, end), {}).get(f, {})
        if not any(value in column.get(t, ()) for t in INCLUDING_FX_TAGS):
            return False
        closing, opening = self._sides(start, end, f)
        return any(
            closing[t][0] - opening[u][0] == value and closing[t][1] and opening[u][1]
            for t in CASH_BALANCE_TAGS
            if t in closing
            for u in CASH_BALANCE_TAGS
            if u in opening
        )

    def ties(self, value: Decimal, start: date, end: date, badge: str | None) -> bool:
        """value is the change in cash the filings state: exactly, or, for a total a filer printed, within one unit of
        its own column's balances."""
        if badge and badge.startswith(
            BRIDGE_BADGE
        ):  # taken exactly through the printed line
            return True
        if self._exact(value, start, end):
            return True
        cited = bool(badge) and str(badge).startswith(CITED_BADGE)
        columns = self.columns.get((start, end), {})
        for f in self.filed:
            closing, opening = self._sides(start, end, f)
            composite = _composite_rolls(closing, opening)
            if value in composite:
                return True
            column = columns.get(f, {})
            has_fx = any(t.startswith(FX_PREFIX) and any(v) for t, v in column.items())
            totals = INCLUDING_FX_TAGS + (() if has_fx else EXCLUDING_FX_TAGS)
            if not (cited or any(value in column.get(t, ()) for t in totals)):
                continue
            rolls = composite + [
                closing[t][0] - opening[t][0]
                for t in CASH_BALANCE_TAGS
                if t in closing and t in opening
            ]
            stated = [v for vs in column.values() for v in vs]
            stated += [v for side in (closing, opening) for v, _ in side.values()]
            if any(cell_rules.ties(value, r, _scale([*stated, r])) for r in rolls):
                return True
        return False

    def earlier_print(self, start: date, end: date) -> Decimal | None:
        """The total the latest column prints, where an earlier filing's column ties it exactly (CRCW FY2018)."""
        columns = self.columns.get((start, end), {})
        if not columns:
            return None
        latest = columns[max(columns, key=self.filed.__getitem__)]
        totals = {v for t in INCLUDING_FX_TAGS for v in latest.get(t, ())}
        for p in self.parts(start, end):
            if p.value in totals and not self._contradicted(p, end):
                return p.value
        return None

    def _contradicted(self, part: _Part, end: date) -> bool:
        """The column's ending cash is below the balance-sheet cash its own filing states, or a later filing states more
        cash for the date (KAYS FY2016). A smaller later figure is balance-sheet cash without the part held for sale."""
        carrying = self.balances.get((part.filing, end), {}).get(
            "CashAndCashEquivalentsAtCarryingValue"
        )
        if carrying is not None and part.closing < carrying[0]:
            return True
        return any(
            v > part.closing
            for f, day in self.balances
            if day == end and self.filed[f] > part.filed
            for t, (v, _) in self.balances[(f, day)].items()
            if t in CASH_BALANCE_TAGS
        )


def _x274(
    facts: list[tuple], start: date, end: date, got: Decimal | None, badge: str | None
) -> tuple[Decimal | None, str | None]:
    if got is None and badge not in (UNTIED_CODE, TIE_MISS_CODE, Q4_BASIS_CODE):
        return got, badge
    cash = _Cash(facts)
    value, out = _tied(cash, start, end, got, badge)
    if value is None:
        return value, out
    if cash.superseded_calendar(value, start, end):
        return None, TIE_MISS_CODE
    if cash.rounding_note(value, start, end):
        out = f"{out}; {ROUNDING_NOTE}" if out else ROUNDING_NOTE
    return value, out


def _tied(
    cash: _Cash, start: date, end: date, got: Decimal | None, badge: str | None
) -> tuple[Decimal | None, str | None]:
    """The figure that ties the cash the filings state, or the hold."""
    if not cash.stated_alone(start, end):  # only a difference can give the quarter
        pair = cash.one_vintage(start, end)
        if pair is not None:
            return (pair[0], badge) if pair[0] == got and pair[1] is None else pair
    if got is not None and cash.ties(got, start, end, badge):
        return got, badge
    bridge = cash.bridged(got, start, end)
    if bridge is not None:
        return bridge
    printed = cash.earlier_print(start, end)
    if printed is not None:
        return printed, EARLIER_BADGE
    line = cash.own_line(start, end)
    if line is not None:
        return line, None
    if (end - start).days >= FULL_YEAR_DAYS and cash.own_sections(
        start, end
    ) is not None:
        total = cash.printed_total(
            start, end
        )  # a year serves its printed total within one unit
        if total is not None:
            return total, None
    # a period a filing states itself takes the difference only where its own column does not say otherwise
    pair = cash.one_vintage(start, end)
    if pair is not None and cash.own_flows_allow(pair[0], start, end):
        return pair
    built = cash.own_sections(start, end)
    if built is not None:
        return built, None
    return None, TIE_MISS_CODE if got is not None else badge


def net_change(
    end: date,
    start: date,
    summed: Decimal,
    source: Source,
    facts: list[tuple],
    fiscal_period: str,
    margins: list[Decimal] | None = None,
) -> tuple[Decimal | None, str | None]:
    """(value, badge) of a net_change_in_cash cell, under X274: whatever is served ties the cash the filings state
    (ties), or is held with its code."""
    facts = _without_cash_tagged_as_fx(facts)
    plain = facts
    if any(r[0] == STATEMENT_CASH for r in facts):
        # the statement's own cash lines only rescue: a figure the known elements tie is served as before
        plain = [r for r in facts if r[0] != STATEMENT_CASH]
        if isinstance(facts, CashFacts):
            plain = CashFacts(plain)
            plain.fx_below, plain.captions = facts.fx_below, facts.captions
            plain.face_fx, plain.accessions = facts.face_fx, facts.accessions
    got, badge = _decided(end, start, summed, source, plain, fiscal_period, margins)
    value, out = _x274(plain, start, end, got, badge)
    if value is not None or plain is facts:
        return _cited(plain, start, end, value, out)
    got, badge = _decided(end, start, summed, source, facts, fiscal_period, margins)
    return _cited(facts, start, end, *_x274(facts, start, end, got, badge))


def _cited(
    facts: list[tuple], start: date, end: date, value: Decimal | None, badge: str | None
) -> tuple[Decimal | None, str | None]:
    """A derived quarter says so and names both input filings, ahead of any other note."""
    if value is None or (end - start).days >= FULL_YEAR_DAYS:
        return value, badge
    cite = _Cash(facts).derivation(value, start, end)
    if cite is None:
        return value, badge
    return value, f"{cite}; {badge}" if badge else cite


def _decided(
    end: date,
    start: date,
    summed: Decimal,
    source: Source,
    facts: list[tuple],
    fiscal_period: str,
    margins: list[Decimal] | None = None,
) -> tuple[Decimal | None, str | None]:
    """(value, badge) of a net_change_in_cash cell whose three sections sum to `summed`; value None: held, the second
    element the hold code. The resolver's printed line is the filing's own face figure; it stands when its sections are
    the served ones, each rounded at most to the unit of the served sum. Its badge cites the FSN face line."""
    cited = frozenset(
        v
        for year_end, (v, _, _) in source.printed.items()
        if fiscal_period == "FY" and _near(year_end, end)
    )
    got, badge, gated = net_change_gated(facts, start, end, summed, cited, margins)
    if gated:  # the cash roll decides; the resolver's face line is cited where it states that figure
        if fiscal_period == "FY" and got is not None:
            for year_end, (shown, _, line) in source.printed.items():
                if _near(year_end, end) and shown == got:
                    return got, CITED_BADGE + line
        return got, badge
    # a face line of another currency is no US dollar figure, and an unchosen figure stays unchosen, cited or not
    if badge in (CURRENCY_CODE, AMBIGUOUS_CODE):
        return got, badge
    if fiscal_period == "FY":
        for year_end, code in source.printed_hold.items():
            if _near(year_end, end):
                return None, code
        for year_end, (value, sections, line) in source.printed.items():
            if _near(year_end, end) and abs(sections - summed) * 2 <= 3 * _rounding(
                summed
            ):
                return value, CITED_BADGE + line
    return got, badge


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
