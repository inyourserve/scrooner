"""The one perimeter selection for metrics (doc 02, rulings of 2026-12-26, items 6 and 7).

Every consumer (mapper/calculate.py, ttm.py, price_metrics.py, expanded_metrics.py, quality_flags.py) asks this module
which figures go together; none of them picks its own. Python only: there is no SQL copy.

Item 6, no mixed perimeters. A company with discontinued operations prints cash from operations for continuing operations
and, apart, for discontinued operations. When it prints capex only for continuing operations, fcf is continuing cfo minus
that capex (badge CONTINUING_BADGE). ocf_to_net_income pairs total cfo with total net income. Where the filings do not let us say which perimeter a figure is on, the metric is
blank with a `perimeter_unproven:` reason, never a guess.

Item 7: net change in cash is the filing's printed line, exchange-rate effect included; without it, cfo + cfi + cff + that
effect.

Net income over revenue is total with total or continuing with continuing. Balance-sheet denominators (roe, roa) are
total, so their net income is the total. A sum over periods on different bases (continuing restatement beside the
original total print) is blank.

A served figure's basis comes from its own lineage: did the filing it was read from present discontinued operations for
that period? Those presence checks read every print; values are only ever taken from the reported (never derived)
authoritative core.fact values; a quarter the filer prints only year to date is
the difference of two year-to-date prints of the SAME element.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable, Iterable

CONTINUING_BADGE = "perimeter:continuing operations (discontinued capex not printed)"
TOTAL_BADGE = "perimeter:total operations (continuing plus discontinued)"
CONTINUING_PAIR_BADGE = "perimeter:continuing operations"
CHANGE_YTD_BADGE = "derived:difference of two year-to-date printed net changes"
CHANGE_SUM_BADGE = "derived:cfo+cfi+cff+exchange-rate effect (no printed net change)"
CHANGE_NO_FX_BADGE = "derived:cfo+cfi+cff (the company files no exchange-rate line)"

SLACK_DAYS = 4  # 52/53-week filers: the same period end printed a few days apart


def _sections(section: str) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    return (
        (f"NetCashProvidedByUsedIn{section}Activities",),
        (f"NetCashProvidedByUsedIn{section}ActivitiesContinuingOperations",),
        (
            f"CashProvidedByUsedIn{section}ActivitiesDiscontinuedOperations",
            f"CashProvidedByUsedInDiscontinuedOperations{section}Activities",
        ),
    )


# (total, continuing, discontinued) element names per cash-flow section
CFO, CFI, CFF = (_sections(s) for s in ("Operating", "Investing", "Financing"))
CAPEX_DISCONTINUED = ("CapitalExpenditureDiscontinuedOperations",)
NI_TOTAL = ("NetIncomeLoss", "ProfitLoss")
NI_CONTINUING = (
    "IncomeLossFromContinuingOperations",
    "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest",
)
DISCONTINUED_INCOME = (
    "IncomeLossFromDiscontinuedOperationsNetOfTax",
    "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
)
# any of these, nonzero, says the period had discontinued operations
DISCONTINUED_ACTIVITY = (*DISCONTINUED_INCOME, *CFO[2], *CFI[2])
MIXED_WINDOW = "perimeter_unproven:mixed_basis_window"
# Printed net change, exchange-rate effect included. Restricted-cash wording first: where a period carries both, the
# narrower element is the older print.
NET_CHANGE = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
    "CashAndCashEquivalentsPeriodIncreaseDecrease",
    "CashPeriodIncreaseDecrease",
)
FX_EFFECT = (
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "EffectOfExchangeRateOnCashAndCashEquivalents",
    "EffectOfExchangeRateOnCash",
)
TAGS: tuple[str, ...] = tuple(
    dict.fromkeys(
        t
        for group in (
            *CFO,
            *CFI,
            *CFF,
            CAPEX_DISCONTINUED,
            NI_CONTINUING,
            NI_TOTAL,
            DISCONTINUED_INCOME,
            NET_CHANGE,
            FX_EFFECT,
        )
        for t in group
    )
)


@dataclass(frozen=True)
class Fact:
    tag: str
    start: date
    end: date
    value: Decimal
    fact_id: int
    filing_id: int | None = None


@dataclass(frozen=True)
class Source:
    """One core.fact row behind a served figure."""

    start: date
    end: date
    filing_id: int | None
    is_derived: bool


@dataclass(frozen=True)
class Hit:
    value: Decimal
    fact_ids: list[int]
    parts: tuple[tuple[int, Fact], ...]  # (sign, fact)

    @property
    def is_difference(self) -> bool:
        return len(self.parts) > 1


def _near(a: date, b: date) -> bool:
    return abs((a - b).days) <= SLACK_DAYS


class Facts:
    """One company's facts. `value` answers for a period: the print itself, else year-to-date minus prior year-to-date."""

    def __init__(
        self,
        facts: Iterable[Fact] = (),
        prints: Iterable[tuple[int | None, date]] = (),
        sources: dict[int, Source] | None = None,
        fetch: Callable[[list[int]], dict[int, Source]] | None = None,
    ):
        self._by_tag: dict[str, list[Fact]] = defaultdict(list)
        for f in sorted(facts, key=lambda f: (f.tag, f.start, f.end, f.fact_id)):
            self._by_tag[f.tag].append(f)
        # (filing, period end) pairs in which a discontinued-operations figure is printed
        self._prints = set(prints) | {
            (f.filing_id, f.end)
            for t in DISCONTINUED_ACTIVITY
            for f in self._by_tag.get(t, ())
        }
        self._sources = dict(sources or {})
        self._fetch = fetch

    def has_discontinued(self) -> bool:
        return any(
            f.value for t in DISCONTINUED_ACTIVITY for f in self._by_tag.get(t, ())
        )

    def activity(self, start: date, end: date) -> bool:
        """A nonzero discontinued figure for a span that holds the period (the period itself, a year to date, the year): a
        quarter the filer never reprinted still had the operation when its year says so."""
        return any(
            f.value != 0
            and f.start <= start + timedelta(SLACK_DAYS)
            and f.end >= end - timedelta(SLACK_DAYS)
            for t in DISCONTINUED_ACTIVITY
            for f in self._by_tag.get(t, ())
        )

    def continuing_income(self, start: date, end: date) -> Hit | None:
        """Income from continuing operations on the same attribution as total net income: where both are printed it must
        tie (continuing plus discontinued), so a figure that includes noncontrolling interests is not paired with the
        parent's total."""
        total = self.value(NI_TOTAL, start, end)
        discontinued = [self.value((t,), start, end) for t in DISCONTINUED_INCOME]
        for tag in NI_CONTINUING:
            hit = self.value((tag,), start, end)
            if hit is None:
                continue
            if total is None or any(
                d is not None and same_amount(hit.value + d.value, total.value)
                for d in discontinued
            ):
                return hit
            if tag == NI_CONTINUING[0] and not any(discontinued):
                return hit  # nothing to tie against: the element is the parent's by definition
        return None

    def basis(self, fact_ids: Iterable[int]) -> set[str]:
        """The bases behind a served figure or sum: "continuing" (read from a filing that presents discontinued operations
        for the period), "original" (read from one that does not, for a period that had them). Periods without
        discontinued operations add nothing: there both are the same figure."""
        ids = list(fact_ids or ())
        if not ids or not self.has_discontinued():
            return set()
        missing = [i for i in ids if i not in self._sources]
        if missing and self._fetch:
            self._sources.update(self._fetch(missing))
        out: set[str] = set()
        for i in ids:
            src = self._sources.get(i)
            if src is None or not self.activity(src.start, src.end):
                continue
            here = (src.filing_id, src.end) in self._prints
            out.add("continuing" if here else "original")
            before = src.start - timedelta(1)
            if src.is_derived and self._year_to_date_activity(src.start, src.end):
                # a derived quarter is year to date less the prior year to date: both sides must be restated
                restated = any(_near(end, before) for _filing, end in self._prints)
                out.add("continuing" if restated else "original")
        return out

    def _year_to_date_activity(self, start: date, end: date) -> bool:
        """A discontinued figure for a span that ends with the quarter and starts before it."""
        return any(
            f.value != 0
            and _near(f.end, end)
            and f.start < start - timedelta(SLACK_DAYS)
            for t in DISCONTINUED_ACTIVITY
            for f in self._by_tag.get(t, ())
        )

    def window_reason(self, fact_ids: Iterable[int]) -> str | None:
        """Why figures with these sources may not be added up, or None."""
        return MIXED_WINDOW if len(self.basis(fact_ids)) > 1 else None

    def files_any(self, tags: Iterable[str]) -> bool:
        return any(self._by_tag.get(t) for t in tags)

    def _exact(self, tag: str, start: date, end: date) -> Fact | None:
        near = [
            f
            for f in self._by_tag.get(tag, ())
            if _near(f.start, start) and _near(f.end, end)
        ]
        return (
            min(
                near,
                key=lambda f: abs((f.end - end).days) + abs((f.start - start).days),
            )
            if near
            else None
        )

    def value(self, tags: Iterable[str], start: date, end: date) -> Hit | None:
        for tag in tags:
            direct = self._exact(tag, start, end)
            if direct is not None:
                return Hit(direct.value, [direct.fact_id], ((1, direct),))
            for ytd in self._by_tag.get(tag, ()):
                if not _near(ytd.end, end) or ytd.start >= start - timedelta(
                    SLACK_DAYS
                ):
                    continue
                prior = self._exact(tag, ytd.start, start - timedelta(1))
                if prior is not None:
                    return Hit(
                        ytd.value - prior.value,
                        [ytd.fact_id, prior.fact_id],
                        ((1, ytd), (-1, prior)),
                    )
        return None

    def nonzero_through(self, tags: Iterable[str], start: date, end: date) -> bool:
        """A nonzero print that ends with the period and starts no later than it (the quarter itself or a year to date)."""
        return any(
            f.value != 0
            and _near(f.end, end)
            and f.start <= start + timedelta(SLACK_DAYS)
            for t in tags
            for f in self._by_tag.get(t, ())
        )


