"""Stage 4a-3 -- Active/stale/unknown/delisted status inference (doc 13,
Sec 4; `delisted` added doc 23 Stage C / doc 24 Phase 1).

No EDGAR field literally says "delisted" -- checked directly, `category`
is a filer-size classification ("Large accelerated filer"), not a
listing-status flag. Filing-recency is the only honest signal for
active/stale/unknown.

Form 15/15F's mere presence is NOT, on its own, a reliable delisting
signal -- found live, the hard way, on the very first real check of this
logic. The golden-10 turned out NOT to be delisting-free after all: the
initial rerun surfaced 4 real Form 15/15D rows for JPMorgan Chase & Co
(CIK 0000019617), which looked like exactly the evidence doc 23 expected
-- until each was actually fetched and read. All four are filed by
"Chase Capital I" / "JPM Capital I" / "JPM Capital II", wholly separate
financing-subsidiary trusts that share JPM's parent CIK for filing
purposes (the same issuer-vs-filer ambiguity doc 19 already found
repeatedly for Schedule 13G and Form 4), deregistering specific debt
instruments ("7.67% Capital Securities, Series A", "7.95%/7.54%
Cumulative Capital Securities") -- not JPM's common stock, and not JPM
itself going private. A large financial-holding-company CIK routinely
registers and deregisters individual debt/trust-preferred security
series under its own CIK as a normal part of running a capital-markets
program; that has nothing to do with whether its common equity is still
listed.

The fix, also confirmed live: every real Form 15's cover page has a
fixed field, "Title of each class of securities covered by this Form"
-- American Woodmark's genuine 2026 delisting says "Common Stock (no
par value)"; JPM's three subsidiary-trust filings say specific debt
instrument names, never "common stock". `_is_common_stock_deregistration`
fetches the filing's full-submission text (same pattern as
beneficial_ownership.py's CUSIP extraction) and requires that field to
actually mention "common stock" before trusting the signal -- doc 23's
original "zero new fetch, form-type presence alone is enough" claim for
this stage was wrong, corrected here with real evidence, not assumed
away.

Two more rules (2026-12-27), both read the collector's filing index
(raw.sec_filing_documents) as well as core.filing:
- A Form 15 is NOT a delisting when the same CIK filed an 8-K12B / 8-K12G3
  (successor issuer) no earlier than SUCCESSOR_NOTICE_WINDOW_DAYS before it, or
  a periodic report after it. Infinity Natural Resources (CIK 0002029118): a
  holding-company reorganization, 8-K12B 2026-12-01, then a Form 15 on
  2026-12-14 for the OLD entity's shares only. The notice comes before the Form
  15, hence the backward window. core.filing does not keep 8-K12B
  (normalizer.identity.FORM_ALLOWLIST), so the index is the only stored source.
  The periodic half also needs the index: identity runs only for 'active'
  companies, so core.filing can lag for one already flagged (Rhino Bitcoin:
  Form 15 2026-02-12, 10-Q 2026-12-23).
- A company whose newest N-CSR / N-CSRS is later than its newest 10-K/10-Q
  family report now reports as a registered fund (Ellington Credit): never
  'active'. The status column allows only the four values below, so it is
  'stale' with a `registered_fund_report:` reason.

Not modelled: a Form 15 filed days ago with nothing after it is 'delisted' at
once, although the next report would not be due yet. There is no
'recently deregistered, unconfirmed' state.

Four states, deliberately not three:
- delisted: a Form 15/15F-family filing exists in core.filing for this
  company AND its own cover page confirms the deregistered security is
  common stock (checked live via SEC fetch, not inferred from form type
  alone) -- checked BEFORE the recency logic below, since a deregistered
  company's 10-K/10-Q history is expected to just stop, which recency
  alone would otherwise misreport as merely "stale." AND (found live
  2026-09-02) no qualifying 10-K/10-Q was filed after that Form 15's own
  date -- 222 real active companies (AMD, Intel, HP, Caterpillar, US
  Bancorp among them) had a "common stock" Form 15 confirmed correctly by
  the cover-page check above, yet 192 of them kept filing real 10-Ks/10-Qs
  for years or decades afterward. A cover-page match alone isn't proof the
  company itself went dark -- see `_load_latest_form15_dates`'s own
  docstring for the fix.
- active: a 10-K or 10-Q filed within STALE_THRESHOLD_DAYS
- stale: no qualifying filing within that window, reason unconfirmed --
  NEVER 'delisted' unless the real, confirmed common-stock signal above
  is present. This project has no OTHER data source that actually
  confirms delisting, and asserting it anyway would be exactly the
  wrong-but-plausible failure mode Mapper's Day 4 ROIC bug was fixed to
  prevent.
- unknown: no qualifying filing at all (nothing to judge from)

Threshold: 18 months. SEC requires quarterly (10-Q) financial reporting for
a domestic operating company, so even a company that's badly behind on
filings would need an unusual, specific reason to go this long dark while
still technically active -- a generous margin, not a tight one, chosen to
minimize false 'stale' flags rather than to catch every real gap quickly.
"""

