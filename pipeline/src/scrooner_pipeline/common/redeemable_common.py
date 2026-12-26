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


# The balance-sheet face line of the redeemable common shares (one copy: the resolver's share sum and the display hold).
# 'Class A ordinary shares subject to possible redemption, 17,250,000 shares ...'
REDEEMABLE_LINE = re.compile(
    r"(?i)^(?!.*\bpreferred\b)(?=.*\b(?:class a|ordinary shares?|common stock|common shares?)\b).*\bsubject to (?:possible )?redemption\b"
)
COMBINED_LINE = re.compile(
    r"(?i)\b(?:and|including)\b[^,;]*\b(?:deficit|equity|liabilit|preferred)|\bnot subject\b|\btotal\b"
)
COMMON_LABEL = re.compile(
    r"(?i)\b(?:class [a-z]|ordinary shares?|common stock|common shares?)\b"
)
NOT_COMMON = re.compile(
    r"(?i)preferred|preference|convertible|series|warrant|noncontrolling|non-controlling|debt|\bnotes?\b|\bunits?\b|mezzanine"
)
UNTAGGED_REASON = "temp_equity_shares_untagged"
UNTAGGED_LABEL = "The balance sheet prints redeemable common shares in temporary equity and tags no count of them; the count without them is not served"


LABEL_REASON = "temp_equity_label_count_not_in_sum"
LABEL_LABEL = "The balance sheet line prints the redeemable common share count in its label; the count without those shares is not served"
# the part of a share sum read from the face line's label, not from a tagged fact (proof re-reads the label)
FACE_LABEL_PART = "TemporaryEquitySharesFaceLabel"
_LABEL_SHARES = re.compile(
    r"(?<![$\d.,])(\d{1,3}(?:,\d{3})+)(?![\d,])(?!\s+(?:[A-Za-z]+\s+){0,4}?shares\s+(?:are\s+)?authorized)"
)


def label_share_counts(label: str) -> list[Decimal]:
    """The share counts a face line's label prints ('41,400,000 shares at redemption value'): every comma-grouped number that
    is neither money nor an authorized count, none when the label does not speak of shares. Pure."""
    if "shares" not in label.lower():
        return []
    return [Decimal(n.replace(",", "")) for n in _LABEL_SHARES.findall(label)]


def is_redeemable_common_line(tag: str, label: str) -> bool:
    """A face line of its own for redeemable common shares (never redeemable preferred, noncontrolling interest, a header
    or a total that combines it with something else). Pure."""
    if tag.endswith("Abstract") or COMBINED_LINE.search(label):
        return False
    return bool(
        REDEEMABLE_LINE.search(label)
        or (
            tag.startswith("TemporaryEquity")
            and COMMON_LABEL.search(label)
            and not NOT_COMMON.search(label)
        )
    )


class Signal(str):
    """The signal text, plus the redeemable share count when the filing tags one (None: only the amount is tagged)."""

    shares: Decimal | None = None
    # 'R3 "<exact label>"' when the face label prints the count
    label_evidence: str = ""

    def __new__(
        cls, text: str, shares: Decimal | None = None, label_evidence: str = ""
    ) -> Signal:
        s = super().__new__(cls, text)
        s.shares = shares
        s.label_evidence = label_evidence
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
                # the temporary-equity line's own count, tagged or printed in its label
                element in (SHARES_TAG, FACE_LABEL_PART)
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
    common: set[Decimal] = (
        set()
    )  # one count filed under two member names is one count (HVMC 23,000,000)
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


FACE_SQL = """
select distinct l.filing_id, v.ddate, t.tag, coalesce(l.plabel, ''), l.report
from fsn.line l
join fsn.tag t on t.id = l.tag_id
join fsn.value v on v.filing_id = l.filing_id and v.tag_id = l.tag_id and v.qtrs = 0 and v.value > 0
where l.filing_id = any(%(fids)s) and l.stmt = 'BS' and not l.inpth and l.plabel ~* 'redemption|redeemable'
"""


def face_signals(
    lines: Iterable[tuple[Any, ...]],
    facts: Iterable[tuple[Any, date, str, str, Decimal]],
) -> dict[tuple[Any, date], Signal]:
    """(filing, column date) -> Signal for every column whose face prints redeemable common on a line of its own with an
    amount; `.shares` is the filing's tagged common TemporaryEquitySharesOutstanding there, None when it tags none. No SIC
    and no cover count (its date differs). `lines`: (filing, date, tag, label[, R page number]); `facts`: (filing, date,
    tag, segments, value). Pure."""
    own = set()
    evidence: dict[tuple[Any, date], str] = {}
    for f, d, tag, label, *report in lines:
        if not is_redeemable_common_line(tag, label):
            continue
        own.add((f, d))
        if label_share_counts(label):
            evidence[(f, d)] = (f"R{report[0]} " if report else "") + f'"{label}"'
    counts: dict[tuple[Any, date], set[Decimal]] = defaultdict(set)
    for f, d, tag, seg, val in facts:
        if (
            tag == SHARES_TAG
            and val
            and val > 0
            and not NOT_COMMON.search(seg.replace("ClassOfStock=", ""))
        ):
            counts[(f, d)].add(val)
    out = {}
    for key in own:
        n = (
            max(counts[key]) if counts.get(key) else None
        )  # the largest: two member names can carry one count
        text = f"redeemable common line on the face at {key[1]}" + (
            "" if n is None else f", {n:,} shares tagged"
        )
        out[key] = Signal(text, n, evidence.get(key, ""))
    return out


def is_short(signal: Signal, shown: Decimal, parts: list[tuple[str, Decimal]]) -> bool:
    """True when the shown share count does not hold the redeemable shares: no part is the redeemable class and, where their
    count is tagged, the shown count is below it. Without a tagged count only a redeemable part releases. Pure."""
    if sum_includes_redeemable(Signal(signal), shown, parts):
        return False
    return signal.shares is None or shown < signal.shares


def load_face_signals(
    conn: Any, company_ids: Iterable[int], *, chunk: int = 10
) -> dict[int, dict[tuple[str, date], Signal]]:
    """company_id -> {(accession, column date): Signal}, read-only; the caller owns the statement timeout."""
    from scrooner_pipeline.common.company_filings import company_filings

    ids = sorted(set(company_ids))
    out: dict[int, dict[tuple[str, date], Signal]] = defaultdict(dict)
    for i in range(0, len(ids), chunk):
        owner = {
            f.id: (f.company_id, f.accession)
            for f in company_filings(
                conn,
                ids[i : i + chunk],
                source="fsn",
                forms=PERIODIC_FORMS,
                min_period=FIRST_DATE,
            )
        }
        if not owner:
            continue
        lines = conn.execute(FACE_SQL, {"fids": list(owner)}).fetchall()
        hit = sorted(
            {row[0] for row in lines if is_redeemable_common_line(row[2], row[3])}
        )
        if not hit:
            continue
        facts = conn.execute(FACTS_SQL, {"fids": hit, "tags": [SHARES_TAG]}).fetchall()
        for (fid, d), sig in face_signals(lines, facts).items():
            cid, accession = owner[fid]
            out[cid][(accession, d)] = sig
    return out
