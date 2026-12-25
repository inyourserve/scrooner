"""calculate/expanded/price read the SERVED concept names; calculate never erases stored rows on starved inputs."""

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.mapper import calculate, expanded_metrics, price_metrics
from scrooner_pipeline.mapper import served_inputs

CONCEPTS = [
    ("revenue", 1),
    ("revenue_resolved", 2),
    ("revenue_sanity_resolved", 3),
    ("net_income", 4),
    ("net_income_resolved", 5),
    ("inventory", 6),
]


class _Conn:
    def __init__(self, stored=()):
        self.stored = list(stored)  # (metric_id, rows, valued)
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
                self.sql = " ".join(sql.split())
                if self.sql.startswith("delete"):
                    conn.deleted.append(params)

            def fetchall(self):
                if "requires_price = false" in self.sql:
                    return [(10, "net_margin")]
                if "metric_definition_input" in self.sql:
                    return [
                        ("net_income", 4, "numerator", "income_statement"),
                        ("revenue", 1, "denominator", "income_statement"),
                    ]
                if "canonical_concept" in self.sql:
                    return CONCEPTS
                return conn.stored

            def executemany(self, _sql, rows):
                conn.inserted.extend(rows)

        return C()

    def commit(self):
        pass


def _rows(metric_id, n, value=Decimal(1), reason=None, end=date(2025, 12, 31)):
    return [
        {
            "metric_definition_id": metric_id,
            "value": value,
            "is_null_reason": reason,
            "period_end": end,
        }
        for _ in range(n)
    ]


@pytest.mark.unit
def test_calculate_inputs_are_the_served_concepts():
    (target,) = calculate._load_target_metrics(_Conn())
    assert [(name, cid) for name, cid, _r, _i in target["inputs"]] == [
        ("net_income", 5),
        ("revenue", 3),
    ]


@pytest.mark.unit
@pytest.mark.parametrize("module", [expanded_metrics, price_metrics])
def test_expanded_and_price_read_the_served_concepts(module):
    got = module._load_concept_ids(_Conn(), {"revenue", "net_income", "inventory"})
    assert got == {"revenue": 3, "net_income": 5, "inventory": 6}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("new", "kept"),
    [
        ([], {1}),
        (_rows(1, 79), {1}),
        (_rows(1, 80), set()),
        (_rows(1, 100, None, "incomplete:denominator"), {1}),  # starved inputs
        (_rows(1, 100, None, "materials_supplies_on_face"), set()),  # a real hide
        (_rows(1, 100, end=date(2014, 12, 31)), {1}),  # outside the window
    ],
)
def test_which_metrics_are_kept(new, kept):
    conn = _Conn(stored=[(1, 100, 90)])
    assert served_inputs.metrics_to_keep(conn, 7, [1], new, "true") == kept


@pytest.mark.unit
def test_calculate_never_deletes_a_metric_it_cannot_recompute(monkeypatch):
    monkeypatch.setattr(
        calculate,
        "_load_facts",
        lambda _c, _co: {"by_period_id": {}, "by_end_date": {}, "periods": {}},
    )
    conn = _Conn(stored=[(10, 40, 40)])
    target = {
        "id": 10,
        "name": "net_margin",
        "inputs": [
            ("net_income", 5, "numerator", False),
            ("revenue", 3, "denominator", False),
        ],
    }
    calculate.calculate_for_company(conn, 7, [target])
    assert conn.deleted == [(7, [])]
    assert conn.inserted == []


@pytest.mark.unit
def test_shown_path_keeps_no_stored_row(monkeypatch):
    """With the shown path on, a stored row may rest on an unproven input, so nothing is kept."""
    monkeypatch.setattr(served_inputs.shown_source, "enabled", lambda: True)
    conn = _Conn(stored=[(1, 100, 90)])
    assert served_inputs.metrics_to_keep(conn, 7, [1], [], "true") == set()