import re
from datetime import date, timedelta
from typing import Any

import psycopg
import structlog

from scrooner_pipeline.common.rule_flags import (
    RULE_SHARED_ACCESSION_PRIMARY,
    rule_enabled,
)
from scrooner_pipeline.common.sec_client import SECClient

logger = structlog.get_logger()

STALE_THRESHOLD_DAYS = 18 * 30  # ~18 months, see module docstring

QUALIFYING_FORMS = {
    "10-K",
    "10-K/A",
    "10-Q",
    "10-Q/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
}

DEREGISTRATION_FORMS = {
    "15-12G",
    "15-12G/A",
    "15-15D",
    "15-15D/A",
    "15F-12B",
    "15F-12B/A",
    "15F-12G",
    "15F-12G/A",
}

SUCCESSOR_NOTICE_FORMS = {"8-K12B", "8-K12B/A", "8-K12G3", "8-K12G3/A"}
# a successor notice precedes the old entity's Form 15 (INR: 13 days)
SUCCESSOR_NOTICE_WINDOW_DAYS = 90

REGISTERED_FUND_REPORT_FORMS = {"N-CSR", "N-CSR/A", "N-CSRS", "N-CSRS/A"}

_TAG_RE = re.compile(r"<[^>]+>")
_TITLE_OF_CLASS_RE = re.compile(
    r"([^()]{2,150}?)\s*\(Title of each class of securities covered by this Form\)",
    re.IGNORECASE,
)


def _is_common_stock_deregistration(
    sec: SECClient, cik: str, accession_number: str
) -> bool | None:
    """True / False from the cover page's own field; None when it could not be read
    (fetch failed, or the field is not found), which is not evidence either way."""
    cik_int = str(int(cik))
    acc_no_dash = accession_number.replace("-", "")
    url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_dash}/{accession_number}.txt"
    try:
        resp = sec.get(url)
    except Exception:
        logger.warning(
            "status.form15_fetch_failed", cik=cik, accession_number=accession_number
        )
        return None
    clean = _TAG_RE.sub(" ", resp.text)
    clean = re.sub(r"\s+", " ", clean)
    match = _TITLE_OF_CLASS_RE.search(clean)
    if match is None:
        logger.warning(
            "status.form15_cover_unparsed", cik=cik, accession_number=accession_number
        )
        return None
    return "common stock" in match.group(1).lower()


_LATEST_FILING_DATES_WITH_REGISTRANTS_SQL = """
    select company_id, max(filing_date) from (
        select company_id, filing_date
        from core.filing
        where company_id = any(%s) and form = any(%s) and filing_date is not null
        union all
        select r.company_id, f.filing_date
        from core.filing_registrant r
        join core.filing f on f.accession_number = r.accession_number
        where r.company_id = any(%s) and r.role in ('primary', 'co_registrant')
          and f.form = any(%s) and f.filing_date is not null
    ) x group by company_id
"""


def _load_latest_filing_dates(
    conn: psycopg.Connection, company_ids: list[int]
) -> dict[int, date | None]:
    if not company_ids:
        return {}
    with conn.cursor() as cur:
        if rule_enabled(RULE_SHARED_ACCESSION_PRIMARY):
            # entity.shared_accession_primary_filer@1: a company is not 'stale' while a
            # filing it is a registrant of (primary OR co-registrant) is recent.
            cur.execute(
                _LATEST_FILING_DATES_WITH_REGISTRANTS_SQL,
                (
                    company_ids,
                    sorted(QUALIFYING_FORMS),
                    company_ids,
                    sorted(QUALIFYING_FORMS),
                ),
            )
            return dict(cur.fetchall())
        cur.execute(
            """
            select company_id, max(filing_date)
            from core.filing
            where company_id = any(%s) and form = any(%s) and filing_date is not null
            group by company_id
            """,
            (company_ids, sorted(QUALIFYING_FORMS)),
        )
        return dict(cur.fetchall())


