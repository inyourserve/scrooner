"""growth/TTM read the SERVED concept names and never erase stored rows on starved inputs (M3, 2026-12-25).

The FSN write stores a company's values only under the served name (revenue_sanity_resolved, net_income_resolved, ...);
growth and ttm_returns read the base name, computed zero rows for AAPL and NVDA, and deleted before inserting.
"""

import pytest

from scrooner_pipeline.mapper import ttm


class _Conn:
    """Answers the concept list and the stored-row counts; records writes."""

    def __init__(self, concepts=None, stored=None):
        self.concepts, self.stored = concepts or {}, stored or {}
        self.deleted: list = []
        self.inserted: list = []

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, sql, params=None):
                self.sql = sql
                if sql.startswith("delete"):
                    conn.deleted.append(params)

            def fetchall(self):
                if "canonical_concept" in self.sql:
                    return list(conn.concepts.items())
                return list(conn.stored.items())

            def executemany(self, _sql, rows):
                conn.inserted.extend(rows)

        return C()

    def commit(self):
        pass


def _rows(metric_id, n):
    return [{"metric_definition_id": metric_id, "value": None} for _ in range(n)]


@pytest.mark.unit
def test_inputs_resolve_to_the_served_concept_names():
    names = [
        "revenue",
        "revenue_resolved",
        "revenue_sanity_resolved",
        "net_income",
        "net_income_resolved",
        "total_debt_resolved",
        "goodwill",
    ]
    conn = _Conn(concepts={n: i for i, n in enumerate(names, 1)})
    got = ttm._load_served_concept_ids(
        conn, {"revenue", "net_income", "total_debt_resolved", "goodwill"}
    )
    assert got == {
        "revenue": 3,  # revenue_sanity_resolved, what the page serves
        "net_income": 5,
        "total_debt_resolved": 6,
        "goodwill": 7,  # no resolved twin: its own name
    }


@pytest.mark.unit
@pytest.mark.parametrize("new", [0, 1, 79])
def test_empty_or_much_smaller_row_set_keeps_the_stored_rows(new):
    conn = _Conn(stored={1: 100, 2: 10})
    out = ttm._replace_metric_rows(conn, 7, [1, 2], _rows(1, new) + _rows(2, 10))
    assert out["kept"] == [1]
    assert conn.deleted == [(7, [2])]  # metric 1 is never deleted
    assert {r["metric_definition_id"] for r in conn.inserted} == {2}


@pytest.mark.unit
def test_comparable_and_first_time_row_sets_are_replaced():
    conn = _Conn(stored={1: 100})
    out = ttm._replace_metric_rows(
        conn, 7, [1, 2], _rows(1, 80) + _rows(2, 3), period_label="TTM"
    )
    assert out["kept"] == []
    assert conn.deleted == [(7, [1, 2], "TTM")]
    assert len(conn.inserted) == 83