def same_amount(a: Decimal, b: Decimal) -> bool:
    """Equal as printed: two printed figures added or subtracted can differ by their rounding (at most 2 units)."""

    def unit(v: Decimal) -> Decimal:
        u = Decimal(1)
        while v and u < 1_000_000 and v % (u * 10) == 0:
            u *= 10
        return u

    return abs(a - b) <= 2 * min(unit(a), unit(b))


@dataclass(frozen=True)
class Choice:
    """The figures one metric uses on one period. `reason` set: blank the metric."""

    values: tuple[Decimal, ...] = ()
    badge: str | None = None
    reason: str | None = None
    fact_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Split:
    state: str  # none | split | unproven
    continuing: Hit | None = None
    discontinued: Hit | None = None
    total: Hit | None = None
    total_value: Decimal | None = None


def split_cfo(facts: Facts, start: date, end: date) -> Split:
    """Does the period's cash from operations have a discontinued part, and what are the parts and the total?"""
    total_tags, cont_tags, disc_tags = CFO
    disc = facts.value(disc_tags, start, end)
    cont = facts.value(cont_tags, start, end)
    total = facts.value(total_tags, start, end)
    if disc is None:
        if not facts.nonzero_through(disc_tags, start, end):
            return Split("none")
        return Split(
            "unproven", total=total, total_value=total.value if total else None
        )
    if disc.value == 0:
        return Split("none")
    if cont is not None:
        # both parts printed: their sum is the total on the latest basis
        return Split("split", cont, disc, total, cont.value + disc.value)
    if facts.nonzero_through(cont_tags, start, end):
        return Split(
            "unproven", total=total, total_value=total.value if total else None
        )
    return Split("none")  # an undivided statement: one total, no continuing print


