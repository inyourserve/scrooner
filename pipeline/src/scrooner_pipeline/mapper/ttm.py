"""Stage 3e -- TTM and growth windows (doc 11). Two independent jobs:

1. Growth metrics (revenue_growth_yoy/3y_cagr, eps_growth_yoy/3y_cagr) --
   deferred from Stage 3d since they compare two different periods of the
   same company, not a single period's inputs. Matches same fiscal_period
   across fiscal years (Q1 vs year-ago Q1, FY vs year-ago FY, etc.) so
   seasonality never distorts the comparison -- this is exactly why the
   comparison is done on matching fiscal_period, not on unrelated periods.

2. Trailing-twelve-month ROIC/ROE for quarterly periods -- Stage 3d
   deliberately left these FY-only, since naively computing them from a
   bare quarter distorts badly (doc 09's Day 3 finding: 127.8% vs a sane
   31.95% for AAPL). Verified live 2026-08-16 before implementing: summing
   AAPL's four quarterly operating_income facts (Q1-Q4 FY2024) reproduces
   the reported FY2024 figure exactly ($123,216,000,000) -- confirms
   trailing-4-quarter reconstruction via fiscal_year/fiscal_period lookup
   is sound, not just theoretically appealing.

TTM period matching uses (fiscal_year, fiscal_period) arithmetic, not raw
date math -- for a target quarter (Y, Q), the trailing 4 quarters are:
    Q4 -> (Y,Q1),(Y,Q2),(Y,Q3),(Y,Q4)         [equals the FY figure -- used as a cross-check]
    Q3 -> (Y-1,Q4),(Y,Q1),(Y,Q2),(Y,Q3)
    Q2 -> (Y-1,Q3),(Y-1,Q4),(Y,Q1),(Y,Q2)
    Q1 -> (Y-1,Q2),(Y-1,Q3),(Y-1,Q4),(Y,Q1)
All 4 must resolve or the TTM value is null with a reason -- same
completeness discipline as Stage 3d's per-role check, not "sum whatever's
available."
"""

from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import psycopg
import structlog

from scrooner_pipeline.common import display_gate, usd_guard
from scrooner_pipeline.common.derivation_policy import (
    PER_SHARE_CANONICAL_CONCEPTS,
    PER_SHARE_NOT_DERIVED_REASON,
    PERIODIC_FORMS_DOMESTIC,
    q4_per_share_reason,
)
from scrooner_pipeline.common.errors import log_error, safe_rollback
from scrooner_pipeline.fsn_store import select as fsn_select
from scrooner_pipeline.fsn_store.xbrl_fsn import round_month_end
from scrooner_pipeline.mapper import ttm_guards
from scrooner_pipeline.common.rule_flags import rule_enabled
from scrooner_pipeline.mapper import shown_source

RULE_PER_SHARE_TTM = "pershare.never_derive_ttm@1"

from scrooner_pipeline.metrics.generate import growth_metrics

logger = structlog.get_logger()

# GENERATED from the metric registry (expression_status growth_wired: growth(concept, years)).
GROWTH_METRICS = growth_metrics()

QUARTER_ORDER = ["Q1", "Q2", "Q3", "Q4"]


# Materiality floors for the growth-rate engine -- added 2026-09-27 root-
# causing plausibility_check.py's net_income_growth_yoy/eps_growth_yoy/
# fcf_growth_yoy cluster (894/702/524 critical violations respectively).
# Traced a top offender (Infleqtion, Inc., CIK 0002007825) to a real,
# generalizable structural cause, not a mapping or arithmetic bug: a
# de-SPAC business-combination discontinuity. Infleqtion's Q1-Q3 2024
# `core.fact` rows are the PRE-MERGER BLANK-CHECK SHELL's own separately-
# filed 10-Qs (net_income as small as -$69 for Q3 2024 -- a real,
# correctly-extracted value for that real filing), while its FY2024 10-K
# (filed post-merger) uses reverse-merger accounting to report the real
# OPERATING COMPANY's full-year financials (~-$55.7M) -- and post-merger
# quarters (Q3 2025: -$33.4M) are the real operating company too. Verified
# against yfinance before concluding this: Yahoo's own quarterly series
# for INFQ starts only at 2025-03-31 (the first clean post-merger quarter)
# with 2024-12-31 returned as NaN -- Yahoo's own data provider evidently
# can't/doesn't produce a comparable pre-merger quarterly figure either,
# independently corroborating that Q3 2024's tiny shell value isn't a
# meaningful economic "prior year" for this company at all. The correct
# general fix generalizes doc's existing `sanity/timeseries_check.py`
# materiality-floor idiom (already applied to CONCEPT-level checks) to
# the growth-rate CALCULATION itself: when the prior-period base is too
# small to be a real operating-scale figure for a mapped concept, a YoY/
# CAGR ratio off it is mathematically well-defined but economically
# meaningless (483,836.84% for Infleqtion) -- correctly null it, the same
# "don't guess, exclude" discipline this project applies everywhere else,
# rather than storing a technically-correct but garbage number.
CONCEPT_MATERIALITY_FLOORS: dict[str, Decimal] = {
    "revenue": Decimal("1000000"),
    "net_income": Decimal("1000000"),
    "diluted_eps": Decimal("0.01"),
    "dividends_per_share": Decimal("0.01"),
    "shares_outstanding": Decimal("10000"),
}


def _growth_value(
    value_t: Decimal,
    value_prior: Decimal,
    lag_years: int,
    materiality_floor: Decimal = Decimal("0"),
) -> tuple[Decimal | None, str | None]:
    """Pure growth calculation shared by the SQL-backed growth job and its
    regression tests. Returns a value or an explicit null reason.
    `materiality_floor` (see CONCEPT_MATERIALITY_FLOORS) guards against a
    tiny/near-zero prior-period base producing a mathematically-correct
    but economically-meaningless ratio -- e.g. a pre-merger SPAC shell's
    trivial quarter used as the "prior year" for a real operating
    company's post-merger quarter."""
    if value_prior == 0:
        return None, "zero_base_value"
    if abs(value_prior) < materiality_floor:
        return None, "immaterial_prior_base"
    if lag_years == 1:
        return (value_t - value_prior) / value_prior, None
    ratio = value_t / value_prior
    if ratio < 0:
        return None, "negative_ratio_undefined_cagr"
    return ratio ** (Decimal(1) / Decimal(lag_years)) - 1, None


