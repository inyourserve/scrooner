"""Stage 3d -- Point-in-time metric calculation (doc 11). Computes
analytics.metric_value for the 10 EDGAR-only, non-growth metrics (of the
12 EDGAR-only metrics in doc 02, Revenue Growth and EPS Growth are
TTM/multi-period by nature -- Stage 3e's job, not this one's; the 6
price-dependent metrics stay undefined here entirely, per requires_price).

Reads only analytics.canonical_fact (Stage 3b's output) plus
analytics.metric_definition/metric_definition_input (Stage 3c's output) --
never reads core.fact directly, so a fact's authoritative/superseded
status is already resolved by the time this stage sees it.

Every metric here is one of three formula shapes (see FORMULA_SHAPES):
- ratio: sum(numerator inputs) / sum(denominator inputs)
- sum_diff: sum(add inputs) - sum(subtract inputs)
- sum_diff_ratio: (sum(add) - sum(subtract)) / sum(denominator)   [fcf_margin]
- roic: the one genuinely custom formula, per Stage 3c's pinned definition

ROIC and ROE are restricted to FY periods only -- Stage 3c found live that
naively computing either from a bare quarter produces a badly misleading
number (AAPL: 127.8% vs a sane 31.95% ROIC, from a single strong quarter
naively annualized). Every other metric here is flow/flow or point-in-
time/point-in-time and has no such restriction.

Duration-vs-instant period matching (found live 2026-08-16, fixed before
any wrong metric_value shipped): a metric mixing a duration concept
(net_income, an income-statement flow) with an instant concept
(stockholders_equity, a balance-sheet snapshot) cannot match them by
period_id -- AAPL's FY2024 net_income has period_id 601
(2023-10-01..2024-09-28, duration) while its FY2024 stockholders_equity
has period_id 797 (2024-09-28..2024-09-28, instant) -- genuinely different
period rows even though both represent "AAPL FY2024." A naive period_id
match made ROE/ROIC silently null even when every input actually existed.
Fixed: for a metric with any duration input, anchor on the duration
period(s) present and look up instant inputs by END DATE matching the
duration period's end_date, not by period_id. core.concept has no
explicit period-type-per-concept flag, but canonical_concept.statement
already encodes it losslessly: 'balance_sheet' is always instant,
'income_statement'/'cash_flow' are always duration -- verified true for
all 17 canonical concepts, used directly rather than adding a new column.

A metric gets a metric_value row for every period where AT LEAST ONE of
its required inputs resolves -- not literally every period the company
has any data for. If some but not all required inputs are present for
that period, the row is written with value=null and is_null_reason set to
exactly which concept(s) were missing -- a null is a traceable outcome
(doc 04), never silence.

**This module is the orchestration "tree root" only, as of 2026-09-28.**
It has grown to 6 formula shapes since the "three formula shapes" note
above was written (ratio/sum_diff/sum_diff_ratio/additive/days/roic) --
each one's own math now lives in its own module under
`mapper/calculate_shapes/`, one "sub-tree node" per shape, registered in
that package's own SHAPE_REGISTRY. This file itself only: loads which
metrics to compute (`_load_target_metrics`), loads a company's already-
resolved facts (`_load_canonical_facts`), matches duration/instant
periods to each metric's anchor period, dispatches to the right shape
via `_compute()` (a thin re-export of `calculate_shapes.compute`), and
writes the results. See `calculate_shapes/__init__.py`'s own docstring
for the full rationale -- the same "registry, not a hardcoded if/elif
chain a human has to remember to extend" principle already proven for
`CONCEPT_MATERIALITY_FLOORS` (also now in `calculate_shapes/
materiality.py`) and for `mapper/main_calculator.py`'s own
module-level registry (doc 42), applied one layer further in.
"""

from datetime import date
from decimal import Decimal

import psycopg
import structlog

from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.common.authority import face_column_eligible
from scrooner_pipeline.common.errors import log_error, safe_rollback
from scrooner_pipeline.common.periodic_forms import ANNUAL_FORMS_ALL
from scrooner_pipeline.mapper.served_inputs import metrics_to_keep
from scrooner_pipeline.mapper import bs_anchor, derived_vintage, rule_flags
from scrooner_pipeline.mapper.rule_flags import DECISIONS, GuardDecision
from scrooner_pipeline.common.rule_flags import rule_enabled
from scrooner_pipeline.mapper import quick_ratio_evidence, shown_inputs, shown_source
from scrooner_pipeline.mapper.sector_templates import data_point_applies, sic_group
from scrooner_pipeline.mapper.calculate_shapes import (
    CONCEPT_MATERIALITY_FLOORS,
    compute as _compute,
)

from scrooner_pipeline.metrics.generate import (
    formula_shapes,
    fy_only_metrics,
    zero_when_absent_concepts,
)

logger = structlog.get_logger()

# Re-exported for backward compatibility -- existing callers/tests that
# import CONCEPT_MATERIALITY_FLOORS or _compute directly from this
# module keep working unchanged. The real source of truth for both is
# now mapper/calculate_shapes/ (see that package's own __init__.py
# docstring for the 2026-09-28 "one sub-tree node per formula shape"
# refactor rationale) -- this module is the orchestration "tree root"
# only: loading targets/facts, period matching, dispatching to the
# right shape via _compute(), and writing analytics.metric_value.

