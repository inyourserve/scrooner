"""Stage 5b -- Most-recent-value resolution (doc 14 Sec 1). analytics.
metric_value has multiple rows per company per metric (one per reported
period, not just the latest) -- checked live before writing doc 14: roic/
roe have FY and TTM rows (TTM updates every quarter, never more than ~3
months stale); every other of the 12 EDGAR-only metrics has FY and
Q1-Q4 rows, no TTM at all.

Rule, evidenced against real data: prefer the most recent TTM row if one
exists for that metric/company; otherwise take the row with the latest
period_end regardless of label. This naturally favors a fresher quarter
over a stale prior-year FY for the 12 metrics that have no TTM, and
favors TTM's quarterly-updating figure over FY for roic/roe.

Read-only against `analytics`/`core` -- the Screener never writes.

History-depth decision (2026-08-29): a company whose only available value
for a metric predates MIN_PERIOD_END is treated as having no confident
current data for it, not silently surfaced as "the most recent" -- XBRL
tagging predating ~2011 is sparse/unreliable (a real, live-checked finding:
27% of all core.period FY rows are pre-2015, mostly from the pre-mandatory-
XBRL era).

**Correction, same day**: the floor above only excludes dates BEFORE
2015 -- it does NOT guard against a malformed FUTURE-dated period, which
is a real, separate, and larger problem than first assumed. Checked live
after finding one bad row (a SPAR Group, Inc. fact end-dated
2104-12-31 -- a real filer XBRL context typo in their own 2016 10-K, not
a Scrooner parsing bug) that this file's own prior version wrongly
claimed the 2015 floor would "incidentally guard against": there are
134 real `core.period` rows dated more than a year past today, the worst
being 6016-06-30 (almost certainly a "2016"->"6016" single-digit
transposition in the source filing). A future-dated period sorts as the
MOST RECENT under this file's own `order by ... period_end desc` rule,
so if any canonical concept's mapped tag ever lands on one of these 134
rows, it would incorrectly win over real, current data. MAX_PERIOD_END
closes this the same way MIN_PERIOD_END closes the other end -- still a
display/resolution boundary only, core/analytics keep every row.
"""

from datetime import date, timedelta

import psycopg
import structlog

from scrooner_pipeline.common.sector_applicability import (
    BANK_SUPPRESSED_METRICS,
    apply_to_resolved,
    load_bank_company_ids,
)
from scrooner_pipeline.common import staleness, usd_guard
from scrooner_pipeline.common import reporting_currency as rcur

logger = structlog.get_logger()

MIN_PERIOD_END = date(2015, 1, 1)
FUTURE_DATE_GRACE_DAYS = 30  # small buffer, not zero -- avoids excluding a real period on the exact boundary day due to clock/timezone skew between this process and whatever wrote the row


def load_screenable_metric_catalog(conn: psycopg.Connection) -> dict[str, int]:
    """metric_name -> metric_definition_id, for every active metric --
    price-dependent ones (Market Cap, P/E, P/S, P/B, Dividend Yield, FCF
    Yield, EV/EBITDA, EV/Sales, PEG, Buyback Yield, Total Shareholder
    Yield) included as of 2026-09-10.

    Doc 14 Sec 5 originally scoped this to EDGAR-only metrics "until the
    price-dependent metrics have real computed values" -- pipeline/
    CLAUDE.md's own note already anticipated this exact widening ("no
    screener/ code change needed when that changes"). That's now true:
    checked live, market_cap has real values for 4,410/5,216 active
    companies (84.5%), trailing_pe for 3,270 (62.7%) -- real, usable
    coverage, not a token handful. No code below this function needed to
    change: the snapshot table, boolean-tree compiler, and citation
    logic in query.py already treat every metric_definition_id
    uniformly, price-dependent or not."""
    with conn.cursor() as cur:
        cur.execute(
            "select metric_name, id from analytics.metric_definition where status = 'active'"
        )
        return dict(cur.fetchall())


