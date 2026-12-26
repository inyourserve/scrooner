"""X232: every shown share count is on the company's LATEST split basis; per-share values stay as printed.

Why this is a serving step: the resolver re-bases share counts (X142), but the value a cell serves is what
canonical_fact holds, which is the count as the filing printed it until the company is re-written. So NVDA FY2022
basic showed 2,496,000,000 under a split_rebased badge, NFLX showed pre-2025 counts beside post-split ones, and
quarter cells (which have no resolver row at all) were never re-based.

Rules (Dhairya 2026-12-25; founder 2026-11-17 "EPS is never derived"):
- A share count = the filed value x the product of every split reported after the filing that printed it, badge
  derived:split_rebased(<ratio>, <first filing on the new basis>).
- EPS and DPS keep the printed value. A value from a filing made before a split carries the badge
  as_printed:pre-split basis (split <ratio> reported from <date>).
- Never twice: the source filing is the LATEST filing that prints exactly the shown value for the period, so a value
  restated by a post-split filing has factor 1; a value the current resolver row already holds re-based is left.
- A share count that cannot be tied to a filing, or whose converted value disagrees with the latest filing's
  restated column, is OPEN with the reason: never a guess.

Split events come from corporate_actions/share_basis.py (two kinds of filing evidence per event, ratio facts,
filed pairs and share-count steps), not from a vendor and not from the resolver's per-row text, which also reads
filer units errors as splits (WRB 1/667).
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

SHARE_TAGS: dict[str, frozenset[str]] = {
    "weighted_basic_shares": frozenset(
        {
            "WeightedAverageNumberOfSharesOutstandingBasic",
            "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
        }
    ),
    "weighted_diluted_shares": frozenset(
        {
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
        }
    ),
    "shares_outstanding": frozenset({"CommonStockSharesOutstanding"}),
}
PER_SHARE_TAGS: dict[str, frozenset[str]] = {
    "basic_eps": frozenset(
        {"EarningsPerShareBasic", "EarningsPerShareBasicAndDiluted"}
    ),
    "diluted_eps": frozenset(
        {"EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"}
    ),
    "dividends_per_share": frozenset(
        {
            "CommonStockDividendsPerShareDeclared",
            "CommonStockDividendsPerShareCashPaid",
        }
    ),
}
DATA_POINTS = frozenset(SHARE_TAGS) | frozenset(PER_SHARE_TAGS)

SPLIT_STEP_PREFIX = "derived:split_rebased("
PRE_SPLIT_PREFIX = "as_printed:pre-split basis (split "
# a later filing's restated count is rounded (NFLX 2014: 7:1 print in millions x 10)
RESTATED_TOLERANCE = Decimal("0.02")
# days between a period's start and end that make a fiscal year / a quarter
FY_DAYS, Q_DAYS = (300, 400), (60, 120)

UNVERIFIED = "split_basis_unverified"
CONFLICT = "split_basis_conflict"
REVIEW = "split_basis_review"
UNSTATED = "pre_split_basis_unstated"
# Dhairya 2026-12-26: a shown share count of a listed company that is zero, negative or below 10^4 is held, not repaired
IMPLAUSIBLE = "share_count_implausible"
MIN_LISTED_SHARES = Decimal(10000)
# a filer tags thousands on the face while a note of the same filing tags the count (DDOG FY2017-18, R71)
NOTE_BADGE = "as_printed:note {page} (face XBRL scale error)"
# the OPEN reasons under which no metric may use the filed count or per-share value (mapper/shown_source.py)
HELD_INPUT_REASONS = (
    "split_basis_[a-z]+",
    UNSTATED,
    "pre_spin_nominal_shares",
    "filer_xbrl_value_differs",
    IMPLAUSIBLE,
)

# one part of a derived cell: `[-]tag[dims]=value@accession#R<page>` (top100_coverage.record_derived_parts)
_PART = re.compile(
    r"^\s*(-?).*=(-?[0-9]+(?:\.[0-9]+)?)@(\d{10}-\d{2}-\d{6})(?:#\S*)?\s*$"
)

# X236 (Dhairya 2026-12-26): a share count whose XBRL value is not the number the filing's face prints
NOMINAL = "pre_spin_nominal_shares"
FACE_DIFFERS = "filer_xbrl_value_differs"
SCALE_PREFIX = "as_printed:filer XBRL scale corrected x"
EXACT_SCALES = (Decimal(1000), Decimal(1000000))
NOMINAL_MAX = Decimal(
    1000
)  # a listed company with 1,000 shares or fewer: a shell before its spin-off
FACE_CSV = (
    Path(__file__).resolve().parents[4]
    / "data-team/tags/line_map/rules/share_face_values.csv"
)


@dataclass(frozen=True)
class Face:
    """One filing-read cell: the XBRL value served for it and the value the filing's face prints."""

    xbrl: Decimal
    face: Decimal
    accession: str
    note_page: str = ""  # the report page of an undimensioned note fact of the same filing that states the value


