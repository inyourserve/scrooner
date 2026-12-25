"""Behaviour of two readers moved to served names: the dividend streak keeps a stored streak it cannot recompute, and
the DQC checks compare the served cell first."""

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.mapper import dividend_streak, dqc_checks


class _Conn:
    def __init__(self, answers):
        self.answers, self.writes = answers, []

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
                    conn.writes.append(self.sql)

            def fetchall(self):
                return next((v for k, v in conn.answers.items() if k in self.sql), [])

            def executemany(self, _sql, rows):
                conn.writes.extend(rows)

        return C()

    def commit(self):
        pass


@pytest.mark.unit
def test_a_stored_streak_survives_when_no_history_is_found():
    conn = _Conn({"from analytics.metric_value": [(50, 1, 1)]})
    dividend_streak.calculate_streak_for_company(conn, 7, 50, 3)
    assert conn.writes == []


@pytest.mark.unit
def test_dqc_compares_the_served_cell_first():
    end = date(2025, 12, 31)
    cells = [
        ("net_income", 1, 10, end, end, "duration", Decimal(1)),
        ("net_income_resolved", 2, 10, end, end, "duration", Decimal(2)),
        ("revenue", 3, 10, end, end, "duration", Decimal(3)),
        ("revenue_sanity_resolved", 4, 10, end, end, "duration", Decimal(4)),
    ]
    ctx = dqc_checks.load_context(
        _Conn({"cf.period_id, p.start_date": cells}), 7, set(), set()
    )
    assert ctx.served("net_income", 10).concept == "net_income_resolved"
    assert ctx.served("revenue", 10).concept == "revenue_sanity_resolved"
