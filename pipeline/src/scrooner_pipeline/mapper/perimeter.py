"""The one perimeter selection for metrics (doc 02, rulings of 2026-12-26, items 6 and 7).

Every consumer (mapper/calculate.py, ttm.py, price_metrics.py, expanded_metrics.py, quality_flags.py) asks this module
which figures go together; none of them picks its own. Python only: there is no SQL copy.

Item 6, no mixed perimeters. A company with discontinued operations prints cash from operations for continuing operations
and, apart, for discontinued operations. When it prints capex only for continuing operations, fcf is continuing cfo minus
that capex (badge CONTINUING_BADGE). ocf_to_net_income pairs total cfo with total net income. Where the filings do not let us say which perimeter a figure is on, the metric is
blank with a `not_verified:` reason code, never a guess.

Item 7: net change in cash is the filing's printed line, exchange-rate effect included, when it reconciles; without it,
cfo + cfi + cff + that effect. Whether there is an exchange-rate line, and whether capex sits under continuing
operations, is read from the structure of the filing's face cash-flow statement (fsn.line captions and fsn.calc_arc
parents, `Face`); element names are the fallback for a filing the structure store does not hold.

Every blank this module causes reads "not yet verified" with a reason code (`unverified`).

Net income over revenue is total with total or continuing with continuing. Balance-sheet denominators (roe, roa) are
total, so their net income is the total. A sum over periods on different bases (continuing restatement beside the
total original print) is blank. Two quarters are on different bases only when the filer's own prints show it: a later
filing that presents discontinued operations gives a different value for a span holding the quarter. A quarter that was
merely never reprinted is not evidence of anything.

A served figure's basis comes from its own lineage: did the filing it was read from present discontinued operations for
that period? Those presence checks read every print; values are only ever taken from the reported (never derived)
authoritative core.fact values; a quarter the filer prints only year to date is
the difference of two year-to-date prints of the SAME element.
"""

from __future__ import annotations

from collections import defaultdict
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Callable, Iterable

from scrooner_pipeline.proof.fsn import STD_PREFIXES, fsn_ddate

CONTINUING_BADGE = "perimeter:continuing operations (discontinued capex not printed)"
TOTAL_BADGE = "perimeter:total operations (continuing plus discontinued)"
CONTINUING_PAIR_BADGE = "perimeter:continuing operations"
CHANGE_YTD_BADGE = "derived:difference of two year-to-date printed net changes"
CHANGE_SUM_BADGE = "derived:cfo+cfi+cff+exchange-rate effect (no printed net change)"
CHANGE_NO_FX_BADGE = "derived:cfo+cfi+cff (no FX line printed)"
CHANGE_FX_ADDED_BADGE = "derived:printed net change plus the exchange-rate line"
RESTRICTED_BADGE = "restricted cash not included"
ORIGINAL_BADGE = "original_basis"
RESTATED_BADGE = "restated comparatives (latest print)"
NOT_TIED_BADGE = "proof_flag:does_not_reconcile"
CONTINUING_DERIVED_BADGE = (
    "perimeter:continuing operations (net income less discontinued operations)"
)
PERIMETER_BADGES = frozenset(
    {CONTINUING_BADGE, TOTAL_BADGE, CONTINUING_PAIR_BADGE, CONTINUING_DERIVED_BADGE}
)


def unverified(code: str) -> str:
    """The reason on every blank this module causes (same prefix as common/display_gate)."""
    return f"not_verified: not yet verified against the filing [{code}]"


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
DISCONTINUED_FLOWS = ("NetCashProvidedByUsedInDiscontinuedOperations",)
# any of these, nonzero, says the period had discontinued operations
DISCONTINUED_ACTIVITY = (*DISCONTINUED_INCOME, *CFO[2], *CFI[2])
MIXED_WINDOW = unverified("mixed_basis_window")
NO_CFO_SPLIT = unverified("no_continuing_split_for_period")
CFO_NEITHER = unverified("cfo_matches_neither_perimeter")
CAPEX_NOT_CONTINUING = unverified("capex_not_on_the_continuing_print")
REVENUE_OTHER = unverified("revenue_on_the_other_perimeter")
NO_CONTINUING_INCOME = unverified("no_continuing_income")
SECTIONS_MISSING = unverified("cfo_cfi_or_cff_missing")
FX_UNREADABLE = unverified("fx_line_unreadable")
NO_STRUCTURE = unverified("fx_line_unknown_no_statement_structure")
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
    filed: date | None = None