def load_faces(path: Path = FACE_CSV) -> dict[tuple[str, str, str], Face]:
    with path.open(newline="") as f:
        return {
            (r["ticker"], r["data_point"], r["period_end"]): Face(
                Decimal(r["xbrl_value"]),
                Decimal(r["face_value"]),
                r["accession"],
                r.get("note_page") or "",
            )
            for r in csv.DictReader(f)
        }


def apply_faces(
    rows: Iterable[dict[str, Any]],
    faces: Mapping[tuple[str, str, str], Face],
    companies: Mapping[int, Company],
) -> dict[str, int]:
    """X236, in place, before the split step. Only a shown cell still holding the XBRL value of the table row: face =
    XBRL x exactly 10^3 or 10^6 (or its inverse) -> the face value with a badge naming the correction; face = XBRL and
    nominal -> OPEN pre_spin_nominal_shares; any other difference -> OPEN. A corrected row is marked so the split
    step leaves it."""
    counts: dict[str, int] = {}
    for r in rows:
        f = faces.get((str(r.get("ticker")), r["data_point"], str(r.get("period_end"))))
        if (
            f is None
            or r.get("display") != "SHOWN_VALUE"
            or _dec(r.get("shown_value")) != f.xbrl
        ):
            continue
        scale = next(
            (k for k in EXACT_SCALES if f.face == f.xbrl * k or f.xbrl == f.face * k),
            None,
        )
        if f.face == f.xbrl and f.xbrl <= NOMINAL_MAX:
            what = NOMINAL
            _open(r, what, f"{f.xbrl} shares in {f.accession} are not the public count")
        elif scale is None and f.note_page and r.get("accession") == f.accession:
            what = "note_served"
            r["_filed_value"] = format(f.xbrl, "f")
            r["shown_value"] = format(f.face, "f")
            r["r_page"] = f.note_page
            r["_badge"] = r["badge"] = NOTE_BADGE.format(page=f.note_page)
        elif scale is None:
            what = FACE_DIFFERS
            _open(
                r,
                what,
                f"XBRL {f.xbrl} and the face of {f.accession} ({f.face}) differ by no exact 10^3 or 10^6",
            )
        else:
            what = "scale_corrected"
            c = companies.get(int(r.get("company_id") or 0))
            filed = c.filing_dates.get(f.accession) if c else None
            if c and c.splits and (filed is None or c.later(filed)):
                what = UNSTATED
                _open(
                    r,
                    what,
                    "a scale correction and a later split: one badge cannot state both",
                )
            else:
                r["_filed_value"] = format(f.xbrl, "f")
                r["shown_value"] = format(f.face, "f")
                r["_badge"] = r["badge"] = f"{SCALE_PREFIX}{scale} ({f.accession})"
        r["_face"] = True
        counts[what] = counts.get(what, 0) + 1
    return counts


@dataclass(frozen=True)
class Split:
    ratio: Fraction
    basis_date: date  # filings made on or after this date are on the new basis
    accession: str  # the first filing evidencing the new basis
    confirmed: bool = True