def _trailing_quarters(fiscal_year: int, fiscal_period: str) -> list[tuple[int, str]]:
    idx = QUARTER_ORDER.index(fiscal_period)
    seq: list[tuple[int, str]] = []
    y, i = fiscal_year, idx
    for _ in range(4):
        seq.append((y, QUARTER_ORDER[i]))
        i -= 1
        if i < 0:
            i = 3
            y -= 1
    return list(reversed(seq))


def _load_metric_ids(conn: psycopg.Connection) -> dict[str, int]:
    # Widened 2026-09-13 to include the 3 margin names too (MARGIN_CONCEPTS,
    # defined further below) -- purely additive, existing callers
    # (compute_growth/compute_ttm_returns) just get a couple of extra,
    # unused keys in the returned dict.
    with conn.cursor() as cur:
        cur.execute(
            "select metric_name, id from analytics.metric_definition where metric_name = any(%s)",
            (
                list(GROWTH_METRICS)
                + [
                    "roic",
                    "roe",
                    # roa added 2026-10-02: unlike roic/roe, roa never got a
                    # TTM reconstruction when this function was built -- it
                    # only ever had calculate.py's FY-anchored row, so it was
                    # comparing a stale fiscal-year-end snapshot against
                    # yfinance's rolling trailing-12-month figure (confirmed
                    # the structural cause of ~29%+ of the sanity check's
                    # "major" roa findings; the fix mirrors roic/roe exactly,
                    # same function, same delete-scope widening below).
                    "roa",
                    "gross_margin",
                    "operating_margin",
                    "net_margin",
                ],
            ),
        )
        return dict(cur.fetchall())


def _load_concept_ids(
    conn: psycopg.Connection, data_points: set[str]
) -> dict[str, int]:
    """data point -> concept id. Base names only: shown_source.fact_relation() turns each into the served concept."""
    with conn.cursor() as cur:
        cur.execute(
            "select name, id from analytics.canonical_concept where name = any(%s)",
            (sorted(data_points),),
        )
        ids = dict(cur.fetchall())
    return {dp: ids[dp] for dp in data_points}


# A new row set below this share of the stored one is read as missing inputs, not as a real change.
REPLACE_MIN_SHARE = Decimal("0.8")


def _replace_metric_rows(
    conn: psycopg.Connection,
    company_id: int,
    metric_ids: list[int],
    rows: list[dict],
    period_label: str | None = None,
) -> dict:
    """Delete then insert one company's rows, one metric at a time judged: a metric whose new row set is empty or
    below REPLACE_MIN_SHARE of the stored one is left as stored (logged), never erased. Returns the rows that were
    written and the ids of the metrics kept."""
    scope = " and period_label = %s" if period_label else ""
    extra = (period_label,) if period_label else ()
    with conn.cursor() as cur:
        cur.execute(
            "select metric_definition_id, count(*) from analytics.metric_value "
            f"where company_id = %s and metric_definition_id = any(%s){scope} group by 1",
            (company_id, metric_ids, *extra),
        )
        stored = dict(cur.fetchall())
        new = Counter(r["metric_definition_id"] for r in rows)
        # shown path on: a stored row may rest on an input that is no longer proven, so it is always replaced
        kept = (
            []
            if shown_source.enabled()
            else sorted(m for m, n in stored.items() if new[m] < n * REPLACE_MIN_SHARE)
        )
        if kept:
            logger.warning(
                "ttm.stored_rows_kept",
                company_id=company_id,
                period_label=period_label,
                metrics={m: {"stored": stored[m], "new": new[m]} for m in kept},
            )
        replaced = [m for m in metric_ids if m not in kept]
        written = [r for r in rows if r["metric_definition_id"] not in kept]
        cur.execute(
            "delete from analytics.metric_value "
            f"where company_id = %s and metric_definition_id = any(%s){scope}",
            (company_id, replaced, *extra),
        )
        if written:
            cur.executemany(
                """
                    insert into analytics.metric_value
                        (company_id, metric_definition_id, period_start, period_end, period_label,
                         value, is_null_reason, source_fact_ids)
                    values
                        (%(company_id)s, %(metric_definition_id)s, %(period_start)s, %(period_end)s, %(period_label)s,
                         %(value)s, %(is_null_reason)s, %(source_fact_ids)s)
                    """,
                written,
            )
        usd_guard.enforce(conn, company_id)
        conn.commit()
    return {"rows": written, "kept": kept}


def _stats(written: dict) -> dict:
    rows = written["rows"]
    return {
        "computed": sum(1 for r in rows if r["value"] is not None),
        "null": sum(1 for r in rows if r["value"] is None),
        "kept_metrics": len(written["kept"]),
    }


class FactsByPeriod(dict):
    """(fiscal_year, fiscal_period) -> (value, fact_ids, period_start,
    period_end), plus `durations`: every duration fact for the concept,
    including the unlabeled 6-/9-month year-to-date spans the dict can't
    key. _ttm_sum's YTD fallback reads `durations`; any plain dict (other
    modules' own loaders) simply has no fallback.

    `per_share` marks a per-share concept (EPS, DPS): it never gets the YTD
    route (YTD + prior FY - prior YTD is a subtraction of per-share values,
    which is never valid), and `derived_keys` lists its periods whose value
    comes from a derived core.fact (treated as not filed)."""

    durations: list[tuple]  # (start, end, value, fact_ids, source_concept_id)
    # (fiscal_year, fiscal_period) -> EVERY (value, fact_ids, start, end) carrying that label, in the loader's order. The
    # dict keeps one (the earliest period end); alts lets _ttm_sum pick the period that chains to the anchor.
    alts: dict
    per_share: bool = False
    derived_keys: frozenset = frozenset()
    # source concept id -> every periodic-form copy of that tag (_load_copies rows). Read only when ttm.consecutive_window@1
    # is on and the YTD route is about to fill a missing quarter; without it the route is not allowed.
    copies: Callable[[int], list[tuple]] | None = None
    # (grain, period_end) of this concept's quarter and year cells that are held (_load_held_cells), same use
    held_cells: Callable[[], set[tuple]] | None = None


