"""Derived 3-month quarters by subtraction, served from the mapper's own served year-to-date cells.

The filings print a 3-month column only for Q1 (and for the income statement Q2/Q3); a cash-flow Q2/Q3/Q4 and every
Q4 exists only as a difference of two printed year-to-date lines:  Q2 = 6M - Q1,  Q3 = 9M - 6M,  Q4 = FY - 9M
(founder 2026-11-04). The cell is served only when BOTH inputs are cells this same mapper run serves (single-line
concept cells with a lineage), so each input is a printed line of the filing that carries its column; the proof's
derived-quarter check (proof/prove.prove_derived) re-derives it from the filings' own structure and judges it.

Never derived: EPS and share counts (proof.prove.never_derived / unit_class), instants (balance sheet), a component
sum, a derived-not-printed cell, a quarter that is already served or held, a quarter whose period row does not exist.
A missing input means no cell (the blank stays; no other value is ever substituted).
Family: company_tag_map:derived_quarter. Lineage: source ids of both inputs.

Same vintage (rule derived_quarter.same_vintage@3, option (2), Dhairya 2026-12-26): the two inputs of one subtraction
are taken from ONE vintage, never two independently selected served cells (MKTX Q4 2016 CFO was served 47,149K = the
ORIGINAL FY2016 80,289K minus the RESTATED 9M 33,140K). Copies (load_ytd_copies) are authoritative core.fact rows only
(a core.fact row with is_authoritative = false is never read, ruling 2026-12-26 (a)), plus, for the original pair only,
the ORIGINAL filing's own XBRL print (fsn.value): the same accession as the input's own-period filing, the same period
end and duration, undimensioned, no co-registrant, the unit of the input's authoritative copies, read through the
authority gate's route (cell_rules.AUTHORITY_FSN_SQL). The selector (pick_pair, the M1 single-vintage selector's
quarter path) takes, in the ruled order:
  1. the latest filing that prints BOTH inputs (one filing, one basis);
  2. else the original pair: each input from its OWN period's filing (period of report = the input's end; an amendment
     of that filing wins over it), the filings prove.prove_derived derives the quarter from. When a later filing
     restates an input, the quarter is still served on the original basis and badged: display badge
     derived:<ytd>-<prior>:original_basis, evidence "FY restated in <accession>" (cell key `_original_basis`);
  3. else the next-year comparative pair (next 10-K's prior-year column, next year's same-quarter 10-Q's prior-year YTD
     column) with the guard (decision 12): no amendment of that fiscal year or the next, no recast 8-K and no restating
     print of either input filed between the two filings used;
  4. else held, with the reason:
     - no_authoritative_input: an input has no authoritative print at all (and no original own print);
     - mixed_vintage_inputs: rule 3's pair exists but a recast witness lies between its two filings;
     - recast_basis_unavailable: prints exist but on no common basis (e.g. the FY only in its own 10-K, the 9M only as
       the next year's comparative);
     - fy_ytd_line_mismatch: the chosen print of an input is another line than the served input (another value under a
       tag the concept's map does not share with the served line: Jefferies 1096 D&A, FY served from the custom total
       line, the 10-K's OtherDepreciationAndAmortization component picked as the FY copy).
The serve note names both accessions. Invariant: when the four quarters and the FY share a basis, Q1 + Q2 + Q3 + Q4 = FY.

Residual-verified quarter-sum check (@4, founder ruling 2026-12-26, option (2)): an original-basis quarter is served with a
residual note only when (1) each input's original print minus the served figure of that period, and (2) when the served
quarters tile a served fiscal year, their sum minus the served FY, is zero or equals a discontinued amount the filings
state (an authoritative core.fact print of the data point's tag-library element, concept-discontinued.csv). Badged
quarters are never skipped. Otherwise (@5, Dhairya 2026-12-26) the quarter falls back to the single-vintage recast pair
(pick_recast_pair: the next year's filings, both inputs on the recast basis, decision 12's guard), badged recast_basis
(`_recast_basis`); this covers discontinued-operations and other recasts (segment or accounting-change re-presentation:
MKTX, PGR, OXY) alike. Only when no such pair exists is it held "not yet verified" (original_basis_residual_unverified).
A quarter never mixes vintages inside one derivation.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from scrooner_pipeline.common.fsn_dates import era_holds
from scrooner_pipeline.common.periodic_forms import PERIODIC_FORMS_DOMESTIC
from scrooner_pipeline.mapper import concept_siblings
from scrooner_pipeline.proof.prove import (
    PER_SHARE,
    SHARE_COUNTS,
    never_derived,
    unit_class,
)

LABEL = "derived_quarter"
RULE_ID = "derived_quarter.same_vintage@5"
HOLD_REASON = "mixed_vintage_inputs"
RECAST_REASON = "recast_basis_unavailable"
NO_AUTH_REASON = "no_authoritative_input"
LINE_REASON = "fy_ytd_line_mismatch"
ORIGINAL_BASIS = "original_basis"
# THE one switch of the original-basis badge path (Dhairya 2026-12-26, pending the founder's restated-quarter answer): True
# serves a quarter on its original pair badged derived:<ytd>-<prior>:original_basis; False holds every such quarter
# (recast_basis_unavailable, detail "original basis not served") and top100_coverage shows none (Q_ORIGINAL_BASIS_OFF).
ORIGINAL_BASIS_SERVES = True
SIBLING_ELEMENT = "sibling_element"
HOLD_OWNER = "period_engineer"
# a filing's period of report stands for the input's end when within this many days (52/53-week years, month-end
# rounding of the SEC's period field)
OWN_PERIOD_DAYS = 10
# a 10-Q prints the tag ITS OWN filing uses, which can lag the 10-K's era cut (MKTX: 2016 10-Qs print
# NetCashProvidedByUsedInOperatingActivities, the FY2016 10-K ...ContinuingOperations): the same one-year slack as
# company_tag_map.TENQ_ERA_SLACK (rule 2, _tenq_in_era)
TENQ_ERA_SLACK = timedelta(days=370)
# residual-verified quarter-sum check (founder ruling 2026-12-26, option (2)): an original-basis quarter is served with a
# residual note only when the residual is zero or equals a stated discontinued amount; else held "not yet verified"
RESIDUAL_REASON = "original_basis_residual_unverified"
RESIDUAL_NOTE = "residual"
# the fallback when an original-basis quarter's residual does not verify (Dhairya 2026-12-26): the next year's filings'
# pair, both inputs on the recast basis, under decision 12's guard (recast_between); badged recast basis
RECAST_BASIS = "recast_basis"
# a quarter tiles its fiscal year when its window lies inside the year's, give or take this (52/53-week years)
TILE_GAP_DAYS = 7
# rounding: a print's unit is read from its trailing zeros, capped at a million (statements print in thousands/millions)
_MAX_ROUND_EXP = 6


@dataclass(frozen=True)
class Stated:
    """A discontinued-operations amount a filing states for an input period: an authoritative core.fact print of the
    data point's tag-library element (concept-discontinued.csv), in the data point's served sign."""

    value: Decimal
    tag: str
    accession: str


def _unit(v: Decimal) -> Decimal | None:
    if v == 0:
        return None
    exp = int(v.normalize().as_tuple().exponent)
    return Decimal(10) ** min(exp, _MAX_ROUND_EXP)


def residual_tolerance(operands: list[Decimal]) -> Decimal:
    """Half the finest rounding unit among the operands: the residual must equal the stated amount to the unit the
    filings print in (a one-unit gap from independent rounding holds the quarter, it is never waved through). Pure."""
    units = [u for u in (_unit(Decimal(v)) for v in operands) if u is not None]
    return min(units) / 2 if units else Decimal(0)


def residual_verdict(
    original: Decimal,
    served: Decimal,
    stated: list[Stated] | tuple[Stated, ...] = (),
    operands: list[Decimal] | tuple[Decimal, ...] = (),
) -> tuple[bool, Decimal, Stated | None]:
    """(verified, residual, the stated amount it equals). residual = original - served: zero (within rounding) or equal to
    a stated discontinued amount verifies it; anything else does not. Pure."""
    residual = Decimal(original) - Decimal(served)
    ops = [Decimal(original), Decimal(served), *(Decimal(v) for v in operands)]
    if abs(residual) <= residual_tolerance(ops):
        return True, residual, None
    for s in stated:
        if abs(residual - s.value) <= residual_tolerance([*ops, s.value]):
            return True, residual, s
    return False, residual, None


def quarter_tile(
    fy: tuple[date, date], quarters: list[tuple[date, date]]
) -> list[tuple[date, date]] | None:
    """The four 3-month windows that tile the fiscal year (start, end), sorted by end, or None. Pure."""
    lo, hi = (
        fy[0] - timedelta(days=TILE_GAP_DAYS),
        fy[1] + timedelta(days=TILE_GAP_DAYS),
    )
    inside = sorted(
        {q for q in quarters if q[0] >= lo and q[1] <= hi}, key=lambda q: q[1]
    )
    if len(inside) != 4:
        return None
    for prev, nxt in zip(inside, inside[1:]):
        if abs((nxt[0] - prev[1]).days - 1) > TILE_GAP_DAYS:
            return None
    return inside


def residual_check(
    new: list[dict],
    cells: list[dict],
    periods: dict[int, tuple[date, date, str]],
    stated: dict[tuple[int, int], list[Stated]] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The residual-verified quarter-sum check of the original-basis quarters among `new` (pure; `cells` untouched).
    Returns (kept, refused). Every quarter carrying `_original_basis` is checked; none is skipped:
      1. per input: the original-basis print of each input minus the served figure of that period is zero or a stated
         discontinued amount of that period (stated: (concept, period id) -> [Stated]);
      2. the quarter sum: when the served quarters (served cells and `new`) tile a served fiscal year, their sum minus the
         served FY is zero or a stated discontinued amount of the year.
    A failure in either holds the quarter (reason RESIDUAL_REASON, "not yet verified"); a pass appends the residual
    note to its serve_note (`_residual_note`)."""
    stated = stated or {}
    bad: dict[tuple[int, int], str] = {}
    notes: dict[tuple[int, int], list[str]] = defaultdict(list)

    def span_of(pid: int) -> str:
        s, e, _ = periods[pid]
        return (_span(s, e) or "?").replace("M9", "9M").replace("H1", "6M")

    def disc(s: Stated | None) -> str:
        return f" = discontinued {s.value} ({s.tag} in {s.accession})" if s else ""

    badged = [c for c in new if c.get("_original_basis")]
    for c in badged:
        key = (c["canonical_concept_id"], c["period_id"])
        for pid, served_v, orig_v in c.get("_inputs", ()):
            ok, res, s = residual_verdict(
                orig_v, served_v, stated.get((key[0], pid), [])
            )
            sp = span_of(pid)
            if not ok:
                bad.setdefault(
                    key,
                    f"the original-basis {sp} {orig_v} minus the served {sp} {served_v} leaves {res}, which is not"
                    f" zero and equals no stated discontinued amount of the {sp}",
                )
            elif res:
                notes[key].append(
                    f"{sp} original {orig_v} - served {served_v} = {res}{disc(s)}"
                )
    if badged:
        by_concept: dict[int, dict[tuple[date, date], dict]] = defaultdict(dict)
        fys: dict[int, list[dict]] = defaultdict(list)
        for c in [*cells, *new]:
            pid = c["period_id"]
            if (
                pid not in periods
                or periods[pid][2] == "instant"
                or c.get("value") is None
            ):
                continue
            ps, pe, _ = periods[pid]
            spn = _span(ps, pe)
            if spn == "Q1":
                by_concept[c["canonical_concept_id"]].setdefault((ps, pe), c)
            elif spn == "FY" and not c.get("_derived_quarter"):
                fys[c["canonical_concept_id"]].append(c)
        for cid in {c["canonical_concept_id"] for c in badged}:
            qs = by_concept.get(cid, {})
            for fy in fys.get(cid, []):
                fs, fe, _ = periods[fy["period_id"]]
                tile = quarter_tile((fs, fe), list(qs))
                if tile is None:
                    continue
                tq = [qs[w] for w in tile]
                marked = [q for q in tq if q.get("_original_basis")]
                if not marked:
                    continue
                vals = [Decimal(str(q["value"])) for q in tq]
                total, fyv = sum(vals, Decimal(0)), Decimal(str(fy["value"]))
                ok, res, s = residual_verdict(
                    total, fyv, stated.get((cid, fy["period_id"]), []), vals
                )
                for q in marked:
                    key = (cid, q["period_id"])
                    if not ok:
                        bad.setdefault(
                            key,
                            f"the quarters {' + '.join(str(v) for v in vals)} = {total} minus the served FY {fyv}"
                            f" leaves {res}, which is not zero and equals no stated discontinued amount of the year",
                        )
                    else:
                        notes[key].append(
                            f"quarters sum {total}, FY {fyv}, residual {res}{disc(s)}"
                        )
    kept: list[dict] = []
    refused: list[dict] = []
    for c in new:
        key = (c["canonical_concept_id"], c["period_id"])
        if key in bad and c.get("_fallback"):
            fbc = c["_fallback"]
            fbc["serve_note"] += f" ({bad[key]})"
            kept.append(fbc)
            continue
        if key in bad:
            refused.append(
                {
                    "canonical_concept_id": key[0],
                    "period_id": key[1],
                    "reason": RESIDUAL_REASON,
                    "detail": bad[key],
                    "inputs": tuple(i[0] for i in c.get("_inputs", ())),
                }
            )
            continue
        c.pop("_fallback", None)
        if c.get("_original_basis"):
            note = "; ".join(notes.get(key) or ["0"])
            c["_residual_note"] = note
            c["serve_note"] += f"; {RESIDUAL_NOTE}: {note}"
        kept.append(c)
    return kept, refused