# Growth metrics are TTM/multi-period -- Stage 3e's job. Price-dependent
# metrics are excluded via metric_definition.requires_price, not this list.
DEFERRED_TO_STAGE_3E = {
    "revenue_growth_yoy",
    "revenue_growth_3y_cagr",
    "eps_growth_yoy",
    "eps_growth_3y_cagr",
    # 5Y/10Y CAGR added 2026-08-19 -- same Stage 3e (ttm.py) computation
    # path as the original 4, just wider GROWTH_METRICS lag_years.
    "revenue_growth_5y_cagr",
    "revenue_growth_10y_cagr",
    "eps_growth_5y_cagr",
    "eps_growth_10y_cagr",
    # dps_growth_yoy/3y_cagr added 2026-08-29 -- same ttm.py GROWTH_METRICS mechanism.
    "dps_growth_yoy",
    "dps_growth_3y_cagr",
    # net_income_growth_*/diluted_shares_growth_* added 2026-09-05
    # (financials display spec) -- same ttm.py GROWTH_METRICS mechanism,
    # net_income and shares_outstanding are both real canonical_fact
    # concepts so this needed zero new logic, only new dict entries.
    "net_income_growth_yoy",
    "net_income_growth_3y_cagr",
    "net_income_growth_5y_cagr",
    "net_income_growth_10y_cagr",
    "diluted_shares_growth_yoy",
    "diluted_shares_growth_3y_cagr",
    "diluted_shares_growth_5y_cagr",
}

# net_debt_ebitda is requires_price=false (it genuinely doesn't need
# price) but its denominator (ebitda) lives in analytics.metric_value,
# not canonical_fact -- this engine can't reach it, so it's computed in
# mapper/expanded_metrics.py instead. Found live 2026-08-18: without this
# exclusion, _load_target_metrics picks it up (matches the
# requires_price=false filter) and crashes with KeyError on
# FORMULA_SHAPES[metric_name] for every company, since it deliberately
# has no shape entry and zero metric_definition_input rows.
DEFERRED_TO_EXPANDED_METRICS = {
    "net_debt_ebitda",
    "institutional_ownership_pct",
    "cash_conversion_cycle",
    "share_dilution_trend",
    "piotroski_f_score",
    "fcf_gt_net_income",
    "zero_debt",
    "profitable_streak_years",
    "margin_expanding_3yr",
    # These 3 are actually computed in mapper/reconciliation.py, not
    # expanded_metrics.py -- grouped into this same set anyway since its
    # real meaning is "not handled by this engine's FORMULA_SHAPES", not
    # literally "lives in expanded_metrics.py". Added 2026-08-21 in the
    # SAME edit as their metric_definition rows (expanded_definitions.py)
    # -- this project has hit the "forgot to defer, next calculate() run
    # crashes with a bare KeyError" bug twice already (net_debt_ebitda,
    # share_dilution_trend), see pipeline/CLAUDE.md.
    "ar_change_reconciliation_gap",
    "inventory_change_reconciliation_gap",
    "ap_change_reconciliation_gap",
    # Added 2026-08-22 (P0/coverage execution pass) -- computed in
    # mapper/tax_reconciliation.py, mapper/fcf_growth.py, and
    # mapper/dividend_streak.py respectively, same "same-edit as the
    # metric_definition row" rule as above.
    "effective_tax_rate_gap",
    "fcf_growth_3y_cagr",
    "fcf_growth_5y_cagr",
    "dividend_growth_streak_years",
    # Added 2026-09-05 (financials display spec gap-fill), same edit as
    # their metric_definition rows. ebitda_margin/debt_to_ebitda/
    # fcf_per_share/share_repurchases_pct_fcf/dividends_pct_fcf all need
    # ebitda or fcf as an input, which live in metric_value not
    # canonical_fact -- computed in expanded_metrics.py. fcf_growth_yoy
    # is computed in mapper/fcf_growth.py (same reasoning as
    # fcf_growth_3y_cagr/5y_cagr above).
    "ebitda_margin",
    "debt_to_ebitda",
    "fcf_per_share",
    "share_repurchases_pct_fcf",
    "dividends_pct_fcf",
    "fcf_growth_yoy",
}

# debtor_days/inventory_days/payables_days added to FY_ONLY_METRICS
# 2026-08-18 for the same reason roic/roe are: a "days" formula
# multiplies by 365, so a quarterly denominator (roughly 1/4 of an
# annual one) would inflate every quarterly row ~4x for the same
# balance -- the exact same annualization trap already documented above
# for ROIC, not a new one.
# roa added 2026-09-08, Data Sanity Layer finding: the exact same
# annualization trap as roic/roe above, just never given the same
# protection. AAPL's own quarterly roa rows (Net Income / Total Assets,
# one quarter's income over a full balance-sheet snapshot) sat at 7-11%
# while its FY row -- using a real full year's net income -- correctly
# landed at 31.2%, close to yfinance's independently-reported 27.1%. A
# quarterly denominator understates roa ~4x for the same reason it
# inflates a "days" metric ~4x: the numerator is a period FLOW, the
# denominator a point-in-time STOCK, and only an annual flow is the right
# scale to divide by an annual-scale balance.
# GENERATED from the metric registry (period_rule == fy_only); see metrics/generate.py.
FY_ONLY_METRICS = fy_only_metrics()