def _load_held_cells(
    conn: psycopg.Connection, company_id: int, concept_id: int
) -> set[tuple]:
    """(grain, period_end) of the concept's Q and FY cells the display state does not show as a value (OPEN, HIDDEN_*, OUT:
    common/display_gate.py). With serve.shown_cell_path@1 off such a cell can still have a canonical_fact row. A cell with
    no display-state row is not held here, as in the metric gate; a 6- or 9-month span never has one."""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select d.grain, d.period_end
            from analytics.canonical_concept cc
            join analytics.cell_display_state d on d.data_point = {display_gate.base_data_point_sql("cc.name")}
            where cc.id = %s and d.company_id = %s and d.grain in ('Q', 'FY') and d.display <> %s
            """,
            (concept_id, company_id, display_gate.SHOWN_VALUE),
        )
        return set(cur.fetchall())


def _load_copies(
    conn: psycopg.Connection, company_id: int, source_concept_id: int
) -> list[tuple]:
    """(fact id, filing id, filing date, unit id, start, end, value, is_derived, is_authoritative) of one tag, from the
    10-K/10-Q family. Non-authoritative copies are included on purpose: they are never an input (_printed_sources), only
    evidence that a figure was restated."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select f.id, f.filing_id, fl.filing_date, f.unit_id, p.start_date, p.end_date, f.value, f.is_derived,
                   f.is_authoritative
            from core.fact f
            join core.filing fl on fl.id = f.filing_id
            join core.period p on p.id = f.period_id
            where f.company_id = %s and f.concept_id = %s and fl.form = any(%s) and p.end_date > p.start_date
            order by f.id
            """,
            (company_id, source_concept_id, sorted(PERIODIC_FORMS_DOMESTIC)),
        )
        return cur.fetchall()


def _load_company_facts(
    conn: psycopg.Connection,
    company_id: int,
    concept_id: int,
    *,
    per_share: bool = False,
) -> FactsByPeriod:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select p.fiscal_year, p.fiscal_period, cf.value, cf.source_fact_ids, p.start_date, p.end_date,
                   (select f.concept_id from core.fact f where f.id = cf.source_fact_ids[1]) as source_concept_id,
                   exists (select 1 from core.fact f
                           where f.id = any(cf.source_fact_ids) and f.is_derived) as any_derived
            from {shown_source.fact_relation()} cf
            join core.period p on p.id = cf.period_id
            where cf.company_id = %s and cf.canonical_concept_id = %s{shown_source.value_filter()}
            order by p.end_date desc, p.start_date desc, cf.period_id
            """,
            (company_id, concept_id),
        )
        rows = cur.fetchall()
    # ORDER BY: two periods of one company can carry the same (fiscal_year, fiscal_period) label (Micron: the quarter ending
    # 2023-11-30 is labelled FY2023 Q1 beside the true FY2023 Q1 ending 2022-12-01). The dict keeps the LAST row, so without
    # an order the pick followed the physical row order and flag off and on (analytics.shown_cell) chose different periods
    # (M3 dry run 2026-12-25: 66 TTM value diffs). Latest end first makes the earliest period the one kept, the same on both paths.
    out = FactsByPeriod(
        ((fy, fp), (val, fids, start, end))
        for fy, fp, val, fids, start, end, _src, _d in rows
        if fp is not None
    )
    out.alts = {}
    for fy, fp, val, fids, start, end, _src, _d in rows:
        if fp is not None:
            out.alts.setdefault((fy, fp), []).append((val, fids, start, end))
    out.per_share = per_share
    if per_share:
        out.durations = []  # no YTD route for per-share values
        out.derived_keys = frozenset(
            (fy, fp) for fy, fp, *_rest, derived in rows if fp is not None and derived
        )
    else:
        out.durations = [
            (start, end, val, fids, src)
            for _fy, _fp, val, fids, start, end, src, _d in rows
            if (end - start).days >= YTD_MIN_SPAN_DAYS
        ]
        out.copies = lambda src: _load_copies(conn, company_id, src)
        out.held_cells = lambda: _load_held_cells(conn, company_id, concept_id)
    return out


def _load_q4_periods(
    conn: psycopg.Connection, company_id: int
) -> dict[int, tuple[date, date]]:
    """fiscal_year -> (start, end) of the company's Q4 period, for the
    per-share growth rows whose Q4 input is not filed (no canonical row to
    take dates from). Only a fiscal year with exactly one Q4 period."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select fiscal_year, start_date, end_date from core.period
            where company_id = %s and period_type = 'duration' and fiscal_period = 'Q4'
            """,
            (company_id,),
        )
        rows = cur.fetchall()
    by_year: dict[int, list[tuple[date, date]]] = {}
    for fy, start, end in rows:
        by_year.setdefault(fy, []).append((start, end))
    return {fy: spans[0] for fy, spans in by_year.items() if len(spans) == 1}


def _per_share_growth_reason(
    by_period: dict, key: tuple[int, str], prior_key: tuple[int, str]
) -> str | None:
    """The input's own cause when either side of a per-share growth
    comparison is a derived value, or is a Q4 that is not filed while the
    same fiscal year's FY is (passed through instead of a generic
    missing:prior_period). For a Q4 of a fiscal year ending before
    2021-08-09 the 10-K had to file it (Item 302(a)), so the reason says
    "not captured yet", not "not filed separately"."""
    if not getattr(by_period, "per_share", False):
        return None
    derived: frozenset = getattr(by_period, "derived_keys", frozenset())
    for k in (key, prior_key):
        fy_hit = by_period.get((k[0], "FY"))
        if k in derived:
            if k[1] == "Q4":
                return q4_per_share_reason(by_period[k][3])
            return PER_SHARE_NOT_DERIVED_REASON
        if k[1] == "Q4" and k not in by_period and fy_hit is not None:
            # NA-1 split by fiscal-year end (Item 302(a), 2021-08-09).
            return q4_per_share_reason(fy_hit[3])
    return None


