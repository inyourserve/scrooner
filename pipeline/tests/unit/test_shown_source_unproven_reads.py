"""Readers that bypassed the proven source, or read a missing input as zero (audit 2026-12-25 row 11): market-cap shares,
EV without debt or cash, the quick ratio without inventory, and the side writers. Postgres 16, rolled back."""

from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest

from scrooner_pipeline.common import rule_flags, usd_guard
from scrooner_pipeline.mapper import (
    calculate,
    dividend_streak,
    expanded_metrics,
    price_metrics,
    shown_source,
)
from tests.unit.display_schema import replace_shown_cell_view

D = Decimal
BS_END = date.today() - timedelta(30)


@pytest.fixture(autouse=True)
def _flag_off(monkeypatch):
    monkeypatch.delenv(rule_flags.ENV_ENABLED, raising=False)
    monkeypatch.delenv(rule_flags.ENV_DRYRUN, raising=False)


@pytest.fixture(autouse=True)
def _no_currency_guard(monkeypatch):
    """The source_fact_ids here name no core.fact row; the currency holds are tested in test_usd_guard.py."""
    monkeypatch.setattr(usd_guard, "enforce", lambda conn, company_id: 0)


def _on(monkeypatch):
    monkeypatch.setenv(rule_flags.ENV_ENABLED, shown_source.SHOWN_CELL_PATH_RULE)


class NoCommit:
    def __init__(self, c):
        self.c = c

    def cursor(self):
        return self.c.cursor()

    def commit(self):
        pass


class Company:
    def __init__(self, c, sic=None):
        self.c = c
        replace_shown_cell_view(c)
        c.execute(
            "create table if not exists analytics.shown_cell (company_id bigint, data_point text, period_end date, "
            "grain text, cell_state text, canonical_concept_id bigint, concept_name text, period_id bigint, "
            "start_date date, fiscal_period text, period_type text, value numeric, source_fact_ids bigint[], "
            "badge text, proof_id bigint)"
        )
        self.id = c.execute(
            "insert into core.company (cik, company_name, sic_code) values ('0000000911', 'UNPROVEN TEST', %s) "
            "returning id",
            (sic,),
        ).fetchone()[0]
        self.periods: dict[tuple, int] = {}
        self.metrics: dict[str, int] = {}

    def concept(self, name):
        return self.c.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) values "
            "(%s, 'income_statement', 'first_match') on conflict (name) do update set name = excluded.name "
            "returning id",
            (name,),
        ).fetchone()[0]

    def period(self, fp="FY", end=BS_END, start=None, kind="instant", fy=2025):
        start = start or end
        key = (fp, start, end, kind)
        if key not in self.periods:
            self.periods[key] = self.c.execute(
                "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
                "values (%s, %s, %s, %s, %s, %s) returning id",
                (self.id, start, end, kind, fy, fp),
            ).fetchone()[0]
        return self.periods[key]

    def fact(self, name, period_id, value):
        self.c.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
            "values (%s, %s, %s, %s, '{11}')",
            (self.id, self.concept(name), period_id, D(value)),
        )

    def shown(self, name, period_id, value, state="value"):
        self.c.execute(
            "insert into analytics.shown_cell (company_id, data_point, period_end, grain, cell_state, "
            "canonical_concept_id, concept_name, period_id, start_date, fiscal_period, period_type, value, "
            "source_fact_ids, proof_id) select %s, %s, end_date, 'I', %s, %s, %s, id, start_date, fiscal_period, "
            "period_type, %s, '{11}', 1 from core.period where id = %s",
            (
                self.id,
                name,
                state,
                self.concept(name),
                name,
                None if value is None else D(value),
                period_id,
            ),
        )

    def metric(self, name):
        if name not in self.metrics:
            self.metrics[name] = self.c.execute(
                "insert into analytics.metric_definition (metric_name, formula_version, formula_description) "
                "values (%s, 98, 'test') returning id",
                (name,),
            ).fetchone()[0]
        return self.metrics[name]

    def values(self, metric_ids):
        by_id = {v: k for k, v in metric_ids.items()}
        return {
            by_id[mid]: (value, reason)
            for mid, value, reason in self.c.execute(
                "select metric_definition_id, value, is_null_reason from analytics.metric_value "
                "where company_id = %s",
                (self.id,),
            ).fetchall()
            if mid in by_id
        }


