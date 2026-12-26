"""The company page serves proven cells only (audit 2026-12-25 row 9): the whole page query on Postgres, over the
display state and analytics.shown_cell (migrations 0130-0143, applied by the CI database build). A raw canonical_fact value never reaches the page.
Everything is rolled back."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from company_page import get_company_page_data
from scrooner_pipeline.mapper import cell_display_state as cds

FY = (date(2025, 1, 1), date(2025, 12, 31))


@pytest.fixture
def conn():
    url = os.getenv("SCROONER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SCROONER_TEST_DATABASE_URL is not configured")
    if "test" not in (url.rsplit("/", 1)[-1]):
        pytest.fail("SCROONER_TEST_DATABASE_URL database name must contain 'test'")
    with psycopg.connect(url) as connection:
        yield connection
        connection.rollback()


@pytest.mark.integration
def test_page_shows_proven_cells_and_no_raw_value(conn):
    c = conn
    cid = c.execute(
        "insert into core.company (cik, company_name) values ('0000000909', 'PAGE TEST') returning id"
    ).fetchone()[0]
    c.execute(
        "insert into core.listing (company_id, ticker, security_type) values (%s, 'ZZPG', 'Common Stock')",
        (cid,),
    )
    periods = {
        kind: c.execute(
            "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
            "values (%s, %s, %s, %s, 2025, 'FY') returning id",
            (cid, FY[0] if kind == "duration" else FY[1], FY[1], kind),
        ).fetchone()[0]
        for kind in ("duration", "instant")
    }
    concepts = {}
    for order, (statement, name) in enumerate(
        (
            ("income_statement", "revenue"),
            ("income_statement", "net_income"),
            ("income_statement", "sga_expense"),
            ("income_statement", "gross_profit"),
            ("balance_sheet", "stockholders_equity"),
        )
    ):
        concepts[name] = c.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) values "
            "(%s, %s, 'first_match') on conflict (name) do update set name = excluded.name returning id",
            (name, statement),
        ).fetchone()[0]
        c.execute(
            "insert into analytics.statement_line (statement, display_order, display_label, canonical_concept_id) "
            "values (%s, %s, %s, %s)",
            (statement, 900 + order, name, concepts[name]),
        )

    def fact(name, value, kind="duration"):
        return c.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, "
            "source_fact_ids) values (%s, %s, %s, %s, '{11}') returning id",
            (cid, concepts[name], periods[kind], value),
        ).fetchone()[0]

    def cell(name, value, verdict, display, grain="FY"):
        fact_id = fact(name, value)
        c.execute(
            "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, "
            "period_end, shown_value, position_value, position_is_expected_line, verdict, reason_code, "
            "detector_version) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'test')",
            (
                cid,
                name,
                grain,
                *FY,
                value,
                value if verdict == "PROVEN" else None,
                True if verdict == "PROVEN" else None,
                verdict,
                None if verdict == "PROVEN" else "r",
            ),
        )
        c.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, badge, "
            "value, canonical_fact_id) values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                cid,
                name,
                FY[1],
                grain,
                display,
                "as_printed" if display == "SHOWN_VALUE" else None,
                value if display == "SHOWN_VALUE" else None,
                fact_id if display == "SHOWN_VALUE" else None,
            ),
        )

    cell("revenue", Decimal(1000), "PROVEN", "SHOWN_VALUE")
    cell("net_income", Decimal(90), "DISAGREE", "SHOWN_VALUE")  # a stale export
    cell("sga_expense", Decimal(70), "PROVEN", "OPEN")
    fact("gross_profit", Decimal(400))  # raw value, never through the resolver
    fact("stockholders_equity", Decimal(5000), "instant")
    fact("public_float", Decimal(1)) if "public_float" in concepts else None
    # the display writer fills the serving table (0143) in the same transaction as the display state
    with c.cursor() as cur:
        cds.refresh_store_rows(cur, cid)

    page = get_company_page_data(c, "ZZPG")

    lines = {line["label"]: line for line in page["incomeStatement"]["lines"]}
    assert Decimal(lines["revenue"]["values"][0]) == 1000
    for name, display in (
        ("net_income", "UNVERIFIED"),
        ("sga_expense", "OPEN"),
        ("gross_profit", "UNVERIFIED"),
    ):
        assert lines[name]["values"] == [None], name
        assert lines[name]["cells"][0]["display"] == display, name
    assert page["bookValue"] is None
    assert page["quarterlyResults"]["unverified_reason"]


@pytest.mark.integration
def test_a_held_free_cash_flow_stays_in_the_statement_with_its_reason_code(conn):
    c = conn
    cid = c.execute(
        "insert into core.company (cik, company_name) values ('0000000910', 'HELD FCF TEST') returning id"
    ).fetchone()[0]
    c.execute(
        "insert into core.listing (company_id, ticker, security_type) values (%s, 'ZZHF', 'Common Stock')",
        (cid,),
    )
    c.execute(
        "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
        "values (%s, %s, %s, 'duration', 2025, 'FY')",
        (cid, *FY),
    )
    concept = c.execute(
        "insert into analytics.canonical_concept (name, statement, combination_mode) values "
        "('revenue', 'income_statement', 'first_match') on conflict (name) do update set name = excluded.name returning id"
    ).fetchone()[0]
    c.execute(
        "insert into analytics.statement_line (statement, display_order, display_label, canonical_concept_id) "
        "values ('income_statement', 950, 'revenue', %s)",
        (concept,),
    )
    c.execute(
        "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display) "
        "values (%s, 'revenue', %s, 'FY', 'OPEN')",
        (cid, FY[1]),
    )
    with c.cursor() as cur:
        cds.refresh_store_rows(cur, cid)
    found = c.execute(
        "select id from analytics.metric_definition where metric_name = 'fcf'"
    ).fetchone()
    metric = (
        found
        or c.execute(
            "insert into analytics.metric_definition (metric_name, formula_description, requires_price) "
            "values ('fcf', 'cfo - capex', false) returning id"
        ).fetchone()
    )[0]
    reason = "not yet verified: mixed_vintage_inputs"
    c.execute(
        "insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, "
        "period_label, value, is_null_reason) values (%s, %s, %s, %s, 'FY', null, %s)",
        (cid, metric, *FY, reason),
    )

    page = get_company_page_data(c, "ZZHF")

    line = {x["label"]: x for x in page["cashFlow"]["lines"]}["Free Cash Flow"]
    assert line["values"] == [None]
    assert (
        line["cells"][0]["display"] == "OPEN" and line["cells"][0]["reason"] == reason
    )