def _compute_growth_for_company(
    conn: psycopg.Connection, company_id: int, metric_ids: dict[str, int]
) -> dict:
    rows: list[dict] = []
    q4_periods: dict | None = None
    concept_ids = _load_concept_ids(
        conn, {concept for concept, _ in GROWTH_METRICS.values()}
    )
    for metric_name, (concept_name, lag_years) in GROWTH_METRICS.items():
        concept_id = concept_ids[concept_name]
        # per-share handling (no YTD route, derived inputs and unfiled Q4 carry their reason) only with the rule ON
        per_share = concept_name in PER_SHARE_CANONICAL_CONCEPTS and rule_enabled(
            RULE_PER_SHARE_TTM
        )
        by_period = _load_company_facts(
            conn, company_id, concept_id, per_share=per_share
        )
        materiality_floor = CONCEPT_MATERIALITY_FLOORS.get(concept_name, Decimal("0"))
        if per_share:
            # A Q4 whose per-share value is not filed has no canonical row,
            # so without this it would have no growth row at all (a blank
            # with no reason). Give it one, carrying the input's cause.
            if q4_periods is None:
                q4_periods = _load_q4_periods(conn, company_id)
            taken_spans = {(v[2], v[3]) for v in by_period.values()}
            for fy in sorted({k[0] for k in by_period if k[1] == "FY"}):
                if (fy, "Q4") in by_period or fy not in q4_periods:
                    continue
                q4_start, q4_end = q4_periods[fy]
                if (q4_start, q4_end) in taken_spans:
                    continue  # mislabelled twin already keys this span
                taken_spans.add((q4_start, q4_end))
                rows.append(
                    {
                        "company_id": company_id,
                        "metric_definition_id": metric_ids[metric_name],
                        "period_start": q4_start,
                        "period_end": q4_end,
                        "period_label": "Q4",
                        "value": None,
                        "is_null_reason": q4_per_share_reason(q4_end),
                        "source_fact_ids": None,
                    }
                )
        for (fy, fp), (value_t, fids_t, start_t, end_t) in by_period.items():
            prior_key = (fy - lag_years, fp)
            prior = by_period.get(prior_key)
            per_share_reason = _per_share_growth_reason(by_period, (fy, fp), prior_key)
            if per_share_reason is not None:
                rows.append(
                    {
                        "company_id": company_id,
                        "metric_definition_id": metric_ids[metric_name],
                        "period_start": start_t,
                        "period_end": end_t,
                        "period_label": fp,
                        "value": None,
                        "is_null_reason": per_share_reason,
                        "source_fact_ids": None,
                    }
                )
                continue
            if prior is None:
                rows.append(
                    {
                        "company_id": company_id,
                        "metric_definition_id": metric_ids[metric_name],
                        "period_start": start_t,
                        "period_end": end_t,
                        "period_label": fp,
                        "value": None,
                        "is_null_reason": f"missing:prior_period({prior_key[0]}_{fp})",
                        "source_fact_ids": None,
                    }
                )
                continue
            value_prior, fids_prior, _s, _e = prior
            growth, growth_reason = _growth_value(
                value_t, value_prior, lag_years, materiality_floor
            )
            if growth_reason is not None:
                rows.append(
                    {
                        "company_id": company_id,
                        "metric_definition_id": metric_ids[metric_name],
                        "period_start": start_t,
                        "period_end": end_t,
                        "period_label": fp,
                        "value": None,
                        "is_null_reason": growth_reason,
                        "source_fact_ids": None,
                    }
                )
                continue
            rows.append(
                {
                    "company_id": company_id,
                    "metric_definition_id": metric_ids[metric_name],
                    "period_start": start_t,
                    "period_end": end_t,
                    "period_label": fp,
                    "value": growth,
                    "is_null_reason": None,
                    "source_fact_ids": list(fids_t) + list(fids_prior),
                }
            )

    return _stats(
        _replace_metric_rows(
            conn, company_id, [metric_ids[m] for m in GROWTH_METRICS], rows
        )
    )


def compute_growth(conn: psycopg.Connection, ciks: set[str]) -> dict:
    metric_ids = _load_metric_ids(conn)
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())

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
            stats = _compute_growth_for_company(conn, company_id, metric_ids)
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "analytics.mapper_error", cik, "growth", exc)
            # safe_rollback() tolerates a dead connection (a real,
            # confirmed cascade found live 2026-09-27: a mid-batch
            # connection drop otherwise fails EVERY remaining company in
            # this call, not just one -- same class of bug already fixed
            # in concept_fallback.py/beneficial_ownership.py etc.).
            conn = safe_rollback(conn, stage="growth", cik=cik)
            continue
        totals["ok"] += 1
        totals["computed"] += stats["computed"]
        totals["null"] += stats["null"]
        logger.info(
            "ttm.growth_done", cik=cik, computed=stats["computed"], null=stats["null"]
        )

    logger.info("ttm.growth.done", **totals)
    return totals


# --- TTM ROIC/ROE for quarterly periods ---

ROIC_CONCEPTS = {
    "operating_income": "nopat_base",
    "income_tax_expense": "tax_rate_numerator",
    "income_before_tax": "tax_rate_denominator",
}
ROE_CONCEPTS = {"net_income": "numerator"}
INSTANT_CONCEPTS = {
    "total_debt_resolved": "invested_capital_add",
    "stockholders_equity": ("invested_capital_add", "denominator"),
    "cash_and_equivalents": "invested_capital_subtract",
}


# YTD-based TTM (2026-09-29, founder suggestion). The four-quarter sum
# needs every discrete quarter, including a derived Q4 that only exists
# when FY and Q1-Q3 (or the 9-month YTD) are all authoritative. The
# standard alternative uses only as-filed cumulative figures:
#   TTM = latest YTD + prior full year - prior year's same-span YTD
# e.g. at Q3 FY2026: 9M FY2026 + FY2025 - 9M FY2025. Symbotic restated all
# of FY2025, so its FY2025 Q4 can never be derived, yet FY2025 and both
# 9-month spans exist. Used only when the four-quarter chain fails.
# All three pieces must come from the same XBRL tag: Plains GP's FY2025
# net income resolved from ProfitLoss ($1,686M, incl. noncontrolling
# interests) while its quarters and YTDs came from NetIncomeLoss ($259M
# for the year), so mixing them gave a $1,980M TTM against a real ~$554M.
YTD_MIN_SPAN_DAYS = 80  # durations only; instants (start == end) excluded
FULL_YEAR_SPAN_DAYS = (350, 380)
DATE_SLACK_DAYS = 3
CHAIN_SLACK_DAYS = 7  # a quarter ends within a week of the day before the next one starts (52/53-week calendars)
PRIOR_YEAR_SLACK_DAYS = 8  # 52/53-week calendars shift a year by up to a week


