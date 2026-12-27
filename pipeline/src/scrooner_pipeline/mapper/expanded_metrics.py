"""Expanded price/EBITDA-based metrics (doc 18 Tier A / doc 26, built
2026-08-18): Net Debt/EBITDA, EV/EBITDA, EV/Sales, PEG Ratio, Buyback
Yield, Total Shareholder Yield, Institutional Ownership %, Share Count
Dilution Trend. Separate from price_metrics.py (doc 25's
own 6 locked metrics) because these mix analytics.metric_value inputs
(ebitda, market_cap, trailing_pe, dividend_yield, eps_growth_yoy) with
canonical_fact inputs in ways calculate.py's generic per-concept engine
can't express -- same reasoning as price_metrics.py itself, one level
further removed (this module depends on price_metrics.py's OWN output
existing already; run calculate-price-metrics before this).

Net Debt/EBITDA does NOT require a real price (Net Debt and EBITDA are
both price-independent) -- computed unconditionally. EV/EBITDA, EV/Sales,
PEG, Buyback Yield, and Total Shareholder Yield all genuinely need
Market Cap, so they're null (with a real reason) for any company
price_metrics.py couldn't price.

PEG uses EPS growth as a plain percentage number (e.g. 15, not 0.15) --
the conventional PEG convention (Price/Earnings ÷ Growth Rate). Null,
not a nonsensical negative/near-zero ratio, when growth is zero or
negative -- a shrinking company's PEG isn't a meaningful valuation
signal (same "N/M" treatment doc 10's own study document already flags
as necessary for negative-denominator ratios).

Dilution (for Total Shareholder Yield) is shares outstanding now vs.
~1 year ago (same day-band tolerance periods.py itself uses for a
full-year span, 350-380 days) -- reuses the exact shares_outstanding
value (with company_master's multi-class fallback) price_metrics.py
already resolves, not a second source of truth.
"""

from datetime import date, timedelta
from decimal import Decimal

import psycopg
import structlog

from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.common.config import settings
from scrooner_pipeline.common.errors import log_error, safe_rollback
from scrooner_pipeline.mapper import rule_flags, shown_source, ttm_guards
from scrooner_pipeline.mapper.reason_store import (
    BlankReason,
    NullReasonSink,
    ReasonSink,
)
from scrooner_pipeline.mapper.rule_flags import DECISIONS, GuardDecision
from scrooner_pipeline.mapper.price_metrics import (
    _latest_instant_fact,
    _load_shares_outstanding_fallback,
    _dated_rows,
    _load_quarterly_facts,
    _latest_quarter,
    _ttm_sum,
)

logger = structlog.get_logger()

FULL_YEAR_MIN_DAYS, FULL_YEAR_MAX_DAYS = 350, 380

# Found live 2026-10-05 (doc/planning/51 Finding 22): _ebitda_ttm()/
# _fcf_ttm() had zero check on how recent their 4 summed quarters actually
# are -- a company whose quarterly ebitda/fcf computation simply stopped
# (data gap, a later stage no longer running for it) kept returning its
# last-known 4 quarters forever, silently mislabeled "TTM". SITE Centers
# Corp's real case: 4 quarters from 2020, presented as a current $492.6M
# TTM EBITDA with no flag. Confirmed systemic: 532/3,330 companies (16%)
# for ebitda, 640/4,087 (16%) for fcf, more than 15 months stale. A TTM
# should never be more than one quarter + filing lag stale -- 5 months
# (150 days) gives real room for a company's own filing cadence/lag
# without accepting a multi-quarter-old snapshot as "current."
TTM_STALENESS_THRESHOLD_DAYS = 150

# Same materiality floor as calculate.py's REVENUE_DENOMINATOR_METRICS
# fix (2026-09-27) -- see ebitda_margin's own computation below for the
# real, confirmed example (Inhibikase Therapeutics' genuine $1 TTM
# revenue).
REVENUE_TTM_MATERIALITY_FLOOR = Decimal("1000000")

# The 9 metrics this module actually WRITES -- everything else in the
# metric_ids dict passed into calculate_expanded_metrics_for_company()
# (ebitda, market_cap, trailing_pe, eps_growth_yoy, dividend_yield,
# debtor_days, inventory_days, payables_days) is a dependency this module
# only READS, computed and owned by price_metrics.py/calculate.py. Found
# live 2026-09-03: the per-company delete used to scope by
# `metric_ids.values()` (the FULL dict, reads included), silently wiping
# those 7 dependency metrics' real, already-computed TTM rows on every
# calculate-expanded-metrics run, with no reinsert to replace them (this
# module has no code path that recomputes market_cap et al). Every rerun
# made the problem worse, not better -- market_cap/trailing_pe/
# dividend_yield ended up at a genuine 0% company-wide after several
# reruns today, even though calculate-price-metrics had computed them
# correctly hours earlier. The delete must only ever touch this set.
OUTPUT_METRIC_NAMES = frozenset(
    {
        "net_debt_ebitda",
        "ev_ebitda",
        "ev_sales",
        "peg_ratio",
        "buyback_yield",
        "total_shareholder_yield",
        "institutional_ownership_pct",
        "share_dilution_trend",
        "cash_conversion_cycle",
        # Added 2026-09-05 (financials display spec gap-fill).
        "ebitda_margin",
        "debt_to_ebitda",
        "fcf_per_share",
        "share_repurchases_pct_fcf",
        "dividends_pct_fcf",
        # Added 2026-09-08 (Data Sanity Layer finding): a TTM `ebitda` row,
        # NOT a new dependency conflict with the comment above -- `ebitda`'s
        # Q1-Q4/FY rows (calculate.py's own output) are untouched, since the
        # delete below is scoped to period_label='TTM' only, which no other
        # writer has ever produced for this metric_definition_id. Real bug
        # found live: yfinance's ebitda ($168.0B for AAPL) matched
        # _ebitda_ttm()'s own already-correct sum of 4 quarters ($167.96B)
        # almost exactly, but that sum was never persisted anywhere reachable
        # -- every other consumer (and the sanity layer's "most recent
        # period" query) could only see a single quarter's ebitda ($39.0B),
        # a ~4x understatement that looked like a data bug but was actually
        # a missing row. See doc/learnings/2026-09-08-data-sanity-layer.md.
        "ebitda",
    }
)


def _load_concept_ids(conn: psycopg.Connection, names: set[str]) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute(
            "select name, id from analytics.canonical_concept where name = any(%s)",
            (sorted(names),),
        )
        return dict(cur.fetchall())