def _load_latest_index_dates(
    conn: psycopg.Connection, company_ids: list[int], forms: set[str]
) -> dict[int, date]:
    """Newest filing_date per company among `forms` in the collector's filing
    index. The index is complete only from August 2026; core.filing drops the
    successor and fund forms and lags for companies that are not 'active'."""
    if not company_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.id, max(d.filing_date)
            from core.company c
            join raw.sec_filing_documents d on d.cik = c.cik
            where c.id = any(%s) and d.form = any(%s) and d.filing_date is not null
            group by c.id
            """,
            (company_ids, sorted(forms)),
        )
        return dict(cur.fetchall())


def _load_latest_form15_dates(
    conn: psycopg.Connection, company_ids: list[int]
) -> dict[int, date | None]:
    """Newest Form 15/15F filing_date per company -- used to sanity-check a
    confirmed common-stock deregistration signal against filing recency
    (see module docstring, 2026-09-02 finding: AMD/Intel/HP/Caterpillar/US
    Bancorp and 188 others all had a decades-old Form 15-12G on record, each
    followed by continuous real 10-K/10-Q filings for years or decades
    after -- almost certainly a historical Section 12(g)-to-12(b) exchange
    up-listing or a specific security-class deregistration under a shared
    CIK, not the company going private. A confirmed 'common stock' cover-
    page match is not sufficient on its own once a qualifying filing exists
    after it."""
    if not company_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select company_id, max(filing_date)
            from core.filing
            where company_id = any(%s) and form = any(%s) and filing_date is not null
            group by company_id
            """,
            (company_ids, sorted(DEREGISTRATION_FORMS)),
        )
        return dict(cur.fetchall())


def _load_candidate_deregistrations(
    conn: psycopg.Connection, company_ids: list[int]
) -> dict[int, list[tuple[str, str]]]:
    """company_id -> [(cik, accession_number), ...] for every Form 15/15F
    filing on record -- candidates only, NOT yet confirmed as a real
    common-stock delisting (see module docstring's JPM finding)."""
    if not company_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select f.company_id, c.cik, f.accession_number
            from core.filing f join core.company c on c.id = f.company_id
            where f.company_id = any(%s) and f.form = any(%s)
            """,
            (company_ids, sorted(DEREGISTRATION_FORMS)),
        )
        candidates: dict[int, list[tuple[str, str]]] = {}
        for company_id, cik, accession_number in cur.fetchall():
            candidates.setdefault(company_id, []).append((cik, accession_number))
        return candidates


def _confirm_deregistered_company_ids(
    sec: SECClient, candidates: dict[int, list[tuple[str, str]]]
) -> tuple[set[int], set[int]]:
    """Fetches and checks each candidate's own cover page -- only a
    confirmed common-stock deregistration counts, per the module
    docstring's JPM/Chase-Capital-trust finding. Stops at the first
    confirmed hit per company; a company with 3 non-equity Form 15s (like
    JPM) correctly stays un-flagged even after checking all 3.
    Returns (confirmed, unread): `unread` companies have no confirmed filing
    and at least one cover page that could not be read."""
    confirmed: set[int] = set()
    unread: set[int] = set()
    for company_id, filings in candidates.items():
        for cik, accession_number in filings:
            found = _is_common_stock_deregistration(sec, cik, accession_number)
            if found:
                confirmed.add(company_id)
                unread.discard(company_id)
                break
            if found is None:
                unread.add(company_id)
    return confirmed, unread


def compute_status(
    latest_filing_date: date | None,
    as_of: date,
    is_deregistered: bool = False,
    latest_fund_report_date: date | None = None,
) -> tuple[str, str]:
    if is_deregistered:
        return "delisted", "form_15_common_stock_confirmed"
    if latest_fund_report_date is not None and (
        latest_filing_date is None or latest_fund_report_date > latest_filing_date
    ):
        return "stale", f"registered_fund_report:{latest_fund_report_date.isoformat()}"
    if latest_filing_date is None:
        return "unknown", "no_qualifying_filing_on_record"
    age_days = (as_of - latest_filing_date).days
    if age_days <= STALE_THRESHOLD_DAYS:
        return "active", f"filed:{latest_filing_date.isoformat()}"
    return "stale", f"no_filing_since:{latest_filing_date.isoformat()}"


def _deregistration_overridden_by_later_filing(
    latest_filing_date: date | None, form15_date: date | None
) -> bool:
    """True when a real qualifying 10-K/10-Q was filed after the newest
    Form 15/15F on record -- see module docstring's 2026-09-02 finding."""
    return (
        latest_filing_date is not None
        and form15_date is not None
        and latest_filing_date > form15_date
    )