def resolve_most_recent_values(
    conn: psycopg.Connection,
    metric_definition_ids: list[int],
    as_of: date | None = None,
) -> dict[tuple[int, int], dict]:
    """(company_id, metric_definition_id) -> {value, period_label, period_end,
    formula_version, is_null_reason} for the single most-recent row per
    company/metric, per the TTM-preferred/latest-period_end rule above.
    Batch-loaded in one query, not per-company -- doc 04's correctness
    controls (load lookups up front, never a query per candidate row)."""
    if not metric_definition_ids:
        return {}
    max_period_end = (as_of or date.today()) + timedelta(days=FUTURE_DATE_GRACE_DAYS)
    with conn.cursor() as cur:
        cur.execute(
            """
            with ranked as (
                select mv.company_id, mv.metric_definition_id, mv.value, mv.period_label,
                       mv.period_end, mv.is_null_reason, md.formula_version,
                       row_number() over (
                           partition by mv.company_id, mv.metric_definition_id
                           order by (mv.period_label = 'TTM') desc, mv.period_end desc
                       ) as rn
                from analytics.metric_value mv
                join analytics.metric_definition md on md.id = mv.metric_definition_id
                where mv.metric_definition_id = any(%s)
                  and mv.period_end >= %s and mv.period_end <= %s
            )
            select company_id, metric_definition_id, value, period_label, period_end,
                   is_null_reason, formula_version
            from ranked
            where rn = 1
            """,
            (metric_definition_ids, MIN_PERIOD_END, max_period_end),
        )
        rows = cur.fetchall()

    result = {}
    for (
        company_id,
        metric_definition_id,
        value,
        period_label,
        period_end,
        is_null_reason,
        formula_version,
    ) in rows:
        result[(company_id, metric_definition_id)] = {
            "value": value,
            "period_label": period_label,
            "period_end": period_end,
            "is_null_reason": is_null_reason,
            "formula_version": formula_version,
        }
    non_usd = _suppress_non_usd(conn, result, metric_definition_ids)
    suppressed = _suppress_for_banks(conn, result, metric_definition_ids)
    stale = _suppress_stale(conn, result)
    logger.info(
        "screener.resolve.done",
        metric_count=len(metric_definition_ids),
        resolved_pairs=len(result),
        bank_suppressed=suppressed,
        stale_suppressed=stale,
        non_usd_suppressed=non_usd,
    )
    return result


def _suppress_non_usd(
    conn: psycopg.Connection,
    result: dict[tuple[int, int], dict],
    metric_definition_ids: list[int],
) -> int:
    """A non-USD reporter's money and price-based values are never served as USD (common/usd_guard.py): replaced by null plus
    `non_usd_reporting`, for stored rows written before the writers' own guard too. analytics.metric_value is not touched."""
    with conn.cursor() as cur:
        cur.execute(
            "select id from analytics.metric_definition where id = any(%s) and metric_name <> all(%s)",
            (metric_definition_ids, sorted(usd_guard.currency_neutral_metrics())),
        )
        withheld = {row[0] for row in cur.fetchall()}
    valued = {
        cid
        for (cid, mid), data in result.items()
        if mid in withheld and data["value"] is not None
    }
    non_usd = usd_guard.non_usd_companies(conn, valued)
    reasons = rcur.hold_reasons(conn, non_usd)
    hidden = 0
    for (cid, mid), data in result.items():
        if cid in non_usd and mid in withheld and data["value"] is not None:
            data["value"] = None
            data["is_null_reason"] = reasons[cid]
            hidden += 1
    return hidden


def _suppress_stale(
    conn: psycopg.Connection, result: dict[tuple[int, int], dict]
) -> int:
    """Staleness guard (common/staleness.py): a value more than 1 fiscal year
    (annual) or 2 quarters (quarterly/TTM) behind the company's OWN latest
    filed period is replaced by null plus the reason, so the screening
    snapshot never serves an old value as current. Runs after the bank
    suppression, so a bank's stated reason is never overwritten. One
    set-based read of core.filing for the companies in `result`; no writes,
    analytics.metric_value untouched."""
    company_ids = {company_id for company_id, _ in result}
    if not company_ids:
        return 0
    with conn.cursor() as cur:
        latest = staleness.load_latest_filed_periods(cur, company_ids)
    return staleness.apply_to_resolved(result, latest)


def _suppress_for_banks(
    conn: psycopg.Connection,
    result: dict[tuple[int, int], dict],
    metric_definition_ids: list[int],
) -> int:
    """Bank applicability (common/sector_applicability.py): a bank's value for
    a suppressed metric is replaced by null plus a stated reason, so the
    screening snapshot (built from this function) and any live resolve never
    carry a misleading bank value. analytics.metric_value is not touched.
    Read-only: two light lookups, no writes."""
    with conn.cursor() as cur:
        cur.execute(
            "select id, metric_name from analytics.metric_definition where id = any(%s)",
            (metric_definition_ids,),
        )
        suppressed_ids = {
            metric_id: BANK_SUPPRESSED_METRICS[name]
            for metric_id, name in cur.fetchall()
            if name in BANK_SUPPRESSED_METRICS
        }
        if not suppressed_ids:
            return 0
        bank_ids = load_bank_company_ids(cur)  # whole population, one set-based query
    return apply_to_resolved(result, bank_ids, suppressed_ids)
