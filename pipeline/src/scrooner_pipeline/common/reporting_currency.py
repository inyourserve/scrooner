"""Reporting currency of a registrant, from the filing's own units (ruling 2026-12-25, doc 02 "Non-USD reporters"; the
2026-12-25 reporting-currency decision keeps this detector and adds the native currency and a derived USD layer, design note
data-team/strategy/reporting-currency-design.md).

V1 is English and USD only (CLAUDE.md). A company whose financial statements are reported in another currency has its MONETARY
cells (money and per-share data points) not served, with the display reason `non_usd_reporting` (hide class HC_NON_USD in
mapper/top100_coverage.py, consumed by apply_display). No FX conversion and no own-currency display. Share counts are not
monetary and follow the normal rules.

Detection is the filing's own unit, never a hand list: in the company's latest annual report (10-K, 10-KT, 20-F, 40-F, not an
amendment) the unit of the undimensioned anchor facts PRESENTED ON ITS FACE STATEMENTS (Assets, LiabilitiesAndStockholdersEquity,
Revenues and the like; face_line_sql). The
company is a non-USD reporter when those anchors carry ANY ISO-4217 currency other than USD, a USD anchor beside it or not
(fail closed, 2026-12-27: a convenience translation is not the reporting currency). One exception: an annual report with no
USD anchor at all whose latest periodic filing (10-Q included) is in USD only is an XBRL unit error, not a change of reporting
currency (CODA, 10-K 0001493152-26-004135: EUR on every monetary fact while the same net income 3,645,996 was USD in the
FY2024 10-K and all FY2026 10-Qs are USD). Pure part first; one set-based
read-only query (`reporting_currencies`) for many companies.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from scrooner_pipeline.proof.fsn import STATEMENTS as FACE_STATEMENTS

# THE one switch (reporting-currency decision 2026-12-25): while False the monetary cells of a non-USD reporter are hidden with
# `non_usd_reporting`; flipping it to True (after 0149/0150 are applied, rates are loaded and the USD layer serves) shows them in
# the native currency with the derived USD layer. Founder-approved flip only.
USD_LAYER_SERVES = False
NON_USD_REASON = "non_usd_reporting"
NON_USD_LABEL = "Reported in a non-USD currency (V1 serves USD only)"
# the same hide, another true reason: the anchors carry USD beside another currency and nothing proves which one the
# statements are in (a US 10-K with one stray EUR fact is not "reported in a non-USD currency"). Hide class unchanged.
UNVERIFIED_REASON = "reporting_currency_unverified"
UNVERIFIED_LABEL = (
    "Reporting currency not yet verified: a non-USD fact sits beside USD figures"
)
ANCHOR_TAGS = (
    "Assets",
    "LiabilitiesAndStockholdersEquity",
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "NetIncomeLoss",
    "StockholdersEquity",
)
ANNUAL_FORMS = ("10-K", "10-KT", "20-F", "40-F")
_ISO = re.compile(r"^[A-Z]{3}$")
_NOT_CURRENCY = frozenset({"SHARES", "PURE", "XBRLI"})


def currency_of_uom(uom: str | None) -> str | None:
    """The ISO-4217 code of a plain monetary unit ('CAD'), else None. A ratio unit ('USD/shares'), shares and pure are not."""
    u = (uom or "").strip().upper()
    if "/" in u or u in _NOT_CURRENCY or not _ISO.match(u):
        return None
    return u


# the US dollar under another code ("USN" is the next-day US dollar; usd_guard.USD_UNITS says the same)
_USD = frozenset({"USD", "USN"})


def reporting_currency(
    uoms: Iterable[str | None], *, usd_proven: bool = False
) -> str | None:
    """THE fail-closed currency decision every consumer goes through: the non-USD currency that keeps a set of anchor-fact
    units from being read as USD, else None. ANY non-USD currency among the anchors is enough, USD beside it or not: a
    20-F filer prints a USD convenience translation next to its CNY or INR statements (CHNR, SIFY, RCON), so a USD anchor
    proves nothing. `usd_proven` (a printed statement currency proves USD; see printed_usd_proven) is the only way out.
    With two non-USD currencies the first by code is named."""
    found = {c for c in (currency_of_uom(u) for u in uoms) if c}
    foreign = found - _USD
    if not foreign or usd_proven:
        return None
    return min(foreign)


def convertible_currency(uoms: Iterable[str | None]) -> str | None:
    """For CONVERSION only, never for the hide: the one non-USD currency of anchors that carry no USD at all, else None.
    reporting_currency keeps a company with USD beside another currency hidden, but which of the two its statements are in
    is unproven, so no value of such a company may be converted or shown as that currency (a US 10-K with one stray EUR
    fact, CECO 0001193125-26-085815, would otherwise be converted from euros)."""
    found = {c for c in (currency_of_uom(u) for u in uoms) if c}
    return reporting_currency(found) if len(found) == 1 else None


def hold_reason(uoms: Iterable[str | None]) -> str:
    """Which reason a company the hide holds carries, from its anchor units."""
    return (
        UNVERIFIED_REASON
        if _USD & {currency_of_uom(u) for u in uoms}
        else NON_USD_REASON
    )


def hold_reasons(conn: Any, company_ids: Iterable[int]) -> dict[int, str]:
    """company_id -> hold reason, for companies the caller already holds as non-USD. FSN anchor units; for a company with
    no FSN annual report the core units usd_guard fell back on. Read-only."""
    from scrooner_pipeline.common import usd_guard

    ids = sorted(set(company_ids))
    if not ids:
        return {}
    units = dict(reporting_currencies(conn, ids, with_units=True))
    missing = [c for c in ids if c not in units]
    if missing:
        with conn.cursor() as cur:
            cur.execute(
                usd_guard.CORE_UNITS_SQL,
                {"ids": missing, "tags": list(usd_guard.CORE_ANCHOR_TAGS)},
            )
            for cid, unit in cur.fetchall():
                units.setdefault(cid, set()).add(unit)
    return {c: hold_reason(units.get(c, ())) for c in ids}


def printed_usd_proven(conn: Any, company_ids: Iterable[int]) -> frozenset[int]:
    """THE hook for proof that a company's printed statements are in USD although its anchors also carry another currency.
    Nothing proves it yet (X269 (c) will): every company is "not proven"."""
    return frozenset()


# share counts by data point name. proof.prove.unit_class knows only three of them (shares_outstanding, the dei-and-balance-sheet
# count, falls through to "money"), so the display layer tests the name too.
SHARE_COUNT_DATA_POINTS = frozenset(
    {
        "shares_outstanding",
        "shares_outstanding_resolved",
        "weighted_basic_shares",
        "weighted_diluted_shares",
    }
)


def is_monetary_data_point(data_point: str, unit_class: str) -> bool:
    """A cell is monetary unless its data point is a share count (by name) or its proof unit class is shares."""
    return data_point not in SHARE_COUNT_DATA_POINTS and is_monetary(unit_class)


def corroborated_currency(
    annual_uoms: Iterable[str | None],
    latest_uoms: Iterable[str | None] | None,
    *,
    usd_proven: bool = False,
) -> str | None:
    """reporting_currency of the annual report, cleared in one case only: its anchors carry NO USD at all and the latest
    periodic filing (`latest_uoms`, any periodic form) carries USD and nothing else (the lone annual report is an XBRL unit
    error: CODA). A later filing with no currency unit, or with any non-USD currency, clears nothing."""
    annual = list(annual_uoms)
    code = reporting_currency(annual, usd_proven=usd_proven)
    if code is None or latest_uoms is None:
        return code
    if _USD & {currency_of_uom(u) for u in annual}:
        return code
    later = {c for c in (currency_of_uom(u) for u in latest_uoms) if c}
    return None if later and later <= _USD else code


def is_monetary(unit_class: str) -> bool:
    """money and per_share data points are currency-denominated (EPS, DPS included); shares are not (proof.prove.unit_class)."""
    return unit_class != "shares"


LATEST_PERIODIC_FORMS = ("10-K", "10-KT", "10-Q", "20-F", "40-F")


def face_line_sql(alias: str = "l") -> str:
    """THE definition of "presented on a face statement": an fsn.line of a primary statement (bind `%(statements)s` to
    proof.fsn.STATEMENTS), parentheticals excluded. A fact is on a face when its filing presents its element on such a
    line. The one predicate for every currency test; do not write the condition again."""
    return f"{alias}.stmt = any(%(statements)s) and not {alias}.inpth"


# A fact counts by WHERE the filing presents it, never by its element alone: CECO's note on the OECD Pillar Two threshold is
# tagged us-gaap:Revenues EUR 750,000,000 (10-K 0001193125-26-085815), PTN's a contract amount (10-K 0001493152-26-044572);
# both print their statements in USD. A filing with no face structure at all counts every anchor fact (fail closed).
LATEST_ANNUAL_ANCHOR_UOMS_SQL = f"""
select c.cid, v.uom
from unnest(%(ids)s::bigint[]) as c(cid)
cross join lateral (
    select f.id
    from fsn.filing f
    where f.company_id = c.cid and f.form = any(%(forms)s) and not f.amendment
    order by f.period desc nulls last, f.accepted desc nulls last
    limit 1
) l
join fsn.value v on v.filing_id = l.id and v.dim_id = 0 and v.value is not null
join fsn.tag t on t.id = v.tag_id and t.tag = any(%(tags)s)
where exists (select 1 from fsn.line n where n.filing_id = l.id and n.tag_id = v.tag_id and {face_line_sql("n")})
   or not exists (select 1 from fsn.line a where a.filing_id = l.id and {face_line_sql("a")})
