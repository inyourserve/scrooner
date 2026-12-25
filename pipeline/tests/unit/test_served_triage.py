"""Live readers found in the 2026-12-25 triage: parser gap selection, yfinance statement comparison, tag candidates."""

import pytest

from scrooner_pipeline.mapper import tag_candidates
from scrooner_pipeline.parsers import cost_of_revenue_parser, revenue_parser
from scrooner_pipeline.yfinance_financials import compare


class _Conn:
    def __init__(self, rows=()):
        self.rows, self.calls = list(rows), []

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, sql, params=None):
                conn.calls.append((" ".join(sql.split()), params))

            def fetchall(self):
                return conn.rows

        return C()

    def commit(self):
        pass


@pytest.mark.unit
@pytest.mark.parametrize(
    ("module", "served"),
    [
        (revenue_parser, "revenue_sanity_resolved"),
        (cost_of_revenue_parser, "cost_of_revenue_resolved"),
    ],
)
def test_a_parser_gap_is_a_missing_served_value(module, served):
    conn = _Conn()
    module.find_gap_companies(conn)
    ((_sql, params),) = conn.calls
    assert params[0] == served  # the value looked for
    assert params[1] == module.CONCEPT_NAME  # the attempt registry keeps the base name


@pytest.mark.unit
def test_statement_comparison_asks_for_the_served_values():
    conn = _Conn()
    compare._load_our_values(conn, 1, {"net_income", "revenue", "goodwill"})
    assert conn.calls[0][1] == (
        1,
        ["goodwill", "net_income_resolved", "revenue_sanity_resolved"],
    )


@pytest.mark.unit
def test_a_concept_covered_where_served_gets_no_candidate_search(monkeypatch):
    concepts = [
        {"id": 1, "name": "net_income"},
        {"id": 2, "name": "net_income_resolved"},
    ]
    monkeypatch.setattr(tag_candidates, "_load_concepts", lambda _c: concepts)
    monkeypatch.setattr(tag_candidates, "_load_concept_id_coverage", lambda _c: {})
    monkeypatch.setattr(
        tag_candidates, "_load_canonical_concept_coverage", lambda _c: {2: 100}
    )
    monkeypatch.setattr(tag_candidates, "_total_active_companies", lambda _c: 100)
    stats = tag_candidates.build_tag_candidates(_Conn())
    assert stats["skipped_well_covered"] == 2