def _one_value(candidates: list[tuple]) -> tuple | None:
    """The single (value, fact_ids) when every candidate agrees, else None."""
    if not candidates or len({c[0] for c in candidates}) != 1:
        return None
    return candidates[0]


def _ytd_pieces(durations: list[tuple], anchor_end) -> list[tuple]:
    """The route's inputs as (value, fact_ids, source_concept_id): [FY] at a Q4 anchor, else [YTD, prior FY, prior YTD];
    [] when a piece is absent (held or not filed), ambiguous, or from another tag."""

    def near(a, b, days):
        return abs((a - b).days) <= days

    full_years = [
        d
        for d in durations
        if FULL_YEAR_SPAN_DAYS[0] <= (d[1] - d[0]).days <= FULL_YEAR_SPAN_DAYS[1]
    ]
    # A Q4 anchor's TTM is the fiscal year that ends with it.
    fy_now = _one_value(
        [
            (v, f, t)
            for s, e, v, f, t in full_years
            if near(e, anchor_end, DATE_SLACK_DAYS)
        ]
    )
    if fy_now is not None:
        return [fy_now]

    prior = [fy for fy in full_years if fy[1] < anchor_end]
    if not prior:
        return []
    p_start, p_end = max(prior, key=lambda fy: fy[1])[:2]
    if (anchor_end - p_end).days > FULL_YEAR_SPAN_DAYS[1]:
        return []
    prior_fy = _one_value(
        [(v, f, t) for s, e, v, f, t in full_years if s == p_start and e == p_end]
    )
    ytd = _one_value(
        [
            (v, f, t)
            for s, e, v, f, t in durations
            if near(s, p_end + timedelta(days=1), DATE_SLACK_DAYS)
            and near(e, anchor_end, DATE_SLACK_DAYS)
        ]
    )
    prior_ytd = _one_value(
        [
            (v, f, t)
            for s, e, v, f, t in durations
            if near(s, p_start, DATE_SLACK_DAYS)
            and near(e, anchor_end - timedelta(days=365), PRIOR_YEAR_SLACK_DAYS)
            and e < p_end
        ]
    )
    if prior_fy is None or ytd is None or prior_ytd is None:
        return []
    if len({prior_fy[2], ytd[2], prior_ytd[2]}) != 1:
        return []  # pieces from different XBRL tags don't subtract
    return [ytd, prior_fy, prior_ytd]


def _ytd_total(pieces: list[tuple]) -> tuple[Decimal | None, list[int]]:
    if not pieces:
        return None, []
    total = pieces[0][0]
    if len(pieces) == 3:
        total = total + pieces[1][0] - pieces[2][0]
    return total, [f for p in pieces for f in p[1]]


def _ttm_from_ytd(
    durations: list[tuple], anchor_end
) -> tuple[Decimal | None, list[int]]:
    return _ytd_total(_ytd_pieces(durations, anchor_end))


def _printed_sources(pieces: list[tuple], copies: list[tuple]) -> list[tuple]:
    """The one authoritative 10-K/10-Q fact each piece was printed in, or [] when a piece is derived, built from several
    facts, not equal to its fact, or rests on a non-authoritative fact (a hard filter)."""
    printed = {row[0]: row for row in copies if row[8] and not row[7]}
    sources = []
    for value, fact_ids, _src in pieces:
        row = printed.get(fact_ids[0]) if len(fact_ids) == 1 else None
        if row is None or row[6] != value:
            return []
        sources.append(row)
    return sources


def _any_held(sources: list[tuple], held_cells: set[tuple]) -> bool:
    for row in sources:
        start, end = row[4], row[5]
        days = (end - start).days + 1
        grain = "Q" if days <= ttm_guards.QUARTER_MAX_DAYS else "FY"
        if grain == "FY" and days < FULL_YEAR_SPAN_DAYS[0]:
            continue  # a 6- or 9-month span is not a display cell
        if any(
            g == grain and abs((e - end).days) <= DATE_SLACK_DAYS for g, e in held_cells
        ):
            return True
    return False


def _one_basis(sources: list[tuple], copies: list[tuple]) -> bool:
    """The filings the pieces were printed in are one basis: SAME_BASIS of the FSN store (fsn_store/select.py), i.e. no
    filing between them restates the tag, and the later filing re-prints an earlier period (the witness)."""
    if len({row[3] for row in sources}) != 1:
        return False
    prints, filings = [], {}
    for fid, filing, filed, unit, start, end, value, derived, _auth in copies:
        if derived or unit != sources[0][3]:
            continue
        filings[filing] = fsn_select.Filing(
            filing, "", datetime.combine(filed, time.min), "", None, None, None
        )
        prints.append(
            fsn_select.Print(
                value_id=fid,
                filing_id=filing,
                tag="",
                ddate=round_month_end(end),
                qtrs=round((end - start).days / 91.3),
                uom="",
                value=value,
                dcml=None,
                stmt="",
                face=True,
            )
        )
    series = fsn_select._Series(prints, filings)
    order = sorted({(row[2], row[1]) for row in sources})
    return all(
        series.same_basis(older[1], newer[1]) is None
        for older, newer in zip(order, order[1:])
    )


def _ytd_fill(by_period: dict, anchor_end) -> tuple[Decimal | None, list[int]]:
    """Rule on, a quarter missing: the YTD route, only when every piece is printed, none is held and all are of one
    vintage. Never for per-share values, and never when the evidence cannot be read."""
    load_copies = getattr(by_period, "copies", None)
    load_held = getattr(by_period, "held_cells", None)
    if (
        getattr(by_period, "per_share", False)
        or load_copies is None
        or load_held is None
    ):
        return None, []
    pieces = _ytd_pieces(getattr(by_period, "durations", None) or [], anchor_end)
    if not pieces or pieces[0][2] is None:
        return None, []
    copies = load_copies(pieces[0][2])
    sources = _printed_sources(pieces, copies)
    if (
        not sources
        or _any_held(sources, load_held())
        or not _one_basis(sources, copies)
    ):
        return None, []
    return _ytd_total(pieces)


