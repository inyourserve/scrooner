"""The tag-map write and the quarters filed after the last 10-K (2026-12-27): eras cover them, and a replace-style
write never deletes a period it does not rebuild."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg
import pytest

from scrooner_pipeline.common.era_tail import tail_era_to
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import derived_vintage
from scrooner_pipeline.proof import shown

from test_x262_print_gates import _Db

FY_END, Q1_END = date(2025, 12, 31), date(2026, 3, 31)
BOUNDS = (FY_END, Q1_END)


@pytest.fixture(autouse=True)
def _no_committed_resolver_rows(monkeypatch, tmp_path):
    # the committed resolver files are not these tests' input (and reading them downloads the set from Storage)
    monkeypatch.setenv("SCROONER_STRUCTURAL_RESOLVER", str(tmp_path))
    monkeypatch.setattr(derived_vintage, "load", lambda cik: derived_vintage.Source())


def test_only_the_era_holding_the_last_annual_period_is_extended():
    args = (date(2015, 1, 1), FY_END, BOUNDS)
    assert tail_era_to("concept", *args) == Q1_END
    # a status row is a claim about filings that were read: never carried to an unread one
    assert tail_era_to("not_presented", *args) == FY_END
    # an era the company left years ago stays closed
    old = date(2019, 12, 31)
    assert tail_era_to("concept", date(2015, 1, 1), old, BOUNDS) == old
    assert tail_era_to("concept", date(2015, 1, 1), None, BOUNDS) is None
    assert tail_era_to("concept", date(2015, 1, 1), FY_END, None) == FY_END


class _Company:
    def __init__(self, conn):
        self.db = _Db(conn, "0000000990")
        self.conn = conn
        self.concept = self.db.concept("tail_revenue", "income_statement")
        self.db.map_row(
            "Revenues", "IS", self.concept, era=("2015-01-01", "2025-12-31")
        )
        self.db.fact(
            "Revenues", "2025-01-01", "2025-12-31", "400",
            "0000000990-26-000001", "10-K", "2026-02-15",
        )  # fmt: skip
        self.db.fact(
            "Revenues", "2026-01-01", "2026-03-31", "110",
            "0000000990-26-000002", "10-Q", "2026-05-01",
        )  # fmt: skip
        conn.execute(
            "update core.filing set period_of_report = case when form = '10-K' then %s::date else %s::date end "
            "where company_id = %s",
            (FY_END, Q1_END, self.db.co),
        )

    def resolve(self):
        ctm.resolve_for_company(
            self.conn,
            self.db.co,
            {self.concept},
            ctm.load_concept_info(self.conn),
            run_id=str(self.db.run),
            commit=False,
        )

    def served(self):
        return dict(
            self.conn.execute(
                "select p.end_date, f.value from analytics.canonical_fact f join core.period p on p.id = f.period_id "
                "where f.company_id = %s",
                (self.db.co,),
            ).fetchall()
        )


@pytest.mark.integration
def test_the_quarter_filed_after_the_last_10k_is_written_and_claimed(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        c = _Company(conn)
        c.resolve()
        assert c.served() == {FY_END: Decimal(400), Q1_END: Decimal(110)}
        # the proof reads the same era, so the new cell has a claim
        assert [r[8] for r in shown.load_map_rows(conn, c.db.co)] == [Q1_END]


@pytest.mark.integration
def test_a_replace_write_never_deletes_a_period_it_cannot_rebuild(
    isolated_database_url,
):
    with psycopg.connect(isolated_database_url) as conn:
        c = _Company(conn)
        c.resolve()
        before = c.served()
        # the 10-Q's fact is gone: the rebuild cannot produce that quarter any more, and nothing explains why
        conn.execute(
            "delete from core.fact where company_id = %s and value = 110", (c.db.co,)
        )
        with pytest.raises(ctm.ReplaceWouldDropPeriods, match="2026-03-31:1"):
            c.resolve()
        assert c.served() == before


def test_a_held_row_counts_only_when_the_hold_wrote_its_reason():
    periods = {7: (FY_END, FY_END, "instant")}
    old, row = {(1, 7)}, {"canonical_concept_id": 1, "period_id": 7}
    ctm.assert_replace_keeps_periods(9, old, [], [row], [row], periods)
    # held with no reason row (a year-to-date column), or a reason no hold produced: the row would just vanish
    for blanks, held in (([], [row]), ([row], [])):
        with pytest.raises(ctm.ReplaceWouldDropPeriods):
            ctm.assert_replace_keeps_periods(9, old, [], blanks, held, periods)


@pytest.mark.integration
def test_a_period_x272_newly_holds_is_written_as_a_held_row(isolated_database_url):
    tag = "PaymentsToAcquirePropertyPlantAndEquipment"
    accession = "0000000990-26-000001"
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000991")
        capex = db.concept("capex", "cash_flow")
        db.map_row(tag, "CF", capex, era=("2015-01-01", "2025-12-31"))
        db.fact(tag, "2025-01-01", "2025-12-31", "900", accession, "10-K", "2026-02-15")
        c = _Company.__new__(_Company)
        c.db, c.conn, c.concept = db, conn, capex
        c.resolve()
        assert c.served() == {FY_END: Decimal(900)}
        # the filing is now in the FSN store and its printed line nets sales against purchases
        fid = db.fsn_filing(accession, "10-K", "2026-02-15")
        conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel) "
            "values (%s,5,1,'CF',false,%s,%s)",
            (
                fid,
                db.tag(tag),
                "Purchases of property and equipment, net of proceeds from sales",
            ),
        )
        db.value(fid, tag, "2025-12-31", 4, "900")
        c.resolve()
        assert c.served() == {}
        assert conn.execute(
            "select period_end, state, reason_code from analytics.cell_blank_reason "
            "where company_id = %s and data_point_name = 'capex'",
            (db.co,),
        ).fetchall() == [(FY_END, "defect", "capex_net_of_disposals")]


@pytest.mark.integration
def test_a_cell_whose_fact_lost_authority_is_re_cited_or_held(isolated_database_url):
    cited = (
        "select p.end_date, f.is_authoritative, fl.accession_number from analytics.canonical_fact cf "
        "join core.period p on p.id = cf.period_id join core.fact f on f.id = any(cf.source_fact_ids) "
        "join core.filing fl on fl.id = f.filing_id where cf.company_id = %s order by 1"
    )
    with psycopg.connect(isolated_database_url) as conn:
        c = _Company(conn)
        c.resolve()
        # the year's authority moves to a later filing's copy of the same number; the quarter keeps no authoritative copy
        conn.execute(
            "update core.fact set is_authoritative = false where company_id = %s",
            (c.db.co,),
        )
        c.db.fact(
            "Revenues", "2025-01-01", "2025-12-31", "400",
            "0000000990-26-000003", "10-K/A", "2026-06-01",
        )  # fmt: skip
        conn.execute(
            "update core.filing set period_of_report = %s where accession_number = '0000000990-26-000003'",
            (FY_END,),
        )
        c.resolve()
        assert conn.execute(cited, (c.db.co,)).fetchall() == [
            (FY_END, True, "0000000990-26-000003")
        ]
        assert conn.execute(
            "select period_end, reason_code from analytics.cell_blank_reason where company_id = %s",
            (c.db.co,),
        ).fetchall() == [(Q1_END, "no_authoritative_fact")]
