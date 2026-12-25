"""0140/0142 apply order and the writer (Ritwik review 2026-11-30): 0140 (columns, vocabulary CHECK, view) must be safe beside
the writer; badge_iff_shown is 0142. The writer writes the badge columns when the table has them and demotes a SHOWN cell
without a badge to OPEN, so no SHOWN row is ever written without a badge. Postgres 16: committed schema + pending 0130/0133/0140
(+ 0142). Mutation-checked: without demote_unbadged the 0142 write fails and the pure test fails."""

from decimal import Decimal

import psycopg
import pytest
from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import top100_coverage as t100

from tests.unit.display_schema import before_display_migrations
from tests.unit.test_shown_inputs import FY, _file, _proof, _setup, _state


def _row(cid, dp, display, badge, hc="", value="100"):
    return {
        "company_id": cid,
        "ticker": "T",
        "data_point": dp,
        "period_end": "2024-12-31",
        "display": display,
        "hide_class": hc,
        "accession": "0001-24-000001",
        "r_page": "R4.htm",
        "shown_value": value,
        "_badge": badge,
        "_canonical_fact_id": None,
    }


def test_demote_unbadged_is_pure_and_only_touches_shown_without_badge():
    rows = cds.state_rows(
        [
            _row(1, "revenue", t100.SHOWN_VALUE, "as_printed"),
            _row(1, "gross_profit", t100.SHOWN_VALUE, None),
            _row(1, "net_income", t100.OPEN, None),
        ],
        [],
        "r",
        "v",
    )
    out, n = cds.demote_unbadged(rows)
    by = {r[1]: r for r in out}
    i = cds.COLUMNS.index("display")
    assert n == 1
    assert (
        by["revenue"][i] == t100.SHOWN_VALUE
        and by["revenue"][len(cds.COLUMNS)] == "as_printed"
    )
    assert by["gross_profit"][i] == t100.OPEN
    assert by["gross_profit"][cds.COLUMNS.index("evidence")].startswith(cds.NO_BADGE)
    assert by["gross_profit"][len(cds.COLUMNS) : len(cds.COLUMNS + cds.BADGE_COLUMNS)] == (None, None, None)
    assert by["net_income"][i] == t100.OPEN
    assert not any(
        r[i] == t100.SHOWN_VALUE and r[len(cds.COLUMNS)] is None for r in out
    )


@pytest.fixture
def db0140(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        cid, dur, inst, k = _setup(c)  # 0130, 0133, 0140 (proposed_0135_sql)
        c.commit()
        yield c, cid, k


def test_0140_alone_accepts_a_shown_cell_without_a_badge(db0140):
    c, cid, _k = db0140
    _state(c, cid, "revenue", "FY", "SHOWN_VALUE", badge=None, value=Decimal(1))
    c.commit()


def test_writer_never_writes_a_shown_row_without_a_badge_under_0142(db0140):
    c, cid, _k = db0140
    c.execute(cds.proposed_0142_sql())
    c.commit()
    assert cds.badge_columns_present(c)
    rows = cds.state_rows(
        [
            _row(cid, "revenue", t100.SHOWN_VALUE, "as_printed"),
            _row(cid, "gross_profit", t100.SHOWN_VALUE, None),
        ],
        [],
        "r",
        "v",
    )
    cds.write_display_state(
        c, rows
    )  # default: columns present -> badges written, unbadged demoted
    got = dict(
        c.execute(
            "select data_point, display from analytics.cell_display_state where company_id = %s",
            (cid,),
        ).fetchall()
    )
    assert got == {"revenue": "SHOWN_VALUE", "gross_profit": "OPEN"}
    assert (
        c.execute(
            "select count(*) from analytics.cell_display_state where display = 'SHOWN_VALUE' and badge is null"
        ).fetchone()[0]
        == 0
    )


def test_writer_before_0140_writes_the_old_columns_only(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        before_display_migrations(c)
        c.execute(_file("0130"))
        c.execute(_file("0133"))
        cid = c.execute(
            "insert into core.company (cik, company_name) values ('0000000140', 'OLD') returning id"
        ).fetchone()[0]
        assert not cds.badge_columns_present(c)
        rows = cds.state_rows(
            [_row(cid, "gross_profit", t100.SHOWN_VALUE, None)], [], "r", "v"
        )
        cds.write_display_state(c, rows)
        assert c.execute(
            "select display from analytics.cell_display_state where company_id = %s",
            (cid,),
        ).fetchall() == [("SHOWN_VALUE",)]


def test_shown_cell_serves_a_not_presented_proof_named_resolved(db0140):
    """MRK/BMY: most NOT_PRESENTED proofs are named <dp>_resolved; the view must still serve the hidden row."""
    c, cid, _k = db0140
    _proof(c, cid, "research_and_development_resolved", "FY", *FY, "NOT_PRESENTED")
    _state(
        c,
        cid,
        "research_and_development",
        "FY",
        "HIDDEN_ROW",
        hc="structural_not_presented",
    )
    _proof(c, cid, "inventory", "I", FY[1], FY[1], "NOT_PRESENTED")
    _state(c, cid, "inventory", "I", "HIDDEN_ROW", hc="structural_not_presented")
    c.commit()
    got = sorted(
        c.execute(
            "select data_point, cell_state from analytics.shown_cell where company_id = %s",
            (cid,),
        ).fetchall()
    )
    assert got == [
        ("inventory", "not_presented"),
        ("research_and_development", "not_presented"),
    ]


def _queue_sql():
    from tests.unit.test_exception_queue import SQL

    return SQL


def test_demoted_and_no_registry_step_cells_get_an_open_exception_row(db0140):
    """The writer opens one OPEN ops.exception_queue row per demoted cell (DEMOTED:no_badge) and per no_registry_step cell
    (DEMOTED:no_registry_step:<issue>), owner resolver, in the company's own transaction. Mutation: drop the upsert in
    write_display_state and this fails."""
    c, cid, _k = db0140
    c.execute(cds.proposed_0142_sql())
    c.execute("drop schema if exists ops cascade")
    c.execute(_queue_sql())
    c.commit()
    nr = _row(cid, "net_income", t100.OPEN, None)
    nr["reason"] = "shown value fits no registry step: badge_undecided: x"
    rows = cds.state_rows(
        [
            _row(cid, "revenue", t100.SHOWN_VALUE, "as_printed"),
            _row(cid, "gross_profit", t100.SHOWN_VALUE, None),
            nr,
        ],
        [],
        "r",
        "v",
    )
    w = cds.write_display_state(c, rows)
    assert w.demoted == [(cid, "gross_profit", "2024-12-31", "FY")] and w.queued == 2
    got = c.execute(
        "select cell_key, kind, root_cause_family, owner_lane, closed_at is null from ops.exception_queue order by 1"
    ).fetchall()
    assert got == [
        ("gross_profit|FY|2024-12-31", "OPEN", "DEMOTED:no_badge", "resolver", True),
        (
            "net_income|FY|2024-12-31",
            "OPEN",
            "DEMOTED:no_registry_step:badge_undecided",
            "resolver",
            True,
        ),
    ]
    cds.write_display_state(c, rows)  # idempotent
    assert c.execute("select count(*) from ops.exception_queue").fetchone()[0] == 2
