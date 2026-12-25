"""growth/TTM read the SERVED concept names and never erase stored rows on starved inputs (M3, 2026-12-25).

The FSN write stores a company's values only under the served name (revenue_sanity_resolved, net_income_resolved, ...);
growth and ttm_returns read the base name, computed zero rows for AAPL and NVDA, and deleted before inserting.
"""

import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.mapper import shown_source, ttm
from scrooner_pipeline.common import usd_guard


@pytest.fixture(autouse=True)
def _usd_reporter(monkeypatch):
    """The fake connection is a USD reporter; the non-USD guard is tested in test_usd_guard.py."""
    monkeypatch.setattr(usd_guard, "enforce", lambda conn, company_id: 0)


@pytest.fixture(autouse=True)
def _flag_off(monkeypatch):
    monkeypatch.delenv(rule_flags.ENV_ENABLED, raising=False)
    monkeypatch.delenv(rule_flags.ENV_DRYRUN, raising=False)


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
                self.params = params[0] if params and "canonical_concept" in sql else params
                if sql.startswith("delete"):
                    conn.deleted.append(params)

            def fetchall(self):
                if "canonical_concept" in self.sql:
                    return [(n, i) for n, i in conn.concepts.items() if n in self.params]
                return list(conn.stored.items())

            def executemany(self, _sql, rows):
                conn.inserted.extend(rows)

        return C()

    def commit(self):
        pass


def _rows(metric_id, n):
    return [{"metric_definition_id": metric_id, "value": None} for _ in range(n)]


@pytest.mark.unit
def test_inputs_are_asked_by_base_name_and_resolved_in_shown_source():
    names = ["revenue", "revenue_sanity_resolved", "net_income", "net_income_resolved"]
    conn = _Conn(concepts={n: i for i, n in enumerate(names, 1)})
    got = ttm._load_concept_ids(conn, {"revenue", "net_income"})
    assert got == {"revenue": 1, "net_income": 3}


@pytest.mark.unit
def test_shown_path_never_keeps_rows_that_rest_on_unproven_inputs(monkeypatch):
    monkeypatch.setenv(rule_flags.ENV_ENABLED, shown_source.SHOWN_CELL_PATH_RULE)
    conn = _Conn(stored={1: 100})
    out = ttm._replace_metric_rows(conn, 7, [1], [])
    assert out["kept"] == []
    assert conn.deleted == [(7, [1])]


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
