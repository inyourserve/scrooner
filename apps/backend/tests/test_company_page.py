import pytest

import cache
from company_page import _assemble_statement
from routers import company as company_router


@pytest.mark.unit
def test_assemble_statement_dedupes_periods_and_sorts_lines():
    rows = [
        {
            "statement": "income_statement",
            "display_order": 2,
            "display_label": "Revenue",
            "fiscal_year": 2025,
            "fiscal_period": "FY",
            "period_end": "2025-12-31",
            "value": "100",
        },
        {
            "statement": "income_statement",
            "display_order": 1,
            "display_label": "COGS",
            "fiscal_year": 2025,
            "fiscal_period": "FY",
            "period_end": "2025-12-31",
            "value": "40",
        },
        {
            "statement": "income_statement",
            "display_order": 2,
            "display_label": "Revenue",
            "fiscal_year": 2024,
            "fiscal_period": "FY",
            "period_end": "2024-12-31",
            "value": "90",
        },
        # A different statement entirely, and a quarterly row -- both must
        # be excluded from an "annual, income_statement" assembly.
        {
            "statement": "balance_sheet",
            "display_order": 1,
            "display_label": "Assets",
            "fiscal_year": 2025,
            "fiscal_period": "FY",
            "period_end": "2025-12-31",
            "value": "500",
        },
        {
            "statement": "income_statement",
            "display_order": 1,
            "display_label": "COGS",
            "fiscal_year": 2025,
            "fiscal_period": "Q4",
            "period_end": "2025-12-31",
            "value": "10",
        },
    ]

    result = _assemble_statement(rows, "income_statement", "annual")

    assert result["periods"] == [
        {"fiscal_year": 2024, "fiscal_period": "FY", "period_end": "2024-12-31"},
        {"fiscal_year": 2025, "fiscal_period": "FY", "period_end": "2025-12-31"},
    ]
    # Lines sorted by display_order; a period with no value for a line is None.
    assert result["lines"] == [
        {"label": "COGS", "values": [None, "40"]},
        {"label": "Revenue", "values": ["90", "100"]},
    ]


@pytest.mark.unit
def test_assemble_statement_quarterly_excludes_fy_rows():
    rows = [
        {
            "statement": "income_statement",
            "display_order": 1,
            "display_label": "Revenue",
            "fiscal_year": 2025,
            "fiscal_period": "FY",
            "period_end": "2025-12-31",
            "value": "400",
        },
        {
            "statement": "income_statement",
            "display_order": 1,
            "display_label": "Revenue",
            "fiscal_year": 2025,
            "fiscal_period": "Q4",
            "period_end": "2025-12-31",
            "value": "100",
        },
    ]

    result = _assemble_statement(rows, "income_statement", "quarterly")

    assert result["periods"] == [
        {"fiscal_year": 2025, "fiscal_period": "Q4", "period_end": "2025-12-31"}
    ]
    assert result["lines"] == [{"label": "Revenue", "values": ["100"]}]


@pytest.mark.unit
def test_get_company_uses_cache_on_hit_without_touching_the_db(monkeypatch):
    cached_page = {"company": {"ticker": "AAPL"}}
    monkeypatch.setattr(
        company_router, "get_cached_company_page", lambda ticker: cached_page
    )
    monkeypatch.setattr(
        company_router,
        "get_pooled_connection",
        lambda: (_ for _ in ()).throw(
            AssertionError("must not touch the DB on a cache hit")
        ),
    )

    assert company_router.get_company("aapl") == cached_page


@pytest.mark.unit
def test_get_company_404s_and_caches_the_miss_on_a_real_db_miss(monkeypatch):
    class FakeConnection:
        pass

    from contextlib import contextmanager

    @contextmanager
    def pooled_connection():
        yield FakeConnection()

    cached_writes = []
    monkeypatch.setattr(
        company_router, "get_cached_company_page", lambda ticker: cache.CACHE_MISS
    )
    monkeypatch.setattr(company_router, "get_pooled_connection", pooled_connection)
    monkeypatch.setattr(
        company_router, "get_company_page_data", lambda conn, ticker: None
    )
    monkeypatch.setattr(
        company_router,
        "set_cached_company_page",
        lambda ticker, data: cached_writes.append((ticker, data)),
    )

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        company_router.get_company("zzznotreal")
    assert excinfo.value.status_code == 404
    # The not-found result is itself cached -- a persistently bad ticker
    # shouldn't re-query Postgres on every request.
    assert cached_writes == [("zzznotreal", None)]