def investing_split(facts: Facts, start: date, end: date) -> bool:
    """Is capex printed for continuing operations only, i.e. does investing have its own discontinued part? A printed
    zero, or neither print, means the capex line is the total."""
    _total, cont_tags, disc_tags = CFI
    if facts.nonzero_through(disc_tags, start, end):
        return True
    if facts.value(disc_tags, start, end) is not None:
        return False
    return facts.nonzero_through(cont_tags, start, end)


def fcf(
    facts: Facts,
    start: date,
    end: date,
    cfo: Decimal,
    capex: Decimal,
    capex_fact_ids: Iterable[int] = (),
) -> Choice:
    """(cfo, capex) on one perimeter. `cfo` and `capex` are the served figures; `capex_fact_ids` the served capex's
    sources, so a discontinued amount already inside it is not added twice."""
    s = split_cfo(facts, start, end)
    if s.state == "none":
        return Choice((cfo, capex))
    if s.state == "unproven":
        return Choice(reason="perimeter_unproven:no_continuing_split_for_period")
    cont, disc, total_value = s.continuing, s.discontinued, s.total_value
    assert cont is not None and disc is not None and total_value is not None  # "split"
    served_is_cont = same_amount(cfo, cont.value)
    served_is_total = same_amount(cfo, total_value) or (
        s.total is not None and same_amount(cfo, s.total.value)
    )
    if not (served_is_cont or served_is_total):
        return Choice(reason="perimeter_unproven:cfo_matches_neither_perimeter")
    disc_capex = facts.value(CAPEX_DISCONTINUED, start, end)
    if disc_capex is not None and disc_capex.value != 0:
        ids = tuple(cont.fact_ids + disc.fact_ids)
        if not set(disc_capex.fact_ids) & set(capex_fact_ids):
            capex, ids = capex + disc_capex.value, ids + tuple(disc_capex.fact_ids)
        return Choice((total_value, capex), TOTAL_BADGE, None, ids)
    if not investing_split(facts, start, end):
        ids = tuple(cont.fact_ids + disc.fact_ids)
        return Choice((total_value, capex), TOTAL_BADGE, None, ids)
    if "original" in facts.basis(capex_fact_ids):
        # this capex is the total print, or a quarter cut from one; continuing cfo would be a mix
        return Choice(reason="perimeter_unproven:capex_not_on_the_continuing_print")
    return Choice((cont.value, capex), CONTINUING_BADGE, None, tuple(cont.fact_ids))


