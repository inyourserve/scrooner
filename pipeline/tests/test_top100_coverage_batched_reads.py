"""The coverage export's large reads run in bounded batches (hourly export statement timeouts, 2026-12-24/25)."""

from __future__ import annotations

from datetime import date

from scrooner_pipeline.certification import display_cert
from scrooner_pipeline.mapper import top100_coverage as tc


class _Conn:
    def __init__(self):
        self.asked: list[list[int]] = []

    def execute(self, _sql, params):
        ids = list(params[0])
        self.asked.append(ids)
        rows = [
            (i, "revenue", date(2020, 1, 1), date(2020, 12, 31), "S", f"c{i}", "t", None)
            for i in ids
        ]
        return type("R", (), {"fetchall": lambda _self: rows})()


def test_blank_reasons_are_read_a_few_companies_at_a_time():
    conn, ids = _Conn(), list(range(1, 13))
    got = tc.load_latest_blanks(conn, ids, ["revenue"])
    assert max(map(len, conn.asked)) <= tc.BLANK_BATCH < len(ids)
    assert [i for part in conn.asked for i in part] == ids
    assert {k[0]: v[1] for k, v in got.items()} == {i: f"c{i}" for i in ids}


def test_derived_part_facts_are_read_a_few_accessions_at_a_time(monkeypatch):
    asked: list[list[str]] = []

    class _Source:
        def __init__(self, _conn, timeout_ms):
            pass

        def facts(self, accessions, tags):
            asked.append(list(accessions))
            return [(a, t) for a in accessions for t in sorted(tags)]

    accs = {f"a{i:03d}" for i in range(tc.FACT_BATCH * 2 + 1)}
    monkeypatch.setattr(display_cert, "SqlFactSource", _Source)
    monkeypatch.setattr(tc, "derived_parts_needs", lambda _rows: (accs, {"Assets"}))
    got = tc.load_derived_part_facts(None, [])
    assert [len(a) for a in asked] == [tc.FACT_BATCH, tc.FACT_BATCH, 1]
    assert got == [(a, "Assets") for a in sorted(accs)]


def test_served_values_are_read_a_few_companies_at_a_time():
    conn, ids = _Conn(), list(range(1, 13))
    got = tc.load_served(conn, ids, ["revenue"])
    assert max(map(len, conn.asked)) <= tc.BLANK_BATCH < len(ids)
    assert [r[0] for r in got] == ids