# gross_margin switched from "ratio" (a direct GrossProfit tag) to
# "sum_diff_ratio" (Revenue - CostOfRevenue, 2026-09-01) -- checked live
# first: the direct `gross_profit` canonical_fact covered only 2,525 of
# 5,024 companies, while `revenue` (4,500) and `cost_of_revenue` (3,025)
# are each individually more widely tagged -- many filers report
# revenue and COGS separately without ever tagging a standalone
# GrossProfit fact. Verified the derivation is exact, not approximate,
# against a real company across 3 periods (Apple: Revenue - CostOfRevenue
# equals its own reported GrossProfit to the dollar in every period
# checked) before switching, not assumed to generalize. doc 02's own
# locked formula ("Gross Profit / Revenue") is unchanged -- only how
# Gross Profit itself is sourced changed, from a single required tag to
# a derived value from two more commonly-tagged inputs.
# GENERATED from the metric registry (expression classified onto the six generic shapes); the
# per-metric history comments that lived here are in git history and the registry `notes` column.
FORMULA_SHAPES = formula_shapes()

# Found live 2026-10-05 (cockpit triage, doc/planning/51): quick_ratio was
# blocking 2,604 companies (50% of the active population) from a full-metric
# Screener query -- the single biggest individual blocker found. Root cause:
# quick_ratio's "subtract" role (inventory) was treated by the generic
# "every role-concept must resolve" rule (see the 2026-08-16 ROIC comment
# below) exactly like a REQUIRED input -- but unlike total_debt/
# stockholders_equity in that ROIC case, a missing `inventory` fact is, for
# most real companies (software, services, most financials), the CORRECT
# signal that the company genuinely holds none, not a data gap. The same
# bug class already fixed once for total_shareholder_yield (2026-09-06,
# doc/learnings): "a composite metric that sums multiple optional
# components must treat a genuinely-absent component as $0, never require
# ALL components non-null."
#
# Scoped PER METRIC, not per shape -- `sum_diff_ratio` is shared by 5
# metrics (gross_margin, fcf_margin, quick_ratio, eps_dilution_spread,
# net_cash_per_share), and verified live that this fix must NOT generalize
# blindly: gross_margin's own "subtract" role (cost_of_revenue) is a real,
# almost-universal line item whose absence is overwhelmingly a genuine
# data gap, not a correct zero (doc/planning/51's Finding 13 table).
# net_cash_per_share (total_debt_resolved) and fcf_margin (capex) were
# explicitly left out here too -- flagged as "ambiguous, needs its own
# verification" in that same finding, not assumed safe by analogy.
SHOWN_CELL_PATH_RULE = "serve.shown_cell_path@1"


ZERO_WHEN_ABSENT_CONCEPTS: dict[str, frozenset[str]] = (
    zero_when_absent_concepts()
)  # registry null_rules


def _load_target_metrics(conn: psycopg.Connection) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "select id, metric_name from analytics.metric_definition where requires_price = false"
        )
        rows = cur.fetchall()
        targets = []
        with conn.cursor() as cur2:
            for metric_id, metric_name in rows:
                if (
                    metric_name in DEFERRED_TO_STAGE_3E
                    or metric_name in DEFERRED_TO_EXPANDED_METRICS
                ):
                    continue
                cur2.execute(
                    """
                    select cc.name, cc.id, mdi.role, cc.statement
                    from analytics.metric_definition_input mdi
                    join analytics.canonical_concept cc on cc.id = mdi.canonical_concept_id
                    where mdi.metric_definition_id = %s
                    """,
                    (metric_id,),
                )
                # (concept_name, concept_id, role, is_instant)
                inputs = [
                    (name, cid, role, statement == "balance_sheet")
                    for name, cid, role, statement in cur2.fetchall()
                ]
                targets.append({"id": metric_id, "name": metric_name, "inputs": inputs})
    return targets


