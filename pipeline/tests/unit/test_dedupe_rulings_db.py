"""Dhairya's dedupe rulings of 2026-12-27, on a migrated scratch database. Values follow MRVL (company 2683): cost of
revenue Q3 2021 printed 623,425,000 in its own filing and 623,400,000 (decimals -5) in a later one."""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import psycopg
import pytest

from scrooner_pipeline.normalizer import dedupe
from scrooner_pipeline.normalizer.matching_copies import values_agree
from scrooner_pipeline.normalizer.restatements import supersede_facts_for_company

END = date(2020, 10, 31)


class Company:
    """One company with one cost-of-revenue quarter; add() files one copy of it."""

    def __init__(self, conn, cik):
        self.conn, self.cik, self.ids, self.filings = conn, cik, {}, {}
        self.id = self._one(
            "insert into core.company (cik, company_name) values (%s, 'T') returning id",
            cik,
        )
        conn.execute(
            "insert into core.unit (unit_name) values ('usd') on conflict do nothing"
        )
        self.unit = self._one("select id from core.unit where unit_name = 'usd'")
        conn.execute(
            "insert into core.concept (taxonomy, tag) values ('us-gaap', 'CostOfRevenue') on conflict do nothing"
        )
        self.concept = self._one(
            "select id from core.concept where tag = 'CostOfRevenue'"
        )
        self.period = self._one(
            "insert into core.period (company_id, start_date, end_date, period_type) "
            "values (%s, '2020-08-02', %s, 'duration') returning id", self.id, END)  # fmt: skip
        self.raw = self._one(
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) "
            "values (%s, 'u', 'h', %s, 200) returning id", cik, f"raw/{cik}")  # fmt: skip

    def _one(self, sql, *a):
        return self.conn.execute(sql, a).fetchone()[0]

    def add(self, name, value, filed, *, dcml=None, form="10-Q", por=END, auth=True):
        accn = f"{self.cik}-{name}"
        filing = self._one(
            "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report, is_amendment) "
            "values (%s, %s, %s, %s, %s, %s) returning id",
            self.id, accn, form, filed, por, form.endswith("/A"))  # fmt: skip
        self.filings[name] = filing
        self.ids[name] = self._one(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, "
            "raw_object_id) values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
            self.id, self.concept, self.unit, self.period, filing, value, auth, self.raw)  # fmt: skip
        if dcml is not None:
            conn = self.conn
            conn.execute(
                "insert into fsn.tag (tag, version) values ('CostOfRevenue', 'us-gaap/2020') on conflict do nothing"
            )
            tag = self._one(
                "select id from fsn.tag where tag = 'CostOfRevenue' limit 1"
            )
            fsn = self._one(
                "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) "
                "values (%s, %s, %s, %s, %s, %s, 'test') returning id", accn, self.id, self.cik, form, por, filed)  # fmt: skip
            conn.execute(
                "insert into fsn.value (filing_id, tag_id, ddate, qtrs, uom, dim_id, value, dcml) "
                "values (%s, %s, %s, 1, 'USD', 0, %s, %s)", (fsn, tag, END, value, dcml))  # fmt: skip
        return self.ids[name]

    def promote(self, name, rule="latest_filed_tagmap_v2"):
        self.conn.execute(
            "insert into core.fact_conflict_resolution (fact_id, rule, group_size, value_min, value_max) "
            "values (%s, %s, 2, 0, 0)", (self.ids[name], rule))  # fmt: skip

    def dedupe(self):
        dedupe.resolve_authoritative_for_company(self.conn, self.id)
        return self.auth()

    def auth(self):
        self.conn.commit()
        back = {v: k for k, v in self.ids.items()}
        return sorted(back[r[0]] for r in self.conn.execute(
            "select id from core.fact where company_id = %s and is_authoritative", (self.id,)))  # fmt: skip


@pytest.fixture()
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        yield c


@pytest.mark.unit
def test_copies_agree_only_within_the_coarser_prints_own_decimals():
    mrvl = (D("623425000"), -3, D("623400000"), -5)
    assert values_agree(*mrvl) and values_agree(*mrvl[2:], *mrvl[:2])
    assert not values_agree(
        D("623425000"), -3, D("601000000"), -5
    )  # a real restatement
    assert not values_agree(
        D("623425000"), -3, D("623300000"), -5
    )  # just outside half of 100,000
    assert not values_agree(
        D("623425000"), None, D("623400000"), -5
    )  # decimals missing: exact only
    assert not values_agree(
        D("623425000"), -5, D("623400000"), -5
    )  # decimals the value contradicts
    assert not values_agree(
        D("1400000000"), -6, D("1000000000"), -9
    )  # one significant digit proves nothing
    assert values_agree(D("1.23"), 2, D("1.23"), None)


