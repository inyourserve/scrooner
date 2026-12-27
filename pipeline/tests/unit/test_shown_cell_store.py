"""Migration 0143 (launch item 4): analytics.shown_cell_store, the serving table behind analytics.shown_cell.

The display writer fills the table in the same company transaction as cell_display_state; the proof runner refreshes a
company after its proofs. These tests replay pending 0130/0133/0140/0142 on Postgres 16, seed one company, and hold:
the store-backed view returns exactly what the 0140 live view returned; a later proof, a newer proof for the key or a
changed canonical_fact value drops the row (fail closed); the writer fills the store; base_group_sql inverts
base_name_sql."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.common.cell_contract import base_name_sql
from scrooner_pipeline.mapper import cell_display_state as cds

from tests.unit.display_schema import before_display_migrations

DB = Path(__file__).parents[2] / "db"
VIEW = f"select {', '.join(cds.VIEW_COLUMNS)} from analytics.shown_cell where company_id = %s order by data_point, period_end, cell_state"


def _file(n: str) -> str:
    found = list(DB.glob(f"pending/{n}_*.sql")) + list(DB.glob(f"migrations/{n}_*.sql"))
    assert len(found) == 1, n
    return found[0].read_text()


def test_pending_0143_is_the_rendered_sql():
    sql = _file("0143")
    assert sql == cds.proposed_0143_sql()
    assert "-- ROLLBACK:" in sql and sql.rstrip().endswith(";")


def _proof(c, cid, name, grain, start, end, verdict, value, rule="proof.cell_proof@1"):
    reason = None if verdict == "PROVEN" else "x"
    return c.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, "
        "shown_value, position_value, position_is_expected_line, verdict, reason_code, rule_id, detector_version) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'd1') returning id",
        (
            cid,
            name,
            grain,
            start,
            end,
            value,
            value,
            verdict == "PROVEN",
            verdict,
            reason,
            rule,
        ),
    ).fetchone()[0]


@pytest.fixture
def db(isolated_database_url):
    """One company: two shown FY values (rev 2023, 2024), one instant shown value, one shown value whose proof is
    DISAGREE (never served), and one hidden structural_not_presented line proved NOT_PRESENTED under `<dp>_resolved`."""
    with psycopg.connect(isolated_database_url) as c:
        before_display_migrations(c)
        for n in ("0130", "0133", "0140", "0142"):
            c.execute(_file(n))
        cid = c.execute(
            "insert into core.company (cik, company_name) values ('0000000143', 'STORE TEST') returning id"
        ).fetchone()[0]
        con = {}
        for name, stmt in (
            ("zz_rev", "income_statement"),
            ("zz_cash", "balance_sheet"),
            ("zz_cogs", "income_statement"),
            ("zz_inv", "balance_sheet"),
        ):
            con[name] = c.execute(
                "insert into analytics.canonical_concept (name, statement, combination_mode) values (%s, %s, 'first_match') "
                "returning id",
                (name, stmt),
            ).fetchone()[0]

        def period(start, end, ptype, fp):
            return c.execute(
                "insert into core.period (company_id, start_date, end_date, period_type, fiscal_period) "
                "values (%s, %s, %s, %s, %s) returning id",
                (cid, start, end, ptype, fp),
            ).fetchone()[0]

        def fact(concept, pid, value):
            return c.execute(
                "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
                "values (%s, %s, %s, %s, '{7}') returning id",
                (cid, con[concept], pid, value),
            ).fetchone()[0]

        def display(dp, end, grain, disp, badge=None, value=None, fid=None, hc=None):
            c.execute(
                "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class, "
                "badge, value, canonical_fact_id, evidence_accession, r_page) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "'0001-24-000001', 'R4.htm')",
                (cid, dp, end, grain, disp, hc, badge, value, fid),
            )

        y23 = (date(2023, 1, 1), date(2023, 12, 31))
        y24 = (date(2024, 1, 1), date(2024, 12, 31))
        p23, p24 = period(*y23, "duration", "FY"), period(*y24, "duration", "FY")
        pi = period(y24[1], y24[1], "instant", "FY")
        for (s, e), pid, v in (
            (y23, p23, Decimal("90.5")),
            (y24, p24, Decimal("100.5")),
        ):
            f = fact("zz_rev", pid, v)
            display("zz_rev", e, "FY", "SHOWN_VALUE", "as_printed", v, f)
            _proof(c, cid, "zz_rev", "FY", s, e, "PROVEN", v)
        f = fact("zz_cash", pi, Decimal(12))
        display("zz_cash", y24[1], "I", "SHOWN_VALUE", "as_printed", Decimal(12), f)
        _proof(c, cid, "zz_cash", "I", y24[1], y24[1], "PROVEN", Decimal(12))
        f = fact("zz_cogs", p24, Decimal(40))
        display("zz_cogs", y24[1], "FY", "SHOWN_VALUE", "as_printed", Decimal(40), f)
        _proof(c, cid, "zz_cogs", "FY", *y24, "DISAGREE", Decimal(40))
        display("zz_inv", y24[1], "FY", "HIDDEN_ROW", hc="structural_not_presented")
        _proof(c, cid, "zz_inv_resolved", "FY", *y24, "NOT_PRESENTED", None)
        c.commit()
        live = c.execute(VIEW, (cid,)).fetchall()  # the 0140 live-join view
        c.execute(_file("0143"))
        c.commit()
        yield c, cid, live


def test_store_view_equals_the_0140_live_view(db):
    c, cid, live = db
    assert (
        len(live) == 4
    )  # 3 PROVEN values + 1 not_presented; the DISAGREE cell is absent
    assert c.execute(VIEW, (cid,)).fetchall() == []  # empty until the store is written
    assert cds.refresh_shown_cell_store(c, [cid]) == {cid: 4}
    assert c.execute(VIEW, (cid,)).fetchall() == live


def test_a_later_proof_change_drops_the_row(db):
    c, cid, _live = db
    cds.refresh_shown_cell_store(c, [cid])
    # the runner's upsert: same row, new verdict, proved_at bumped
    c.execute(
        "update analytics.cell_proof set verdict = 'DISAGREE', reason_code = 'x', proved_at = now() + interval '1 s' "
        "where company_id = %s and data_point_name = 'zz_rev' and period_end = '2024-12-31'",
        (cid,),
    )
    got = c.execute(VIEW, (cid,)).fetchall()
    assert len(got) == 3 and all(
        not (r[1] == "zz_rev" and r[2] == date(2024, 12, 31)) for r in got
    )


def test_a_newer_proof_under_another_rule_drops_the_row(db):
    c, cid, _live = db
    cds.refresh_shown_cell_store(c, [cid])
    c.execute(
        "update analytics.cell_proof set proved_at = now() - interval '1 day' where company_id = %s",
        (cid,),
    )
    cds.refresh_shown_cell_store(c, [cid])
    assert len(c.execute(VIEW, (cid,)).fetchall()) == 4
    _proof(
        c,
        cid,
        "zz_cash",
        "I",
        date(2024, 12, 31),
        date(2024, 12, 31),
        "DISAGREE",
        Decimal(12),
        "proof.other@1",
    )
    # a newer NOT_PRESENTED-group proof, under the base name, also drops the hidden zero cell
    _proof(
        c,
        cid,
        "zz_inv",
        "FY",
        date(2024, 1, 1),
        date(2024, 12, 31),
        "DISAGREE",
        None,
        "proof.other@1",
    )
    got = {r[1] for r in c.execute(VIEW, (cid,)).fetchall()}
    assert got == {"zz_rev"}


def test_a_changed_or_reloaded_fact_drops_the_row(db):
    c, cid, _live = db
    cds.refresh_shown_cell_store(c, [cid])
    c.execute(
        "update analytics.canonical_fact set value = 91 where company_id = %s and value = 90.5",
        (cid,),
    )
    got = c.execute(VIEW, (cid,)).fetchall()
    assert len(got) == 3 and Decimal("90.5") not in {r[11] for r in got}


def test_writer_fills_the_store_in_the_company_transaction(db):
    from scrooner_pipeline.mapper import top100_coverage as t100

    c, cid, _live = db
    rows = [
        {
            "company_id": cid,
            "ticker": "T",
            "data_point": "zz_rev",
            "period_end": date(2024, 12, 31),
            "display": t100.SHOWN_VALUE,
            "hide_class": "",
            "accession": "0001-24-000001",
            "r_page": "R4.htm",
            "shown_value": "100.5",
            "_badge": "as_printed",
            "_canonical_fact_id": c.execute(
                "select id from analytics.canonical_fact where company_id = %s and value = 100.5",
                (cid,),
            ).fetchone()[0],
        }
    ]
    # the writer is under test, not a replacement of the fixture's shown cells (the replace guard would refuse that)
    c.execute("delete from analytics.cell_display_state where company_id = %s", (cid,))
    c.commit()
    written = cds.write_display_state(
        c, cds.state_rows(rows, [], "r", "v"), with_badges=True
    )
    assert written.served == 1
    got = c.execute(VIEW, (cid,)).fetchall()
    assert [(r[1], r[2], r[11]) for r in got] == [
        ("zz_rev", date(2024, 12, 31), Decimal("100.5"))
    ]


def test_base_group_sql_inverts_base_name_sql(db):
    c, _, _ = db
    names = [
        "revenue",
        "revenue_resolved",
        "revenue_sanity",
        "revenue_sanity_resolved",
        "inventory",
        "inventory_resolved",
        "x",
        "x_resolved",
        "x_resolved_resolved",
    ]
    for base in ["revenue", "revenue_sanity", "inventory", "x", "x_resolved"]:
        want = {
            n
            for n in names
            if c.execute(
                f"select {base_name_sql('n')} = %s from (select %s::text as n) t",
                (base, n),
            ).fetchone()[0]
        }
        group = set(
            c.execute(
                f"select {cds.base_group_sql('b')} from (select %s::text as b) t",
                (base,),
            ).fetchone()[0]
        )
        assert want == group, base


def test_orphan_check_queues_a_blank_company_and_closes_it_after_the_rebuild(db):
    """Facts rewritten (new ids) with no display rebuild: the view serves nothing and the queue says so."""
    from scrooner_pipeline.certification import exception_queue as eq

    c, cid, _ = db
    c.execute(cds.SHOWN_CELL_STORE_DELETE_SQL, {"cid": cid})
    cds.refresh_store_rows(c.cursor(), cid)
    c.commit()
    assert eq.orphan_sync(c, [cid]) == {"checked": 1, "companies": []}

    rewrite = (
        "with gone as (delete from analytics.canonical_fact where company_id = %(cid)s returning *) "
        "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
        "select company_id, canonical_concept_id, period_id, value, source_fact_ids from gone"
    )
    c.execute(rewrite, {"cid": cid})
    c.commit()
    key = f"{eq.ORPHAN_PREFIX}{cid}"
    row = "select closed_at is null, cells_affected, reopened_count from ops.exception_queue where idempotency_key = %s"
    assert eq.orphan_sync(c)["companies"] == [cid]  # None: every company
    assert c.execute(row, (key,)).fetchone() == (True, 4, 0)

    c.execute(
        "update analytics.cell_display_state d set canonical_fact_id = f.id from analytics.canonical_fact f, "
        "analytics.canonical_concept k, core.period p where d.company_id = %s and d.display = 'SHOWN_VALUE' "
        "and f.company_id = d.company_id and k.id = f.canonical_concept_id and k.name = d.data_point "
        "and p.id = f.period_id and p.end_date = d.period_end",
        (cid,),
    )
    cds.refresh_store_rows(c.cursor(), cid)
    c.commit()
    assert eq.orphan_sync(c, [cid])["companies"] == []
    assert c.execute(row, (key,)).fetchone()[0] is False

    c.execute(rewrite, {"cid": cid})
    c.commit()
    assert eq.orphan_sync(c, [cid])["companies"] == [cid]
    assert c.execute(row, (key,)).fetchone() == (True, 4, 1)  # reopened, not left closed