@pytest.fixture
def make(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        try:
            yield lambda sic=None: Company(c, sic)
        finally:
            c.rollback()


def _market_cap(co):
    ids = {m: co.metric(m) for m in price_metrics_names()}
    concept_ids = {
        n: co.concept(n)
        for n in price_metrics.TTM_CONCEPTS
        | price_metrics.INSTANT_CONCEPTS
        | {"weighted_diluted_shares"}
    }
    price_metrics.calculate_price_metrics_for_company(
        NoCommit(co.c), co.id, ids, concept_ids
    )
    return co.values(ids)["market_cap"]


def price_metrics_names():
    return (
        "market_cap",
        "trailing_pe",
        "price_to_sales",
        "price_to_book",
        "dividend_yield",
        "fcf_yield",
    )


def _price_bar(co):
    co.c.execute(
        "insert into core.market_price_alpaca (company_id, symbol, price_date, price, bar_timestamp) "
        "values (%s, 'TST', %s, 10, now())",
        (co.id, date.today()),
    )


@pytest.mark.integration
def test_market_cap_shares_come_only_from_proven_cells(make, monkeypatch):
    co = make()
    _price_bar(co)
    co.c.execute(
        "insert into core.shares_outstanding_fallback (company_id, shares, accession_number, filing_date) "
        "values (%s, 500, 'a', %s)",
        (co.id, BS_END),
    )
    _on(monkeypatch)
    value, reason = _market_cap(co)
    assert value is None and reason  # an unproven cover-page count prices nothing

    co.shown("weighted_diluted_shares", co.period(), 300)
    assert _market_cap(co) == (D(3000), None)


EXPANDED = sorted(expanded_metrics.OUTPUT_METRIC_NAMES) + [
    "market_cap",
    "trailing_pe",
    "eps_growth_yoy",
    "dividend_yield",
]


@pytest.mark.integration
def test_ev_without_cash_is_not_computed(make):
    co = make()
    ids = {m: co.metric(m) for m in EXPANDED}
    co.c.execute(
        "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, "
        "period_label, value) values (%s, %s, %s, %s, 'TTM', 1000)",
        (co.id, ids["market_cap"], date.today(), date.today()),
    )
    for n, (m, start, end) in enumerate(
        (("Q1", 1, 3), ("Q2", 4, 6), ("Q3", 7, 9), ("Q4", 10, 12))
    ):
        p = co.period(
            m, date(2025, end, 28), date(2025, start, 1), "duration"
        )
        co.fact("revenue", p, 100 + n)
    co.fact("total_debt_resolved", co.period(), 200)
    concept_ids = {
        n: co.concept(n)
        for n in (
            "total_debt_resolved",
            "cash_and_equivalents",
            "revenue",
            "share_buybacks",
            "shares_outstanding",
            "dividends_paid",
        )
    }
    expanded_metrics.calculate_expanded_metrics_for_company(
        NoCommit(co.c), co.id, ids, concept_ids
    )
    out = co.values(ids)
    assert out["ev_sales"] == (None, "missing:total_debt_or_cash")
    assert out["ev_ebitda"] == (None, "missing:total_debt_or_cash")


def _quick_ratio(co):
    mid = co.metric("quick_ratio")
    target = {
        "id": mid,
        "name": "quick_ratio",
        "inputs": [
            ("current_assets", co.concept("current_assets"), "add", True),
            ("inventory", co.concept("inventory"), "subtract", True),
            (
                "current_liabilities",
                co.concept("current_liabilities"),
                "denominator",
                True,
            ),
        ],
    }
    calculate.calculate_for_company(NoCommit(co.c), co.id, [target])
    return co.values({"quick_ratio": mid})["quick_ratio"]


def _balance_sheet(co):
    p = co.period()
    co.shown("current_assets", p, 4_000_000)
    co.shown("current_liabilities", p, 2_000_000)
    return p


@pytest.mark.integration
def test_quick_ratio_unproven_inventory_is_not_zero(make, monkeypatch):
    _on(monkeypatch)
    co = make("3571")
    p = _balance_sheet(co)
    assert _quick_ratio(co) == (None, "input_not_served:inventory")
    co.shown("inventory", p, None, state="not_presented")
    assert _quick_ratio(co) == (D(2), None)


@pytest.mark.integration
def test_quick_ratio_follows_the_sector_template_for_a_bank(make, monkeypatch):
    _on(monkeypatch)
    co = make("6022")
    p = _balance_sheet(co)
    co.shown("inventory", p, None, state="not_presented")
    assert _quick_ratio(co) == (None, "not_applicable:inventory:bank")


def _streak(co):
    mid = co.metric("dividend_growth_streak_years")
    dividend_streak.calculate_streak_for_company(
        NoCommit(co.c), co.id, mid, co.concept("dividends_per_share")
    )
    return co.values({"s": mid})["s"]


@pytest.mark.integration
def test_side_writer_reads_the_proven_source(make, monkeypatch):
    co = make()
    periods = {
        fy: co.period("FY", date(fy, 12, 31), date(fy, 1, 1), "duration", fy)
        for fy in (2022, 2023, 2024)
    }
    for n, p in enumerate(periods.values()):
        co.fact("dividends_per_share_resolved", p, n + 1)
    assert _streak(co) == (D(2), None)  # flag off: resolved cells, asked by base name

    _on(monkeypatch)
    value, reason = _streak(co)
    assert value is None and reason == "no_dividend_history"

    # a proven history with a hole: the streak cannot be counted through it
    co.shown("dividends_per_share", periods[2022], 1)
    co.shown("dividends_per_share", periods[2024], 3)
    assert _streak(co) == (None, "input_not_served:dividends_per_share(2023)")


@pytest.mark.unit
def test_no_calculator_selects_canonical_fact_itself():
    from pathlib import Path

    import scrooner_pipeline.mapper as mapper

    for name in (
        "calculate",
        "ttm",
        "price_metrics",
        "expanded_metrics",
        "reconciliation",
        "tax_reconciliation",
        "dividend_streak",
        "quality_score",
        "quality_flags",
        "ttm_guards",
    ):
        source = (Path(mapper.__file__).parent / f"{name}.py").read_text()
        assert "analytics.canonical_fact cf" not in source, name