@pytest.mark.integration
def test_mrvl_rounding_the_latest_print_wins(conn):
    co = Company(conn, "0000000031")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 623400000, "2021-11-30", dcml=-5)
    assert co.dedupe() == ["next_year"]


@pytest.mark.integration
def test_a_restatement_outside_precision_takes_the_latest_print(conn):
    co = Company(conn, "0000000032")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 601000000, "2021-11-30", dcml=-5)
    assert co.dedupe() == ["next_year"]


@pytest.mark.integration
def test_a_recorded_promotion_survives_a_dedupe_rerun(conn):
    co = Company(conn, "0000000033")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 601000000, "2021-11-30", dcml=-5)
    co.promote("own")
    assert co.dedupe() == ["own"]  # without the record the later print would take over
    assert co.dedupe() == ["own"]


@pytest.mark.integration
def test_a_promotion_beats_the_latest_print_of_agreeing_copies(conn):
    co = Company(conn, "0000000034")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 623400000, "2021-11-30", dcml=-5)
    co.promote("own")
    assert co.dedupe() == ["own"]


@pytest.mark.integration
def test_a_demotion_marker_is_not_a_promotion(conn):
    co = Company(conn, "0000000035")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 601000000, "2021-11-30", dcml=-5)
    co.promote("own", "latest_filed_tagmap_v2:demoted_not_face_column_eligible")
    assert co.dedupe() == ["next_year"]


@pytest.mark.integration
def test_a_precision_promotion_does_not_outlive_the_latest_print_ruling(conn):
    co = Company(conn, "0000000042")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.add("next_year", 623400000, "2021-11-30", dcml=-5)
    co.promote("own", "precision_tagmap_v2")
    assert co.dedupe() == ["next_year"]


@pytest.mark.integration
def test_a_promotion_gives_way_to_a_later_filing_that_arrives_after_it_with_another_figure(
    conn,
):
    co = Company(conn, "0000000036")
    co.add("own", 623425000, "2020-12-07", dcml=-3)
    co.promote("own")
    conn.commit()  # the next copy's created_at (transaction time) is after resolved_at
    co.add("next_year", 601000000, "2021-11-30", dcml=-5)
    assert co.dedupe() == ["next_year"]


@pytest.mark.integration
def test_a_promotion_of_an_amended_original_gives_way_to_the_amendment(conn):
    co = Company(conn, "0000000037")
    co.add("own", 623425000, "2020-12-07")
    amend = co.add("amend", 601000000, "2021-01-15", form="10-Q/A")
    co.promote("own")
    conn.execute(
        "update core.fact set supersedes_fact_id = %s where id = %s",
        (co.ids["own"], amend),
    )
    assert "own" not in co.dedupe()


@pytest.mark.integration
def test_an_amendment_stands_in_its_originals_place_and_a_later_filing_beats_both(conn):
    co = Company(conn, "0000000038")
    co.add("own", 100000000, "2020-12-07")
    co.add("next_year", 100000000, "2021-11-30")
    co.add(
        "amend", 100000000, "2022-06-01", form="10-Q/A"
    )  # filed last, stands where "own" stood
    assert co.dedupe() == ["next_year"]
    alone = Company(conn, "0000000039")
    alone.add("own", 100000000, "2020-12-07")
    alone.add("amend", 100000000, "2022-06-01", form="10-Q/A")
    assert alone.dedupe() == ["amend"]


@pytest.mark.integration
@pytest.mark.parametrize("later", [False, True])
def test_restatements_promote_an_amendment_only_when_no_later_filing_prints_the_period(
    conn, later
):
    co = Company(conn, "0000000040" if later else "0000000041")
    co.add("own", 100000000, "2020-12-07")
    co.add("amend", 90000000, "2021-01-15", form="10-Q/A", auth=False)
    if later:
        co.add("next_year", 80000000, "2021-11-30")
    conn.execute(
        "update core.filing set amends_filing_id = %s where id = %s",
        (co.filings["own"], co.filings["amend"]),
    )
    assert co.dedupe() == (["next_year"] if later else ["amend"])
    supersede_facts_for_company(conn, co.id)
    assert co.auth() == (["next_year"] if later else ["amend"])