@dataclass(frozen=True)
class Source:
    """One core.fact row behind a served figure."""

    start: date
    end: date
    filing_id: int | None
    is_derived: bool
    tag: str | None = None


_INCOME_WORDS = re.compile(r"income|loss|gain|earnings")
_FX_WORDS = re.compile(r"exchange|currenc|translation")
_FX_VERBS = re.compile(r"effect|impact|change")


@dataclass
class Face:
    """What one filing's face cash-flow statement prints."""

    standard_fx: bool = False
    custom_fx: tuple[str, ...] = ()
    capex_split: bool = False  # discontinued investing flows are printed apart
    restricted_in_flows: bool = False
    net_children: dict[str, list[tuple[str, Decimal]]] = field(default_factory=dict)
    values: dict[tuple[str, date, int], Decimal] = field(default_factory=dict)

    @property
    def has_fx_line(self) -> bool:
        return self.standard_fx or bool(self.custom_fx)

    def number(self, tag: str, start: date, end: date) -> Decimal | None:
        qtrs = max(1, round((end - start).days / 91.3))
        return self.values.get((tag, fsn_ddate(end), qtrs))


def face_from_rows(
    lines: Iterable[tuple[str, str | None, str | None]],
    arcs: Iterable[tuple[str, str, Decimal]],
) -> Face:
    """lines: (tag, version, caption) of stmt CF; arcs: (parent tag, child tag, weight) of the filing's calculation."""
    lines, arcs = list(lines), list(arcs)
    parents: dict[str, set[str]] = defaultdict(set)
    for parent, child, _w in arcs:
        parents[child].add(parent)

    def above(tag: str) -> set[str]:
        seen: set[str] = set()
        todo = [tag]
        while todo:
            for p in parents.get(todo.pop(), ()):
                if p not in seen:
                    seen.add(p)
                    todo.append(p)
        return seen

    face = Face()
    custom_fx: list[str] = []
    for tag, version, caption in lines:
        standard = (version or "").startswith(STD_PREFIXES)
        text = f"{tag} {caption or ''}".lower()
        up = above(tag)
        in_section = bool(up & {*CFO[0], *CFI[0], *CFF[0], *CFO[1], *CFI[1], *CFF[1]})
        if standard and tag.startswith("EffectOfExchangeRate"):
            face.standard_fx = True
        elif (
            not standard
            and not in_section
            and "cash" in text
            and _FX_WORDS.search(text)
            and _FX_VERBS.search(text)
        ):
            custom_fx.append(tag)
        if tag in (*CFI[1], *CFI[2], *CAPEX_DISCONTINUED, *DISCONTINUED_FLOWS):
            face.capex_split = True
        elif (
            "discontinu" in text
            and "cash" in text
            and not _INCOME_WORDS.search(text)
            and tag not in (*CFO[2], *CFF[2])
            and not up & {*CFO[0], *CFF[0]}
        ):
            face.capex_split = True
        elif tag.startswith("PaymentsToAcquire") and up & set(CFI[1]):
            face.capex_split = True
        if "restricted" in text and up & {*CFI[0], *CFI[1]}:
            face.restricted_in_flows = True
    face.custom_fx = tuple(dict.fromkeys(custom_fx))
    for parent, child, weight in arcs:
        if parent in NET_CHANGE:
            face.net_children.setdefault(parent, []).append((child, Decimal(weight)))
    return face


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
        reprints: Iterable[Fact] = (),
        fetch_reprints: Callable[[list[str]], list[Fact]] | None = None,
        faces: dict[int, Face] | None = None,
        fetch_faces: Callable[[list[int]], dict[int, Face]] | None = None,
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
        # every reported print of the elements behind served figures, for evidence of a restatement
        self._reprints: dict[str, dict[tuple[date, date], list[Fact]]] = {}
        self._add_reprints(reprints)
        self._fetch_reprints = fetch_reprints
        self._faces: dict[int, Face | None] = dict(faces or {})
        self._fetch_faces = fetch_faces

    def _add_reprints(self, reprints: Iterable[Fact]) -> None:
        for f in reprints:
            spans = self._reprints.setdefault(f.tag, {})
            spans.setdefault((f.start, f.end), []).append(f)

    def face(self, filing_id: int | None) -> Face | None:
        """The filing's face cash-flow structure, or None when the structure store does not hold it."""
        if filing_id is None:
            return None
        if filing_id not in self._faces and self._fetch_faces:
            # one round trip for every filing that reports cash from operations
            ids = {
                f.filing_id
                for t in (*CFO[0], *CFO[1])
                for f in self._by_tag.get(t, ())
                if f.filing_id is not None
            } | {filing_id}
            ids -= set(self._faces)
            found = self._fetch_faces(sorted(ids))
            for i in ids:
                self._faces[i] = found.get(i)
        return self._faces.get(filing_id)

    def recast(self, tags: Iterable[str], start: date, end: date) -> bool:
        """Did a filing that presents discontinued operations print a different value, for a span holding the period, than
        a filing that does not?"""
        tags = [t for t in tags if t]
        missing = [t for t in tags if t not in self._reprints]
        if missing and self._fetch_reprints:
            self._add_reprints(self._fetch_reprints(missing))
            for t in missing:
                self._reprints.setdefault(t, {})
        for tag in tags:
            # the period's own reprint decides; only a period never reprinted is judged by a span that holds it
            own, holding = [], []
            for (s, e), prints in self._reprints.get(tag, {}).items():
                if _near(s, start) and _near(e, end):
                    own.append(prints)
                elif s <= start + timedelta(SLACK_DAYS) and e >= end - timedelta(
                    SLACK_DAYS
                ):
                    holding.append(prints)
            reprinted = [
                p
                for p in own
                if any((f.filing_id, f.end) in self._prints for f in p)
                and any((f.filing_id, f.end) not in self._prints for f in p)
            ]
            if any(self._differs(p) for p in reprinted or holding):
                return True
        return False

    def _differs(self, prints: list[Fact]) -> bool:
        restated = [f for f in prints if (f.filing_id, f.end) in self._prints]
        original = [f for f in prints if (f.filing_id, f.end) not in self._prints]
        return any(
            not same_amount(a.value, b.value) for a in restated for b in original
        )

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

    def derived_continuing_income(self, start: date, end: date) -> Hit | None:
        """Total net income less discontinued operations, both printed and on the same attribution."""
        total = self.value(("NetIncomeLoss",), start, end)
        if total is None:
            return None
        discontinued = self.value(DISCONTINUED_INCOME[1:], start, end)
        if discontinued is None:
            # the element without an attribution is the parent's only when there is no noncontrolling share
            profit = self.value(("ProfitLoss",), start, end)
            if profit is None or same_amount(profit.value, total.value):
                discontinued = self.value(DISCONTINUED_INCOME[:1], start, end)
        if discontinued is None:
            return None
        return Hit(
            total.value - discontinued.value,
            total.fact_ids + discontinued.fact_ids,
            total.parts + tuple((-sign, f) for sign, f in discontinued.parts),
        )

    def prints_discontinued_income(self, start: date, end: date) -> bool:
        """Does the period itself print income or loss from discontinued operations?"""
        hit = self.value(DISCONTINUED_INCOME, start, end)
        if hit is not None:
            return hit.value != 0
        return self.nonzero_through(DISCONTINUED_INCOME, start, end)

    def _latest_restated(self, tag: str, start: date, end: date) -> Fact | None:
        """The latest-filed print of exactly this span in a filing that presents discontinued operations."""
        found = [
            f
            for (s, e), prints in self._reprints.get(tag, {}).items()
            if _near(s, start) and _near(e, end)
            for f in prints
            if (f.filing_id, f.end) in self._prints
        ]
        if not found:
            return None
        return max(found, key=lambda f: (f.filed or date.min, f.filing_id or 0))

    def restated(
        self, tag: str, start: date, end: date
    ) -> tuple[Decimal, list[Fact]] | None:
        """The period on the continuing basis from restated comparatives: its own reprint, else restated year to date less
        restated prior year to date."""
        direct = self._latest_restated(tag, start, end)
        if direct is not None:
            return direct.value, [direct]
        for s, e in sorted(self._reprints.get(tag, {})):
            if not _near(e, end) or s >= start - timedelta(SLACK_DAYS):
                continue
            ytd = self._latest_restated(tag, s, e)
            prior = self._latest_restated(tag, s, start - timedelta(1))
            if ytd is not None and prior is not None:
                return ytd.value - prior.value, [ytd, prior]
        return None

    def same_basis_sum(
        self, quarters: Iterable[tuple[Decimal, list[int], date, date]]
    ) -> tuple[Decimal, list[int]] | None:
        """The window's sum with every original-basis quarter replaced by its restated comparative, or None when one of
        them has no restated print. A figure built from several elements is rebuilt only as revenue less cost."""
        total = Decimal(0)
        ids: list[int] = []
        for value, fact_ids, start, end in quarters:
            if "original" not in self.basis(fact_ids):
                total, ids = total + value, ids + list(fact_ids)
                continue
            tags = {
                self._sources[i].tag for i in fact_ids or () if i in self._sources
            } - {None}
            costs = {t for t in tags if t and t.startswith("CostOf")}
            if len(tags) != 1 and not (len(tags) == 2 and len(costs) == 1):
                return None
            for tag in sorted(t for t in tags if t):
                found = self.restated(tag, start, end)
                if found is None:
                    return None
                amount, prints = found
                total += -amount if len(tags) == 2 and tag in costs else amount
                for f in prints:
                    self._sources[f.fact_id] = Source(
                        f.start, f.end, f.filing_id, False, f.tag
                    )
                    ids.append(f.fact_id)
        return total, ids

    def basis(self, fact_ids: Iterable[int]) -> set[str]:
        """The bases behind a served figure or sum: "continuing" (read from a filing that presents discontinued operations
        for the period), "original" (read from one that does not, AND the filer later printed the figure differently on the
        continuing basis). Anything else adds nothing: there both bases are, as far as any filing shows, one figure."""
        ids = list(fact_ids or ())
        if not ids or not self.has_discontinued():
            return set()
        missing = [i for i in ids if i not in self._sources]
        if missing and self._fetch:
            self._sources.update(self._fetch(missing))
        sources = [self._sources[i] for i in ids if i in self._sources]
        tags = sorted({s.tag or "" for s in sources})
        out: set[str] = set()
        for src in sources:
            if not self.activity(src.start, src.end):
                continue
            if (src.filing_id, src.end) in self._prints:
                out.add("continuing")
            elif self.recast(tags, src.start, src.end):
                out.add("original")
            before = src.start - timedelta(1)
            if src.is_derived and self._year_to_date_activity(src.start, src.end):
                # a derived quarter is year to date less the prior year to date: both sides must be restated
                if any(_near(end, before) for _filing, end in self._prints):
                    out.add("continuing")
                elif self.recast(tags, src.start, src.end):
                    out.add("original")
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

    def source(self, fact_ids: Iterable[int]) -> Source | None:
        ids = list(fact_ids or ())
        missing = [i for i in ids if i not in self._sources]
        if missing and self._fetch:
            self._sources.update(self._fetch(missing))
        return next((self._sources[i] for i in ids if i in self._sources), None)

    def window_reason(self, fact_ids: Iterable[int]) -> str | None:
        """Why figures with these sources may not be added up, or None."""
        return MIXED_WINDOW if len(self.basis(fact_ids)) > 1 else None

    def window_badge(self, fact_ids: Iterable[int]) -> str | None:
        """The badge on a served sum that is wholly on the original print, though the filer later restated it."""
        return ORIGINAL_BADGE if self.basis(fact_ids) == {"original"} else None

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
        return Choice(reason=NO_CFO_SPLIT)
    cont, disc, total_value = s.continuing, s.discontinued, s.total_value
    assert cont is not None and disc is not None and total_value is not None  # "split"
    served_is_cont = same_amount(cfo, cont.value)
    served_is_total = same_amount(cfo, total_value) or (
        s.total is not None and same_amount(cfo, s.total.value)
    )
    if not (served_is_cont or served_is_total):
        return Choice(reason=CFO_NEITHER)
    disc_capex = facts.value(CAPEX_DISCONTINUED, start, end)
    if disc_capex is not None and disc_capex.value != 0:
        ids = tuple(cont.fact_ids + disc.fact_ids)
        if not set(disc_capex.fact_ids) & set(capex_fact_ids):
            capex, ids = capex + disc_capex.value, ids + tuple(disc_capex.fact_ids)
        return Choice((total_value, capex), TOTAL_BADGE, None, ids)
    source = facts.source(capex_fact_ids)
    face = facts.face(source.filing_id) if source else None
    split = face.capex_split if face else investing_split(facts, start, end)
    if not split:
        ids = tuple(cont.fact_ids + disc.fact_ids)
        return Choice((total_value, capex), TOTAL_BADGE, None, ids)
    if "original" in facts.basis(capex_fact_ids):
        # this capex is the total print, or a quarter cut from one; continuing cfo would be a mix
        return Choice(reason=CAPEX_NOT_CONTINUING)
    return Choice((cont.value, capex), CONTINUING_BADGE, None, tuple(cont.fact_ids))


