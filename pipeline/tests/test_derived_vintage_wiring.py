"""Ritwik 2026-12-26 condition 2: the metric stage writes a held derived cell with no value and its reason."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.mapper import calculate


def test_the_metric_stage_applies_the_hold(monkeypatch):
    end = date(2015, 12, 31)
    facts = dict(periods={1: (date(2015, 1, 1), end, 'FY')}, by_end_date={}, by_period_id={10: {1: (D(120), [])}, 11: {1: (D(40), [])}})
    written = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a): pass
        def executemany(self, _sql, rows): written.extend(rows)

    conn = type('Conn', (), {'cursor': lambda self: Cur(), 'commit': lambda self: None})()
    monkeypatch.setattr(calculate, '_load_facts', lambda *a: facts)
    monkeypatch.setattr(calculate, '_source_holds', lambda *a: ({('fcf', end): 'mixed_vintage_inputs'}, {}))
    monkeypatch.setattr(calculate, 'metrics_to_keep', lambda *a: set())
    monkeypatch.setattr(calculate.usd_guard, 'enforce', lambda *a: None)
    calculate.calculate_for_company(conn, 1, [{'id': 1, 'name': 'fcf', 'inputs': [('cfo', 10, 'add', False), ('capex', 11, 'subtract', False)]}])
    assert [(r['value'], r['is_null_reason']) for r in written] == [(None, 'not yet verified: mixed_vintage_inputs')]