def _deregistration_overridden_by_successor_notice(
    successor_date: date | None, form15_date: date | None
) -> bool:
    """True when the same CIK filed a successor-issuer notice around or after the
    newest Form 15: the Form 15 covers the predecessor's securities only."""
    return (
        successor_date is not None
        and form15_date is not None
        and successor_date >= form15_date - timedelta(days=SUCCESSOR_NOTICE_WINDOW_DAYS)
    )


def _evidence_accessions(
    conn: psycopg.Connection, wanted: list[tuple[str, set[str], date | None]]
) -> list[str | None]:
    """For each (cik, forms, filing_date): the accession of that filing, from the index or core.filing."""
    if not wanted:
        return []
    ciks = sorted({c for c, _, _ in wanted})
    forms = sorted(set().union(*(f for _, f, _ in wanted)))
    dates = sorted({d for _, _, d in wanted if d is not None})
    with conn.cursor() as cur:
        cur.execute(
            """
            select d.cik, d.form, d.filing_date, d.accession_number
            from raw.sec_filing_documents d
            where d.cik = any(%s) and d.form = any(%s) and d.filing_date = any(%s)
            union all
            select c.cik, f.form, f.filing_date, f.accession_number
            from core.filing f join core.company c on c.id = f.company_id
            where c.cik = any(%s) and f.form = any(%s) and f.filing_date = any(%s)
            """,
            (ciks, forms, dates) * 2,
        )
        rows = cur.fetchall()
    return [
        next(
            (a for c, f, d, a in rows if c == cik and f in wanted_forms and d == filed),
            None,
        )
        for cik, wanted_forms, filed in wanted
    ]