@dataclass(frozen=True)
class Print:
    """One filed (never derived) fact of a share or per-share tag."""

    tag: str
    start: date | None
    end: date
    value: Decimal
    filing_date: date
    accession: str


@dataclass(frozen=True)
class Company:
    splits: tuple[Split, ...]
    prints: Mapping[date, tuple[Print, ...]]  # by period end
    filing_dates: Mapping[str, date]  # by accession

    def later(self, filed: date, *, confirmed: bool = True) -> list[Split]:
        return sorted(
            (
                s
                for s in self.splits
                if s.confirmed is confirmed and s.basis_date > filed
            ),
            key=lambda s: s.basis_date,
        )

    def factor(self, filed: date) -> Fraction:
        out = Fraction(1)
        for s in self.later(filed):
            out *= s.ratio
        return out


def _decimal_ratio(r: Fraction) -> Decimal:
    return Decimal(r.numerator) / Decimal(r.denominator)


def ratio_text(r: Fraction) -> str:
    return format(_decimal_ratio(r).normalize(), "f")


def _times(v: Decimal, f: Fraction) -> Decimal:
    return (v * f.numerator / f.denominator).quantize(
        Decimal(1), rounding=ROUND_HALF_EVEN
    )


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= RESTATED_TOLERANCE * abs(b)


def _dec(v: Any) -> Decimal | None:
    try:
        return None if v in (None, "") else Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def same_period(row: Mapping[str, Any], p: Print) -> bool:
    """The print is of the row's period: an instant for an instant cell, else a fiscal year or a quarter."""
    grain = row.get("_grain") or (
        "I" if row["data_point"] == "shares_outstanding" else "FY"
    )
    if grain == "I":
        return p.start is None or p.start == p.end
    if p.start is None:
        return False
    days = (p.end - p.start).days
    lo, hi = Q_DAYS if grain == "Q" else FY_DAYS
    return lo <= days <= hi


def period_prints(row: Mapping[str, Any], company: Company) -> list[Print]:
    dp = row["data_point"]
    tags = SHARE_TAGS.get(dp) or PER_SHARE_TAGS[dp]
    end = date.fromisoformat(str(row["period_end"]))
    return [
        p for p in company.prints.get(end, ()) if p.tag in tags and same_period(row, p)
    ]


def source_filing(
    row: Mapping[str, Any], shown: Decimal, prints: list[Print], company: Company
) -> date | None:
    """The filing date whose basis the shown value is on: the latest filing printing exactly that value for the
    period, else the single filing its derivation parts were read from (a class sum, issued less treasury)."""
    hits = [p.filing_date for p in prints if p.value == shown]
    if hits:
        return max(hits)
    total, filed = parts_total(row, company)
    return filed if total == shown else None


def parts_total(
    row: Mapping[str, Any], company: Company
) -> tuple[Decimal | None, date | None]:
    """The signed sum of the row's derivation parts and the filing date of their one filing, or (None, None). The parts
    state the basis of a shown value only when they reproduce it: a value already re-based keeps its pre-split parts."""
    raw = [p for p in str(row.get("parts") or "").split(";") if p.strip()]
    got = [m for m in (_PART.match(p) for p in raw) if m]
    if not raw or len(got) != len(raw) or len({m.group(3) for m in got}) != 1:
        return None, None
    total = sum(
        (Decimal(m.group(2)) * (-1 if m.group(1) else 1) for m in got), Decimal(0)
    )
    return total, company.filing_dates.get(got[0].group(3))


def _open(row: dict[str, Any], code: str, why: str) -> None:
    row["display"] = "OPEN"
    row["hide_class"] = ""
    row["_badge"], row["badge"] = None, ""
    row["reason_code"] = code
    row["reason"] = f"{code}: {why}"
    row["evidence"] = row["reason"]


def resolver_holds(row: Mapping[str, Any], value: Decimal) -> bool:
    """The current resolver row of the cell (attach_badges) holds this re-based (X142) value."""
    hit = row.get("_resolver_hit") or {}
    rv = _dec(hit.get("value"))
    return (
        rv is not None
        and "split_basis_derived" in str(hit.get("flags") or "")
        and _close(value, rv)
    )