def fcf_margin_revenue(
    facts: Facts, choice: Choice, revenue_fact_ids: Iterable[int]
) -> str | None:
    """Why the served revenue is not on the perimeter of the fcf `choice`, or None when it is."""
    basis = facts.basis(revenue_fact_ids)
    if choice.badge == CONTINUING_BADGE:
        wrong = "original" in basis
    elif choice.badge == TOTAL_BADGE:
        wrong = "continuing" in basis  # restated revenue is continuing only
    else:
        wrong = len(basis) > 1
    return REVENUE_OTHER if wrong else None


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
        badge = ORIGINAL_BADGE if basis == {"original"} else None
        return Choice((total,), badge)
    cont_sum, ids, derived = Decimal(0), [], False
    for start, end, served in spans:
        cont = facts.continuing_income(start, end)
        if cont is None:
            cont = facts.derived_continuing_income(start, end)
            derived = derived or cont is not None
        if cont is not None:
            cont_sum += cont.value
            ids += cont.fact_ids
        elif not facts.prints_discontinued_income(start, end):
            cont_sum += served  # no discontinued line in this period: net income is continuing income
        else:
            return Choice(reason=NO_CONTINUING_INCOME)
    if same_amount(cont_sum, total):
        return Choice((total,))
    badge = CONTINUING_DERIVED_BADGE if derived else CONTINUING_PAIR_BADGE
    return Choice((cont_sum,), badge, None, tuple(ids))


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
        return Choice(reason=NO_CFO_SPLIT)
    hits = (s.total,) if s.continuing is None else (s.continuing, s.discontinued)
    ids = tuple(i for hit in hits if hit is not None for i in hit.fact_ids)
    return Choice(
        (s.total_value, net_income),
        TOTAL_BADGE,
        None,
        ids,
    )