def update_status(
    conn: psycopg.Connection,
    ciks: set[str],
    as_of: date | None = None,
    dry_run: bool = False,
    hold_new_changes: bool = False,
    report_only_ciks: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """A company whose status depends on a Form 15 cover page that could not be
    read keeps its current row, and its CIK is listed in `cover_page_unread`.
    `dry_run` writes nothing and returns the rows in `would_write`.

    `hold_new_changes` (the nightly while STATUS_UNFLAG_APPLY is not on): each company is judged twice, by the
    earlier rule (core.filing dates only, no successor notice, no fund report) and by the current one. A status
    change is HELD, nothing written for the company, when it leaves 'delisted' (any un-flag) or when the earlier
    rule would not have made it; held rows come back in `held`. Where both rules agree, the earlier rule's row is
    written, so the nightly writes what it wrote before. `report_only_ciks` (companies only the new selection
    picks up) are never written; their status changes are listed in `held` too."""
    as_of = as_of or date.today()
    with conn.cursor() as cur:
        cur.execute(
            "select id, cik, status from core.company where cik = any(%s)",
            (sorted(ciks),),
        )
        found = cur.fetchall()
    company_id_by_cik = {cik: cid for cid, cik, _ in found}
    current_status = {cid: status for cid, _, status in found}

    company_ids = list(company_id_by_cik.values())
    latest_by_company = _load_latest_filing_dates(conn, company_ids)
    core_latest_by_company = dict(latest_by_company)
    for cid, filed in _load_latest_index_dates(
        conn, company_ids, QUALIFYING_FORMS
    ).items():
        latest_by_company[cid] = max(filed, latest_by_company.get(cid) or filed)
    successor_by_company = _load_latest_index_dates(
        conn, company_ids, SUCCESSOR_NOTICE_FORMS
    )
    fund_by_company = _load_latest_index_dates(
        conn, company_ids, REGISTERED_FUND_REPORT_FORMS
    )
    form15_by_company = _load_latest_form15_dates(conn, company_ids)
    candidates = _load_candidate_deregistrations(conn, company_ids)
    with SECClient() as sec:
        deregistered_company_ids, unread_company_ids = (
            _confirm_deregistered_company_ids(sec, candidates)
        )

    rows = []
    held: list[dict[str, Any]] = []
    unread: list[str] = []
    stats: dict[str, Any] = {
        "considered": 0,
        "active": 0,
        "stale": 0,
        "unknown": 0,
        "delisted": 0,
        "no_company": 0,
        "delisting_signal_overridden_by_later_filing": 0,
        "delisting_signal_overridden_by_successor_notice": 0,
    }
    for cik in sorted(ciks):
        stats["considered"] += 1
        company_id = company_id_by_cik.get(cik)
        if company_id is None:
            stats["no_company"] += 1
            continue
        latest = latest_by_company.get(company_id)
        is_deregistered = company_id in deregistered_company_ids
        form15 = form15_by_company.get(company_id)
        successor = successor_by_company.get(company_id)
        successor_notice = None
        # an unread cover page matters only when no later report or successor
        # notice settles the status by itself
        if company_id in unread_company_ids and not (
            _deregistration_overridden_by_later_filing(latest, form15)
            or _deregistration_overridden_by_successor_notice(successor, form15)
        ):
            unread.append(cik)
            continue
        if is_deregistered and _deregistration_overridden_by_later_filing(
            latest, form15
        ):
            is_deregistered = False
            stats["delisting_signal_overridden_by_later_filing"] += 1
        elif is_deregistered and _deregistration_overridden_by_successor_notice(
            successor, form15
        ):
            is_deregistered = False
            successor_notice = successor
            stats["delisting_signal_overridden_by_successor_notice"] += 1
        status, reason = compute_status(
            latest, as_of, is_deregistered, fund_by_company.get(company_id)
        )
        if successor_notice:
            reason = f"successor_notice:{successor_notice.isoformat()};{reason}"
        stats[status] += 1
        row = {
            "company_id": company_id,
            "status": status,
            "status_as_of": as_of,
            "status_reason": reason,
        }
        current = current_status[company_id]
        report_only = cik in report_only_ciks
        if hold_new_changes or report_only:
            core_latest = core_latest_by_company.get(company_id)
            old_status, old_reason = compute_status(
                core_latest,
                as_of,
                company_id in deregistered_company_ids
                and not _deregistration_overridden_by_later_filing(core_latest, form15),
            )
            if status != current and (
                report_only or current == "delisted" or status != old_status
            ):
                evidence: tuple[set[str], date | None]
                if successor_notice:
                    evidence = (SUCCESSOR_NOTICE_FORMS, successor_notice)
                elif reason.startswith("registered_fund_report"):
                    evidence = (
                        REGISTERED_FUND_REPORT_FORMS,
                        fund_by_company[company_id],
                    )
                elif status == "delisted":
                    evidence = (DEREGISTRATION_FORMS, form15)
                else:
                    evidence = (QUALIFYING_FORMS, latest)
                held.append(
                    {
                        "cik": cik,
                        "company_id": company_id,
                        "current_status": current,
                        "status": status,
                        "status_reason": reason,
                        "evidence": evidence,
                    }
                )
                continue
            if report_only:
                continue
            if status == old_status:
                row["status_reason"] = old_reason
        rows.append(row)

    if rows and not dry_run:
        with conn.cursor() as cur:
            cur.executemany(
                """
                update core.company
                   set status = %(status)s, status_as_of = %(status_as_of)s, status_reason = %(status_reason)s
                 where id = %(company_id)s
                """,
                rows,
            )
        conn.commit()

    accessions = _evidence_accessions(conn, [(h["cik"], *h["evidence"]) for h in held])
    for h, accession in zip(held, accessions):
        del h["evidence"]
        h["evidence_accession"] = accession
    if unread:
        logger.warning("company_master.status.cover_page_unread", ciks=unread)
    logger.info("company_master.status.done", **stats)
    stats["cover_page_unread"] = unread
    stats["held"] = held
    if dry_run:
        cik_by_id = {cid: cik for cik, cid in company_id_by_cik.items()}
        stats["would_write"] = [
            {
                "cik": cik_by_id[r["company_id"]],
                "current_status": current_status[r["company_id"]],
                **r,
            }
            for r in rows
        ]
    return stats