def _load_canonical_facts(conn: psycopg.Connection, company_id: int) -> dict:
    """by_period_id: concept_id -> period_id -> (value, fact_ids) -- for duration lookups.
    by_end_date: concept_id -> end_date -> (value, fact_ids) -- for instant lookups, keyed
    by date so they can be matched against a duration period's end_date, not its period_id.
    periods: period_id -> (start, end, fiscal_period)."""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select cf.canonical_concept_id, cf.period_id, cf.value, cf.source_fact_ids,
                   p.start_date, p.end_date, p.fiscal_period, p.period_type
            from {shown_source.fact_relation()} cf
            join core.period p on p.id = cf.period_id
            where cf.company_id = %s{shown_source.value_filter()}
            """,
            (company_id,),
        )
        by_period_id: dict[int, dict[int, tuple]] = {}
        by_end_date: dict[int, dict] = {}
        periods: dict[int, tuple] = {}
        for (
            concept_id,
            period_id,
            value,
            fact_ids,
            start,
            end,
            fiscal_period,
            period_type,
        ) in cur.fetchall():
            by_period_id.setdefault(concept_id, {})[period_id] = (value, fact_ids)
            if period_type == "instant":
                by_end_date.setdefault(concept_id, {})[end] = (value, fact_ids)
            periods[period_id] = (start, end, fiscal_period)
    return {
        "by_period_id": by_period_id,
        "by_end_date": by_end_date,
        "periods": periods,
    }


def _load_facts(conn: psycopg.Connection, company_id: int) -> dict:
    """Flag off (default): every canonical_fact row, as before. Flag serve.shown_cell_path@1 on: SHOWN and PROVEN
    cells only (analytics.shown_cell, one batched read per company); an unproven input is simply absent."""
    if rule_enabled(SHOWN_CELL_PATH_RULE):
        return shown_inputs.load_shown_cells(conn, company_id)
    return _load_canonical_facts(conn, company_id)


def _sector_group(conn: psycopg.Connection, company_id: int) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select cik, sic_code from core.company where id = %s", (company_id,)
        )
        row = cur.fetchone()
    cik, sic = row if row else ("", None)
    return sic_group(cik, int(sic) if sic and sic.strip().isdigit() else None)


def _shown_zero_block(
    facts: dict, missing: dict[int, str], group: str, period_id: int, end
) -> str | None:
    """Why a zero_when_absent input missing from the shown cells may NOT be read as zero, or None when it may."""
    for concept_id, name in sorted(missing.items(), key=lambda kv: kv[1]):
        if not data_point_applies(name, group):
            return f"not_applicable:{name}:{group}"
        evidenced = any(
            cid == concept_id
            and cell.status == "NOT_PRESENTED"
            and (pid == period_id or facts["periods"][pid][1] == end)
            for (cid, pid), cell in facts.get("cells", {}).items()
        )
        if not evidenced:
            return f"input_not_served:{name}"
    return None


def _record_w10_dry_run(
    company_id: int,
    metric_name: str,
    metric_rows: list[dict],
    period_ids: list[int],
    kept_period_ids: set[int],
) -> None:
    """RF-10 shadow mode: what the newest row of this metric would become."""
    if not metric_rows:
        return
    kept = [r for r, pid in zip(metric_rows, period_ids) if pid in kept_period_ids]
    now = max(metric_rows, key=lambda r: r["period_end"])
    after = max(kept, key=lambda r: r["period_end"]) if kept else None
    outcome = "kept" if after is now else "changed"
    DECISIONS.add(
        GuardDecision(
            rule_id=rule_flags.RF10_BS_DATE_ANCHOR,
            mode=rule_flags.DRY_RUN,
            company_id=company_id,
            data_point=metric_name,
            period_grain=now["period_label"],
            period_start=now["period_start"],
            period_end=now["period_end"],
            outcome=outcome,
            reason_code=now["is_null_reason"],
            old_value=now["value"],
            new_value=after["value"] if after else None,
            detail=f"newest row {now['period_end']} -> {after['period_end'] if after else None}",
        )
    )


def _source_holds(conn: psycopg.Connection, company_id: int) -> derived_vintage.Source:
    with conn.cursor() as cur:
        cur.execute("select cik from core.company where id = %s", (company_id,))
        row = cur.fetchone()
    return derived_vintage.load(row[0]) if row else derived_vintage.Source()


def _cash_facts(conn: psycopg.Connection, company_id: int) -> list[tuple]:
    """Every net-change and FX fact in the company's reporting currency: (tag, start, end, value, filing,
    is_authoritative, on_face, is_annual_filing, filing_date). The non-authoritative ones are never a value
    (derived_vintage): they show what was printed. on_face: the filing's cash-flow statement presents the element (FSN),
    None when that statement is not loaded. Only filings inside the authority window of the period (doc 02) count.
    A column that prints the period only in another currency than the served one keeps its line with no value (it is
    still the latest print): a convenience translation beside it is read, a CNY figure is never served as USD."""
    currency = usd_guard.non_usd_companies(conn, [company_id]).get(company_id, "USD")
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.tag, p.start_date, p.end_date, f.value, f.filing_id, f.is_authoritative,
                   fl.accession_number, fl.form = any(%s), fl.filing_date, fl.form, fl.period_of_report,
                   upper(u.unit_name) = any(%s)
            from core.fact f
            join core.concept c on c.id = f.concept_id
            join core.period p on p.id = f.period_id
            join core.unit u on u.id = f.unit_id
            join core.filing fl on fl.id = f.filing_id
            where f.company_id = %s and c.taxonomy = 'us-gaap' and (c.tag = any(%s) or c.tag like %s)
              and p.start_date is not null and f.value is not null
            """,
            (
                list(ANNUAL_FORMS_ALL),
                list(usd_guard.USD_UNITS) if currency == "USD" else [currency],
                company_id,
                list(
                    derived_vintage.NET_CHANGE_TAGS
                    + derived_vintage.SECTION_TAGS
                    + derived_vintage.BALANCE_TAGS
                    + derived_vintage.DISCONTINUED_TAGS
                    + derived_vintage.CONTINUING_CHANGE_TAGS
                ),
                f"{derived_vintage.FX_PREFIX}%",
            ),
        )
        found = [
            row
            for row in cur.fetchall()
            # a balance is only the column's own evidence: an older column's opening balance falls outside the window
            if row[0] in derived_vintage.BALANCE_TAGS
            or face_column_eligible(row[9], row[10], row[2], "duration")
        ]
        if not found:
            return []
        # one read for all the filings: the elements each cash-flow statement presents (no row: not loaded)
        cur.execute(
            """
            select x.accession, array_agg(distinct t.tag) filter (where not l.inpth),
                   array_agg(distinct t.tag) filter (where not l.inpth and t.tag = any(%s)
                       and exists (select 1 from fsn.line b join fsn.tag bt on bt.id = b.tag_id
                                   where b.filing_id = l.filing_id and b.stmt = 'CF' and b.report = l.report
                                     and not b.inpth and b.line > l.line and bt.tag like %s)
                       and not exists (select 1 from fsn.line a join fsn.tag at on at.id = a.tag_id
                                       where a.filing_id = l.filing_id and a.stmt = 'CF' and a.report = l.report
                                         and not a.inpth and a.line < l.line and at.tag like %s))
            from fsn.filing x
            join fsn.line l on l.filing_id = x.id and l.stmt = 'CF'
            join fsn.tag t on t.id = l.tag_id
            where x.accession = any(%s)
            group by x.accession
            """,
            (
                list(derived_vintage.NET_CHANGE_TAGS),
                f"{derived_vintage.FX_PREFIX}%",
                f"{derived_vintage.FX_PREFIX}%",
                sorted({row[6] for row in found}),
            ),
        )
        face, below = {}, {}
        for acc, tags, above_fx in cur.fetchall():
            face[acc], below[acc] = set(tags or ()), set(above_fx or ())
        # an FX line with no authoritative core.fact copy: the value the statement itself prints (FSN)
        unmarked = sorted(
            {
                row[6]
                for row in found
                if row[0].startswith(derived_vintage.FX_PREFIX) and not row[5]
            }
        )
        printed_fx = []
        if unmarked and currency == "USD":
            cur.execute(
                """
                select x.accession, v.ddate, v.value, l.report, l.line
                from fsn.filing x
                join fsn.value v on v.filing_id = x.id and v.qtrs = 4 and v.dim_id = 0 and v.iprx = 0
                    and v.coreg = '' and v.uom = 'USD'
                join fsn.tag t on t.id = v.tag_id
                join fsn.line l on l.filing_id = x.id and l.tag_id = v.tag_id and l.stmt = 'CF' and not l.inpth
                where x.accession = any(%s) and t.tag like %s
                order by x.accession, v.ddate, l.report, l.line
                """,
                (unmarked, f"{derived_vintage.FX_PREFIX}%"),
            )
            printed_fx = cur.fetchall()
        # the captions of the lines a bridge badge names
        lines = derived_vintage.HELD_FOR_SALE_PARTS + derived_vintage.DISCONTINUED_TAGS
        captioned = sorted({row[6] for row in found if row[0] in lines})
        printed_captions = []
        if captioned:
            cur.execute(
                """
                select x.accession, t.tag, l.plabel, l.report, l.line
                from fsn.filing x
                join fsn.line l on l.filing_id = x.id and l.stmt = 'CF' and not l.inpth
                join fsn.tag t on t.id = l.tag_id
                where x.accession = any(%s) and t.tag = any(%s)
                order by x.accession, l.report, l.line
                """,
                (captioned, list(lines)),
            )
            printed_captions = cur.fetchall()
        # the statement's own cash lines, whatever element they carry
        cur.execute(
            """
            select x.accession, t.tag, v.ddate, v.value, v.dim_id
            from fsn.filing x
            join fsn.line l on l.filing_id = x.id and l.stmt = 'CF' and not l.inpth
            join fsn.tag t on t.id = l.tag_id and t.iord = 'I'
            join fsn.value v on v.filing_id = x.id and v.tag_id = l.tag_id and v.qtrs = 0
                and (v.dim_id = 0 or t.tag = any(%s)) and v.iprx = 0 and v.coreg = '' and v.uom = %s
            where x.accession = any(%s) and v.value is not null
            group by 1, 2, 3, 4, 5
            """,
            (
                list(derived_vintage.CASH_BALANCE_TAGS),
                currency,
                sorted({row[6] for row in found}),
            ),
        )
        by_accession: dict[str, dict[str, dict[date, set[Decimal]]]] = {}
        under_dimension: dict[str, dict[str, dict[date, set[Decimal]]]] = {}
        for acc, tag, day, value, dim in cur.fetchall():
            (under_dimension if dim else by_accession).setdefault(acc, {}).setdefault(
                tag, {}
            ).setdefault(day, set()).add(value)
        # a loaded statement with no such figure outside a dimension: read its cash and net change under one
        dimmed = sorted(
            {row[6] for row in found if row[6] in face and row[6] not in by_accession}
        )
        dimensioned: list[tuple] = []
        if dimmed:
            cur.execute(
                """
                select x.accession, v.dim_id, t.tag, v.ddate, v.qtrs, v.value
                from fsn.filing x
                join fsn.line l on l.filing_id = x.id and l.stmt = 'CF' and not l.inpth
                join fsn.tag t on t.id = l.tag_id and (t.iord = 'I' or t.tag = any(%s) or t.tag like %s)
                join fsn.value v on v.filing_id = x.id and v.tag_id = l.tag_id and (v.dim_id <> 0 or t.tag = %s)
                    and v.iprx = 0 and v.coreg in ('', 'ParentCompany') and v.uom = %s
                where x.accession = any(%s) and v.value is not null
                group by 1, 2, 3, 4, 5, 6
                """,
                (
                    list(
                        derived_vintage.NET_CHANGE_TAGS
                        + derived_vintage.CONTINUING_CHANGE_TAGS
                        + (derived_vintage.UNNAMED_TOTAL_TAG,)
                    ),
                    f"{derived_vintage.FX_PREFIX}%",
                    derived_vintage.UNNAMED_TOTAL_TAG,
                    currency,
                    dimmed,
                ),
            )
            dimensioned = cur.fetchall()
    rows = [
        (*row[:6], row[0] in face[row[6]] if row[6] in face else None, *row[7:])
        for row in found
    ]
    served = {(r[1], r[2], r[4]) for r in rows if r[11]}
    kept = [
        r[:9] if r[11] else (*r[:3], None, r[4], False, *r[6:9])
        for r in rows
        if r[11] or (r[1], r[2], r[4]) not in served
    ]
    lines_of = {row[4]: by_accession[row[6]] for row in found if row[6] in by_accession}
    filing_of = {row[6]: row[4] for row in found}
    kept += derived_vintage.dimensioned_face(
        kept, [(filing_of[row[0]], *row[1:]) for row in dimensioned]
    )
    dims_of = {
        row[4]: under_dimension[row[6]] for row in found if row[6] in under_dimension
    }
    out = derived_vintage.CashFacts(
        kept + derived_vintage.statement_cash(kept, lines_of, dims_of)
    )
    out.accessions = {row[4]: row[6] for row in found}
    out.captions = {}
    for acc, tag, caption, report, line in printed_captions:
        out.captions.setdefault((filing_of[acc], tag), []).append(
            (caption, f"R{report}.htm:{line}@{acc}")
        )
    out.face_fx = {}
    for acc, day, value, report, line in printed_fx:
        out.face_fx.setdefault((filing_of[acc], day), {}).setdefault(
            value, f"R{report}.htm:{line}@{acc}"
        )
    out.fx_below = frozenset(
        (row[4], row[0]) for row in found if row[0] in below.get(row[6], ())
    )
    return out