def _latest_metric_value(
    conn: psycopg.Connection, company_id: int, metric_definition_id: int
) -> Decimal | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select value from analytics.metric_value
            where company_id = %s and metric_definition_id = %s and value is not null
            order by (period_label = 'TTM') desc, period_end desc
            limit 1
            """,
            (company_id, metric_definition_id),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _ebitda_ttm(
    conn: psycopg.Connection,
    company_id: int,
    ebitda_metric_id: int,
    current_end: date | None = None,
) -> Decimal | None:
    """Sum of the 4 most recent quarterly `ebitda` metric_value rows --
    same trailing-quarter idea as price_metrics.py's TTM concepts, but
    over metric_value (ebitda is a metric, not a canonical_fact concept),
    so it needs its own small loader rather than reusing _ttm_sum's
    canonical_fact-shaped input directly.

    Guards against staleness (2026-10-05, doc/planning/51 Finding 22):
    returns None if the most recent of the 4 quarters is more than
    TTM_STALENESS_THRESHOLD_DAYS old -- without this, a company whose
    quarterly ebitda computation stopped updating keeps returning its
    last-known 4 quarters forever, silently mislabeled a current "TTM"."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select mv.value, mv.period_end
            from analytics.metric_value mv
            where mv.company_id = %s and mv.metric_definition_id = %s
              and mv.period_label in ('Q1', 'Q2', 'Q3', 'Q4') and mv.value is not null
            order by mv.period_end desc
            limit 4
            """,
            (company_id, ebitda_metric_id),
        )
        rows = cur.fetchall()
    if len(rows) < 4:
        return None
    most_recent_end = rows[0][1]
    if (date.today() - most_recent_end).days > TTM_STALENESS_THRESHOLD_DAYS:
        return None
    return _apply_window_guard(
        conn,
        company_id,
        ebitda_metric_id,
        "ebitda",
        sum((Decimal(value) for value, _end in rows), Decimal(0)),
        current_end,
    )


def _fcf_ttm(
    conn: psycopg.Connection,
    company_id: int,
    fcf_metric_id: int,
    current_end: date | None = None,
) -> Decimal | None:
    """Sum of the 4 most recent quarterly `fcf` metric_value rows --
    identical shape to _ebitda_ttm above (fcf is also a metric, not a
    canonical_fact concept), added 2026-09-05 for fcf_per_share/
    share_repurchases_pct_fcf/dividends_pct_fcf. Same staleness guard as
    _ebitda_ttm above -- see its docstring."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select mv.value, mv.period_end
            from analytics.metric_value mv
            where mv.company_id = %s and mv.metric_definition_id = %s
              and mv.period_label in ('Q1', 'Q2', 'Q3', 'Q4') and mv.value is not null
            order by mv.period_end desc
            limit 4
            """,
            (company_id, fcf_metric_id),
        )
        rows = cur.fetchall()
    if len(rows) < 4:
        return None
    most_recent_end = rows[0][1]
    if (date.today() - most_recent_end).days > TTM_STALENESS_THRESHOLD_DAYS:
        return None
    return _apply_window_guard(
        conn,
        company_id,
        fcf_metric_id,
        "fcf",
        sum((Decimal(value) for value, _end in rows), Decimal(0)),
        current_end,
    )


# --- Tier 0 guards (Data Engineer lane 2, 2026-10-22) -------------------
# RF-01 ttm.consecutive_window@1 (W1) and RF-02 ttm.age_guard@1 (W2). Both
# default OFF: with no SCROONER_RULES_ENABLED / SCROONER_RULES_DRYRUN entry the
# code below is never reached and every value and reason is the legacy one.
# See mapper/rule_flags.py (modes), mapper/ttm_guards.py (rules and evidence).
REASON_SINK: ReasonSink = NullReasonSink()

WINDOW_CONSUMERS = {
    "ebitda": (
        "ebitda",
        "net_debt_ebitda",
        "ebitda_margin",
        "debt_to_ebitda",
        "ev_ebitda",
    ),
    "fcf": ("fcf_per_share", "share_repurchases_pct_fcf", "dividends_pct_fcf"),
    "revenue": ("ebitda_margin", "ev_sales"),
    "share_buybacks": (
        "buyback_yield",
        "share_repurchases_pct_fcf",
        "total_shareholder_yield",
    ),
    "dividends_paid": ("dividends_pct_fcf", "total_shareholder_yield"),
}
AGE_CONSUMERS = {
    "share_buybacks": (
        "buyback_yield",
        "share_repurchases_pct_fcf",
        "total_shareholder_yield",
    ),
    "dividends_paid": ("dividends_pct_fcf", "total_shareholder_yield"),
}
# Composites that need ALL their components current and on one window end
# (RF-02 v2). total_shareholder_yield is a registered consumer of both.
COMPOSITE_COMPONENTS = {"total_shareholder_yield": ("share_buybacks", "dividends_paid")}
# Filing-evidenced zeros (none exist until lane 1's cell_evidence does).
ZERO_EVIDENCE: ttm_guards.ZeroEvidence = ttm_guards.NoZeroEvidence()
UNEVIDENCED_CODE = ttm_guards.ZERO_NOT_PROVEN
# Hidden cells are defect(guard_hidden) with this root cause (evidence_pending).
UNEVIDENCED_ROOT_CAUSE = "evidence_pending"


def _guard_reason(code: str, data_point: str) -> str:
    return f"guard:{code}:{data_point}"


def _record(
    mode: str,
    rule_id: str,
    company_id: int,
    data_point: str,
    outcome: str,
    reason_code: str | None,
    old_value: Decimal | None,
    new_value: Decimal | None,
    detail: str,
    consumers: tuple[str, ...],
    root_cause_class: str | None = None,
) -> None:
    as_of = date.today()
    DECISIONS.add(
        GuardDecision(
            rule_id=rule_id,
            mode=mode,
            company_id=company_id,
            data_point=data_point,
            period_grain="TTM",
            period_start=as_of,
            period_end=as_of,
            outcome=outcome,
            reason_code=reason_code,
            old_value=old_value,
            new_value=new_value,
            detail=detail,
            consumers=consumers,
        )
    )
    if mode == rule_flags.ON and outcome == "hidden" and reason_code:
        for consumer in consumers:
            REASON_SINK.add(
                BlankReason(
                    company_id=company_id,
                    data_point_name=consumer,
                    period_grain="TTM",
                    period_start=as_of,
                    period_end=as_of,
                    rule_id=rule_id,
                    reason_code=reason_code,
                    root_cause_class=root_cause_class,
                    detail={"input": data_point, "detail": detail},
                )
            )


def _load_quarter_rows(
    conn: psycopg.Connection, company_id: int, metric_definition_id: int
) -> list[ttm_guards.QuarterRow]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select mv.value, mv.period_start, mv.period_end, mv.period_label
            from analytics.metric_value mv
            where mv.company_id = %s and mv.metric_definition_id = %s
              and mv.period_label in ('Q1', 'Q2', 'Q3', 'Q4') and mv.value is not null
            order by mv.period_end desc
            limit 12
            """,
            (company_id, metric_definition_id),
        )
        return ttm_guards.rows_from_tuples(cur.fetchall())


