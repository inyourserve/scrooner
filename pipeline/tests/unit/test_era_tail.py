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
        # the 10-Q's fact stops being authoritative: the rebuild cannot produce that quarter any more
        conn.execute(
            "update core.fact set is_authoritative = false where company_id = %s and value = 110",
            (c.db.co,),
        )
        with pytest.raises(ctm.ReplaceWouldDropPeriods, match="2026-03-31:1"):
            c.resolve()
        assert c.served() == before
