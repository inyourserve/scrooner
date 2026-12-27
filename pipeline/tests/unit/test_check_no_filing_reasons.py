"""The post-backfill gate: a "no filing" reason on a period the company filed is found; a true one is not."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import cell_store as cs
from scrooner_pipeline.common.cell_contract import CellKey

from test_x262_print_gates import _Db

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_no_filing_reasons.py"
spec = importlib.util.spec_from_file_location("check_no_filing_reasons", SCRIPT)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.mark.integration
def test_only_a_reason_on_a_filed_period_is_false(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000995")
        db.fact(
            "Revenues", "2026-01-01", "2026-03-31", "1",
            "0000000995-26-000001", "10-Q", "2026-05-01",
        )  # fmt: skip
        conn.execute(
            "update core.filing set period_of_report = '2026-03-31' where company_id = %s",
            (db.co,),
        )

        def reason(name, end, code):
            return cs.BlankReason(
                key=CellKey(db.co, name, "Q", date(2026, 1, 1), end),
                state="defect",
                rule_id="gate.test@1",
                reason_code=code,
                defect_class="finding_open",
                owner="tag_mapper",
                reason_text="t",
                input_refs={},
            )

        cs.write_blank_reasons(
            conn,
            str(db.run),
            [
                reason("false_one", date(2026, 3, 31), "no_filed_column_for_period"),
                reason("not_filed", date(2026, 6, 30), "no_filed_column_for_period"),
                # a 10-Q is not an annual report
                reason("annual", date(2026, 3, 31), "no_10k_presents_period"),
                reason("other_code", date(2026, 3, 31), "no_revenue_line"),
            ],
        )
        assert [r[3] for r in gate.false_reasons(conn, [db.co])] == ["false_one"]