def fcf_margin_revenue(
    facts: Facts, choice: Choice, revenue_fact_ids: Iterable[int]
) -> str | None:
    """Why the served revenue is not on the perimeter of the fcf `choice`, or None when it is."""
    basis = facts.basis(revenue_fact_ids)
    if choice.badge == CONTINUING_BADGE:
        wrong = "original" in basis
    elif choice.badge == TOTAL_BADGE:
        wrong = basis != {"original"}  # restated revenue is continuing only
    else:
        wrong = len(basis) > 1
    return "perimeter_unproven:revenue_on_the_other_perimeter" if wrong else None


def total_net_income(
    facts: Facts, start: date, end: date, net_income: Decimal
) -> Choice:
    """(net income,) for a total denominator (roe, roa: the balance sheet holds discontinued operations too). The served
    figure, unless it is the continuing one."""
    if facts.activity(start, end):
        cont = facts.continuing_income(start, end)
        total = facts.value(NI_TOTAL, start, end)
        if (
            cont is not None
            and total is not None
            and same_amount(net_income, cont.value)
            and not same_amount(net_income, total.value)
        ):
            return Choice((total.value,), TOTAL_BADGE, None, tuple(total.fact_ids))
    return Choice((net_income,))


def net_income_over_revenue(
    facts: Facts,
    spans: list[tuple[date, date, Decimal]],
    revenue_fact_ids: Iterable[int],
) -> Choice:
    """(net income,) on the revenue's perimeter, for one period or a window of periods. `spans`: (start, end, served net
    income) per period; `revenue_fact_ids`: the sources of the revenue figure(s) it is divided by."""
    basis = facts.basis(revenue_fact_ids)
    if len(basis) > 1:
        return Choice(reason=MIXED_WINDOW)
    total = sum((ni for _s, _e, ni in spans), Decimal(0))
    if basis != {"continuing"}:
        return Choice((total,))
    cont_sum, ids = Decimal(0), []
    for start, end, served in spans:
        cont = facts.continuing_income(start, end)
        if cont is not None:
            cont_sum += cont.value
            ids += cont.fact_ids
        elif not facts.activity(start, end):
            cont_sum += served  # nothing discontinued in this period: the total is the continuing figure
        else:
            return Choice(reason="perimeter_unproven:no_continuing_income")
    if same_amount(cont_sum, total):
        return Choice((total,))
    return Choice((cont_sum,), CONTINUING_PAIR_BADGE, None, tuple(ids))