def _chain_hits(by_period: dict, needed: list[tuple[int, str]]) -> list | None:
    """The four quarter hits oldest first, or None when one is missing or the four do not chain. Walking back from the anchor,
    each quarter must END within CHAIN_SLACK_DAYS of the day before the next quarter starts: a sum over a gap (a quarter
    missing under its label, or a label carried by the wrong fiscal year: Micron FY2023 Q1, Apple FY2022 Q4) is not a
    trailing twelve months. A label shared by two periods (FactsByPeriod.alts) is resolved by the same dates, so the pick no
    longer depends on which rows a path serves. A plain dict (other modules' loaders) has no `alts`: the dict's one hit."""
    alts = getattr(by_period, "alts", None) or {}
    hits: list = []
    next_start = None
    for key in reversed(needed):
        hit = by_period.get(key)
        cands = alts.get(key) or ([hit] if hit is not None else [])
        if next_start is not None and cands:
            want = next_start - timedelta(days=1)
            ok = [c for c in cands if abs((c[3] - want).days) <= CHAIN_SLACK_DAYS]
            if not ok:
                return None
            hit = hit if hit in ok else ok[0]
        if hit is None:
            return None
        hits.append(hit)
        next_start = hit[2]
    hits.reverse()
    return hits


def _ttm_window(
    by_period: dict, fiscal_year: int, fiscal_period: str
) -> tuple[Decimal | None, list[int]]:
    """ttm.consecutive_window@1 on: the four consecutive quarters ending at this quarter, by date, through the one shared
    window (ttm_guards.contiguous_ttm_window). A held or missing quarter holds the TTM, unless the YTD route covers the same
    twelve months with printed figures of one vintage (_ytd_fill)."""
    anchor = by_period.get((fiscal_year, fiscal_period))
    if anchor is None or len(anchor) < 4:  # an undated hit cannot prove a window
        return None, []
    hits = getattr(by_period, "alts", None) or {k: [v] for k, v in by_period.items()}
    rows = [
        ttm_guards.QuarterRow(v, start, end, fp, tuple(fids))
        for (_fy, fp), cands in hits.items()
        if fp in QUARTER_ORDER
        for v, fids, start, end in cands
        if end <= anchor[3]
    ]
    decision = ttm_guards.contiguous_ttm_window(rows, anchor[3])
    if decision.failure in (ttm_guards.WINDOW_GAP, ttm_guards.WINDOW_TOO_FEW):
        return _ytd_fill(by_period, anchor[3])
    if not decision.ok:
        return None, []
    return decision.total, [f for r in reversed(decision.window) for f in r.fact_ids]


def _no_ttm_reason(legacy: str, held: dict[str, dict]) -> str:
    """Rule on: a TTM input (`held`: name -> its periods) that has quarters but no four consecutive ones names the rule."""
    names = [n for n, p in held.items() if any(k[1] in QUARTER_ORDER for k in p)]
    if names and ttm_guards.window_rule_on():
        return ttm_guards.window_hold_reason(*names)
    return legacy


def _ttm_sum(
    by_period: dict, fiscal_year: int, fiscal_period: str
) -> tuple[Decimal | None, list[int]]:
    if ttm_guards.window_rule_on():
        return _ttm_window(by_period, fiscal_year, fiscal_period)
    needed = _trailing_quarters(fiscal_year, fiscal_period)
    total = Decimal(0)
    fact_ids: list[int] = []
    hits = _chain_hits(by_period, needed)
    if hits is not None:
        for value, fids, _s, _e in hits:
            total += value
            fact_ids.extend(fids)
        return total, fact_ids

    if getattr(by_period, "per_share", False):
        return None, []  # never YTD + prior FY - prior YTD for per-share values
    durations = getattr(by_period, "durations", None)
    anchor = by_period.get((fiscal_year, fiscal_period))
    if durations and anchor is not None:
        return _ttm_from_ytd(durations, anchor[3])
    return None, []


# --- TTM margins (2026-09-13) ---
#
# Found live doing a "close the saga" sanity sweep of the locked screener
# metrics against yfinance: net_margin sat at a 20% match rate, debt_to_
# equity-adjacent margins similarly poor -- not because net_income/revenue
# were wrong (both independently verified correct earlier the same day),
# but because net_margin/gross_margin/operating_margin were NEVER computed
# as a rolling trailing-twelve-month figure at all, only as a raw single-
# quarter ratio (calculate.py's generic engine, no FY_ONLY_METRICS entry).
# yfinance's own margin fields are always TTM. Confirmed by hand before
# building this: computing TTM net_income/revenue directly from our own
# already-verified canonical_fact data and dividing reproduced yfinance's
# reported margin almost exactly for several real companies (TOMI
# Environmental, RELIABILITY INC, ADM TRONICS -- all matched to 4+ decimal
# places), proving the underlying DATA was never the problem.
#
# Modeled directly on compute_ttm_returns (ROIC/ROE) above -- the identical
# shape of bug, already fixed once for those two metrics. Deliberately
# does NOT add net_margin/gross_margin/operating_margin to calculate.py's
# FY_ONLY_METRICS (unlike ROIC/ROE, a single quarter's margin is still a
# legitimate, real number worth showing on a quarterly-results trend --
# ROIC/ROE's quarterly figures are the ones that are genuinely nonsensical,
# an annualization-scale mismatch, not just "noisier than TTM"). Adding a
# TTM row is sufficient on its own: screener/resolve.py's existing
# TTM-preferred/latest-period_end rule already prefers it automatically
# the moment it exists, without needing the quarterly rows removed.
#
# Uses the *_resolved concepts (revenue_sanity_resolved, gross_profit_
# resolved, operating_income_resolved, net_income_resolved) -- the same
# ones verified/improved earlier the same session -- for the widest safe
# coverage, not the raw first_match/sum concepts calculate.py's own
# quarterly margins read.
MARGIN_CONCEPTS: dict[str, tuple[str, str]] = {
    "gross_margin": ("gross_profit_resolved", "revenue_sanity_resolved"),
    "operating_margin": ("operating_income_resolved", "revenue_sanity_resolved"),
    "net_margin": ("net_income_resolved", "revenue_sanity_resolved"),
}


