"""Migration 0144 (pending): cell_display_state grain 'Q', and the display writer's quarter rows.

Replays pending 0130/0133/0140/0142/0143 on Postgres 16, seeds one company with a shown FY cell and a shown quarter
(proof grain Q), and holds: before 0144 the writer drops the Q rows (the FY row is written, nothing fails); after 0144 it
writes them and the grain-generic serving store (0143) serves the quarter; the pending file is the rendered SQL."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import top100_coverage as t100

from tests.unit.display_schema import before_display_migrations

DB = Path(__file__).parents[2] / "db"


def _file(n: str) -> str:
    found = list(DB.glob(f"pending/{n}_*.sql")) + list(DB.glob(f"migrations/{n}_*.sql"))
    assert len(found) == 1, n
    return found[0].read_text()


def test_pending_0144_is_the_rendered_sql():
    sql = _file("0144")
    assert sql == cds.proposed_0144_sql()
    assert "-- ROLLBACK:" in sql and sql.rstrip().endswith(";")
    assert "check (grain in ('FY', 'I', 'Q'))" in sql


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        before_display_migrations(c)
        for n in ("0130", "0133", "0140", "0142", "0143"):
            c.execute(_file(n))
        cid = c.execute(
            "insert into core.company (cik, company_name) values ('0000000144', 'QUARTER TEST') returning id"
        ).fetchone()[0]
        con = c.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) "
            "values ('zz_rev', 'income_statement', 'first_match') returning id"
        ).fetchone()[0]
        ids = {}
        for key, (s, e, fp) in {
            "FY": (date(2024, 1, 1), date(2024, 12, 31), "FY"),
            "Q": (date(2024, 10, 1), date(2024, 12, 31), "Q4"),
        }.items():
            pid = c.execute(
                "insert into core.period (company_id, start_date, end_date, period_type, fiscal_period) "
                "values (%s, %s, %s, 'duration', %s) returning id",
                (cid, s, e, fp),
            ).fetchone()[0]
            v = Decimal("100.5") if key == "FY" else Decimal("30.5")
            ids[key] = c.execute(
                "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
                "values (%s, %s, %s, %s, '{7}') returning id",
                (cid, con, pid, v),
            ).fetchone()[0]
            c.execute(
                "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, "
                "shown_value, position_value, position_is_expected_line, verdict, detector_version) "
                "values (%s, 'zz_rev', %s, %s, %s, %s, %s, true, 'PROVEN', 'd1')",
                (cid, key, s, e, v, v),
            )
        c.commit()
        yield c, cid, ids


def _rows(cid, ids):
    base = {
        "company_id": cid,
        "ticker": "T",
        "data_point": "zz_rev",
        "period_end": date(2024, 12, 31),
        "display": t100.SHOWN_VALUE,
        "hide_class": "",
        "accession": "0001-24-000001",
        "r_page": "R4.htm",
    }
    fy = {
        **base,
        "shown_value": "100.5",
        "_badge": "as_printed",
        "_canonical_fact_id": ids["FY"],
    }
    q = {
        **base,
        "shown_value": "30.5",
        "_badge": "derived:fy-9m",
        "_canonical_fact_id": ids["Q"],
        "_grain": "Q",
        "_shown_evidence": "parts: Rev[4q]=100.5@0001-24-000001; -Rev[3q]=70@0001-24-000002",
    }
    return cds.state_rows([fy, q], [], "r", "v")


SERVED = "select grain, value, badge from analytics.shown_cell where company_id = %s order by grain"


def test_writer_drops_quarter_rows_until_0144(db):
    c, cid, ids = db
    assert not cds.quarter_grain_allowed(c)
    written = cds.write_display_state(c, _rows(cid, ids), with_badges=True)
    assert written.quarters_skipped == 1 and written[cid] == 1
    assert c.execute(
        "select grain from analytics.cell_display_state where company_id = %s", (cid,)
    ).fetchall() == [("FY",)]
    with pytest.raises(psycopg.errors.CheckViolation):
        c.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display) "
            "values (%s, 'zz_x', '2024-12-31', 'Q', 'OPEN')",
            (cid,),
        )
    c.rollback()


def test_after_0144_quarter_rows_are_written_and_served(db):
    c, cid, ids = db
    c.execute(_file("0144"))
    c.commit()
    assert cds.quarter_grain_allowed(c)
    written = cds.write_display_state(c, _rows(cid, ids), with_badges=True)
    assert written.quarters_skipped == 0 and written[cid] == 2 and written.served == 2
    got = c.execute(
        "select grain, display, badge, evidence from analytics.cell_display_state where company_id = %s order by grain",
        (cid,),
    ).fetchall()
    assert got[0][:3] == ("FY", "SHOWN_VALUE", "as_printed")
    assert got[1][:3] == ("Q", "SHOWN_VALUE", "derived:fy-9m") and got[1][3].startswith(
        "parts: "
    )
    assert c.execute(SERVED, (cid,)).fetchall() == [
        ("FY", Decimal("100.5"), "as_printed"),
        ("Q", Decimal("30.5"), "derived:fy-9m"),
    ]


def _instant_rows(cid):
    r = {
        "company_id": cid,
        "ticker": "T",
        "data_point": "zz_cash",
        "period_end": date(2024, 3, 31),
        "display": t100.OPEN,
        "hide_class": "",
        "accession": "0001-24-000001",
        "r_page": "R2.htm",
        "reason": "unproven",
        "_grain": "I",
        "_quarter_instant": True,
    }
    fy = {**r, "period_end": date(2023, 12, 31), "_quarter_instant": False}
    return [r, fy]


def test_quarter_instants_wait_for_0144_with_the_q_rows(db):
    c, cid, _ids = db
    rows = _instant_rows(cid)
    keys = cds.quarter_instant_keys(rows)
    written = cds.write_display_state(
        c, cds.state_rows(rows, [], "r", "v"), with_badges=True, quarter_keys=keys
    )
    assert written.quarters_skipped == 1
    got = c.execute(
        "select period_end, grain from analytics.cell_display_state where company_id = %s",
        (cid,),
    ).fetchall()
    assert got == [(date(2023, 12, 31), "I")]
    c.execute(_file("0144"))
    c.commit()
    written = cds.write_display_state(
        c, cds.state_rows(rows, [], "r", "v"), with_badges=True, quarter_keys=keys
    )
    assert written.quarters_skipped == 0 and written[cid] == 2
