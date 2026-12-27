"""Reporting currency of a registrant, from the filing's own units (ruling 2026-12-25, doc 02 "Non-USD reporters"; the
2026-12-25 reporting-currency decision keeps this detector and adds the native currency and a derived USD layer, design note
data-team/strategy/reporting-currency-design.md).

V1 is English and USD only (CLAUDE.md). A company whose financial statements are reported in another currency has its MONETARY
cells (money and per-share data points) not served, with the display reason `non_usd_reporting` (hide class HC_NON_USD in
mapper/top100_coverage.py, consumed by apply_display). No FX conversion and no own-currency display. Share counts are not
monetary and follow the normal rules.

Detection is the filing's own unit, never a hand list: in the company's latest annual report (10-K, 10-KT, 20-F, 40-F, not an
amendment) the unit of the undimensioned anchor facts (Assets, LiabilitiesAndStockholdersEquity, Revenues and the like). The
company is a non-USD reporter when those anchors carry a single ISO-4217 currency that is not USD and no USD anchor at all.
A filing with USD anchors (or none, or two currencies) is not flagged: the normal proof decides. The annual report's currency
must also be CORROBORATED by the company's latest periodic filing of any form (10-Q included): a lone annual report whose
units disagree with every later filing is an XBRL unit error, not a change of reporting currency (CODA, 10-K 0001493152-26-004135:
EUR on every monetary fact while the same net income 3,645,996 was USD in the FY2024 10-K and all FY2026 10-Qs are USD). Pure part first; one set-based
read-only query (`reporting_currencies`) for many companies.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

# THE one switch (reporting-currency decision 2026-12-25): while False the monetary cells of a non-USD reporter are hidden with
# `non_usd_reporting`; flipping it to True (after 0149/0150 are applied, rates are loaded and the USD layer serves) shows them in
# the native currency with the derived USD layer. Founder-approved flip only.
USD_LAYER_SERVES = False
NON_USD_REASON = "non_usd_reporting"
NON_USD_LABEL = "Reported in a non-USD currency (V1 serves USD only)"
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


def reporting_currency(uoms: Iterable[str | None]) -> str | None:
    """The one non-USD currency of a set of anchor-fact units, else None (USD present, no currency unit, or two currencies)."""
    found = {c for c in (currency_of_uom(u) for u in uoms) if c}
    if len(found) == 1 and "USD" not in found:
        return next(iter(found))
    return None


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
    annual_uoms: Iterable[str | None], latest_uoms: Iterable[str | None] | None
) -> str | None:
    """The annual report's non-USD currency, kept only when the latest periodic filing (`latest_uoms`, any periodic form) does
    not contradict it: that filing's anchors carry the same single non-USD currency, or carry no anchor currency at all (None
    or empty: nothing to contradict, e.g. a 20-F filer with no later filing). A USD anchor or another currency there clears the
    flag (the unit error stays a normal proof matter)."""
    code = reporting_currency(annual_uoms)
    if code is None or latest_uoms is None:
        return code
    later = {c for c in (currency_of_uom(u) for u in latest_uoms) if c}
    return code if not later or later == {code} else None


def is_monetary(unit_class: str) -> bool:
    """money and per_share data points are currency-denominated (EPS, DPS included); shares are not (proof.prove.unit_class)."""
    return unit_class != "shares"


LATEST_PERIODIC_FORMS = ("10-K", "10-KT", "10-Q", "20-F", "40-F")
LATEST_ANNUAL_ANCHOR_UOMS_SQL = """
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
group by c.cid, v.uom
"""


def reporting_currencies(
    conn: Any, company_ids: Iterable[int], *, with_units: bool = False, chunk: int = 40
) -> Mapping[int, Any]:
    """company_id -> reporting currency, for the companies whose latest annual report is non-USD (with_units: company_id ->
    the set of anchor units, every company that has any). Read-only, `chunk` companies per query (about 0.3 s per company on the shared pooler, so a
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
                    },
                )
                for cid, uom in cur.fetchall():
                    later_by_co.setdefault(cid, []).append(uom)
    if with_units:
        return {cid: set(u) for cid, u in by_co.items()}
    out: dict[int, str] = {}
    for cid, uoms in by_co.items():
        code = corroborated_currency(uoms, later_by_co.get(cid))
        if code:
            out[cid] = code
    return out


LATEST_CORE_ANCHOR_UOMS_SQL = """
select c.cid, u.unit_name
from unnest(%(ids)s::bigint[]) as c(cid)
cross join lateral (
    select fl.id
    from core.filing fl
    where fl.company_id = c.cid and fl.form = any(%(forms)s)
    order by fl.period_of_report desc nulls last, fl.filing_date desc nulls last
    limit 1
) l
join core.fact f on f.filing_id = l.id and f.company_id = c.cid
join core.concept k on k.id = f.concept_id and k.tag = any(%(tags)s)
join core.unit u on u.id = f.unit_id
group by c.cid, u.unit_name
"""


def core_reporting_currencies(
    conn: Any, company_ids: Iterable[int]
) -> Mapping[int, str]:
    """reporting_currencies for companies the FSN store holds no anchor for: the same rule on core.fact's anchor units."""
    ids = sorted(set(company_ids))
    if not ids:
        return {}
    uoms: list[dict[int, list[str]]] = []
    with conn.cursor() as cur:
        for forms in (ANNUAL_FORMS, LATEST_PERIODIC_FORMS):
            cur.execute(
                LATEST_CORE_ANCHOR_UOMS_SQL,
                {"ids": ids, "forms": list(forms), "tags": list(ANCHOR_TAGS)},
            )
            by_co: dict[int, list[str]] = {}
            for cid, uom in cur.fetchall():
                by_co.setdefault(cid, []).append(uom)
            uoms.append(by_co)
    annual, latest = uoms
    found = {
        cid: corroborated_currency(u, latest.get(cid)) for cid, u in annual.items()
    }
    return {cid: code for cid, code in found.items() if code}