def _newest_metric_quarter_end(
    conn: psycopg.Connection, company_id: int, metric_definition_ids: list[int]
) -> date | None:
    """Newest quarter these metrics have a row for, HELD (null) rows included."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select max(mv.period_end) from analytics.metric_value mv
            where mv.company_id = %s and mv.metric_definition_id = any(%s)
              and mv.period_label in ('Q1', 'Q2', 'Q3', 'Q4') and mv.period_end <= %s
              and mv.period_end - mv.period_start + 1 between %s and %s
            """,
            (
                company_id,
                metric_definition_ids,
                date.today(),
                ttm_guards.QUARTER_MIN_DAYS,
                ttm_guards.QUARTER_MAX_DAYS,
            ),
        )
        row = cur.fetchone()
    return row[0] if row else None


def _apply_window_guard(
    conn: psycopg.Connection,
    company_id: int,
    metric_definition_id: int,
    data_point: str,
    legacy: Decimal,
    current_end: date | None = None,
) -> Decimal | None:
    """RF-01 for a metric input (ebitda, fcf)."""
    if rule_flags.rule_mode(rule_flags.RF01_CONSECUTIVE_WINDOW) == rule_flags.OFF:
        return legacy
    return _guard_window(
        company_id,
        data_point,
        _load_quarter_rows(conn, company_id, metric_definition_id),
        legacy,
        current_end,
    )


def _guard_window(
    company_id: int,
    data_point: str,
    rows: list[ttm_guards.QuarterRow],
    legacy: Decimal | None,
    current_end: date | None,
) -> Decimal | None:
    """RF-01: a TTM is the sum of the four consecutive quarters ending at the current one, else held."""
    mode = rule_flags.rule_mode(rule_flags.RF01_CONSECUTIVE_WINDOW)
    decision = ttm_guards.contiguous_ttm_window(rows, current_end)
    consumers = WINDOW_CONSUMERS[data_point]
    rule_id = rule_flags.RF01_CONSECUTIVE_WINDOW
    if not decision.ok:
        _record(
            mode,
            rule_id,
            company_id,
            data_point,
            "hidden",
            ttm_guards.NON_CONTIGUOUS,
            legacy,
            None,
            f"{decision.failure}: {decision.detail}",
            consumers,
        )
        return None if mode == rule_flags.ON else legacy
    if decision.total == legacy:
        _record(
            mode,
            rule_id,
            company_id,
            data_point,
            "kept",
            None,
            legacy,
            legacy,
            "",
            consumers,
        )
        return legacy
    _record(
        mode,
        rule_id,
        company_id,
        data_point,
        "changed",
        None,
        legacy,
        decision.total,
        "contiguous window differs from the 4 most recent rows",
        consumers,
    )
    return decision.total if mode == rule_flags.ON else legacy


def _newest_quarter_end(
    conn: psycopg.Connection, company_id: int, metric_definition_id: int
) -> date | None:
    rows = _load_quarter_rows(conn, company_id, metric_definition_id)
    return max((r.end for r in rows), default=None)


def _age_component(
    mode: str | None,
    company_id: int,
    data_point: str,
    ttm_value: Decimal | None,
    anchor: tuple[int, str] | None,
    bounds: dict[tuple[int, str], tuple[date, date]],
    expected_end: date | None,
) -> ttm_guards.Component:
    """RF-02 v2 for one concept: classify its TTM against the expected period and
    record the decision. Hiding is applied by the caller (mode on only)."""
    anchor_end = bounds[anchor][1] if anchor is not None and anchor in bounds else None
    comp = ttm_guards.component(data_point, ttm_value, anchor_end, expected_end)
    if mode is None:  # classification only (a TSY rule is active, RF-02 is off)
        return comp
    consumers = AGE_CONSUMERS[data_point]
    rule_id = rule_flags.RF02_AGE_GUARD
    if comp.status == ttm_guards.CURRENT:
        _record(
            mode,
            rule_id,
            company_id,
            data_point,
            "kept",
            None,
            ttm_value,
            ttm_value,
            "",
            consumers,
        )
    elif comp.status in (ttm_guards.STALE, ttm_guards.NO_REFERENCE):
        detail = (
            f"anchor {comp.anchor_end} vs expected period end {expected_end}: "
            f"{comp.lag_days} days behind"
            if comp.status == ttm_guards.STALE
            else f"anchor {comp.anchor_end}: company has no periodic filing period end"
        )
        _record(
            mode,
            rule_id,
            company_id,
            data_point,
            "hidden",
            ttm_guards.STALE_INPUT,
            ttm_value,
            None,
            detail,
            consumers,
        )
    return comp


def _shares_outstanding_now_and_1y_ago(
    conn: psycopg.Connection, company_id: int, shares_concept_id: int
) -> tuple[Decimal | None, Decimal | None]:
    now_hit = _latest_instant_fact(conn, company_id, shares_concept_id)
    if now_hit is None:
        fallback = _load_shares_outstanding_fallback(conn, company_id)
        now_value, now_end = (fallback[0], None) if fallback else (None, None)
    else:
        now_value, _fids, now_end = now_hit
    if now_value is None or now_end is None:
        return now_value, None

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select cf.value, p.end_date
            from {shown_source.fact_relation()} cf
            join core.period p on p.id = cf.period_id
            where cf.company_id = %s and cf.canonical_concept_id = %s{shown_source.value_filter()} and p.end_date <= %s
            order by p.end_date desc
            """,
            (
                company_id,
                shares_concept_id,
                now_end - timedelta(days=FULL_YEAR_MIN_DAYS),
            ),
        )
        for value, end in cur.fetchall():
            age_days = (now_end - end).days
            if FULL_YEAR_MIN_DAYS <= age_days <= FULL_YEAR_MAX_DAYS:
                return now_value, value
    return now_value, None


def _not_presented(
    conn: psycopg.Connection, company_id: int, concept_id: int | None
) -> bool:
    """Flag on only: the newest shown cell of the concept says the filing does not present the line."""
    if concept_id is None:
        return False
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select cf.cell_state from {shown_source.fact_relation()} cf
            where cf.company_id = %s and cf.canonical_concept_id = %s
            order by cf.period_end desc
            limit 1
            """,
            (company_id, concept_id),
        )
        row = cur.fetchone()
    return row is not None and row[0] == "not_presented"


LATEST_WINDOW_SQL = """
    select source_zip from core.institutional_ownership
    where company_id = %s
    order by filing_date desc nulls last
    limit 1
"""