group by c.cid, v.uom
"""


def reporting_currencies(
    conn: Any,
    company_ids: Iterable[int],
    *,
    with_units: bool = False,
    convertible_only: bool = False,
    chunk: int = 40,
) -> Mapping[int, Any]:
    """company_id -> reporting currency, for the companies whose latest annual report is non-USD (with_units: company_id ->
    the set of anchor units, every company that has any; convertible_only: only those whose values may be converted). Read-only, `chunk` companies per query (about 0.3 s per company on the shared pooler, so a
    5,000-company list needs chunks under a 60 s statement timeout)."""
    ids = sorted(set(company_ids))
    by_co: dict[int, list[str]] = {}
    later_by_co: dict[int, list[str]] = {}
    with conn.cursor() as cur:
        for i in range(0, len(ids), chunk):
            cur.execute(
                LATEST_ANNUAL_ANCHOR_UOMS_SQL,
                {
                    "ids": ids[i : i + chunk],
                    "forms": list(ANNUAL_FORMS),
                    "tags": list(ANCHOR_TAGS),
                    "statements": list(FACE_STATEMENTS),
                },
            )
            for cid, uom in cur.fetchall():
                by_co.setdefault(cid, []).append(uom)
            # only the companies the annual report flags need the corroboration read
            flagged = [
                c for c in ids[i : i + chunk] if reporting_currency(by_co.get(c, ()))
            ]
            if flagged:
                cur.execute(
                    LATEST_ANNUAL_ANCHOR_UOMS_SQL,
                    {
                        "ids": flagged,
                        "forms": list(LATEST_PERIODIC_FORMS),
                        "tags": list(ANCHOR_TAGS),
                        "statements": list(FACE_STATEMENTS),
                    },
                )
                for cid, uom in cur.fetchall():
                    later_by_co.setdefault(cid, []).append(uom)
    if with_units:
        return {cid: set(u) for cid, u in by_co.items()}
    proven = printed_usd_proven(conn, later_by_co)
    out: dict[int, str] = {}
    for cid, uoms in by_co.items():
        code = corroborated_currency(
            uoms, later_by_co.get(cid), usd_proven=cid in proven
        )
        if code and (not convertible_only or convertible_currency(uoms) == code):
            out[cid] = code
    return out