def _flows(
    facts: Facts, start: date, end: date, served: tuple[Decimal | None, ...]
) -> tuple[Decimal | None, list[int], str | None]:
    """cfo + cfi + cff on total operations: (sum, extra source ids, why there is none)."""
    total, ids = Decimal(0), []
    for section, figure in zip((CFO, CFI, CFF), served):
        _total_tags, cont_tags, disc_tags = section
        disc = facts.value(disc_tags, start, end)
        cont = facts.value(cont_tags, start, end)
        if disc is not None and cont is not None and disc.value != 0:
            total += cont.value + disc.value
            ids += cont.fact_ids + disc.fact_ids
        elif figure is None:
            return None, [], SECTIONS_MISSING
        elif disc is None and facts.nonzero_through(disc_tags, start, end):
            return None, [], NO_CFO_SPLIT
        else:
            total += figure
    return total, ids, None


def _cash_statements(
    facts: Facts, start: date, end: date
) -> list[tuple[Fact, Face | None]]:
    """The (cash-from-operations fact, face) of each filing the period's cash flows are read from."""
    for tags in (CFO[0], CFO[1]):
        hit = facts.value(tags, start, end)
        if hit is not None:
            return [(f, facts.face(f.filing_id)) for _sign, f in hit.parts]
    return []


