"""quality_score, quality_flags, reconciliation and tax_reconciliation read the SERVED concept names and never erase
stored rows on inputs they cannot find."""

import pytest

from scrooner_pipeline.mapper import (
    quality_flags,
    quality_score,
    reconciliation,
    served_inputs,
    tax_reconciliation,
)

MODULES = [quality_score, quality_flags, reconciliation, tax_reconciliation]


class _Conn:
    def __init__(self, concepts=(), stored=()):
        self.concepts, self.stored = list(concepts), list(stored)
        self.deleted: list = []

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
                if "canonical_concept" in self.sql:
                    return conn.concepts
                if "analytics.metric_value" in self.sql:
                    return conn.stored
                return []  # no facts found for this company

            def fetchone(self):
                return None

            def executemany(self, _sql, _rows):
                raise AssertionError("nothing to insert")

        return C()

    def commit(self):
        pass


@pytest.mark.unit
@pytest.mark.parametrize("module", MODULES)
def test_inputs_are_the_served_concepts(module):
    wanted = list(module.REQUIRED_CONCEPTS)
    concepts = [(n, i) for i, n in enumerate(wanted, 1)]
    served = {
        n: "revenue_sanity_resolved"
        if n == "revenue"
        else n
        if n.endswith("_resolved")
        else f"{n}_resolved"
        for n in wanted
    }
    concepts += [(s, i) for i, (n, s) in enumerate(served.items(), 100) if s != n]
    got = module._load_concept_ids(_Conn(concepts))
    by_name = dict(concepts)
    assert {n: got[n] for n in wanted} == {n: by_name[served[n]] for n in wanted}


@pytest.mark.unit
def test_a_missing_concept_is_left_out_so_the_seed_check_still_fires():
    assert served_inputs.load_served_concept_ids(_Conn(), {"net_income"}) == {}


def _run(module, conn):
    ids = {name: i for i, name in enumerate(module.REQUIRED_CONCEPTS, 1)}
    ids.setdefault("cost_of_revenue", 99)
    if module is quality_score:
        return module.calculate_piotroski_for_company(conn, 7, 50, ids)
    if module is tax_reconciliation:
        return module.calculate_tax_reconciliation_for_company(conn, 7, 50, ids)
    metrics = (
        [
            "fcf_gt_net_income",
            "zero_debt",
            "profitable_streak_years",
            "margin_expansion_3y",
        ]
        if module is quality_flags
        else list(reconciliation.BALANCE_SHEET_CONCEPTS)
    )
    metric_ids = {name: 50 + i for i, name in enumerate(metrics)}
    if module is quality_flags:
        return module.calculate_quality_flags_for_company(conn, 7, metric_ids, ids)
    return module.calculate_reconciliation_for_company(conn, 7, metric_ids, ids)


@pytest.mark.unit
@pytest.mark.parametrize("module", MODULES)
def test_stored_rows_survive_when_no_input_is_found(module):
    stored = [(50 + i, 10, 10) for i in range(4)]
    conn = _Conn(stored=stored)
    _run(module, conn)
    for params in conn.deleted:
        assert 50 not in (params[1] if isinstance(params[1], list) else [params[1]])


@pytest.mark.unit
def test_a_row_set_that_only_says_missing_is_starved():
    rows = [
        {
            "metric_definition_id": 1,
            "value": None,
            "is_null_reason": "missing:net_income(2025)",
            "period_end": served_inputs.DATA_WINDOW_START,
        }
    ] * 10
    conn = _Conn(stored=[(1, 10, 9)])
    assert served_inputs.metrics_to_keep(conn, 7, [1], rows, "true") == {1}