def _compute_ttm_margins_for_company(
    conn: psycopg.Connection,
    company_id: int,
    metric_ids: dict[str, int],
    concept_ids: dict[str, int],
) -> dict:
    by_concept = {
        name: _load_company_facts(conn, company_id, cid)
        for name, cid in concept_ids.items()
    }
    revenue_by_period = by_concept["revenue_sanity_resolved"]

    quarter_keys: set[tuple[int, str]] = set()
    for numerator_name, _ in MARGIN_CONCEPTS.values():
        quarter_keys |= {k for k in by_concept[numerator_name] if k[1] in QUARTER_ORDER}

    rows: list[dict] = []
    # Found live 2026-09-13/14, the first population run: a real, if rare,
    # instance of the "two quarters share an end_date" trap this whole
    # session has hit repeatedly elsewhere (Nike's FY/Q4, MSGS's
    # overlapping durations) -- TRANSCAT INC has a genuine Q1 2012
    # (2012-01-01 to 2012-03-31) AND a genuine Q4 2012 (2011-12-25 to
    # 2012-03-31), both real, both ending 2012-03-31, from a fiscal-
    # calendar realignment. metric_value's unique constraint is on
    # (company_id, metric_definition_id, period_start, period_end,
    # period_label), not fiscal_year/fiscal_period, so inserting a TTM row
    # for both crashed with a duplicate-key violation and silently
    # stranded the whole company (errored=1, zero margin rows) rather than
    # writing anything. Iterate a sorted, deterministic key order and skip
    # a (fy, fp) whose (metric_definition_id, period_end) was already
    # claimed by an earlier key in this same pass -- the same "keep one,
    # don't crash" idiom already used for metric_value's own historical
    # duplicate-row cleanup (see pipeline/CLAUDE.md's 2026-08-31 entry).
    claimed_period_ends: set[tuple[int, object]] = set()
    for fy, fp in sorted(quarter_keys):
        end_date = None
        for numerator_name, _ in MARGIN_CONCEPTS.values():
            hit = by_concept[numerator_name].get((fy, fp))
            if hit is not None:
                end_date = hit[3]
                break
        start_date = end_date

        for metric_name, (numerator_name, _denominator_name) in MARGIN_CONCEPTS.items():
            metric_id = metric_ids[metric_name]
            claim_key = (metric_id, end_date)
            if claim_key in claimed_period_ends:
                continue
            claimed_period_ends.add(claim_key)

            ttm_numerator, fids_num = _ttm_sum(by_concept[numerator_name], fy, fp)
            ttm_revenue, fids_rev = _ttm_sum(revenue_by_period, fy, fp)
            if ttm_numerator is None or ttm_revenue is None:
                missing = (
                    numerator_name
                    if ttm_numerator is None
                    else "revenue_sanity_resolved"
                )
                value, fids = None, None
                reason = _no_ttm_reason(
                    f"incomplete:{missing}", {missing: by_concept[missing]}
                )
            elif ttm_revenue == 0:
                value, reason, fids = None, "zero_denominator", None
            else:
                value = ttm_numerator / ttm_revenue
                reason, fids = None, fids_num + fids_rev
            rows.append(
                {
                    "company_id": company_id,
                    "metric_definition_id": metric_id,
                    "period_start": start_date,
                    "period_end": end_date,
                    "period_label": "TTM",
                    "value": value,
                    "is_null_reason": reason,
                    "source_fact_ids": fids,
                }
            )

    return _stats(
        _replace_metric_rows(
            conn,
            company_id,
            [metric_ids[m] for m in MARGIN_CONCEPTS],
            rows,
            period_label="TTM",
        )
    )


def compute_ttm_margins(conn: psycopg.Connection, ciks: set[str]) -> dict:
    metric_ids = _load_metric_ids(conn)
    concept_names = {name for pair in MARGIN_CONCEPTS.values() for name in pair}
    concept_ids = _load_concept_ids(conn, concept_names)
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())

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
            stats = _compute_ttm_margins_for_company(
                conn, company_id, metric_ids, concept_ids
            )
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "analytics.mapper_error", cik, "ttm_margins", exc)
            conn = safe_rollback(conn, stage="ttm_margins", cik=cik)
            continue
        totals["ok"] += 1
        totals["computed"] += stats["computed"]
        totals["null"] += stats["null"]

    logger.info("ttm.margins.done", **totals)
    return totals


def _dedupe_ttm_rows(rows: list[dict]) -> list[dict]:
    """One row per (metric, period_end, period_label), the table's unique key.

    Two different (fiscal_year, fiscal_period) keys can resolve to the same
    end date when a company's periods are labelled inconsistently (Vishay has
    two Q4 spans ending 2009-01-03). Both produced a TTM row for that date and
    the insert aborted the whole company with a UniqueViolation (found
    2026-10-03, 2 of 98 companies). Keep the first row, but let a real value
    replace a null-reason one so a good TTM is never dropped for a bad twin."""
    kept: dict[tuple, dict] = {}
    for row in rows:
        key = (row["metric_definition_id"], row["period_end"], row["period_label"])
        current = kept.get(key)
        if current is None or (current["value"] is None and row["value"] is not None):
            kept[key] = row
    return list(kept.values())