def _year_values(facts: dict, inputs: list, end) -> dict[str, Decimal]:
    """data point -> the served FY figure of the year ending `end`."""
    out = {}
    for name, concept_id, _role, _is_instant in inputs:
        for period_id, (value, _ids) in (
            facts["by_period_id"].get(concept_id, {}).items()
        ):
            start, stop, label = facts["periods"][period_id]
            if label == "FY" and stop == end:
                out[derived_vintage.base_name(name)] = value
    return out


def calculate_for_company(
    conn: psycopg.Connection, company_id: int, targets: list[dict]
) -> dict:
    shown_path = rule_enabled(SHOWN_CELL_PATH_RULE)
    facts = _load_facts(conn, company_id)
    by_period_id, by_end_date, periods = (
        facts["by_period_id"],
        facts["by_end_date"],
        facts["periods"],
    )

    group: str | None = None

    stats = {"computed": 0, "null": 0}
    rows: list[dict] = []
    source_holds: derived_vintage.Source | None = None
    cash_facts: list | None = None
    inventory_rule_on = rule_enabled(quick_ratio_evidence.RULE_ID)
    inventory_ctx: quick_ratio_evidence.Context | None = None

    for target in targets:
        metric_id, metric_name, inputs = target["id"], target["name"], target["inputs"]
        shape = FORMULA_SHAPES[metric_name]
        fy_only = metric_name in FY_ONLY_METRICS
        denominator_concept_names = frozenset(
            name for name, _cid, role, _is_instant in inputs if role == "denominator"
        )

        duration_inputs = [i for i in inputs if not i[3]]
        instant_inputs = [i for i in inputs if i[3]]

        # Anchor on duration periods when any exist (the "reporting period" a
        # mixed metric conceptually belongs to); pure-instant metrics
        # (current_ratio, debt_to_equity) anchor on their own instant periods
        # instead, matched by period_id as before -- both concepts in those
        # metrics are always dated as of the same balance-sheet date.
        anchor_inputs = duration_inputs or instant_inputs
        # RF-10 (W10, default OFF): anchor per-share balance-sheet metrics on
        # the balance-sheet date, not on the later cover-page share-count date.
        # Dry-run mode keeps the legacy anchors and only records the effect.
        w10_mode = (
            rule_flags.rule_mode(rule_flags.RF10_BS_DATE_ANCHOR)
            if metric_name in bs_anchor.BS_ANCHORED_METRICS
            else rule_flags.OFF
        )
        w10_anchor_inputs = bs_anchor.anchor_inputs(
            metric_name, duration_inputs, instant_inputs
        )
        if w10_mode == rule_flags.ON:
            anchor_inputs = w10_anchor_inputs
        anchor_concept_ids = {cid for _name, cid, _role, _is_instant in anchor_inputs}
        anchor_period_ids: set[int] = set()
        for concept_id in anchor_concept_ids:
            anchor_period_ids.update(by_period_id.get(concept_id, {}).keys())
        w10_kept_period_ids: set[int] = set()
        for _name, concept_id, _role, _is_instant in w10_anchor_inputs:
            w10_kept_period_ids.update(by_period_id.get(concept_id, {}).keys())
        metric_rows_start = len(rows)
        metric_period_ids: list[int] = []

        # A role can have MORE THAN ONE expected concept (roic's
        # invested_capital_add covers both total_debt and
        # stockholders_equity). Found live 2026-08-16: checking only
        # "did this role get at least one value" silently drops a missing
        # summand instead of nulling the whole metric -- for AAPL FY2024,
        # total_debt was genuinely unresolved (a real Stage 2e conflict) but
        # stockholders_equity wasn't, so ROIC silently computed using equity
        # alone as "invested capital," reporting 346% instead of null. A
        # role is only usable if EVERY concept mapped to it resolved.
        expected_concepts_by_role: dict[str, set[int]] = {}
        concept_id_to_name: dict[int, str] = {}
        for name, concept_id, role, _is_instant in inputs:
            expected_concepts_by_role.setdefault(role, set()).add(concept_id)
            concept_id_to_name[concept_id] = name
        zero_when_absent_ids = {
            cid
            for cid, name in concept_id_to_name.items()
            if name in ZERO_WHEN_ABSENT_CONCEPTS.get(metric_name, frozenset())
        }

        for period_id in anchor_period_ids:
            start, end, fiscal_period = periods[period_id]
            if fiscal_period is None:
                # Non-standard duration Stage 2b deliberately left unclassified
                # (e.g. a 6-month YTD span) -- doesn't fit the FY/Q1-4/TTM
                # period_label model this table requires, so it gets no
                # point-in-time metric row at all. Not a bug: doc 09's own
                # Normalizer design already chose not to force a label here.
                continue
            if fy_only and fiscal_period != "FY":
                continue

            values_by_role: dict[str, list[Decimal]] = {}
            found_concepts_by_role: dict[str, set[int]] = {}
            source_fact_ids: list[int] = []

            for _concept_name, concept_id, role, is_instant in duration_inputs:
                hit = by_period_id.get(concept_id, {}).get(period_id)
                if hit is not None:
                    value, fact_ids = hit
                    values_by_role.setdefault(role, []).append(value)
                    found_concepts_by_role.setdefault(role, set()).add(concept_id)
                    source_fact_ids.extend(fact_ids or [])

            for _concept_name, concept_id, role, is_instant in instant_inputs:
                # Matched by END DATE against the anchor period's end, not
                # period_id -- see module docstring.
                hit = by_end_date.get(concept_id, {}).get(end)
                if hit is not None:
                    value, fact_ids = hit
                    values_by_role.setdefault(role, []).append(value)
                    found_concepts_by_role.setdefault(role, set()).add(concept_id)
                    source_fact_ids.extend(fact_ids or [])

            # Drop any role where not every expected concept resolved --
            # a partial summand list must null the whole metric, never
            # silently compute from whichever subset happened to resolve.
            # Exception, scoped per metric via ZERO_WHEN_ABSENT_CONCEPTS
            # above: a missing concept that's verified-safe to treat as a
            # genuine zero (not a data gap) doesn't block the role -- it
            # simply contributes nothing to the sum, same as if it had
            # resolved to Decimal(0). Still requires every OTHER (non-
            # zero-safe) expected concept in that role to resolve.
            incomplete_role = None
            evidence_reason = None
            for role, expected in expected_concepts_by_role.items():
                missing = expected - found_concepts_by_role.get(role, set())
                if missing and not missing <= zero_when_absent_ids:
                    incomplete_role = role
                    values_by_role.pop(role, None)
                    if shown_path:
                        # reasoned null: name the inputs that are not shown-and-proven, never a fallback
                        evidence_reason = "input_not_served:" + ",".join(
                            sorted(concept_id_to_name[c] for c in missing)
                        )
                    break
                if missing and shown_path:
                    # an unproven input is not a zero: only a line the filing does not present, in a sector
                    # whose template has the line, counts as zero
                    group = group or _sector_group(conn, company_id)
                    evidence_reason = _shown_zero_block(
                        facts,
                        {c: concept_id_to_name[c] for c in missing},
                        group,
                        period_id,
                        end,
                    )
                    if evidence_reason is not None:
                        incomplete_role = role
                        values_by_role.pop(role, None)
                        break
                if missing and inventory_rule_on:
                    # a missing inventory is a zero only where the filing says the line is not presented
                    if inventory_ctx is None:
                        inventory_ctx = quick_ratio_evidence.load_context(
                            conn, company_id
                        )
                    evidence_reason = quick_ratio_evidence.inventory_missing_reason(
                        inventory_ctx,
                        end,
                        sum(values_by_role["add"], Decimal(0))
                        if values_by_role.get("add")
                        else None,
                    )
                    if evidence_reason is not None:
                        incomplete_role = role
                        values_by_role.pop(role, None)
                        break
                if missing:
                    values_by_role.setdefault(role, [])

            if incomplete_role is not None:
                value, null_reason = (
                    None,
                    evidence_reason or f"incomplete:{incomplete_role}",
                )
            else:
                value, null_reason = _compute(
                    shape, values_by_role, denominator_concept_names
                )
            if inventory_rule_on and zero_when_absent_ids and value is not None:
                # founder ruling: a current materials-and-supplies face line hides the figure with a reason
                if inventory_ctx is None:
                    inventory_ctx = quick_ratio_evidence.load_context(conn, company_id)
                materials_reason = quick_ratio_evidence.materials_supplies_reason(
                    inventory_ctx,
                    end,
                    sum(values_by_role["add"], Decimal(0))
                    if values_by_role.get("add")
                    else None,
                )
                if materials_reason is not None:
                    value, null_reason = None, materials_reason
            badge = None
            if metric_name in derived_vintage.METRIC_INPUTS:
                if source_holds is None:
                    source_holds = _source_holds(conn, company_id)
                if metric_name == "net_change_in_cash" and value is not None:
                    if cash_facts is None:
                        cash_facts = _cash_facts(conn, company_id)
                    margins: list[Decimal] = []
                    value, badge = derived_vintage.net_change(
                        end,
                        start,
                        value,
                        source_holds,
                        cash_facts,
                        fiscal_period,
                        margins,
                    )
                    if margins:  # metric_value has no provenance column: the run log keeps the tie margin
                        logger.info(
                            "calculate.net_change_tie_margin",
                            company_id=company_id,
                            period_end=str(end),
                            fiscal_period=fiscal_period,
                            value=str(value),
                            margin=str(margins[0]),
                        )
                    if value is None:
                        null_reason, badge = (
                            f"{derived_vintage.NOT_VERIFIED}: {badge}",
                            None,
                        )
                    elif badge and badge.startswith(
                        (derived_vintage.CITED_BADGE, derived_vintage.FSN_FX_BADGE)
                    ):
                        source_fact_ids = []  # the badge cites the FSN face line; no core.fact row is behind the figure
                value, null_reason = derived_vintage.apply(
                    metric_name,
                    end,
                    value,
                    null_reason,
                    source_holds,
                    fiscal_period,
                    _year_values(facts, inputs, end),
                )
                if value is None:
                    badge = None
            rows.append(
                {
                    "company_id": company_id,
                    "metric_definition_id": metric_id,
                    "period_start": start,
                    "period_end": end,
                    "period_label": fiscal_period,
                    "value": value,
                    "is_null_reason": null_reason,
                    "source_fact_ids": source_fact_ids or None,
                    "badge": badge,
                }
            )
            metric_period_ids.append(period_id)
            stats["computed" if value is not None else "null"] += 1

        if w10_mode == rule_flags.DRY_RUN:
            _record_w10_dry_run(
                company_id,
                metric_name,
                rows[metric_rows_start:],
                metric_period_ids,
                w10_kept_period_ids,
            )

    target_ids = [t["id"] for t in targets]
    kept = metrics_to_keep(conn, company_id, target_ids, rows, "period_label != 'TTM'")
    target_ids = [i for i in target_ids if i not in kept]
    rows = [r for r in rows if r["metric_definition_id"] not in kept]
    with conn.cursor() as cur:
        # Scoped to only the metric_definition_ids this stage owns AND
        # excluding period_label='TTM' -- an unscoped delete here (found
        # live 2026-08-16) wiped out Stage 3e's growth/TTM rows for the
        # company too, since metric_value is a shared table across stages.
        # Scoping by metric_definition_id alone still wasn't enough: roic
        # and roe share the same metric_definition_id between this stage's
        # FY rows and Stage 3e's TTM rows (compute_ttm_returns in ttm.py),
        # distinguished only by period_label. This stage never writes
        # period_label='TTM' (fiscal_period is always FY/Q1-4), so
        # excluding it here mirrors ttm.py's own TTM-scoped delete and
        # keeps the two stages' writes fully partitioned. See mapper-day-06
        # learnings.
        cur.execute(
            "delete from analytics.metric_value where company_id = %s and metric_definition_id = any(%s) and period_label != 'TTM'",
            (company_id, target_ids),
        )
        if rows:
            cur.executemany(
                """
                insert into analytics.metric_value
                    (company_id, metric_definition_id, period_start, period_end, period_label,
                     value, is_null_reason, source_fact_ids, badge)
                values
                    (%(company_id)s, %(metric_definition_id)s, %(period_start)s, %(period_end)s, %(period_label)s,
                     %(value)s, %(is_null_reason)s, %(source_fact_ids)s, %(badge)s)
                """,
                rows,
            )
        usd_guard.enforce(conn, company_id)
        conn.commit()
    logger.info("calculate.company_done", company_id=company_id, **stats)
    return stats


def calculate(conn: psycopg.Connection, ciks: set[str]) -> dict:
    targets = _load_target_metrics(conn)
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
            stats = calculate_for_company(conn, company_id, targets)
        except Exception as exc:
            totals["errored"] += 1
            log_error(conn, "analytics.mapper_error", cik, "calculate", exc)
            conn = safe_rollback(conn, stage="calculate", cik=cik)
            continue
        totals["ok"] += 1
        totals["computed"] += stats["computed"]
        totals["null"] += stats["null"]

    logger.info("calculate.done", **totals)
    return totals