def _institutional_ownership_shares(
    conn: psycopg.Connection, company_id: int
) -> Decimal | None:
    """Sum of Form 13F holdings for the single most recent reporting
    window, deduped per FILER (by filer_cik, not filer_name text) and
    per FILING (by accession_number, preferring an amendment over the
    original) -- but SUMMING every row within whichever one filing is
    chosen, not picking a single row.

    Found live 2026-09-05, a real, serious undercounting bug: the
    original query deduped with `distinct on (filer_name)` with no
    scoping at all beyond company_id (silently blending rows from
    every stored reporting window together) and kept only ONE row per
    filer. A single Form 13F filing can legitimately report the SAME
    security across MULTIPLE separate INFOTABLE rows for one filer
    (different investment-discretion/managed-account categories) --
    confirmed live for AAPL: "BlackRock, Inc." reports 25 separate
    rows, all is_amendment=false, all under the SAME accession_number,
    summing to ~$1.1B of AAPL's real ~5.5B-share institutional total in
    the most recent window alone. `distinct on (filer_name)` kept only
    ONE of those 25 rows (the largest at $423.9M), discarding the other
    24 -- the same undercounting shape for every large multi-fund
    manager (Vanguard's various sub-manager entities showed the same
    pattern). This alone explained most of the gap between the
    originally-reported ~36% and AAPL's real, publicly-known
    institutional ownership (~60%).

    Distinguishing a genuine multi-row filing (sum all of them) from a
    genuine amendment (use only the newer one, not both) requires two
    different keys: filer_cik identifies WHO, accession_number
    identifies WHICH FILING -- an amendment is a different
    accession_number for the same filer_cik (verified live: Vanguard
    Capital Management LLC's original and amendment shared the same
    953,847,648-share value under two different accession numbers),
    while BlackRock's 25 rows all share one accession_number (a real
    multi-line position within one filing, not duplicates)."""
    with conn.cursor() as cur:
        # source_zip is a bulk-download filename, not a sortable date --
        # picking the window with the latest real filing_date is the
        # robust way to find "the most recent reporting window",
        # instead of a fragile string comparison over source_zip itself.
        # The window of the row with the latest filing_date (the same window the old
        # `group by source_zip order by max(filing_date) desc nulls last limit 1` picked, and the
        # same arbitrary choice between windows tied on the date). Written as a plain ordered
        # LIMIT 1 so it is one index-only probe on
        # idx_institutional_ownership_company_filing_date (company_id, filing_date desc nulls
        # last) include (source_zip) (migration 0147); the group-by had to read every row of a
        # large company from the heap and hit the 120 s statement timeout (2026-12-24).
        cur.execute(LATEST_WINDOW_SQL, (company_id,))
        row = cur.fetchone()
        latest_window = row[0] if row else None
        if latest_window is None:
            return None
        cur.execute(
            """
            select sum(io.shares)
            from core.institutional_ownership io
            join (
                select distinct on (filer_cik) filer_cik, accession_number
                from core.institutional_ownership
                where company_id = %s and source_zip = %s
                order by filer_cik, is_amendment desc, filing_date desc nulls last
            ) chosen_filing
              on chosen_filing.filer_cik = io.filer_cik
             and chosen_filing.accession_number = io.accession_number
            where io.company_id = %s and io.source_zip = %s
            """,
            (company_id, latest_window, company_id, latest_window),
        )
        row = cur.fetchone()
        return row[0] if row and row[0] is not None else None