def _compute_ttm_returns_for_company(
    conn: psycopg.Connection,
    company_id: int,
    metric_ids: dict[str, int],
    concept_ids: dict[str, int],
) -> dict:
    by_concept = {
        name: _load_company_facts(conn, company_id, cid)
        for name, cid in concept_ids.items()
    }
    # Instant facts indexed by end_date for matching against a quarter's own balance-sheet date.
    instant_by_end_date = {}
    for name in (
        "total_debt_resolved",
        "stockholders_equity",
        "cash_and_equivalents",
        "total_assets",
    ):
        instant_by_end_date[name] = {
            end: (val, fids)
            for (_fy, _fp), (val, fids, _s, end) in by_concept[name].items()
        }

    # Every (fiscal_year, Q1-4) this company has ANY operating_income or net_income for.
    quarter_keys = {
        k for k in by_concept["operating_income"] if k[1] in QUARTER_ORDER
    } | {k for k in by_concept["net_income"] if k[1] in QUARTER_ORDER}

    rows: list[dict] = []
    for fy, fp in sorted(quarter_keys):
        anchor_row = by_concept["operating_income"].get((fy, fp)) or by_concept[
            "net_income"
        ].get((fy, fp))
        assert anchor_row is not None  # (fy, fp) came from one of these two maps
        end_date = anchor_row[3]
        start_date = end_date  # TTM window end; period_start intentionally same as end for a "TTM as of" marker

        # ROIC (TTM)
        ttm_op_income, fids_op = _ttm_sum(by_concept["operating_income"], fy, fp)
        ttm_tax_num, fids_tax_num = _ttm_sum(by_concept["income_tax_expense"], fy, fp)
        ttm_tax_denom, fids_tax_denom = _ttm_sum(
            by_concept["income_before_tax"], fy, fp
        )
        debt_hit = instant_by_end_date["total_debt_resolved"].get(end_date)
        equity_hit = instant_by_end_date["stockholders_equity"].get(end_date)
        cash_hit = instant_by_end_date["cash_and_equivalents"].get(end_date)

        if (
            ttm_op_income is None
            or ttm_tax_num is None
            or ttm_tax_denom is None
            or debt_hit is None
            or equity_hit is None
            or cash_hit is None
        ):
            missing = []
            if ttm_op_income is None:
                missing.append("ttm_operating_income")
            if ttm_tax_num is None:
                missing.append("ttm_income_tax_expense")
            if ttm_tax_denom is None:
                missing.append("ttm_income_before_tax")
            if debt_hit is None:
                missing.append("total_debt_resolved")
            if equity_hit is None:
                missing.append("stockholders_equity")
            if cash_hit is None:
                missing.append("cash_and_equivalents")
            roic_value, roic_reason, roic_fids = (
                None,
                _no_ttm_reason(
                    f"incomplete:{','.join(missing)}",
                    {
                        n.removeprefix("ttm_"): by_concept[n.removeprefix("ttm_")]
                        for n in missing
                        if n.startswith("ttm_")
                    },
                ),
                None,
            )
        else:
            tax_rate = ttm_tax_num / ttm_tax_denom if ttm_tax_denom != 0 else None
            if tax_rate is None:
                roic_value, roic_reason, roic_fids = None, "zero_pretax_income", None
            else:
                nopat = ttm_op_income * (1 - tax_rate)
                invested_capital = debt_hit[0] + equity_hit[0] - cash_hit[0]
                if invested_capital == 0:
                    roic_value, roic_reason, roic_fids = (
                        None,
                        "zero_invested_capital",
                        None,
                    )
                else:
                    roic_value = nopat / invested_capital
                    roic_reason = None
                    roic_fids = (
                        fids_op
                        + fids_tax_num
                        + fids_tax_denom
                        + list(debt_hit[1])
                        + list(equity_hit[1])
                        + list(cash_hit[1])
                    )

        rows.append(
            {
                "company_id": company_id,
                "metric_definition_id": metric_ids["roic"],
                "period_start": start_date,
                "period_end": end_date,
                "period_label": "TTM",
                "value": roic_value,
                "is_null_reason": roic_reason,
                "source_fact_ids": roic_fids,
            }
        )

        # ROE (TTM)
        ttm_net_income, fids_ni = _ttm_sum(by_concept["net_income"], fy, fp)
        if ttm_net_income is None or equity_hit is None:
            roe_value = None
            roe_reason = (
                _no_ttm_reason(
                    "incomplete:ttm_net_income",
                    {"net_income": by_concept["net_income"]},
                )
                if ttm_net_income is None
                else "incomplete:stockholders_equity"
            )
            roe_fids = None
        elif equity_hit[0] == 0:
            roe_value, roe_reason, roe_fids = None, "zero_denominator", None
        else:
            roe_value = ttm_net_income / equity_hit[0]
            roe_reason = None
            roe_fids = fids_ni + list(equity_hit[1])

        rows.append(
            {
                "company_id": company_id,
                "metric_definition_id": metric_ids["roe"],
                "period_start": start_date,
                "period_end": end_date,
                "period_label": "TTM",
                "value": roe_value,
                "is_null_reason": roe_reason,
                "source_fact_ids": roe_fids,
            }
        )

        # ROA (TTM) -- added 2026-10-02, same ttm_net_income already
        # computed above for ROE, denominated by total_assets at the same
        # end_date instead of stockholders_equity. Ending-balance (not
        # average) total_assets, matching ROIC/ROE's own convention --
        # checked live before shipping: averaging moved the result by only
        # 1-4 points on real companies, never closed the real gap this fix
        # targets (a stale FY snapshot vs. yfinance's rolling TTM figure).
        assets_hit = instant_by_end_date["total_assets"].get(end_date)
        if ttm_net_income is None or assets_hit is None:
            roa_value = None
            roa_reason = (
                _no_ttm_reason(
                    "incomplete:ttm_net_income",
                    {"net_income": by_concept["net_income"]},
                )
                if ttm_net_income is None
                else "incomplete:total_assets"
            )
            roa_fids = None
        elif assets_hit[0] == 0:
            roa_value, roa_reason, roa_fids = None, "zero_denominator", None
        else:
            roa_value = ttm_net_income / assets_hit[0]
            roa_reason = None
            roa_fids = fids_ni + list(assets_hit[1])

        rows.append(
            {
                "company_id": company_id,
                "metric_definition_id": metric_ids["roa"],
                "period_start": start_date,
                "period_end": end_date,
                "period_label": "TTM",
                "value": roa_value,
                "is_null_reason": roa_reason,
                "source_fact_ids": roa_fids,
            }
        )

    rows = _dedupe_ttm_rows(rows)
    return _stats(
        _replace_metric_rows(
            conn,
            company_id,
            [metric_ids["roic"], metric_ids["roe"], metric_ids["roa"]],
            rows,
            period_label="TTM",
        )
    )


def compute_ttm_returns(conn: psycopg.Connection, ciks: set[str]) -> dict:
    metric_ids = _load_metric_ids(conn)
    concept_ids = _load_concept_ids(
        conn,
        {
            "operating_income",
            "income_tax_expense",
            "income_before_tax",
            "net_income",
            "total_debt_resolved",
            "stockholders_equity",
            "cash_and_equivalents",
            "total_assets",
        },
    )
    with conn.cursor() as cur:
        cur.execute(
            "select cik, id from core.company where cik = any(%s)", (sorted(ciks),)
        )
        company_id_by_cik = dict(cur.fetchall())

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
            stats = _compute_ttm_returns_for_company(
                conn, company_id, metric_ids, concept_ids
            )
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "analytics.mapper_error", cik, "ttm_returns", exc)
            conn = safe_rollback(conn, stage="ttm_returns", cik=cik)
            continue
        totals["ok"] += 1
        totals["computed"] += stats["computed"]
        totals["null"] += stats["null"]
        logger.info(
            "ttm.returns_done", cik=cik, computed=stats["computed"], null=stats["null"]
        )

    logger.info("ttm.returns.done", **totals)
    return totals