def apply_row(row: dict[str, Any], company: Company) -> str:
    """One shown share or per-share cell, in place. Returns what happened ('' when nothing). Pure but for `row`."""
    dp = row["data_point"]
    shown = _dec(row.get("shown_value"))
    stale_only = row.get("_split_stale")  # opened only because value != resolver's
    if dp not in DATA_POINTS or shown is None or not company.splits:
        return ""
    if row.get("display") != "SHOWN_VALUE" and not stale_only:
        return ""
    badge = str(row.get("_badge") or stale_only or "")
    if dp in PER_SHARE_TAGS:
        return _per_share(row, shown, badge, company)
    # a split badge from the resolver row beside its own value: already re-based
    if (
        badge.startswith(SPLIT_STEP_PREFIX)
        and not stale_only
        and resolver_holds(row, shown)
    ):
        return ""
    prints = period_prints(row, company)
    filed = source_filing(row, shown, prints, company)
    if filed is None:
        total, parts_filed = parts_total(row, company)
        if total is not None and parts_filed is not None:
            f = company.factor(parts_filed)
            if f != 1 and _times(total, f) == shown:
                _rebased(row, total, shown, f, company.later(parts_filed)[0])
                return "already_rebased"
        if resolver_holds(row, shown):
            return ""
        first = min((p.filing_date for p in prints), default=None)
        if first is None:
            first = date.fromisoformat(str(row["period_end"]))
        if company.later(first) or company.later(first, confirmed=False):
            _open(
                row,
                UNVERIFIED,
                f"shown {shown} is printed by no filing for the period and a stock split was reported after "
                f"{first}: its share basis cannot be stated",
            )
            return UNVERIFIED
        return ""
    if company.later(filed, confirmed=False):
        _open(row, REVIEW, f"filed {filed}, before an unconfirmed split candidate")
        return REVIEW
    later = company.later(filed)
    factor = company.factor(filed)
    if factor == 1:
        if stale_only or badge.startswith(SPLIT_STEP_PREFIX):
            return (
                ""  # a split badge on a post-split print: the stale guard keeps it open
            )
        return ""
    value = _times(shown, factor)
    if stale_only and not resolver_holds(row, value):
        return ""  # stale for another reason too: it stays open with that reason
    newest = max(prints, key=lambda p: p.filing_date, default=None)
    if newest is not None and newest.filing_date > filed:
        restated = _times(newest.value, company.factor(newest.filing_date))
        if not _close(value, restated):
            _open(
                row,
                CONFLICT,
                f"{shown} x {ratio_text(factor)} = {value}, but the latest filing {newest.accession} "
                f"restates the period as {restated}",
            )
            return CONFLICT
    _rebased(row, shown, value, factor, later[0])
    row["display"] = "SHOWN_VALUE"
    row["hide_class"] = ""
    row["_badge_issue"] = ""
    if stale_only:
        row["reason_code"] = row["reason"] = ""
    return "rebased"


def _rebased(
    row: dict[str, Any], filed: Decimal, value: Decimal, factor: Fraction, first: Split
) -> None:
    """The row serves `value` = the filed count on the latest basis, badge stating the ratio and any rounding."""
    row["shown_value"] = format(value, "f")
    row["_filed_value"] = format(filed, "f")
    row["_basis_factor"] = _decimal_ratio(factor)
    exact = filed * factor.numerator / factor.denominator
    note = "" if exact == value else ", rounded to a whole share"
    row["_badge"] = row["badge"] = (
        f"{SPLIT_STEP_PREFIX}{ratio_text(factor)}, {first.accession}{note})"
    )