def calculate_expanded_metrics_for_company(
    conn: psycopg.Connection,
    company_id: int,
    metric_ids: dict[str, int],
    concept_ids: dict[str, int],
) -> dict:
    # These are all "as of now" composite metrics (some price-dependent,
    # some not) -- anchored on today's date, same "as-of" framing
    # price_metrics.py uses its own price_date for. metric_value's
    # period_start/period_end are NOT NULL (found live: the first
    # version passed None and hit a real constraint violation).
    as_of = date.today()
    DECISIONS.clear_company(company_id)

    def _row(metric_name: str, value: Decimal | None, reason: str | None) -> dict:
        return {
            "company_id": company_id,
            "metric_definition_id": metric_ids[metric_name],
            "period_start": as_of,
            "period_end": as_of,
            "period_label": "TTM",
            "value": value,
            "is_null_reason": reason,
            "source_fact_ids": None,
        }

    rows: list[dict] = []

    # total_debt_resolved (doc 40, 2026-09-02), not total_debt directly --
    # prefers the combined LongTermDebt tag, falls back to the summed
    # split tags (LongTermDebtCurrent+LongTermDebtNoncurrent) when the
    # combined tag is absent. See mapper/concept_fallback.py.
    total_debt_hit = (
        _latest_instant_fact(conn, company_id, concept_ids["total_debt_resolved"])
        if "total_debt_resolved" in concept_ids
        else None
    )
    cash_hit = (
        _latest_instant_fact(conn, company_id, concept_ids["cash_and_equivalents"])
        if "cash_and_equivalents" in concept_ids
        else None
    )

    def _quarters(name: str) -> dict:
        if name not in concept_ids:
            return {}
        return _load_quarterly_facts(conn, company_id, concept_ids[name])

    revenue_q = _quarters("revenue")
    buybacks_q = _quarters("share_buybacks")
    dividends_q = _quarters("dividends_paid")
    # RF-01: the company's current quarter, from every TTM input this module sums
    # (held metric rows included). Empty with the rule off: nothing is computed.
    window_mode = rule_flags.rule_mode(rule_flags.RF01_CONSECUTIVE_WINDOW)
    current_end: tuple[date | None, ...] = ()
    if window_mode != rule_flags.OFF:
        ends = (
            ttm_guards.newest_quarter_end(
                [
                    r
                    for s in (revenue_q, buybacks_q, dividends_q)
                    for r in _dated_rows(s)
                ],
                as_of,
            ),
            _newest_metric_quarter_end(
                conn,
                company_id,
                [metric_ids[m] for m in ("ebitda", "fcf") if m in metric_ids],
            ),
        )
        current_end = (max((e for e in ends if e), default=None),)
    ebitda_ttm = _ebitda_ttm(conn, company_id, metric_ids["ebitda"], *current_end)
    # RF-01: when the window guard (mode "on") hid the sum, say so instead of
    # the legacy "missing" wording; dependents inherit the same reason.
    _ebitda_guard = DECISIONS.reason_for(company_id, "ebitda")
    no_ebitda = (
        _guard_reason(_ebitda_guard, "ebitda")
        if _ebitda_guard
        else "missing:ebitda_ttm"
    )
    market_cap = _latest_metric_value(conn, company_id, metric_ids["market_cap"])

    # Persist the TTM sum itself (2026-09-08) -- previously computed fresh
    # every call but never stored, so any OTHER reader (the Data Sanity
    # Layer, a future feature, a human debugging) could only see a single
    # quarter's ebitda via metric_value's own "most recent period" rule.
    rows.append(
        _row(
            "ebitda",
            ebitda_ttm,
            None
            if ebitda_ttm is not None
            else (
                _guard_reason(_ebitda_guard, "ebitda")
                if _ebitda_guard
                else "missing:4_consecutive_quarters"
            ),
        )
    )

    # Net Debt / EBITDA -- price-independent
    if total_debt_hit is None or cash_hit is None:
        rows.append(_row("net_debt_ebitda", None, "missing:total_debt_or_cash"))
    elif ebitda_ttm is None:
        rows.append(_row("net_debt_ebitda", None, no_ebitda))
    elif ebitda_ttm == 0:
        rows.append(_row("net_debt_ebitda", None, "zero_denominator"))
    elif ebitda_ttm < 0:
        rows.append(_row("net_debt_ebitda", None, "negative_ratio_undefined"))
    else:
        net_debt = total_debt_hit[0] - cash_hit[0]
        rows.append(_row("net_debt_ebitda", net_debt / ebitda_ttm, None))

    # Revenue/FCF/Buybacks/Dividends TTM, computed once here (all
    # price-independent) and reused below by both the price-independent
    # rows in this block (ebitda_margin, debt_to_ebitda, fcf_per_share,
    # share_repurchases_pct_fcf, dividends_pct_fcf, added 2026-09-05) and
    # the price-dependent ev_sales/buyback_yield rows further down --
    # revenue_q/buybacks_q used to be computed twice (once here
    # implicitly via duplication, once inside the price-dependent block);
    # consolidated into one fetch each to avoid the drift risk of two
    # separate queries silently disagreeing.
    revenue_anchor = _latest_quarter(revenue_q)
    revenue_ttm, _revenue_fids = (
        _ttm_sum(revenue_q, *revenue_anchor) if revenue_anchor else (None, [])
    )
    fcf_ttm = (
        _fcf_ttm(conn, company_id, metric_ids["fcf"], *current_end)
        if "fcf" in metric_ids
        else None
    )
    _fcf_guard = DECISIONS.reason_for(company_id, "fcf")
    no_fcf = _guard_reason(_fcf_guard, "fcf") if _fcf_guard else "missing:fcf_ttm"
    buybacks_anchor = _latest_quarter(buybacks_q)
    buybacks_ttm, _buybacks_fids = (
        _ttm_sum(buybacks_q, *buybacks_anchor) if buybacks_anchor else (None, [])
    )
    dividends_anchor = _latest_quarter(dividends_q)
    dividends_ttm, _dividends_fids = (
        _ttm_sum(dividends_q, *dividends_anchor) if dividends_anchor else (None, [])
    )
    if window_mode != rule_flags.OFF:
        # RF-01 for the concept inputs: same window, same current quarter.
        revenue_ttm, buybacks_ttm, dividends_ttm = (
            _guard_window(company_id, name, _dated_rows(series), legacy, *current_end)
            if series
            else legacy
            for name, series, legacy in (
                ("revenue", revenue_q, revenue_ttm),
                ("share_buybacks", buybacks_q, buybacks_ttm),
                ("dividends_paid", dividends_q, dividends_ttm),
            )
        )
    window_held = {
        name: _guard_reason(code, name)
        for name in ("revenue", "share_buybacks", "dividends_paid")
        if (code := DECISIONS.reason_for(company_id, name))
    }
    no_revenue = window_held.get("revenue", "missing:revenue_ttm")

    # RF-02 v2 (W2, ttm.age_guard@2). Off by default; "dry_run" only records.
    # A buyback/dividend TTM must END at the expected period (the latest periodic
    # filing's period_of_report, +/- 7 days); a composite needs every component
    # current (or a filing-evidenced zero) on one window end. Hiding is applied
    # in mode "on" only.
    no_buybacks = window_held.get("share_buybacks", "missing:share_buybacks_ttm")
    no_dividends = window_held.get("dividends_paid", "missing:dividends_paid_ttm")
    pct_fcf_block: dict[str, str | None] = {
        "share_buybacks": None,
        "dividends_paid": None,
    }
    tsy_block: str | None = None
    # RF-01: a held component holds the composite; it is never priced as 0.
    tsy_parts: list[str] = [
        window_held[n].removeprefix("guard:")
        for n in ("share_buybacks", "dividends_paid")
        if n in window_held
    ]
    # total_shareholder_yield is governed by its own two rules (Chief decision
    # 2026-10-22): stale/misaligned components may hide it; "no TTM at all" is
    # dry-run only (rule_flags.DRY_RUN_ONLY) and never hides anything.
    age_mode = rule_flags.rule_mode(rule_flags.RF02_AGE_GUARD)
    tsy_stale_mode = rule_flags.rule_mode(rule_flags.RF_TSY_STALE)
    tsy_unev_mode = rule_flags.rule_mode(rule_flags.RF_TSY_UNEVIDENCED_ZERO)
    # TSY prices the TTMs as they were BEFORE RF-02 hides a stale one, so turning
    # RF-02 on alone never turns a hidden component into an implicit 0.
    buybacks_ttm_tsy, dividends_ttm_tsy = buybacks_ttm, dividends_ttm
    if (
        rule_flags.OFF != age_mode
        or tsy_stale_mode != rule_flags.OFF
        or tsy_unev_mode != rule_flags.OFF
    ):
        expected_end = ttm_guards.expected_period_end(conn, company_id)
        bounds = ttm_guards.load_quarter_bounds(
            conn,
            company_id,
            [
                concept_ids[n]
                for n in ("share_buybacks", "dividends_paid")
                if n in concept_ids
            ],
        )
        comps = {
            name: _age_component(
                None if age_mode == rule_flags.OFF else age_mode,
                company_id,
                name,
                ttm,
                anchor,
                bounds.get(concept_ids.get(name, -1), {}),
                expected_end,
            )
            for name, ttm, anchor in (
                ("share_buybacks", buybacks_ttm, buybacks_anchor),
                ("dividends_paid", dividends_ttm, dividends_anchor),
            )
        }
        fcf_end = (
            _newest_quarter_end(conn, company_id, metric_ids["fcf"])
            if fcf_ttm is not None and "fcf" in metric_ids
            else None
        )
        for name, comp in comps.items():
            if comp.status == ttm_guards.CURRENT and fcf_ttm is not None:
                if not ttm_guards.windows_aligned(comp.anchor_end, fcf_end):
                    pct_fcf_block[name] = _guard_reason(
                        ttm_guards.MISALIGNED, f"{name}+fcf"
                    )
        composite = ttm_guards.composite_decision(
            company_id, list(comps.values()), ZERO_EVIDENCE
        )
        if tsy_stale_mode != rule_flags.OFF:
            _record(
                tsy_stale_mode,
                rule_flags.RF_TSY_STALE,
                company_id,
                "total_shareholder_yield",
                "hidden" if composite.stale_reason else "kept",
                composite.stale_reason.split(":")[0]
                if composite.stale_reason
                else None,
                None,
                None,
                composite.stale_reason or "",
                ("total_shareholder_yield",),
            )
            if tsy_stale_mode == rule_flags.ON and composite.stale_reason:
                tsy_parts.append(composite.stale_reason)
        if tsy_unev_mode != rule_flags.OFF:
            # RF-08 applied to TSY (Chief ruling 2026-10-22): a component with no TTM
            # is "zero not proven", not a zero. Hidden cells are
            # defect(guard_hidden, root_cause evidence_pending); mode dry_run records.
            _record(
                tsy_unev_mode,
                rule_flags.RF_TSY_UNEVIDENCED_ZERO,
                company_id,
                "total_shareholder_yield",
                "hidden" if composite.unevidenced_reason else "kept",
                UNEVIDENCED_CODE if composite.unevidenced_reason else None,
                None,
                None,
                composite.unevidenced_reason or "",
                ("total_shareholder_yield",),
                root_cause_class=UNEVIDENCED_ROOT_CAUSE,
            )
            if tsy_unev_mode == rule_flags.ON and composite.unevidenced_reason:
                tsy_parts.append(composite.unevidenced_reason)
        if age_mode == rule_flags.ON:
            if comps["share_buybacks"].status in (
                ttm_guards.STALE,
                ttm_guards.NO_REFERENCE,
            ):
                buybacks_ttm = None
                no_buybacks = _guard_reason(ttm_guards.STALE_INPUT, "share_buybacks")
            if comps["dividends_paid"].status in (
                ttm_guards.STALE,
                ttm_guards.NO_REFERENCE,
            ):
                dividends_ttm = None
                no_dividends = _guard_reason(ttm_guards.STALE_INPUT, "dividends_paid")

    if tsy_parts:
        tsy_block = "guard:" + ";".join(tsy_parts)

    # EBITDA Margin = EBITDA (TTM) / Revenue (TTM)
    if ebitda_ttm is None:
        rows.append(_row("ebitda_margin", None, no_ebitda))
    elif revenue_ttm is None:
        rows.append(_row("ebitda_margin", None, no_revenue))
    elif revenue_ttm == 0:
        rows.append(_row("ebitda_margin", None, "zero_denominator"))
    elif abs(revenue_ttm) < REVENUE_TTM_MATERIALITY_FLOOR:
        # Same materiality-floor fix as calculate.py's REVENUE_DENOMINATOR_
        # METRICS, 2026-09-27 -- a near-zero-but-nonzero TTM revenue base
        # (e.g. a pre-revenue biotech's real $1 licensing payment) makes
        # ANY ratio off it mathematically correct but economically
        # meaningless, the same pattern found for operating_margin/
        # net_margin/pretax_margin in calculate.py.
        rows.append(_row("ebitda_margin", None, "immaterial_revenue_base"))
    else:
        rows.append(_row("ebitda_margin", ebitda_ttm / revenue_ttm, None))

    # Debt / EBITDA -- gross leverage (unlike net_debt_ebitda above, does
    # NOT net out cash first).
    if total_debt_hit is None:
        rows.append(_row("debt_to_ebitda", None, "missing:total_debt"))
    elif ebitda_ttm is None:
        rows.append(_row("debt_to_ebitda", None, no_ebitda))
    elif ebitda_ttm == 0:
        rows.append(_row("debt_to_ebitda", None, "zero_denominator"))
    elif ebitda_ttm < 0:
        rows.append(_row("debt_to_ebitda", None, "negative_ratio_undefined"))
    else:
        rows.append(_row("debt_to_ebitda", total_debt_hit[0] / ebitda_ttm, None))

    # Cash Conversion Cycle = Debtor Days + Inventory Days - Payables
    # Days -- combines three ALREADY-COMPUTED metric outputs (each its
    # own FY-only "days" shape row in calculate.py), not raw concepts,
    # same "combines other metrics' output" pattern as net_debt_ebitda.
    # Uses each metric's own most-recent-FY value independently (same
    # _latest_metric_value helper as everywhere else in this module) --
    # not guaranteed to be the exact same fiscal year across all three
    # if one input is missing for the latest year but present for an
    # earlier one; is_null_reason below flags exactly which is missing.
    debtor_days = (
        _latest_metric_value(conn, company_id, metric_ids["debtor_days"])
        if "debtor_days" in metric_ids
        else None
    )
    inventory_days = (
        _latest_metric_value(conn, company_id, metric_ids["inventory_days"])
        if "inventory_days" in metric_ids
        else None
    )
    payables_days = (
        _latest_metric_value(conn, company_id, metric_ids["payables_days"])
        if "payables_days" in metric_ids
        else None
    )
    if debtor_days is None:
        rows.append(_row("cash_conversion_cycle", None, "missing:debtor_days"))
    elif inventory_days is None:
        rows.append(_row("cash_conversion_cycle", None, "missing:inventory_days"))
    elif payables_days is None:
        rows.append(_row("cash_conversion_cycle", None, "missing:payables_days"))
    else:
        rows.append(
            _row(
                "cash_conversion_cycle",
                debtor_days + inventory_days - payables_days,
                None,
            )
        )

    # Institutional Ownership % -- price-independent, needs shares_outstanding
    # (same instant-fact + cover-page-fallback resolution price_metrics.py
    # already uses for shares_outstanding elsewhere in this module).
    inst_shares = _institutional_ownership_shares(conn, company_id)
    shares_out_value = None
    if "shares_outstanding" in concept_ids:
        shares_out_hit = _latest_instant_fact(
            conn, company_id, concept_ids["shares_outstanding"]
        )
        shares_out_value = shares_out_hit[0] if shares_out_hit else None
        if shares_out_value is None:
            fallback = _load_shares_outstanding_fallback(conn, company_id)
            shares_out_value = fallback[0] if fallback else None
    if inst_shares is None:
        rows.append(
            _row("institutional_ownership_pct", None, "missing:institutional_holdings")
        )
    elif shares_out_value is None:
        rows.append(
            _row("institutional_ownership_pct", None, "missing:shares_outstanding")
        )
    elif shares_out_value == 0:
        rows.append(_row("institutional_ownership_pct", None, "zero_denominator"))
    elif inst_shares > shares_out_value:
        # Institutional ownership can never exceed 100% by definition --
        # a result over that is proof the denominator is wrong (a stale
        # or wrong shares_outstanding resolution), not evidence of real
        # ownership. Found live 2026-09-05: NIKE's shares_outstanding
        # has had no real authoritative EntityCommonStockSharesOutstanding
        # fact since 2015-07-17 (almost certainly the same dimensional/
        # multi-class-share stripping this project already documented for
        # Block/Reddit) -- with the institutional-dedup bug fixed the same
        # day (see _institutional_ownership_shares's own docstring), the
        # real 961M-share institutional total correctly exceeded NIKE's
        # stale ~868M-share denominator, producing an impossible 110.6%.
        # Null with a clear, distinct reason rather than silently show a
        # number that's definitionally impossible -- the shares_outstanding
        # resolution gap itself is a separate, not-yet-fixed problem.
        rows.append(
            _row(
                "institutional_ownership_pct",
                None,
                "implausible:institutional_shares_exceed_shares_outstanding",
            )
        )
    else:
        rows.append(
            _row("institutional_ownership_pct", inst_shares / shares_out_value, None)
        )

    # Share Count Dilution Trend -- price-independent, reused below for
    # Total Shareholder Yield rather than recomputed a second time.
    shares_now, shares_1y_ago = (None, None)
    if "shares_outstanding" in concept_ids:
        shares_now, shares_1y_ago = _shares_outstanding_now_and_1y_ago(
            conn, company_id, concept_ids["shares_outstanding"]
        )
    dilution = None
    if shares_now is not None and shares_1y_ago not in (None, 0):
        dilution = (shares_now - shares_1y_ago) / shares_1y_ago
    if shares_now is None:
        rows.append(_row("share_dilution_trend", None, "missing:shares_outstanding"))
    elif dilution is None:
        rows.append(_row("share_dilution_trend", None, "missing:share_count_1y_ago"))
    else:
        rows.append(_row("share_dilution_trend", dilution, None))

    # FCF Per Share = Free Cash Flow (TTM) / Shares Outstanding (reuses
    # shares_now, already resolved above for share_dilution_trend).
    if fcf_ttm is None:
        rows.append(_row("fcf_per_share", None, no_fcf))
    elif shares_now is None:
        rows.append(_row("fcf_per_share", None, "missing:shares_outstanding"))
    elif shares_now == 0:
        rows.append(_row("fcf_per_share", None, "zero_denominator"))
    else:
        rows.append(_row("fcf_per_share", fcf_ttm / shares_now, None))

    # Share Repurchases % of FCF -- what fraction of real cash generation
    # went to buybacks, distinct from buyback_yield (buybacks / Market Cap).
    if buybacks_ttm is None:
        rows.append(_row("share_repurchases_pct_fcf", None, no_buybacks))
    elif pct_fcf_block["share_buybacks"]:
        rows.append(
            _row("share_repurchases_pct_fcf", None, pct_fcf_block["share_buybacks"])
        )
    elif fcf_ttm is None:
        rows.append(_row("share_repurchases_pct_fcf", None, no_fcf))
    elif fcf_ttm == 0:
        rows.append(_row("share_repurchases_pct_fcf", None, "zero_denominator"))
    elif fcf_ttm < 0:
        rows.append(_row("share_repurchases_pct_fcf", None, "negative_ratio_undefined"))
    else:
        rows.append(_row("share_repurchases_pct_fcf", buybacks_ttm / fcf_ttm, None))

    # Dividends % of FCF -- a cash-based payout coverage check, distinct
    # from payout_ratio (Dividends per Share / Diluted EPS, earnings-based).
    if dividends_ttm is None:
        rows.append(_row("dividends_pct_fcf", None, no_dividends))
    elif pct_fcf_block["dividends_paid"]:
        rows.append(_row("dividends_pct_fcf", None, pct_fcf_block["dividends_paid"]))
    elif fcf_ttm is None:
        rows.append(_row("dividends_pct_fcf", None, no_fcf))
    elif fcf_ttm == 0:
        rows.append(_row("dividends_pct_fcf", None, "zero_denominator"))
    elif fcf_ttm < 0:
        rows.append(_row("dividends_pct_fcf", None, "negative_ratio_undefined"))
    else:
        rows.append(_row("dividends_pct_fcf", dividends_ttm / fcf_ttm, None))

    # Everything below genuinely needs Market Cap (price-dependent)
    if market_cap is None:
        for m in (
            "ev_ebitda",
            "ev_sales",
            "peg_ratio",
            "buyback_yield",
            "total_shareholder_yield",
        ):
            rows.append(_row(m, None, "missing:market_cap"))
    else:
        enterprise_value: Decimal | None = market_cap
        if total_debt_hit is not None:
            enterprise_value += total_debt_hit[0]
        if cash_hit is not None:
            enterprise_value -= cash_hit[0]
        # EV without debt or cash is a different number, not a partial one: no value.
        if total_debt_hit is None or cash_hit is None:
            enterprise_value = None

        # EV/EBITDA
        if enterprise_value is None:
            rows.append(_row("ev_ebitda", None, "missing:total_debt_or_cash"))
        elif ebitda_ttm is None:
            rows.append(_row("ev_ebitda", None, no_ebitda))
        elif ebitda_ttm == 0:
            rows.append(_row("ev_ebitda", None, "zero_denominator"))
        elif ebitda_ttm < 0:
            rows.append(_row("ev_ebitda", None, "negative_ratio_undefined"))
        else:
            rows.append(_row("ev_ebitda", enterprise_value / ebitda_ttm, None))

        # EV/Sales -- reuses revenue_ttm, already computed price-independently above.
        if enterprise_value is None:
            rows.append(_row("ev_sales", None, "missing:total_debt_or_cash"))
        elif revenue_ttm is None:
            rows.append(_row("ev_sales", None, no_revenue))
        elif revenue_ttm == 0:
            rows.append(_row("ev_sales", None, "zero_denominator"))
        else:
            rows.append(_row("ev_sales", enterprise_value / revenue_ttm, None))

        # PEG = Trailing P/E / EPS Growth Rate (as a percentage number)
        trailing_pe = _latest_metric_value(conn, company_id, metric_ids["trailing_pe"])
        eps_growth = _latest_metric_value(
            conn, company_id, metric_ids["eps_growth_yoy"]
        )
        if trailing_pe is None:
            rows.append(_row("peg_ratio", None, "missing:trailing_pe"))
        elif eps_growth is None:
            rows.append(_row("peg_ratio", None, "missing:eps_growth_yoy"))
        elif eps_growth <= 0:
            rows.append(_row("peg_ratio", None, "non_positive_growth_not_meaningful"))
        else:
            rows.append(_row("peg_ratio", trailing_pe / (eps_growth * 100), None))

        # Buyback Yield = Share Buybacks (TTM) / Market Cap -- reuses
        # buybacks_ttm, already computed price-independently above.
        buyback_yield = None
        if buybacks_ttm is None:
            rows.append(_row("buyback_yield", None, no_buybacks))
        elif market_cap == 0:
            rows.append(_row("buyback_yield", None, "zero_denominator"))
        else:
            buyback_yield = buybacks_ttm / market_cap
            rows.append(_row("buyback_yield", buyback_yield, None))

        # Total Shareholder Yield = Dividend Yield + Buyback Yield - Dilution
        # (dilution already computed above, price-independent, reused here).
        # Found live 2026-09-05: gating this on dividend_yield AND buyback_
        # yield both being non-null (the original logic) nulled the whole
        # metric for the common case of a company that pays no dividend but
        # does buy back stock, or vice versa -- 11.33% company coverage,
        # LOWER than either individual component. A company with no
        # dividends_ttm/buybacks_ttm fact genuinely reported none for the
        # period (not an unknown value) -- dividends_paid's own concept
        # coverage (41.45%, ~2,162 companies) already closely matches the
        # known ~1,979-company dividend-paying population, confirming
        # capture is complete for payers, not partially missing. Computed
        # directly from dividends_ttm/buybacks_ttm here (not the separately-
        # computed dividend_yield/buyback_yield metric_value rows) so a
        # missing one can default to $0 without disturbing those metrics'
        # own, still-conservative, independent null behavior.
        # Found live 2026-09-05 (real DivisionByZero crash, CIK 0001800227):
        # market_cap can be exactly Decimal("0") even when not None (a
        # genuine degenerate case, e.g. zero shares_outstanding captured).
        # buyback_yield above already guards this with market_cap == 0 --
        # this direct division needs the same guard, not just a None check.
        unproven = [
            name
            for name, ttm in (
                ("dividends_paid", dividends_ttm_tsy),
                ("share_buybacks", buybacks_ttm_tsy),
            )
            if ttm is None
            and shown_source.enabled()
            and not _not_presented(conn, company_id, concept_ids.get(name))
        ]
        if market_cap == 0:
            rows.append(_row("total_shareholder_yield", None, "zero_denominator"))
        elif unproven:
            rows.append(
                _row(
                    "total_shareholder_yield",
                    None,
                    "input_not_served:" + ",".join(unproven),
                )
            )
        elif tsy_block:
            # RF-02 v2: a stale, unevidenced-zero or misaligned component hides
            # the composite; every offending component is named in the reason.
            rows.append(_row("total_shareholder_yield", None, tsy_block))
        elif dilution is None:
            rows.append(
                _row("total_shareholder_yield", None, "missing:share_count_1y_ago")
            )
        else:
            dividend_contribution = (
                (dividends_ttm_tsy / market_cap)
                if dividends_ttm_tsy is not None
                else Decimal("0")
            )
            buyback_contribution = (
                (buybacks_ttm_tsy / market_cap)
                if buybacks_ttm_tsy is not None
                else Decimal("0")
            )
            rows.append(
                _row(
                    "total_shareholder_yield",
                    dividend_contribution + buyback_contribution - dilution,
                    None,
                )
            )

    with conn.cursor() as cur:
        # Upsert, not delete-then-insert -- found live 2026-09-09/10: this
        # module's rows are all anchored on period_start=period_end=
        # date.today() (an "as of now" composite), so two concurrent
        # invocations for the SAME company on the SAME calendar day (e.g.
        # a manual run overlapping the daily cron, or two dev sessions on
        # this shared environment) target the identical primary key and
        # can race -- one process's INSERT landing between another's
        # DELETE and its own INSERT raises a real UniqueViolation
        # (metric_value_company_id_metric_definition_id_period_start_p_key),
        # confirmed live: 6 real companies hit exactly this in one ~16-
        # minute window. Safe to upsert instead of delete-first here
        # specifically because `rows` always contains a full entry for
        # every OUTPUT_METRIC_NAMES metric on every call (never a partial
        # subset short-circuited early) -- so there's no "stale row from a
        # metric this run didn't recompute" case an upsert would leave
        # behind. ON CONFLICT is atomic per row, so it can't race with
        # itself the way delete-then-insert could.
        cur.executemany(
            """
            insert into analytics.metric_value
                (company_id, metric_definition_id, period_start, period_end, period_label,
                 value, is_null_reason, source_fact_ids)
            values
                (%(company_id)s, %(metric_definition_id)s, %(period_start)s, %(period_end)s, %(period_label)s,
                 %(value)s, %(is_null_reason)s, %(source_fact_ids)s)
            on conflict (company_id, metric_definition_id, period_start, period_end, period_label)
            do update set
                value = excluded.value,
                is_null_reason = excluded.is_null_reason,
                source_fact_ids = excluded.source_fact_ids
            """,
            rows,
        )
        usd_guard.enforce(conn, company_id)
        conn.commit()

    computed = sum(1 for r in rows if r["value"] is not None)
    null = sum(1 for r in rows if r["value"] is None)
    logger.info(
        "expanded_metrics.company_done",
        company_id=company_id,
        computed=computed,
        null=null,
    )
    return {"computed": computed, "null": null}


