"""mapper/shown_source.py name resolution (audit 2026-12-25 row 8): calculators ask for base concept names, rebuilt companies
store `*_resolved` ones, so P/E, P/S and P/B were null. Postgres 16; everything runs in one rolled-back transaction."""

from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.mapper import price_metrics, shown_source
from tests.unit.display_schema import replace_shown_cell_view

D = Decimal
PRICE_METRICS = (
    "market_cap",
    "trailing_pe",
    "price_to_sales",
    "price_to_book",
    "dividend_yield",
    "fcf_yield",
)
QUARTERS = [
    ("Q1", date(2025, 1, 1), date(2025, 3, 31)),
    ("Q2", date(2025, 4, 1), date(2025, 6, 30)),
    ("Q3", date(2025, 7, 1), date(2025, 9, 30)),
    ("Q4", date(2025, 10, 1), date(2025, 12, 31)),
]


@pytest.fixture(autouse=True)
def _flag_off(monkeypatch):
    monkeypatch.delenv(rule_flags.ENV_ENABLED, raising=False)
    monkeypatch.delenv(rule_flags.ENV_DRYRUN, raising=False)


class NoCommit:
    def __init__(self, c):
        self.c = c

    def cursor(self):
        return self.c.cursor()

    def commit(self):
        pass


class Company:
    def __init__(self, c):
        self.c = c
        self.id = c.execute(
            "insert into core.company (cik, company_name) values ('0000000908', 'RESOLVED TEST') returning id"
        ).fetchone()[0]
        self.concepts: dict[str, int] = {}
        self.periods: dict[tuple, int] = {}

    def concept(self, name):
        if name not in self.concepts:
            self.concepts[name] = self.c.execute(
                "insert into analytics.canonical_concept (name, statement, combination_mode) values "
                "(%s, 'income_statement', 'first_match') on conflict (name) do update set name = excluded.name "
                "returning id",
                (name,),
            ).fetchone()[0]
        return self.concepts[name]

    def period(self, fp, start, end, kind="duration"):
        key = (fp, start, end, kind)
        if key not in self.periods:
            self.periods[key] = self.c.execute(
                "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
                "values (%s, %s, %s, %s, 2025, %s) returning id",
                (self.id, start, end, kind, fp),
            ).fetchone()[0]
        return self.periods[key]

    def fact(self, name, period_id, value):
        self.c.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
            "values (%s, %s, %s, %s, '{11}')",
            (self.id, self.concept(name), period_id, D(value)),
        )

    def price_setup(self, price="50"):
        self.c.execute(
            "insert into core.market_price_alpaca (company_id, symbol, price_date, price, bar_timestamp) "
            "values (%s, 'TST', %s, %s, now())",
            (self.id, date.today(), D(price)),
        )
        ids = {}
        for m in PRICE_METRICS:
            ids[m] = self.c.execute(
                "insert into analytics.metric_definition (metric_name, formula_version, formula_description, "
                "requires_price) values (%s, 99, 'test', true) returning id",
                (m,),
            ).fetchone()[0]
        return ids


@pytest.fixture
def company(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        try:
            yield Company(c)
        finally:
            c.rollback()


def _run_price(co, metric_ids, names):
    concept_ids = {n: co.concept(n) for n in names}
    price_metrics.calculate_price_metrics_for_company(
        NoCommit(co.c), co.id, metric_ids, concept_ids
    )
    by_id = {v: k for k, v in metric_ids.items()}
    return {
        by_id[mid]: (value, reason)
        for mid, value, reason in co.c.execute(
            "select metric_definition_id, value, is_null_reason from analytics.metric_value where company_id = %s",
            (co.id,),
        ).fetchall()
    }


CALCULATOR_NAMES = sorted(
    price_metrics.TTM_CONCEPTS | price_metrics.INSTANT_CONCEPTS
)


@pytest.mark.integration
def test_price_metrics_compute_from_resolved_only_facts(company):
    today = date.today()
    for fp, start, end in QUARTERS:
        p = company.period(fp, start, end)
        company.fact("revenue_sanity_resolved", p, 250)
        company.fact("net_income_resolved", p, 25)
    fy = company.period("FY", date(2025, 1, 1), date(2025, 12, 31))
    company.fact("diluted_eps_resolved", fy, 5)
    bs = company.period("FY", today - timedelta(30), today - timedelta(30), "instant")
    company.fact("shares_outstanding_resolved", bs, 100)
    company.fact("stockholders_equity_resolved", bs, 1000)

    out = _run_price(company, company.price_setup("50"), CALCULATOR_NAMES)

    assert out["market_cap"] == (D(5000), None)
    assert out["trailing_pe"] == (D(50), None)  # market cap 5000 / TTM net income 100 (no quarterly EPS)
    assert out["price_to_sales"] == (D(5), None)
    assert out["price_to_book"] == (D(5), None)


def _read(co, name):
    with co.c.cursor() as cur:
        cur.execute(
            f"select cf.value from {shown_source.fact_relation()} cf where cf.company_id = %s "
            f"and cf.canonical_concept_id = %s{shown_source.value_filter()} order by cf.period_id",
            (co.id, co.concept(name)),
        )
        return [r[0] for r in cur.fetchall()]


@pytest.mark.integration
def test_resolved_is_preferred_and_base_fills_only_a_base_request(company):
    p1 = company.period("Q1", *QUARTERS[0][1:])
    p2 = company.period("Q2", *QUARTERS[1][1:])
    company.fact("revenue", p1, 111)
    company.fact("revenue_sanity_resolved", p1, 222)
    company.fact("revenue", p2, 333)
    company.fact("total_debt", p1, 7)

    assert _read(company, "revenue") == [D(222), D(333)]  # one row per period
    # a period the resolver withheld is never filled from the old base mapping
    assert _read(company, "revenue_sanity_resolved") == [D(222)]
    assert _read(company, "total_debt_resolved") == []


@pytest.mark.integration
def test_flag_on_resolves_names_over_shown_cells_only(company, monkeypatch):
    replace_shown_cell_view(company.c)
    company.c.execute(
        "create table if not exists analytics.shown_cell (company_id bigint, data_point text, period_end date, "
        "grain text, cell_state text, canonical_concept_id bigint, concept_name text, period_id bigint, "
        "start_date date, fiscal_period text, period_type text, value numeric, source_fact_ids bigint[], badge text, "
        "proof_id bigint)"
    )
    p1 = company.period("Q1", *QUARTERS[0][1:])
    company.fact("diluted_eps_resolved", p1, 9)  # in canonical_fact, not shown
    for name, state, value, end in (
        ("net_income_resolved", "value", D(25), QUARTERS[0][2]),
        ("inventory", "not_presented", None, QUARTERS[0][2]),
    ):
        company.c.execute(
            "insert into analytics.shown_cell (company_id, period_end, grain, cell_state, canonical_concept_id, "
            "period_id, value) values (%s, %s, 'Q', %s, %s, %s, %s)",
            (company.id, end, state, company.concept(name), p1, value),
        )
    monkeypatch.setenv(rule_flags.ENV_ENABLED, shown_source.SHOWN_CELL_PATH_RULE)

    assert _read(company, "net_income") == [D(25)]
    assert _read(company, "net_income_resolved") == [D(25)]
    assert _read(company, "diluted_eps") == []
    assert _read(company, "inventory") == []  # not_presented is never a value