@dataclass(frozen=True)
class Copy:
    """One filing's print of a year-to-date input, already in served units (row sign applied). fact_ids / value_ids:
    the core.fact / fsn.value rows it was read from (lineage)."""

    accession: str
    filed: date | None
    form: str
    por: date | None  # the filing's period of report
    value: Decimal
    fact_ids: tuple[int, ...] = ()
    value_ids: tuple[int, ...] = ()
    # False for a print resting on a core.fact row that is not authoritative: never a pair member nor a witness in any
    # rule (ruling 2026-12-26 (a); HOMB 0001193125-16-759691, a Q3 2016 10-Q, tags FY2015 amortization 862K and 9M 2015
    # 3,217K, both non-authoritative). load_ytd_copies does not read such rows; the flag guards any other caller.
    trusted: bool = True
    # False for a print in a non-periodic form (8-K): never a pair member, only a recast witness for rule 3
    periodic: bool = True
    # True for the original filing's own fsn.value print of an input whose core.fact row is not authoritative: a member
    # of the original pair (rule 2) only, never of rules 1 or 3, never a witness
    own_print: bool = False
    # True for an own print under a SIBLING element of the concept (tag library concept-siblings.csv, never searched):
    # pairs only when its value equals the served input exactly, and the quarter is badged :sibling_element
    sibling: bool = False
    tag: str | None = None  # the element printed (line check)


@dataclass(frozen=True)
class Filing:
    """One of the company's filings (core.filing via the shared company_core_filings rule)."""

    accession: str
    form: str
    filed: date | None
    por: date | None