# Launch rule (pipeline common/display_gate.py): statement cells come from
# analytics.cell_display_state; only SHOWN_VALUE carries a number.
def _cell_row(label, order, year, display, value=None, badge=None, reason=None):
    return {
        "statement": "income_statement",
        "display_order": order,
        "display_label": label,
        "fiscal_year": year,
        "fiscal_period": "FY",
        "period_end": f"{year}-12-31",
        "value": value,
        "display": display,
        "badge": badge,
        "reason": reason,
    }


@pytest.mark.unit
def test_display_state_keeps_shown_values_only_and_drops_hidden_rows_and_years():
    rows = [
        _cell_row("Revenue", 1, 2014, "HIDDEN_YEAR"),
        _cell_row("Opex", 2, 2014, "HIDDEN_YEAR"),
        _cell_row("Revenue", 1, 2024, "SHOWN_VALUE", "100", "as_printed"),
        _cell_row("Revenue", 1, 2025, "SHOWN_VALUE", "110", "restated"),
        # an OPEN cell never carries a number, even if one leaked into the row
        _cell_row("Opex", 2, 2024, "OPEN", "70", reason="combined line"),
        _cell_row("Opex", 2, 2025, "UNVERIFIED"),
        _cell_row("R&D", 3, 2024, "HIDDEN_ROW"),
        _cell_row("R&D", 3, 2025, "OUT"),
    ]
    result = _assemble_statement(rows, "income_statement", "annual")

    assert [p["fiscal_year"] for p in result["periods"]] == [2024, 2025]
    assert [line["label"] for line in result["lines"]] == ["Revenue", "Opex"]
    revenue, opex = result["lines"]
    assert revenue["values"] == ["100", "110"]
    assert [c["badge"] for c in revenue["cells"]] == ["as_printed", "restated"]
    assert opex["values"] == [None, None]
    assert [c["display"] for c in opex["cells"]] == ["OPEN", "UNVERIFIED"]
    assert opex["cells"][0]["reason"] == "combined line"


@pytest.mark.unit
def test_metric_with_an_open_input_is_returned_without_a_value():
    from company_page import gate_unverified_metrics

    out = gate_unverified_metrics(
        [
            {
                "metric_name": "quick_ratio",
                "value": "1.2",
                "is_null_reason": None,
                "open_inputs": ["inventory"],
            },
            {
                "metric_name": "roe",
                "value": "0.2",
                "is_null_reason": None,
                "open_inputs": None,
            },
        ]
    )
    assert out[0]["value"] is None
    assert out[0]["is_null_reason"].startswith("not_verified: inventory")
    assert out[1] == {"metric_name": "roe", "value": "0.2", "is_null_reason": None}


@pytest.mark.unit
def test_page_query_takes_numbers_from_shown_cell_and_never_canonical_fact():
    from company_page import _QUERY

    assert "analytics.shown_cell" in _QUERY
    assert "canonical_fact" not in _QUERY.replace("never from canonical_fact", "")
    start = _QUERY.index("statement_rows as (")
    block = _QUERY[start : _QUERY.index("metric_history_rows as (")]
    assert "page_cells" in block and "cell_display_state" not in block


@pytest.mark.unit
def test_quarterly_notice_only_when_no_quarter_cell_exists():
    from company_page import quarterly_results

    q = {**_cell_row("Revenue", 1, 2025, "SHOWN_VALUE", "5"), "fiscal_period": "Q1"}
    out = quarterly_results([q], False)
    assert out["lines"][0]["values"] == ["5"] and "unverified_reason" not in out
    assert quarterly_results([], False)["unverified_reason"]