def _calc_ties(printed: Hit, facts: Facts) -> bool | None:
    """Does the printed net change equal the filing's own calculation children? None: the filing gives no calculation."""
    verdicts = []
    for _sign, f in printed.parts:
        face = facts.face(f.filing_id)
        children = face.net_children.get(f.tag) if face else None
        if not face or not children:
            return None
        parts = [(face.number(tag, f.start, f.end), w) for tag, w in children]
        known = [v * w for v, w in parts if v is not None]
        if not known:
            return None
        verdicts.append(same_amount(sum(known, Decimal(0)), f.value))
    return all(verdicts)


def _custom_fx(
    statements: list[tuple[Fact, Face | None]], start: date, end: date
) -> Decimal | None:
    """The value of the filer's own exchange-rate element(s), year to date less prior year to date for a quarter."""
    total = Decimal(0)
    for position, (f, face) in enumerate(statements):
        assert face is not None
        values = [face.number(t, f.start, f.end) for t in face.custom_fx]
        if not values or any(v is None for v in values):
            return None
        amount = sum((v for v in values if v is not None), Decimal(0))
        total += amount if position == 0 else -amount
    return total


def net_change_in_cash(
    facts: Facts,
    start: date,
    end: date,
    cfo: Decimal | None,
    cfi: Decimal | None,
    cff: Decimal | None,
) -> Choice:
    """(value,): the printed net change first, flagged when it does not reconcile; without a printed line, cfo + cfi + cff
    + the exchange-rate line, and no exchange-rate term when the face statement prints no such line."""
    flows, ids, missing = _flows(facts, start, end, (cfo, cfi, cff))
    fx = facts.value(FX_EFFECT, start, end)
    printed = facts.value(NET_CHANGE, start, end)
    if printed is not None:
        badges = [CHANGE_YTD_BADGE] if printed.is_difference else []
        value = printed.value
        if flows is not None:
            adjusted = flows + (fx.value if fx else 0)
            if not same_amount(value, adjusted):
                if fx and fx.value and same_amount(value, flows):
                    value, badges = value + fx.value, [CHANGE_FX_ADDED_BADGE]
                elif not _calc_ties(printed, facts):
                    badges.append(NOT_TIED_BADGE)
        elif _calc_ties(printed, facts) is False:
            badges.append(NOT_TIED_BADGE)
        if "RestrictedCash" not in printed.parts[0][1].tag and any(
            face and face.restricted_in_flows
            for face in (facts.face(f.filing_id) for _s, f in printed.parts)
        ):
            badges.append(RESTRICTED_BADGE)
        return Choice(
            (value,), "; ".join(badges) or None, None, tuple(printed.fact_ids)
        )
    if flows is None:
        return Choice(reason=missing)
    statements = _cash_statements(facts, start, end)
    faces = [face for _f, face in statements]
    restricted = (
        "; " + RESTRICTED_BADGE
        if any(face and face.restricted_in_flows for face in faces)
        else ""
    )
    if fx is not None:
        return Choice(
            (flows + fx.value,),
            CHANGE_SUM_BADGE + restricted,
            None,
            tuple(ids + fx.fact_ids),
        )
    if faces and all(faces):
        if not any(face.has_fx_line for face in faces if face):
            return Choice((flows,), CHANGE_NO_FX_BADGE + restricted, None, tuple(ids))
        if all(face.custom_fx for face in faces if face):
            custom = _custom_fx(statements, start, end)
            if custom is not None:
                return Choice(
                    (flows + custom,), CHANGE_SUM_BADGE + restricted, None, tuple(ids)
                )
        return Choice(reason=FX_UNREADABLE)
    if not facts.files_any(FX_EFFECT):
        return Choice((flows,), CHANGE_NO_FX_BADGE + restricted, None, tuple(ids))
    return Choice(reason=NO_STRUCTURE)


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
select f.id, p.start_date, p.end_date, f.filing_id, f.is_derived, c.tag
from core.fact f
join core.period p on p.id = f.period_id
join core.concept c on c.id = f.concept_id
where f.company_id = %s and f.id = any(%s)
"""


REPRINTS_SQL = """
select c.tag, p.start_date, p.end_date, f.value, f.id, f.filing_id, g.filing_date
from core.fact f
join core.concept c on c.id = f.concept_id
join core.period p on p.id = f.period_id
join core.filing g on g.id = f.filing_id
where f.company_id = %s and c.tag = any(%s) and not f.is_derived and p.period_type = 'duration'
"""

# face cash-flow structure, keyed by core.filing id (the accession joins the two stores)
FACE_LINES_SQL = """
select cf.id, t.tag, t.version, l.plabel
from core.filing cf
join fsn.filing ff on ff.accession = cf.accession_number
join fsn.line l on l.filing_id = ff.id and l.stmt = 'CF' and not l.inpth
join fsn.tag t on t.id = l.tag_id
where cf.company_id = %s and cf.id = any(%s)
"""

FACE_ARCS_SQL = """
select cf.id, pt.tag, ct.tag, a.weight
from core.filing cf
join fsn.filing ff on ff.accession = cf.accession_number
join fsn.calc_arc a on a.filing_id = ff.id
join fsn.tag pt on pt.id = a.parent_tag_id
join fsn.tag ct on ct.id = a.child_tag_id
where cf.company_id = %s and cf.id = any(%s)
"""

# values only for the elements a face verdict needs: the filer's own FX line and the net change's calc children
FACE_VALUES_SQL = """
select cf.id, t.tag, v.ddate, v.qtrs, v.value
from core.filing cf
join fsn.filing ff on ff.accession = cf.accession_number
join fsn.value v on v.filing_id = ff.id and v.dim_id = 0 and v.iprx = 0 and v.coreg = ''
join fsn.tag t on t.id = v.tag_id
where cf.company_id = %s and cf.id = any(%s) and t.tag = any(%s) and v.value is not null
"""


def load(conn: Any, company_id: int) -> Facts:
    def query(sql: str, *args: list) -> list:
        with conn.cursor() as cur:
            cur.execute(sql, (company_id, *args))
            return cur.fetchall()

    def fetch(ids: list[int]) -> dict[int, Source]:
        return {i: Source(*rest) for i, *rest in query(SOURCES_SQL, ids)}

    def fetch_reprints(tags: list[str]) -> list[Fact]:
        return [Fact(*row) for row in query(REPRINTS_SQL, tags)]

    def fetch_faces(ids: list[int]) -> dict[int, Face]:
        lines: dict[int, list] = defaultdict(list)
        arcs: dict[int, list] = defaultdict(list)
        for i, *row in query(FACE_LINES_SQL, ids):
            lines[i].append(row)
        for i, *row in query(FACE_ARCS_SQL, ids):
            arcs[i].append(row)
        out = {i: face_from_rows(rows, arcs[i]) for i, rows in lines.items()}
        wanted = {
            t
            for face in out.values()
            for t in (
                *face.custom_fx,
                *(c for kids in face.net_children.values() for c, _w in kids),
            )
        }
        if wanted:
            for i, tag, ddate, qtrs, value in query(
                FACE_VALUES_SQL, sorted(out), sorted(wanted)
            ):
                out[i].values[(tag, ddate, int(qtrs))] = value
        return out

    lazy = partial(
        Facts, fetch=fetch, fetch_reprints=fetch_reprints, fetch_faces=fetch_faces
    )
    facts = [Fact(*row) for row in query(FACTS_SQL, list(TAGS))]
    out = lazy(facts)
    if out.has_discontinued():
        out = lazy(facts, query(PRINTS_SQL, list(DISCONTINUED_ACTIVITY)))
    return out