def ocf_to_net_income(
    facts: Facts, start: date, end: date, cfo: Decimal, net_income: Decimal
) -> Choice:
    """(cfo, net income) on one perimeter. Net income is the total, so cfo is the total too. A period with a discontinued
    part and no total (no print, no pair of parts) is blank."""
    s = split_cfo(facts, start, end)
    if s.state == "none" or (
        s.total_value is not None and same_amount(cfo, s.total_value)
    ):
        return Choice((cfo, net_income))
    if s.total_value is None:
        return Choice(reason="perimeter_unproven:no_continuing_split_for_period")
    hits = (s.total,) if s.continuing is None else (s.continuing, s.discontinued)
    ids = tuple(i for hit in hits if hit is not None for i in hit.fact_ids)
    return Choice(
        (s.total_value, net_income),
        TOTAL_BADGE,
        None,
        ids,
    )


def net_change_in_cash(
    facts: Facts,
    start: date,
    end: date,
    cfo: Decimal | None,
    cfi: Decimal | None,
    cff: Decimal | None,
) -> Choice:
    """(value,): the printed net change, else cfo + cfi + cff + exchange-rate effect on total operations."""
    printed = facts.value(NET_CHANGE, start, end)
    if printed is not None:
        return Choice(
            (printed.value,),
            CHANGE_YTD_BADGE if printed.is_difference else None,
            None,
            tuple(printed.fact_ids),
        )
    if cfo is None or cfi is None or cff is None:
        return Choice(reason="incomplete:add")
    total, ids = Decimal(0), []
    for section, served in ((CFO, cfo), (CFI, cfi), (CFF, cff)):
        total_tags, cont_tags, disc_tags = section
        disc = facts.value(disc_tags, start, end)
        cont = facts.value(cont_tags, start, end)
        if disc is not None and cont is not None and disc.value != 0:
            total += cont.value + disc.value
            ids += cont.fact_ids + disc.fact_ids
        elif disc is None and facts.nonzero_through(disc_tags, start, end):
            return Choice(reason="perimeter_unproven:no_continuing_split_for_period")
        else:
            total += served
    fx = facts.value(FX_EFFECT, start, end)
    if fx is not None:
        return Choice(
            (total + fx.value,), CHANGE_SUM_BADGE, None, tuple(ids + fx.fact_ids)
        )
    if facts.files_any(FX_EFFECT):
        return Choice(reason="missing:fx_effect")
    return Choice((total,), CHANGE_NO_FX_BADGE, None, tuple(ids))


FACTS_SQL = """
select c.tag, p.start_date, p.end_date, f.value, f.id, f.filing_id
from core.fact f
join core.concept c on c.id = f.concept_id
join core.period p on p.id = f.period_id
where f.company_id = %s and c.taxonomy = 'us-gaap' and c.tag = any(%s)
  and f.is_authoritative and not f.is_derived and p.period_type = 'duration'
"""

# presence only (never a value): every filing that prints a discontinued-operations figure for a period end
PRINTS_SQL = """
select distinct f.filing_id, p.end_date
from core.fact f
join core.concept c on c.id = f.concept_id
join core.period p on p.id = f.period_id
where f.company_id = %s and c.taxonomy = 'us-gaap' and c.tag = any(%s) and not f.is_derived
"""

SOURCES_SQL = """
select f.id, p.start_date, p.end_date, f.filing_id, f.is_derived
from core.fact f
join core.period p on p.id = f.period_id
where f.company_id = %s and f.id = any(%s)
"""


def load(conn: Any, company_id: int) -> Facts:
    def query(sql: str, arg: list) -> list:
        with conn.cursor() as cur:
            cur.execute(sql, (company_id, arg))
            return cur.fetchall()

    def fetch(ids: list[int]) -> dict[int, Source]:
        return {i: Source(*rest) for i, *rest in query(SOURCES_SQL, ids)}

    facts = [Fact(*row) for row in query(FACTS_SQL, list(TAGS))]
    out = Facts(facts, fetch=fetch)
    if out.has_discontinued():
        out = Facts(facts, query(PRINTS_SQL, list(DISCONTINUED_ACTIVITY)), fetch=fetch)
    return out