def _per_share(
    row: dict[str, Any], shown: Decimal, badge: str, company: Company
) -> str:
    """EPS / DPS: the value is never touched; a pre-split value says so."""
    if row.get("display") != "SHOWN_VALUE" or shown == 0:
        return ""  # a zero is the same on every share basis
    filed = source_filing(row, shown, period_prints(row, company), company)
    if filed is None:
        filed = company.filing_dates.get(str(row.get("accession") or ""))
    pre = company.later(filed) if filed is not None else []
    if filed is None or not pre:
        if badge.startswith(PRE_SPLIT_PREFIX):  # a quarter copying its FY cell's badge
            row["_badge"] = row["badge"] = "as_printed"
        return ""
    if not (badge.startswith("as_printed") or badge == "restated"):
        _open(
            row,
            UNSTATED,
            f"{badge} value on a pre-split basis: the badge cannot state both",
        )
        return UNSTATED
    text = "; ".join(
        f"{ratio_text(s.ratio)} reported from {s.basis_date.isoformat()}" for s in pre
    )
    row["_badge"] = row["badge"] = f"{PRE_SPLIT_PREFIX}{text})"
    row["_basis_factor"] = _decimal_ratio(company.factor(filed))
    return "basis_stated"


def hold_implausible(rows: Iterable[dict[str, Any]]) -> int:
    """After the face and split steps: a shown share count that no listed company can have is OPEN. Never repaired."""
    n = 0
    for r in rows:
        v = _dec(r.get("shown_value"))
        if (
            r["data_point"] in SHARE_TAGS
            and r.get("display") == "SHOWN_VALUE"
            and v is not None
            and v < MIN_LISTED_SHARES
        ):
            _open(r, IMPLAUSIBLE, f"{v} shares is not a listed company's share count")
            n += 1
    return n


def apply(
    rows: Iterable[dict[str, Any]], companies: Mapping[int, Company]
) -> dict[str, int]:
    """Re-base the shown share counts and state the per-share basis of `rows`, in place. Counts by outcome."""
    counts: dict[str, int] = {}
    for r in rows:
        c = companies.get(r["company_id"])
        if c is None or r.get("_face"):
            continue
        what = apply_row(r, c)
        if what:
            counts[what] = counts.get(what, 0) + 1
    return counts


def company_from_facts(result: Any, facts: Iterable[Any]) -> Company | None:
    """share_basis.compute_company's events plus the filed prints, or None for a company with no split."""
    splits: list[Split] = []
    for e in result.events:
        if e.status not in ("confirmed", "review"):
            continue
        evid = (
            [(p.new.filing_date, p.new.accession) for p in e.pairs]
            + [(s.new_fact.filing_date, s.new_fact.accession) for s in e.steps]
            + [(d.fact.filing_date, d.fact.accession) for d in e.disclosures]
        )
        on_new = sorted(x for x in evid if x[0] >= e.basis_date) or sorted(evid)
        splits.append(
            Split(
                e.ratio,
                e.basis_date,
                on_new[0][1] if on_new else "",
                e.status == "confirmed",
            )
        )
    if not splits:
        return None
    tags = frozenset().union(*SHARE_TAGS.values(), *PER_SHARE_TAGS.values())
    prints: dict[date, list[Print]] = {}
    dates: dict[str, date] = {}
    for f in facts:
        dates[f.accession] = f.filing_date
        if f.tag in tags and not f.is_derived:
            start = None if f.period_type == "instant" else f.start_date
            prints.setdefault(f.end_date, []).append(
                Print(f.tag, start, f.end_date, f.value, f.filing_date, f.accession)
            )
    return Company(tuple(splits), {k: tuple(v) for k, v in prints.items()}, dates)


def load_companies(conn: Any, company_ids: Iterable[int]) -> dict[int, Company]:
    """Read-only: one facts query per company (indexed on company_id)."""
    from scrooner_pipeline.corporate_actions import share_basis as sb

    mapped = sb.load_mapped_tags(conn)
    concept_ids = sb.load_concept_ids(conn, sb.all_input_tags(mapped))
    out: dict[int, Company] = {}
    for cid in company_ids:
        facts = sb.load_company_facts(conn, cid, concept_ids)
        got = company_from_facts(sb.compute_company(cid, facts, mapped), facts)
        if got is not None:
            out[cid] = got
    return out