def calculate_expanded_metrics(conn: psycopg.Connection, ciks: set[str]) -> dict:
    metric_names = [
        "net_debt_ebitda",
        "ev_ebitda",
        "ev_sales",
        "peg_ratio",
        "buyback_yield",
        "total_shareholder_yield",
        "institutional_ownership_pct",
        "share_dilution_trend",
        "cash_conversion_cycle",
        "debtor_days",
        "inventory_days",
        "payables_days",
        "ebitda",
        "market_cap",
        "trailing_pe",
        "eps_growth_yoy",
        "dividend_yield",
        # Added 2026-09-05 (financials display spec gap-fill): fcf (input,
        # via _fcf_ttm) plus the 5 new output metrics.
        "fcf",
        "ebitda_margin",
        "debt_to_ebitda",
        "fcf_per_share",
        "share_repurchases_pct_fcf",
        "dividends_pct_fcf",
    ]
    with conn.cursor() as cur:
        cur.execute(
            "select metric_name, id from analytics.metric_definition where metric_name = any(%s)",
            (metric_names,),
        )
        metric_ids = dict(cur.fetchall())
    concept_ids = _load_concept_ids(
        conn,
        {
            "total_debt_resolved",
            "cash_and_equivalents",
            "revenue",
            "share_buybacks",
            "shares_outstanding",
            "dividends_paid",
        },
    )

    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())

    output_metric_ids = {
        k: v for k, v in metric_ids.items() if k in OUTPUT_METRIC_NAMES
    }

    totals = {
        "considered": 0,
        "ok": 0,
        "no_company": 0,
        "errored": 0,
        "computed": 0,
        "null": 0,
    }
    for cik in sorted(ciks):
        totals["considered"] += 1
        company_id = company_id_by_cik.get(cik)
        if company_id is None:
            totals["no_company"] += 1
            continue
        try:
            stats = calculate_expanded_metrics_for_company(
                conn, company_id, {**metric_ids, **output_metric_ids}, concept_ids
            )
        except psycopg.OperationalError as exc:
            # Found live 2026-09-14/15: a Supabase pooler connection drop
            # mid-loop (this project's own documented, recurring, still-
            # unresolved pooler-reliability issue -- see pipeline/CLAUDE.md's
            # "Connection reliability, Supabase side" note) left `conn`
            # permanently dead for the REST of a 5,216-company run --
            # every subsequent company, and every log_error() call for it,
            # failed identically (5,183 of 5,216 in one real run), because
            # nothing here ever replaced the connection object once it went
            # bad. Reconnect and keep going, same proven pattern as
            # company_master/yfinance_industry.py's _write_batch().
            logger.warning(
                "expanded_metrics.connection_dropped_reconnecting",
                cik=cik,
                exc_info=True,
            )
            conn = psycopg.connect(settings.database_url)
            totals["errored"] += 1
            try:
                log_error(conn, "analytics.mapper_error", cik, "expanded_metrics", exc)
            except Exception:
                pass
            continue
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "analytics.mapper_error", cik, "expanded_metrics", exc)
            conn = safe_rollback(conn, stage="expanded_metrics", cik=cik)
            continue
        totals["ok"] += 1
        totals["computed"] += stats["computed"]
        totals["null"] += stats["null"]

    logger.info("expanded_metrics.done", **totals)
    return totals