class YtdCopies(dict):
    """(canonical concept id, period id) -> [Copy]; .filings: the company's filings (rule 3's recast guard);
    .line_tags: canonical concept id -> the elements its map rows serve; .served_tags: (concept, period) -> the element
    the served input was read from (an authoritative fact or a custom fsn line)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.filings: tuple[Filing, ...] = ()
        self.line_tags: dict[int, frozenset[str]] = {}
        self.served_tags: dict[tuple[int, int], str] = {}
        # (concept, period id) -> the stated discontinued amounts of that input period (residual_check)
        self.stated: dict[tuple[int, int], list[Stated]] = {}


def _latest(copies: list[Copy]) -> Copy:
    return max(copies, key=lambda c: (c.filed or date.min, c.accession))


def _own_period(copies: list[Copy], end: date, years: int = 0) -> Copy | None:
    """The copy printed in the filing whose period of report is `end` (years=0) or the same period one year later
    (years=1: the prior-year column); an amendment of that filing wins (latest filed)."""
    own = [
        c
        for c in copies
        if c.por is not None
        and abs((c.por - end).days - 365 * years) <= OWN_PERIOD_DAYS
    ]
    return _latest(own) if own else None


RECAST_POR_DAYS = 375  # an amendment "of that fiscal year or the next": period of report within this of the FY end


def recast_between(
    a: Copy,
    b: Copy,
    big: list[Copy],
    small: list[Copy],
    big_end: date,
    filings: tuple[Filing, ...] | list[Filing] = (),
) -> str | None:
    """Rule 3's guard: why the two comparatives may not share a restatement basis, or None. Pure. A witness is a
    filing filed strictly between the two filings used: an amendment (form /A) whose period of report lies within a
    year of the minuend's end, an 8-K printing either input (a recast), or any filing printing either input with a
    value other than the one used. An unknown filing date cannot be ordered: it is a witness."""
    if a.filed is None or b.filed is None:
        return "filing date unknown"
    lo, hi = min(a.filed, b.filed), max(a.filed, b.filed)
    used = {a.accession, b.accession}

    def inside(d: date | None) -> bool:
        return d is None or lo < d < hi

    for copies, chosen in ((big, a), (small, b)):
        for c in copies:
            if c.accession in used or not inside(c.filed):
                continue
            if not c.periodic:
                return f"recast {c.form} {c.accession} prints the input between {lo} and {hi}"
            if c.value != chosen.value:
                return f"{c.form} {c.accession} restates the input ({c.value} vs {chosen.value})"
    for f in filings:
        if f.accession in used or not f.form.endswith("/A") or not inside(f.filed):
            continue
        if f.por is None or abs((f.por - big_end).days) <= RECAST_POR_DAYS:
            return f"amendment {f.form} {f.accession} filed between {lo} and {hi}"
    return None


@dataclass(frozen=True)
class Pick:
    """pick_pair's answer. A pair: big/small/basis set, reason None; restated_in / restated_input name the earliest later
    filing printing an input of an original pair with another value (the original_basis badge). A refusal: reason
    (NO_AUTH_REASON, HOLD_REASON or RECAST_REASON) and detail."""

    big: Copy | None = None
    small: Copy | None = None
    basis: str | None = None
    reason: str | None = None
    detail: str = ""
    restated_in: str | None = None
    restated_input: str | None = None  # "minuend" | "subtrahend"

    @property
    def pair(self) -> tuple[Copy, Copy, str] | None:
        return None if self.reason else (self.big, self.small, self.basis)  # type: ignore[return-value]


def _restated_in(chosen: Copy, copies: list[Copy], after: date | None) -> Copy | None:
    later = [
        c
        for c in copies
        if not c.own_print
        and c.periodic
        and c.value != chosen.value
        and c.filed is not None
        and (after is None or c.filed > after)
    ]
    return min(later, key=lambda c: (c.filed, c.accession)) if later else None


def pick_pair(
    big: list[Copy],
    small: list[Copy],
    big_end: date,
    small_end: date,
    filings: tuple[Filing, ...] | list[Filing] = (),
    served_big: Decimal | None = None,
    served_small: Decimal | None = None,
) -> Pick:
    """The single-vintage selector's quarter path (pure): the one-basis pair (minuend copy, subtrahend copy) of a
    derived quarter = minuend - subtrahend, or a refusal with its reason.

    big / small: the prints of the minuend / subtrahend year-to-date input (untrusted prints are never members; an
    8-K print only witnesses a recast; an own_print copy is a member of the original pair only). big_end / small_end:
    the inputs' period ends. filings: the company's filings (amendments witness a recast for rule 3). served_big /
    served_small: when given, only prints of exactly those values count (a caller pinning the served basis); the
    quarter path of the mapper passes None (option (2): the original pair is served, badged when restated)."""
    big = [c for c in big if c.trusted]
    small = [c for c in small if c.trusted]
    big = [c for c in big if served_big is None or c.value == served_big]
    small = [c for c in small if served_small is None or c.value == served_small]
    wit_big = [c for c in big if not c.own_print]
    wit_small = [c for c in small if not c.own_print]
    pb = [c for c in big if c.periodic]
    ps = [c for c in small if c.periodic]
    if not pb or not ps:
        missing = [n for n, cs in (("minuend", pb), ("subtrahend", ps)) if not cs]
        return Pick(
            reason=NO_AUTH_REASON,
            detail="; ".join(f"the {n} has no authoritative print" for n in missing),
        )
    full_b = [c for c in pb if not c.own_print]
    by_acc = {c.accession: c for c in ps if not c.own_print}
    common = [c for c in full_b if c.accession in by_acc]
    if common:
        la = _latest(common)
        return Pick(la, by_acc[la.accession], "same_filing")
    a, b = _own_period(pb, big_end), _own_period(ps, small_end)
    if a is not None and b is not None:
        after = (
            max(d for d in (a.filed, b.filed) if d is not None)
            if (a.filed or b.filed)
            else None
        )
        for name, chosen, cs in (("minuend", a, wit_big), ("subtrahend", b, wit_small)):
            r = _restated_in(chosen, cs, after)
            if r is not None:
                return Pick(
                    a, b, "original_pair", restated_in=r.accession, restated_input=name
                )
        return Pick(a, b, "original_pair")
    a1 = _own_period([c for c in pb if not c.own_print], big_end, 1)
    b1 = _own_period([c for c in ps if not c.own_print], small_end, 1)
    if a1 is not None and b1 is not None:
        return pick_recast_pair(big, small, big_end, small_end, filings)
    parts = []
    for name, own, nxt, cs in (("minuend", a, a1, pb), ("subtrahend", b, b1, ps)):
        if own is not None:
            parts.append(
                f"the {name} is printed in its own period's {own.form} {own.accession}"
            )
        elif nxt is not None:
            parts.append(
                f"the {name} is printed in the next year's {nxt.form} {nxt.accession}"
            )
        else:
            first = min(cs, key=lambda c: (c.filed or date.max, c.accession))
            parts.append(
                f"the {name} is printed only in {first.form} {first.accession}"
            )
    return Pick(reason=RECAST_REASON, detail="; ".join(parts))


def pick_recast_pair(
    big: list[Copy],
    small: list[Copy],
    big_end: date,
    small_end: date,
    filings: tuple[Filing, ...] | list[Filing] = (),
) -> Pick:
    """Rule 3 alone (pure): the next year's filings' pair, both inputs on the recast basis (the next 10-K's prior-year
    column, the next year's same-quarter 10-Q's prior-year year-to-date column), under decision 12's guard
    (recast_between: no amendment, recast 8-K or restating print between the two filings). pick_pair's rule 3, and
    the fallback of an original-basis quarter whose residual does not verify. Refusal: RECAST_REASON (no such pair)
    or HOLD_REASON (the guard)."""
    big = [c for c in big if c.trusted]
    small = [c for c in small if c.trusted]
    wit_big = [c for c in big if not c.own_print]
    wit_small = [c for c in small if not c.own_print]
    a1 = _own_period([c for c in wit_big if c.periodic], big_end, 1)
    b1 = _own_period([c for c in wit_small if c.periodic], small_end, 1)
    if a1 is None or b1 is None:
        return Pick(
            reason=RECAST_REASON, detail="no next-year pair on the recast basis"
        )
    why = recast_between(a1, b1, wit_big, wit_small, big_end, filings)
    if why is not None:
        return Pick(reason=HOLD_REASON, detail=why)
    return Pick(a1, b1, "next_year_comparative_pair")


def _base(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def eligible_concept(name: str, statement: str) -> bool:
    if statement == "balance_sheet":
        return False
    full = _base(name) + "_resolved"
    if (
        name in SHARE_COUNTS
        or full in SHARE_COUNTS
        or never_derived(name)
        or never_derived(full)
    ):
        return False
    if name in PER_SHARE or full in PER_SHARE:
        return (
            full == "dividends_per_share_resolved"
        )  # DPS by subtraction: founder 2026-11-04
    return True


def _span(start: date, end: date) -> str | None:
    d = (end - start).days
    if 80 <= d <= 100:
        return "Q1"
    if 170 <= d <= 195:
        return "H1"
    if 260 <= d <= 285:
        return "M9"
    if 350 <= d <= 380:
        return "FY"
    return None


# (minuend span, subtrahend span): the difference is the quarter after the subtrahend
RULES = (("H1", "Q1"), ("M9", "H1"), ("FY", "M9"))


def line_mismatch(
    chosen: Copy, served: Decimal, served_tag: str | None, line_tags: frozenset[str]
) -> bool:
    """True when the chosen print of an input is another LINE than the served input: another value under an element
    that is not the served element and that the concept's map does not share with it (a restated value of the same line
    keeps the element, or both elements are the concept's map rows: MKTX's 10-Q total element and 10-K continuing
    element). Pure."""
    if chosen.value == served or chosen.tag is None:
        return False
    if served_tag is not None and chosen.tag == served_tag:
        return False
    return not (
        chosen.tag in line_tags and (served_tag is None or served_tag in line_tags)
    )


def derive_quarters(
    cells: list[dict],
    stats: dict[str, Any],
    concept_info: dict[int, tuple[str, str]],
    periods: dict[int, tuple[date, date, str]],
    copies: dict[tuple[int, int], list[Copy]] | None = None,
    refused: list[dict] | None = None,
) -> list[dict]:
    """The derived quarter cells (pure); `cells`/`stats` are not touched. copies: (canonical concept id, period id)
    -> the prints of that year-to-date input (load_ytd_copies). A quarter with no same-vintage pair is appended to
    `refused` (when given) as {canonical_concept_id, period_id, reason, detail, inputs}."""
    filings = getattr(copies, "filings", ())
    line_tags = getattr(copies, "line_tags", {})
    served_tags = getattr(copies, "served_tags", {})
    copies = copies or {}
    by_dates = {(s, e): pid for pid, (s, e, t) in periods.items() if t != "instant"}
    held = {(h["canonical_concept_id"], h["period_id"]) for h in stats["held"]}
    served = {(c["canonical_concept_id"], c["period_id"]) for c in cells}
    groups: dict[tuple[int, date], dict[str, dict]] = defaultdict(dict)
    for c in cells:
        info = concept_info.get(c["canonical_concept_id"])
        pid = c["period_id"]
        if info is None or pid not in periods or not eligible_concept(*info):
            continue
        if c.get("_from_components") or c.get("_derived_not_printed"):
            continue
        if not (c.get("source_fact_ids") or c.get("source_value_ids")):
            continue
        start, end, ptype = periods[pid]
        sp = _span(start, end) if ptype != "instant" else None
        if sp is not None:
            groups[(c["canonical_concept_id"], start)][sp] = c
    out: list[dict] = []

    # one answer per quarter: two year-to-date calendars can target the same quarter (a fiscal-year change: company 5869
    # Oct-Dec 2020 is 9M - 6M of the March year and FY - 9M of a calendar year). A derivation wins over a refusal; two
    # derivations of different values are refused (never a defect blank beside a served cell, never two cells)
    by_key: dict[tuple[int, int], dict] = {}
    refs: dict[tuple[int, int], dict] = {}
    conflict: set[tuple[int, int]] = set()

    def refuse(cid, target, reason, detail, a, b):
        k = (cid, target)
        if k in by_key or k in conflict:
            return
        refs.setdefault(
            k,
            {
                "canonical_concept_id": cid,
                "period_id": target,
                "reason": reason,
                "detail": detail,
                "inputs": (a["period_id"], b["period_id"]),
            },
        )

    def keep(cell, a, b):
        k = (cell["canonical_concept_id"], cell["period_id"])
        if k in conflict:
            return
        if k in by_key:
            if by_key[k]["value"] != cell["value"]:
                first = by_key.pop(k)
                conflict.add(k)
                refs[k] = {
                    "canonical_concept_id": k[0],
                    "period_id": k[1],
                    "reason": RECAST_REASON,
                    "detail": f"two year-to-date calendars give {first['value']} and {cell['value']}",
                    "inputs": (a["period_id"], b["period_id"]),
                }
            return
        refs.pop(k, None)
        by_key[k] = cell

    for (cid, _start), g in groups.items():
        lt = line_tags.get(cid, frozenset())
        for big, small in RULES:
            a, b = g.get(big), g.get(small)
            if a is None or b is None:
                continue
            a_end = periods[a["period_id"]][1]
            b_end = periods[b["period_id"]][1]
            target = by_dates.get((b_end + timedelta(days=1), a_end))
            if target is None or (cid, target) in served or (cid, target) in held:
                continue
            if _span(*periods[target][:2]) != "Q1":
                continue
            big_copies = [
                c
                for c in copies.get((cid, a["period_id"]), [])
                if not c.sibling or c.value == Decimal(a["value"])
            ]
            small_copies = [
                c
                for c in copies.get((cid, b["period_id"]), [])
                if not c.sibling or c.value == Decimal(b["value"])
            ]
            pick = pick_pair(big_copies, small_copies, a_end, b_end, filings)
            if pick.reason:
                refuse(cid, target, pick.reason, pick.detail, a, b)
                continue
            ca, cb, basis = pick.big, pick.small, pick.basis
            assert (
                ca is not None and cb is not None
            )  # a pick without a reason is a pair

            def span_name(sp: str) -> str:
                return sp.replace("M9", "9M").replace("H1", "6M")

            what = span_name(big if pick.restated_input == "minuend" else small)
            if pick.restated_in and not ORIGINAL_BASIS_SERVES:
                refuse(
                    cid,
                    target,
                    RECAST_REASON,
                    f"original basis not served (ORIGINAL_BASIS_SERVES off): {what} restated in {pick.restated_in}",
                    a,
                    b,
                )
                continue
            bad = [
                f"the {name} print {c.value} ({c.tag} in {c.accession}) is another line than the served"
                f" {Decimal(cell['value'])} ({served_tags.get((cid, cell['period_id'])) or 'element unknown'})"
                for name, c, cell in (("minuend", ca, a), ("subtrahend", cb, b))
                if line_mismatch(
                    c,
                    Decimal(cell["value"]),
                    served_tags.get((cid, cell["period_id"])),
                    lt,
                )
            ]
            if bad:
                refuse(cid, target, LINE_REASON, "; ".join(bad), a, b)
                continue
            note = (
                f"{LABEL}: {big} {ca.value} ({ca.accession}) - {small} {cb.value} ({cb.accession}),"
                f" one vintage: {basis} ({RULE_ID}; accessions {ca.accession}, {cb.accession})"
            )
            cell: dict[str, Any] = {
                "canonical_concept_id": cid,
                "period_id": target,
                "value": ca.value - cb.value,
                "value_source": LABEL,
                "source_fact_ids": sorted(set(ca.fact_ids) | set(cb.fact_ids)),
                "source_value_ids": sorted(set(ca.value_ids) | set(cb.value_ids)),
                "serve_note": note,
                "_scaled": False,
                "_derived_quarter": True,
                "_vintage_basis": basis,
                "_vintage_accessions": (ca.accession, cb.accession),
                # (input period id, served value, the print used): the residual check's inputs
                "_inputs": (
                    (a["period_id"], Decimal(str(a["value"])), ca.value),
                    (b["period_id"], Decimal(str(b["value"])), cb.value),
                ),
            }
            if pick.restated_in:
                cell["_original_basis"] = (what, pick.restated_in)
                cell["serve_note"] += (
                    f"; {ORIGINAL_BASIS}: {what} restated in {pick.restated_in}"
                )
                # the single-vintage fallback, used only when this quarter's residual does not verify
                fb = pick_recast_pair(big_copies, small_copies, a_end, b_end, filings)
                fa, fbs = fb.big, fb.small
                if (
                    fb.pair is not None
                    and fa is not None
                    and fbs is not None
                    and not any(
                        line_mismatch(
                            c,
                            Decimal(x["value"]),
                            served_tags.get((cid, x["period_id"])),
                            lt,
                        )
                        for c, x in ((fa, a), (fbs, b))
                    )
                ):
                    cell["_fallback"] = {
                        **{
                            k: v
                            for k, v in cell.items()
                            if k not in ("_original_basis", "_fallback")
                        },
                        "value": fa.value - fbs.value,
                        "source_fact_ids": sorted(set(fa.fact_ids) | set(fbs.fact_ids)),
                        "source_value_ids": sorted(
                            set(fa.value_ids) | set(fbs.value_ids)
                        ),
                        "serve_note": (
                            f"{LABEL}: {big} {fa.value} ({fa.accession}) - {small} {fbs.value} ({fbs.accession}),"
                            f" one vintage: {fb.basis} ({RULE_ID}; accessions {fa.accession}, {fbs.accession});"
                            f" {RECAST_BASIS}: the original basis ({what} restated in {pick.restated_in}) did not"
                            " verify"
                        ),
                        "_vintage_basis": fb.basis,
                        "_vintage_accessions": (fa.accession, fbs.accession),
                        "_recast_basis": (fa.accession, fbs.accession),
                        "_inputs": (
                            (a["period_id"], Decimal(str(a["value"])), fa.value),
                            (b["period_id"], Decimal(str(b["value"])), fbs.value),
                        ),
                    }
                    fsib = [
                        (span_name(sp), c.tag, c.accession)
                        for sp, c in ((big, fa), (small, fbs))
                        if c.sibling
                    ]
                    if fsib:
                        cell["_fallback"]["_sibling_element"] = fsib[0]
                        cell["_fallback"]["serve_note"] += "; " + "; ".join(
                            f"{SIBLING_ELEMENT}: {w} printed as {t} in {acc}"
                            for w, t, acc in fsib
                        )
            sib = [
                (span_name(sp), c.tag, c.accession)
                for sp, c in ((big, ca), (small, cb))
                if c.sibling
            ]
            if sib:
                cell["_sibling_element"] = sib[0]
                cell["serve_note"] += "; " + "; ".join(
                    f"{SIBLING_ELEMENT}: {w} printed as {t} in {acc}"
                    for w, t, acc in sib
                )
            keep(cell, a, b)
    out = list(by_key.values())
    if refused is not None:
        refused.extend(refs.values())
    return out


def _grain_q(start: date, end: date) -> str | None:
    return "Q" if _span(start, end) == "Q1" else None


def add_derived_quarters(
    cells: list[dict],
    stats: dict[str, Any],
    concept_info: dict[int, tuple[str, str]],
    periods: dict[int, tuple[date, date, str]],
    copies: dict[tuple[int, int], list[Copy]] | None = None,
) -> int:
    """Adds the derived quarters to `cells`; a quarter refused for want of a same-vintage pair is held with its reason
    (stats["held"], and its blank row is replaced by a reasoned defect blank), never served from mixed inputs."""
    refused: list[dict] = []
    new = derive_quarters(cells, stats, concept_info, periods, copies, refused)
    new, unverified = residual_check(
        new, cells, periods, getattr(copies, "stated", None)
    )
    refused.extend(unverified)
    by_reason: dict[str, int] = defaultdict(int)
    for r in refused:
        by_reason[r["reason"]] += 1
    stats["derived_quarters_refused"] = dict(by_reason)
    stats["derived_quarters_refused_mixed_vintage"] = by_reason.get(HOLD_REASON, 0)
    by_basis: dict[str, int] = defaultdict(int)
    for c in new:
        by_basis[c["_vintage_basis"]] += 1
    stats["derived_quarters_by_basis"] = dict(by_basis)
    stats["derived_quarters_sibling_element"] = [
        {
            "canonical_concept_id": c["canonical_concept_id"],
            "period_id": c["period_id"],
            "element": c["_sibling_element"][1],
            "accession": c["_sibling_element"][2],
        }
        for c in new
        if c.get("_sibling_element")
    ]
    stats["derived_quarters_original_basis"] = [
        {
            "canonical_concept_id": c["canonical_concept_id"],
            "period_id": c["period_id"],
            "restated": c["_original_basis"][0],
            "restated_in": c["_original_basis"][1],
        }
        for c in new
        if c.get("_original_basis")
    ]
    stats["derived_quarters_recast_basis"] = [
        {
            "canonical_concept_id": c["canonical_concept_id"],
            "period_id": c["period_id"],
            "accessions": c["_recast_basis"],
        }
        for c in new
        if c.get("_recast_basis")
    ]
    stats["derived_quarters_residual"] = [
        {
            "canonical_concept_id": c["canonical_concept_id"],
            "period_id": c["period_id"],
            "note": c["_residual_note"],
        }
        for c in new
        if c.get("_residual_note")
    ]
    keys = {(c["canonical_concept_id"], c["period_id"]) for c in new} | {
        (r["canonical_concept_id"], r["period_id"]) for r in refused
    }
    if keys:
        stats["blanks"] = [
            b
            for b in stats["blanks"]
            if (b.get("canonical_concept_id"), b.get("period_id")) not in keys
        ]
    why_of = {
        NO_AUTH_REASON: "an input of the quarter has no authoritative print",
        HOLD_REASON: "the next year's comparatives are the only common basis and a recast lies between them",
        RECAST_REASON: "the inputs are printed on no common basis",
        LINE_REASON: "the chosen print of an input is another line than the served input",
        RESIDUAL_REASON: "not yet verified: the original-basis residual is not a stated discontinued amount",
    }
    for r in refused:
        start, end, _ = periods[r["period_id"]]
        stats["held"].append(
            {
                "canonical_concept_id": r["canonical_concept_id"],
                "period_id": r["period_id"],
                "reason": r["reason"],
            }
        )
        stats["blanks"].append(
            {
                "canonical_concept_id": r["canonical_concept_id"],
                "concept_name": concept_info[r["canonical_concept_id"]][0],
                "period_id": r["period_id"],
                "state": "defect",
                "defect_class": "guard_hidden",
                "owner": HOLD_OWNER,
                "reason_code": r["reason"],
                "reason": (
                    f"held by the tag-map mapper: {why_of[r['reason']]} ({r['detail']}), so the quarter is not"
                    f" derived ({RULE_ID})"
                ),
                "rule_id": RULE_ID,
                "period_start": start,
                "period_end": end,
                "grain": _grain_q(start, end),
            }
        )
    if not new:
        return 0
    cells.extend(new)
    stats["derived_quarters"] = len(new)
    return len(new)


def copies_from_rows(
    rows: list[tuple],
    tag_rows: dict[tuple[str | None, str], list[tuple[int, int, date, date | None]]],
    served_tags: dict[tuple[int, int], dict[tuple[str | None, str], int]] | None = None,
) -> dict[tuple[int, int], list[Copy]]:
    """Group fact rows into per-input copies. Pure.

    rows: (taxonomy, tag, period_id, value, fact_id, accession, filed, form, period_of_report, period_end[,
    is_authoritative]); a row whose is_authoritative is False is dropped unread (hard filter, ruling 2026-12-26 (a)).
    tag_rows: (taxonomy, tag) -> [(canonical_concept_id, sign, era_from, era_to)] of the concept rows (scale 1).
    served_tags: (canonical_concept_id, period_id) -> {(taxonomy, tag): sign} of the tag the served input itself was
    read from (any era: it IS the input's line).
    A map tag counts for a concept only where its row's era holds the filing's period of report or the input's end
    (the per-filing tag era of company_tag_map._filing_in_era), a 10-Q's print within TENQ_ERA_SLACK of the era (rule
    2, company_tag_map._tenq_in_era). One copy per filing: a filing printing two different values for one input
    (two tags, two units) gives no copy."""
    served_tags = served_tags or {}
    by_tag: dict[tuple[str | None, str], list[tuple[int, int, int]]] = defaultdict(list)
    for (cid, pid), tags in served_tags.items():
        for k, sign in tags.items():
            by_tag[k].append((cid, pid, sign))
    per: dict[tuple[int, int, str], dict] = {}

    def add(cid, period_id, sign, value, fact_id, acc, filed, form, por, auth, tag):
        v = Decimal(sign) * Decimal(value)
        k = (cid, period_id, acc)
        cur = per.setdefault(
            k,
            {
                "copy": Copy(
                    acc,
                    filed,
                    form,
                    por,
                    v,
                    (fact_id,),
                    periodic=form in PERIODIC_FORMS_DOMESTIC,
                ),
                "values": set(),
                "auth": False,
                "tags": set(),
            },
        )
        cur["values"].add(v)
        cur["tags"].add(tag)
        cur["auth"] = cur["auth"] or auth

    for row in rows:
        taxonomy, tag, period_id, value, fact_id, acc, filed, form, por, end = row[:10]
        auth = bool(row[10]) if len(row) > 10 else True
        if not auth:
            continue
        periodic = form in PERIODIC_FORMS_DOMESTIC
        if not periodic and not form.startswith("8-K"):
            continue
        hits: set[tuple[int, int]] = set()
        for cid, sign, era_from, era_to in tag_rows.get((taxonomy, tag), ()):
            in_era = (
                por is not None and era_holds(era_from, era_to, por)
            ) or era_holds(era_from, era_to, end)
            if not in_era and form.startswith("10-Q"):
                hi = era_to + TENQ_ERA_SLACK if era_to else date.max
                in_era = era_from - TENQ_ERA_SLACK <= end <= hi
            if in_era:
                hits.add((cid, sign))
        for cid, pid, sign in by_tag.get((taxonomy, tag), ()):
            if pid == period_id:
                hits.add((cid, sign))
        for cid, sign in hits:
            add(cid, period_id, sign, value, fact_id, acc, filed, form, por, auth, tag)
    out: dict[tuple[int, int], list[Copy]] = defaultdict(list)
    for (cid, period_id, _acc), d in per.items():
        # a non-periodic (8-K) print is kept even when ambiguous: it only ever witnesses a recast
        if len(d["values"]) == 1 or not d["copy"].periodic:
            one_tag = next(iter(d["tags"])) if len(d["tags"]) == 1 else None
            out[(cid, period_id)].append(
                replace(d["copy"], trusted=d["auth"], tag=one_tag)
            )
    return dict(out)


def merge_served_copies(
    copies: dict[tuple[int, int], list[Copy]],
    served: dict[tuple[int, int], Copy],
) -> dict[tuple[int, int], list[Copy]]:
    """Add each served input as a copy of its own filing (a sum whose parts come from one filing, an fsn_xbrl custom
    line), then keep ONE copy per filing: a filing whose copies (fact rows, fsn rows, the served input) disagree gives
    no copy at all (which print is the input's would be a guess). Pure."""
    out: dict[tuple[int, int], list[Copy]] = {}
    for key in set(copies) | set(served):
        group: dict[str, list[Copy]] = defaultdict(list)
        for c in copies.get(key, []):
            group[c.accession].append(c)
        if key in served:
            group[served[key].accession].append(served[key])
        # a full copy (core.fact, any rule) is kept over the same filing's own fsn print (rule 2 only)
        out[key] = [
            min(cs, key=lambda c: c.own_print)
            for cs in group.values()
            if len({c.value for c in cs}) == 1
        ]
    return out


def tag_rows_from_map(
    map_rows,
) -> dict[tuple[str | None, str], list[tuple[int, int, date, date | None]]]:
    """(taxonomy, tag) -> [(canonical_concept_id, sign, era_from, era_to)] of the 'concept' rows. Pure. A tag mapped
    with both signs is dropped (which sign a copy carries would be a guess); a concept with any scaled row (a
    filing-checked override) is dropped (its copies are not in served units)."""
    signs: dict[tuple[str | None, str], set[int]] = defaultdict(set)
    tag_rows: dict[tuple[str | None, str], list[tuple[int, int, date, date | None]]] = (
        defaultdict(list)
    )
    scaled: set[int] = set()
    for r in map_rows:
        if r.decision != "concept" or r.tag is None or r.canonical_concept_id is None:
            continue
        if r.scale != 1:
            scaled.add(r.canonical_concept_id)
            continue
        signs[(r.taxonomy, r.tag)].add(int(r.sign or 1))
        tag_rows[(r.taxonomy, r.tag)].append(
            (r.canonical_concept_id, int(r.sign or 1), r.era_from, r.era_to)
        )
    return {
        k: kept
        for k, v in tag_rows.items()
        if len(signs[k]) == 1 and (kept := [x for x in v if x[0] not in scaled])
    }


_QTRS = {"Q1": 1, "H1": 2, "M9": 3, "FY": 4}


def _unit_sign(served: Decimal, stored: Decimal) -> int | None:
    if stored == 0 or served == 0:
        return 1 if served == stored else None
    if served == stored:
        return 1
    if served == -stored:
        return -1
    return None  # scaled or a sum: not a single-line copy


# the own-period filing of a year-to-date input of this many quarters: the 10-K closes the year, a 10-Q the interim
OWN_FORMS = {
    4: ("10-K", "10-K/A", "10-KT", "10-KT/A"),
    3: ("10-Q", "10-Q/A"),
    2: ("10-Q", "10-Q/A"),
    1: ("10-Q", "10-Q/A"),
}


def own_print_units(
    name: str,
    auth_units: set[str],
    served_uom: str | None = None,
    currency: str | None = None,
) -> set[str]:
    """The units an own print of an input may carry. Pure. The units of the input's authoritative copies (and of a
    served fsn line); when the input has no authoritative copy at all (every copy non-authoritative, e.g. a rounding
    conflict: company 2003 FY2024 ShareBasedCompensation 38,459K in its 10-K, 38.5M in the next one), a money concept's
    unit is the company's reporting `currency` (common/reporting_currency, the 0149/0150 detector: company_currency); an
    unknown currency gives no unit, so no own print and the quarter holds no_authoritative_input. A known currency that
    conflicts with the input's units also gives none (Dhairya 2026-12-26). The non-authoritative row's own unit is never
    read. A per-share or share concept without an authoritative copy gets no unit (no own print)."""
    units = set(auth_units)
    if served_uom:
        units.add(served_uom)
    money = (
        bool(name)
        and unit_class(name) == unit_class(_base(name) + "_resolved") == "money"
    )
    if not units:
        return {currency} if money and currency else set()
    if money and currency and currency.upper() not in {str(u).upper() for u in units}:
        return set()  # the input's unit conflicts with the reporting currency
    return units


def known_currency(non_usd: str | None, anchor_uoms) -> str | None:
    """The company's reporting currency, else None (unknown). Pure. non_usd: reporting_currencies' corroborated non-USD code;
    anchor_uoms: the latest annual report's anchor-fact units (reporting_currencies with_units). USD only when the anchors carry
    USD and no other currency."""
    from scrooner_pipeline.common.reporting_currency import currency_of_uom

    if non_usd:
        return non_usd.upper()
    found = {c for c in (currency_of_uom(u) for u in anchor_uoms or ()) if c}
    return "USD" if found == {"USD"} else None


def company_currency(conn, company_id: int) -> str | None:
    """The company's reporting currency (two read-only queries of common/reporting_currency), else None."""
    from scrooner_pipeline.common.reporting_currency import reporting_currencies

    non_usd = reporting_currencies(conn, [company_id]).get(company_id)
    units = reporting_currencies(conn, [company_id], with_units=True).get(
        company_id, set()
    )
    return known_currency(non_usd, units)


def own_print_copies(
    rows: list[tuple],
    wanted: dict[tuple[int, int], dict],
) -> dict[tuple[int, int], list[Copy]]:
    """The original filing's own XBRL prints (fsn.value) of the inputs, as rule-2-only copies. Pure.

    rows: (accession, tag, ddate, qtrs, value, dcml, fsn.value id, uom) of cell_rules.AUTHORITY_FSN_SQL (undimensioned,
    no co-registrant). wanted: (concept, period) -> {"filings": {accession: Filing} (the input's own-period filings),
    "tags": {tag: sign}, "qtrs": n, "ends": {ddate, ...} (the end and its FSN month-end matches), "units": {uom}}. A
    print counts only for an own-period filing of the input, a wanted tag, the same duration and end, and a unit of the
    input's authoritative copies (compared case-blind: core.unit 'usd' is fsn 'USD'); one copy per filing (a filing printing
    two values gives none)."""
    per: dict[tuple[int, int, str], dict] = {}
    for acc, tag, ddate, qtrs, value, _dcml, vid, uom in rows:
        for key, w in wanted.items():
            f = w["filings"].get(acc)
            if (
                f is None
                or (tag not in w["tags"] and tag not in w.get("siblings", {}))
                or qtrs != w["qtrs"]
                or ddate not in w["ends"]
            ):
                continue
            # core.unit names are lower case ('usd'), fsn.value.uom upper case ('USD'): one unit compared case-blind
            if str(uom or "").upper() not in {str(u).upper() for u in w["units"]}:
                continue
            sibling = tag not in w["tags"]
            v = Decimal((w["tags"] if not sibling else w["siblings"])[tag]) * Decimal(
                value
            )
            d = per.setdefault(
                (key[0], key[1], acc),
                {
                    "copy": Copy(
                        acc,
                        f.filed,
                        f.form,
                        f.por,
                        v,
                        (),
                        (vid,),
                        own_print=True,
                        tag=tag,
                    ),
                    "values": set(),
                    "mapped": False,
                },
            )
            d["values"].add(v)
            d["mapped"] = d["mapped"] or not sibling
            if not sibling:
                d["copy"] = replace(d["copy"], tag=tag)
    out: dict[tuple[int, int], list[Copy]] = defaultdict(list)
    for (cid, pid, _acc), d in per.items():
        if len(d["values"]) == 1:
            out[(cid, pid)].append(replace(d["copy"], sibling=not d["mapped"]))
    return dict(out)


STATED_SQL = """
select f.period_id, c.tag, f.value, fl.accession_number, u.unit_name
from core.fact f
join core.concept c on c.id = f.concept_id
join core.filing fl on fl.id = f.filing_id
join core.unit u on u.id = f.unit_id
where f.company_id = %s and c.tag = any(%s) and f.period_id = any(%s) and f.filing_id = any(%s)
  and f.is_authoritative and not f.is_derived
  and not exists (
      select 1 from core.filing_registrant r
      where r.accession_number = fl.accession_number and r.company_id = f.company_id
        and r.role in ('co_registrant', 'quarantined'))
"""


def stated_from_rows(
    rows: list[tuple],
    wanted: dict[tuple[int, int], tuple[dict[str, int], frozenset[str]]],
) -> dict[tuple[int, int], list[Stated]]:
    """Group STATED_SQL rows (period_id, tag, value, accession, unit) into the stated discontinued amounts of each
    wanted input: (concept, period id) -> (element -> sign, the units of the input's authoritative copies, lower case). A
    row in another unit is never read. Pure."""
    out: dict[tuple[int, int], list[Stated]] = defaultdict(list)
    for pid, tag, value, acc, unit in rows:
        for (cid, wpid), (els, units) in wanted.items():
            if wpid != pid or tag not in els or (unit or "").lower() not in units:
                continue
            out[(cid, pid)].append(Stated(Decimal(els[tag]) * Decimal(value), tag, acc))
    return dict(out)


def load_stated(
    cur, company_id, inputs, concept_info, filing_ids, copies, units_by_fact
) -> dict[tuple[int, int], list[Stated]]:
    """The stated discontinued amounts of the inputs' periods (one indexed read): authoritative core.fact prints of the
    data point's tag-library element (concept_discontinued), in a unit of the input's own authoritative copies."""
    from scrooner_pipeline.mapper import concept_discontinued

    wanted: dict[tuple[int, int], tuple[dict[str, int], frozenset[str]]] = {}
    for c in inputs:
        key = (c["canonical_concept_id"], c["period_id"])
        els = concept_discontinued.elements((concept_info.get(key[0]) or ("",))[0])
        units = frozenset(
            units_by_fact[i].lower()
            for cp in copies.get(key, [])
            for i in cp.fact_ids
            if i in units_by_fact and units_by_fact[i]
        )
        if els and units:
            wanted[key] = (els, units)
    if not wanted or not filing_ids:
        return {}
    cur.execute(
        STATED_SQL,
        (
            company_id,
            sorted({t for els, _ in wanted.values() for t in els}),
            sorted({k[1] for k in wanted}),
            filing_ids,
        ),
    )
    return stated_from_rows(cur.fetchall(), wanted)


def load_ytd_copies(
    conn, company_id: int, map_rows, cells: list[dict], concept_info, periods
) -> dict[tuple[int, int], list[Copy]]:
    """Every print of each year-to-date input a derived quarter could use:
    (a) authoritative core.fact prints of the concept's mapped tags (tag era as company_tag_map) and of the element the
        served input was read from;
    (b) fsn.value prints (undimensioned, no co-registrant, iprx 0) of the custom element a served fsn_xbrl input was
        read from;
    (c) the served input itself when all its parts come from one filing and every core.fact it cites is authoritative;
    (d) for the original pair only: the input's OWN-PERIOD filing's own fsn.value print of a mapped or served element
        (same accession, end and duration, undimensioned, no co-registrant, a unit of own_print_units),
        read through cell_rules.AUTHORITY_FSN_SQL, the authority gate's route for a print whose core.fact row is not
        authoritative.
    A core.fact row with is_authoritative = false is never read: every core.fact read here filters it (ruling 2026-12-26
    (a); a served input citing such a row gives neither a copy nor an element). Filings in which the company is only a
    co-registrant (or quarantined) are excluded, as in company_tag_map._load_fact_vintages. A handful of indexed reads
    per company."""
    from scrooner_pipeline.common.company_filings import HAS_FACT, core_filings_cte
    from scrooner_pipeline.common.fsn_dates import fsn_end_matches, nearest_month_ends
    from scrooner_pipeline.mapper.cell_rules import AUTHORITY_FSN_SQL

    tag_rows = tag_rows_from_map(map_rows)
    inputs = [
        c
        for c in cells
        if c["period_id"] in periods
        and periods[c["period_id"]][2] != "instant"
        and _span(*periods[c["period_id"]][:2]) in _QTRS
        and (c.get("source_fact_ids") or c.get("source_value_ids"))
    ]
    if not inputs:
        return {}
    fids = sorted({f for c in inputs for f in c.get("source_fact_ids") or ()})
    vids = sorted({v for c in inputs for v in c.get("source_value_ids") or ()})
    with conn.cursor() as cur:
        cur.execute(
            "with "
            + core_filings_cte("co.id = %s", HAS_FACT)
            + " select id, accession, form, filed, period from company_core_filings",
            (company_id,),
        )
        frows = cur.fetchall()
        filing_ids = [r[0] for r in frows]
        filings = tuple(Filing(r[1], r[2], r[3], r[4]) for r in frows)
        fmeta: dict[int, tuple] = {}
        if fids:
            cur.execute(
                """
                select f.id, c.taxonomy, c.tag, f.value, fl.accession_number, fl.filing_date, fl.form,
                       fl.period_of_report
                from core.fact f join core.concept c on c.id = f.concept_id join core.filing fl on fl.id = f.filing_id
                where f.id = any(%s) and f.is_authoritative
                """,
                (fids,),
            )
            fmeta = {r[0]: r[1:] for r in cur.fetchall()}
        vmeta: dict[int, tuple] = {}
        if vids:
            cur.execute(
                """
                select v.id, v.tag_id, v.value, v.uom, fl.accession, fl.filed, fl.form, fl.period, t.tag
                from fsn.value v join fsn.filing fl on fl.id = v.filing_id join fsn.tag t on t.id = v.tag_id
                where v.id = any(%s)
                """,
                (vids,),
            )
            vmeta = {r[0]: r[1:] for r in cur.fetchall()}
        # (c) the served input as its own filing's copy; (a) the element it was read from
        served: dict[tuple[int, int], Copy] = {}
        served_tags: dict[tuple[int, int], dict[tuple[str | None, str], int]] = {}
        served_line: dict[tuple[int, int], str] = {}
        served_uom: dict[tuple[int, int], str] = {}
        fsn_tags: dict[tuple[int, str], list[tuple[int, int, int]]] = defaultdict(list)
        for c in inputs:
            key = (c["canonical_concept_id"], c["period_id"])
            fs: list[Any] = [fmeta.get(f) for f in c.get("source_fact_ids") or ()]
            vs: list[Any] = [vmeta.get(v) for v in c.get("source_value_ids") or ()]
            if None in fs or None in vs:
                continue  # a cited fact that is not authoritative (unread) or missing: neither a copy nor an element
            accs = {m[3] for m in fs} | {m[3] for m in vs}
            if len(accs) == 1:
                m = (fs or vs)[0]
                served[key] = Copy(
                    m[3],
                    m[4],
                    m[5],
                    m[6],
                    Decimal(c["value"]),
                    tuple(c.get("source_fact_ids") or ()),
                    tuple(c.get("source_value_ids") or ()),
                    tag=(
                        fs[0][1]
                        if len(fs) == 1 and not vs
                        else vs[0][7]
                        if len(vs) == 1 and not fs
                        else None
                    ),
                )
            if len(fs) == 1 and not vs:
                sign = _unit_sign(Decimal(c["value"]), Decimal(fs[0][2]))
                served_line[key] = fs[0][1]
                if sign is not None:
                    served_tags.setdefault(key, {})[(fs[0][0], fs[0][1])] = sign
            if len(vs) == 1 and not fs and vs[0][1] is not None:
                served_line[key] = vs[0][7]
                served_uom[key] = vs[0][2]
                sign = _unit_sign(Decimal(c["value"]), Decimal(vs[0][1]))
                if sign is not None:
                    fsn_tags[(vs[0][0], vs[0][2])].append((key[0], key[1], sign))
        tags = sorted(
            {t for _, t in tag_rows} | {t for d in served_tags.values() for _, t in d}
        )
        rows: list[tuple] = []
        units_by_fact: dict[int, str] = {}
        pids = sorted({c["period_id"] for c in inputs})
        if tags and filing_ids:
            cur.execute("select id from core.concept where tag = any(%s)", (tags,))
            concept_ids = [r[0] for r in cur.fetchall()]
            if concept_ids:
                # (company_id, concept_id, period_id) index; the company's filings by the shared rule
                cur.execute(
                    """
                    select c.taxonomy, c.tag, f.period_id, f.value, f.id, fl.accession_number, fl.filing_date,
                           fl.form, fl.period_of_report, p.end_date, u.unit_name
                    from core.fact f
                    join core.concept c on c.id = f.concept_id
                    join core.period p on p.id = f.period_id
                    join core.filing fl on fl.id = f.filing_id
                    join core.unit u on u.id = f.unit_id
                    where f.company_id = %s and f.concept_id = any(%s) and f.period_id = any(%s)
                      and f.filing_id = any(%s)
                      and f.is_authoritative  -- the ONLY authority filter of this read: no flag is returned
                      and not f.is_derived
                      and not exists (
                          select 1 from core.filing_registrant r
                          where r.accession_number = fl.accession_number and r.company_id = f.company_id
                            and r.role in ('co_registrant', 'quarantined'))
                    """,
                    (company_id, concept_ids, pids, filing_ids),
                )
                for r in cur.fetchall():
                    rows.append(r[:10])
                    units_by_fact[r[4]] = r[10]
        copies = copies_from_rows(rows, tag_rows, served_tags)
        # (b) every filing's print of a custom line, series index (company_id, tag_id, ddate, qtrs) where dim_id = 0
        if fsn_tags:
            cur.execute(
                """
                select v.id, v.tag_id, v.uom, v.ddate, v.qtrs, v.value, fl.accession, fl.filed, fl.form, fl.period, t.tag
                from fsn.value v join fsn.filing fl on fl.id = v.filing_id join fsn.tag t on t.id = v.tag_id
                where v.company_id = %s and v.tag_id = any(%s) and v.dim_id = 0 and v.iprx = 0 and v.coreg = ''
                  and v.qtrs between 1 and 4 and v.value is not null
                """,
                (company_id, sorted({t for t, _ in fsn_tags})),
            )
            fsn_rows: dict[tuple[int, int, str], dict] = {}
            for (
                vid,
                tag_id,
                uom,
                ddate,
                qtrs,
                value,
                acc,
                filed,
                form,
                por,
                tag,
            ) in cur.fetchall():
                if form not in PERIODIC_FORMS_DOMESTIC:
                    continue
                for cid, pid, sign in fsn_tags.get((tag_id, uom), ()):
                    start, end, _ = periods[pid]
                    if _QTRS.get(
                        _span(start, end) or ""
                    ) != qtrs or not fsn_end_matches(ddate, end):
                        continue
                    v = Decimal(sign) * Decimal(value)
                    d = fsn_rows.setdefault(
                        (cid, pid, acc),
                        {
                            "copy": Copy(acc, filed, form, por, v, (), (vid,), tag=tag),
                            "values": set(),
                        },
                    )
                    d["values"].add(v)
            for (cid, pid, _acc), d in fsn_rows.items():
                if len(d["values"]) == 1:
                    copies.setdefault((cid, pid), []).append(d["copy"])
        # (d) the own-period filing's own print, for the original pair
        wanted: dict[tuple[int, int], dict] = {}
        currency_box: dict[str, str | None] = {}
        for c in inputs:
            key = (c["canonical_concept_id"], c["period_id"])
            start, end, _ = periods[c["period_id"]]
            q = _QTRS[str(_span(start, end))]
            own = {
                f.accession: f
                for f in filings
                if f.form in OWN_FORMS[q]
                and f.por is not None
                and abs((f.por - end).days) <= OWN_PERIOD_DAYS
            }
            cname = (concept_info.get(key[0]) or ("",))[0]
            if (
                "currency" not in currency_box
            ):  # read once per company, only when an own print is wanted
                currency_box["currency"] = company_currency(conn, company_id)
            units = own_print_units(
                cname,
                {
                    units_by_fact[i]
                    for cp in copies.get(key, [])
                    for i in cp.fact_ids
                    if i in units_by_fact
                },
                served_uom.get(key),
                currency_box["currency"],
            )
            if not own or not units:
                continue
            signs: dict[str, int] = {}
            for (_tx, tag), rows_ in tag_rows.items():
                for cid, sign, era_from, era_to in rows_:
                    if cid != key[0]:
                        continue
                    if any(
                        era_holds(era_from, era_to, f.por)
                        or era_holds(era_from, era_to, end)
                        or (
                            f.form.startswith("10-Q")
                            and era_from - TENQ_ERA_SLACK
                            <= end
                            <= (era_to + TENQ_ERA_SLACK if era_to else date.max)
                        )
                        for f in own.values()
                    ):
                        signs[tag] = sign
            for (_tx, tag), sign in served_tags.get(key, {}).items():
                signs.setdefault(tag, sign)
            # condition (a): only the tag library's listed siblings of a mapped element, signed as that element
            sib_signs: dict[str, int] = {}
            for tag, sign in signs.items():
                for sib in concept_siblings.siblings(cname, tag):
                    if sib not in signs:
                        sib_signs[sib] = sign if sib_signs.get(sib, sign) == sign else 0
            sib_signs = {t: sg for t, sg in sib_signs.items() if sg}
            if signs:
                wanted[key] = {
                    "filings": own,
                    "tags": signs,
                    "siblings": sib_signs,
                    "qtrs": q,
                    "ends": {end} | nearest_month_ends(end),
                    "units": units,
                }
        if wanted:
            cur.execute(
                AUTHORITY_FSN_SQL,
                {
                    "acc": sorted({a for w in wanted.values() for a in w["filings"]}),
                    "tags": sorted(
                        {
                            t
                            for w in wanted.values()
                            for t in (*w["tags"], *w["siblings"])
                        }
                    ),
                    "ends": sorted({e for w in wanted.values() for e in w["ends"]}),
                },
            )
            for key, cs in own_print_copies(cur.fetchall(), wanted).items():
                copies.setdefault(key, []).extend(cs)
        stated = load_stated(
            cur, company_id, inputs, concept_info, filing_ids, copies, units_by_fact
        )
    out = YtdCopies(merge_served_copies(copies, served))
    out.filings = filings
    out.stated = stated
    line_tags: dict[int, set[str]] = {}
    for (_tx, tag), rows_ in tag_rows.items():
        for cid, *_r in rows_:
            line_tags.setdefault(cid, set()).add(tag)
    out.line_tags = {k: frozenset(v) for k, v in line_tags.items()}
    out.served_tags = served_line
    return out
