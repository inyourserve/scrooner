"""Redeemable common shares in temporary equity (SPAC perimeter): a share count or book value per share is never served while
the registrant's balance sheet holds common shares subject to possible redemption outside permanent equity.

Why (ledger 2026-10-22, decision card DC-SHARE-COUNT-DATE section 5, default until the accountant rules AC-31): the permanent
equity share count (founder and non-redeemable shares) is not the count of the priced security. GUAC 7,877,500 against 31,510,000
redeemable; CSTAF 10-K 0001213900-25-027555 serves 7,750,000 (Class A 7,600,000 + Class B 150,000) and leaves out the
2,367,684 public Class A shares in temporary equity (TemporaryEquitySharesOutstanding, ClassOfStock=CommonClassA). The card's
default existed only as text, never as code; this module is its code.

Signal: the registrant is a blank check (SIC 6770) AND its filing facts at the balance-sheet date D show the redeemable class
(never a name list, never the SIC alone: a de-SPAC company can keep SIC 6770 for a while and its shares are then ordinary).
The SIC is required for every branch because the member-only test false-hit real operating companies in the top 1,000 (VNO and
WMS operating-partnership or ESOP redeemable common, RYTM, BJ, pre-IPO preferred filed under common-sounding members; blast
radius run 2026-12-25). A de-SPAC company whose SIC is no longer 6770 is a residual, not covered here.

  A. TemporaryEquitySharesOutstanding > 0 at D on a member that names common shares (CommonClassA, RedeemableClassAOrdinaryShares,
     PublicShares), or an undimensioned count that is NOT explained by preferred (explained when it
     equals the sum of the preferred-member facts: STKS 160,000 twice, once undimensioned, once with SeriesAPreferredStockMember).
     An undimensioned count of an operating company is never read as common (SPCX files 135,000,000 convertible preferred
     undimensioned, no member).
  B. SIC 6770 AND a TemporaryEquityCarryingAmount* > 0 at D, undimensioned: the filer does not tag the share count but the
     shares-subject-to-redemption amount is on the face.

Redeemable preferred, redeemable NCI and mezzanine preferred never fire. Pure functions plus one set-based read-only query.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import Any

REASON = "redeemable_common_in_temporary_equity"
LABEL = "Common shares subject to redemption sit in temporary equity; the share perimeter is not ruled (AC-31)"
SHARES_TAG = "TemporaryEquitySharesOutstanding"
AMOUNT_TAGS = (
    "TemporaryEquityCarryingAmountAttributableToParent",
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
    "TemporaryEquityCarryingAmount",
)
FACT_TAGS = (SHARES_TAG, *AMOUNT_TAGS)
BLANK_CHECK_SIC = "6770"
# base data point names the hold applies to (DC-SHARE-COUNT-DATE s5: the share count and the per-share data built on it)
HELD_DATA_POINTS = frozenset(
    {"shares_outstanding", "book_value_per_share", "price_to_book"}
)
PERIODIC_FORMS = ("10-K", "10-KT", "10-Q")
FIRST_DATE = date(2015, 1, 1)
_PREFERRED = re.compile(r"preferred", re.IGNORECASE)
_COMMON_MEMBER = re.compile(r"common|ordinary|class[ab]|public", re.IGNORECASE)
_NOT_COMMON_MEMBER = re.compile(
    r"preferred|convertible|series|warrant|noncontrolling|debt|note|unit|mezzanine",
    re.IGNORECASE,
)

# a class member that says the shares ARE the redeemable ones ("...SubjectToPossibleRedemption", "Redeemable...")
_REDEEMABLE_MEMBER = re.compile(r"subjectto\w*redemption|redeemable", re.IGNORECASE)
_NOT_REDEEMABLE_MEMBER = re.compile(r"notsubject|nonredeem", re.IGNORECASE)


class Signal(str):
    """The signal text, plus the redeemable share count when the filing tags one (None: only the amount is tagged)."""

    shares: Decimal | None = None

    def __new__(cls, text: str, shares: Decimal | None = None) -> Signal:
        s = super().__new__(cls, text)
        s.shares = shares
        return s


def sum_includes_redeemable(
    signal: str, shown: Decimal, parts: Iterable[tuple[str, Decimal]]
) -> bool:
    """True when the shown share count is a sum of the filing's printed parts and one part is the redeemable class itself
    (ADAC: 28,750,000 = CommonClassB 5,750,000 + ...SubjectToPossibleRedemption 23,000,000). `parts`: (element[member],
    value). The redeemable part must equal the tagged redeemable count when there is one. Anything else is False and the
    hold stands (CSTAF: 7,750,000 of Class A + Class B, the 2,367,684 public shares left out). Pure."""
    parts = list(parts)
    if not parts or sum((v for _, v in parts), Decimal(0)) != shown:
        return False
    count = getattr(signal, "shares", None)
    for name, value in parts:
        element, _, member = name.partition("[")
        if (
            (
                element == SHARES_TAG  # the temporary-equity line's own count
                or (member and _REDEEMABLE_MEMBER.search(member))
            )
            and not _NOT_REDEEMABLE_MEMBER.search(member)
            and value > 0
            and (count is None or value == count)
        ):
            return True
    return False


# (ddate, tag, segments, value): segments is fsn.dim.segments ('' undimensioned), e.g. 'ClassOfStock=CommonClassA;'
Fact = tuple[date, str, str, Decimal]


def base_name(name: str | None) -> str:
    n = name or ""
    for suffix in ("_sanity_resolved", "_resolved"):
        if n.endswith(suffix):
            return n[: -len(suffix)]
    return n


def is_held_data_point(name: str | None) -> bool:
    return base_name(name) in HELD_DATA_POINTS


def signal_at(facts: Iterable[Fact], sic: str | None, d: date) -> str | None:
    """The signal text when the facts dated `d` show redeemable common in temporary equity, else None. Pure."""
    blank_check = str(sic or "") == BLANK_CHECK_SIC
    # the same fact repeats in every filing that presents the column: one value per (tag, segments), never a sum of copies
    once: dict[tuple[str, str], Decimal] = {}
    for dd, tag, seg, val in facts:
        if dd == d and val is not None and val > 0:
            once[(tag, seg)] = max(once.get((tag, seg), val), val)
    shares_undim = Decimal(0)
    shares_pref = Decimal(0)
    common: set[Decimal] = set()  # one count filed under two member names is one count (HVMC 23,000,000)
    amount = Decimal(0)
    for (tag, seg), val in once.items():
        if tag == SHARES_TAG:
            if not seg:
                shares_undim = max(shares_undim, val)
            elif _PREFERRED.search(seg):
                shares_pref += val
            elif _COMMON_MEMBER.search(seg) and not _NOT_COMMON_MEMBER.search(seg):
                common.add(val)
        elif tag in AMOUNT_TAGS and not seg:
            amount = max(amount, val)
    if not blank_check:
        return None
    shares_common = sum(common, Decimal(0))
    if shares_common > 0:
        return Signal(
            f"{SHARES_TAG} {shares_common:,} (common class member) at {d}",
            shares_common,
        )
    if shares_undim > shares_pref:
        return Signal(
            f"{SHARES_TAG} {shares_undim - shares_pref:,} undimensioned, not explained by preferred, at {d}",
            shares_undim - shares_pref,
        )
    if amount > 0:
        return Signal(
            f"SIC 6770 and temporary equity carrying amount {amount:,} at {d}"
        )
    return None


def company_signals(
    facts_by_company: Mapping[int, Iterable[Fact]],
    sic_by_company: Mapping[int, str | None],
) -> dict[int, dict[date, str]]:
    """company_id -> {balance-sheet date: signal text} for every date where the signal fires. Pure."""
    out: dict[int, dict[date, str]] = {}
    for cid, facts in facts_by_company.items():
        fl = list(facts)
        hit: dict[date, str] = {}
        for d in sorted({f[0] for f in fl}):
            s = signal_at(fl, sic_by_company.get(cid), d)
            if s:
                hit[d] = s
        if hit:
            out[cid] = hit
    return out


FACTS_SQL = """
select v.filing_id, v.ddate, t.tag, coalesce(d.segments, ''), v.value
from fsn.value v
join fsn.tag t on t.id = v.tag_id
left join fsn.dim d on d.id = v.dim_id
where v.filing_id = any(%(fids)s) and t.tag = any(%(tags)s) and v.qtrs = 0 and v.value > 0
"""


def load_signals(
    conn: Any, company_ids: Iterable[int], *, chunk: int = 10
) -> dict[int, dict[date, str]]:
    """company_id -> {date: signal} over the company's periodic filings (company_filings: predecessors inside their windows),
    read-only, `chunk` companies per query; the caller owns the statement timeout."""
    from scrooner_pipeline.common.company_filings import company_filings

    ids = sorted(set(company_ids))
    facts: dict[int, list[Fact]] = defaultdict(list)
    sic: dict[int, str | None] = {}
    for i in range(0, len(ids), chunk):
        part = ids[i : i + chunk]
        for cid, s in conn.execute(
            "select id, sic_code from core.company where id = any(%s)", (part,)
        ).fetchall():
            sic[cid] = s
        owner = {
            f.id: f.company_id
            for f in company_filings(
                conn, part, source="fsn", forms=PERIODIC_FORMS, min_period=FIRST_DATE
            )
        }
        if not owner:
            continue
        for fid, dd, tag, seg, val in conn.execute(
            FACTS_SQL, {"fids": list(owner), "tags": list(FACT_TAGS)}
        ).fetchall():
            facts[owner[fid]].append((dd, tag, seg, val))
    return company_signals(facts, sic)
