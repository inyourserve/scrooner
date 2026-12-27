"""X272. A line that nets property sales against purchases is never capex.

Real case: NXT Energy Solutions (CIK 1009922), filing 0001654954-19-005027, cash flow statement (R5): 'Proceeds from
sale / purchase of property & equipment, net' (10,006) 3,133,532 (89,702) for FY2018/2017/2016, tagged
PaymentsToAcquirePropertyPlantAndEquipment; no note prints a purchase amount. FY2017 was served as capex -3,133,532.
The note-purchase case below is SYNTHETIC (stored shape of a net face line beside a purchase element in a note)."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common.print_rules import (
    CAPEX_NET_OF_DISPOSALS,
    capex_net_of_disposals,
    separate_purchase_amount,
)
from scrooner_pipeline.mapper import cell_rules, resolve
from scrooner_pipeline.mapper.concept_fallback import resolve_capex_with_software
from scrooner_pipeline.mapper.print_gates import apply_print_gates

PPE = "PaymentsToAcquirePropertyPlantAndEquipment"
PRODUCTIVE = "PaymentsToAcquireProductiveAssets"
NXT_CAPTION = "Proceeds from sale / purchase of property & equipment, net"


@pytest.mark.parametrize(
    "caption",
    [
        NXT_CAPTION,
        "Purchases of property and equipment, net of proceeds from sales",
        "(Purchases) sales of property and equipment, net",
        "Acquisition and disposal of property and equipment",
        "Additions to property, plant and equipment, net of disposals",
        "Capital expenditures, net of proceeds from disposals",
        "Premises, equipment, and software, net of disposals",
    ],
)
def test_combined_captions(caption):
    assert capex_net_of_disposals(caption)


@pytest.mark.parametrize(
    "caption",
    [
        "Purchases of property and equipment",
        "Proceeds from sale of property and equipment",
        "Capital expenditures, net",
        "Capital expenditures, net of flight equipment purchase deposit returns",
        "Purchases of property and equipment, net of trades",
        "Purchases of property, plant and equipment, net of grant proceeds (see Note 7)",
        "Purchases of equipment held for sale",
        "Proceeds from sale of property acquired in foreclosure",
        "Proceeds from sales of acquired property and equipment",
        "Purchases of property and equipment financed by proceeds from borrowings",
        None,
    ],
)
def test_separate_captions(caption):
    assert not capex_net_of_disposals(caption)


def test_a_purchase_amount_printed_apart():
    one = (PRODUCTIVE, Decimal("500"), "Purchases of property and equipment")
    assert separate_purchase_amount([one]) == (PRODUCTIVE, Decimal("500"))
    assert separate_purchase_amount([(PRODUCTIVE, Decimal("500"), NXT_CAPTION)]) is None
    assert separate_purchase_amount([one, (PPE, Decimal("400"), "")]) is None


def _lane_capex(*investing):
    """The quarter lane (scripts/slot_records/cf_da_capex_variants, also the FSN store detector) on one column."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "scripts/slot_records"))
    import cf_da_capex_variants as lane

    rows = [
        ("NetCashProvidedByUsedInOperatingActivities", "Net cash used in operating activities", "-5464679"),
        *investing,
        ("NetCashProvidedByUsedInInvestingActivities", "Net cash from investing activities", "3117858"),
    ]
    face = [
        {"stmt": "CF", "report": 5, "line": i, "tag": t, "plabel": label, "negating": False, "custom": False}
        for i, (t, label, _) in enumerate(rows, 1)
    ]
    f = {
        "adsh": "a", "ticker": "NXT", "cik": "1009922", "form": "10-K", "face": face, "cal": [],
        "values": {"20171231|4": {t: v for t, _, v in rows}},
    }
    return next(c for c in lane.evaluate("1009922", "20171231", 4, f) if c["family"] == "capex")


def test_quarter_lane_holds_the_net_line():
    c = _lane_capex((PPE, NXT_CAPTION, "-3133532"))
    assert c["interim"] is None and c["interim_reason"] == CAPEX_NET_OF_DISPOSALS


def test_quarter_lane_keeps_a_separate_purchase_line():
    c = _lane_capex((PPE, "Purchases of property and equipment", "900"))
    assert c["interim"] == "900"


def test_the_hold_is_registered_for_the_display_gate():
    assert CAPEX_NET_OF_DISPOSALS in cell_rules.HELD_REASONS


class _World:
    def __init__(self, conn, cik="1009922"):
        self.conn, self.cik = conn, cik
        self.co = self.one(
            "insert into core.company (cik, company_name) values (%s,'t') returning id",
            cik,
        )
        self.raw = self.one(
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) "
            "values (%s,'u',%s,'p',200) returning id",
            cik,
            cik,
        )
        self.unit = self.one("insert into core.unit (unit_name) values ('USD_x272') returning id")
        self.capex = self.concept("capex")
        self.resolved = self.concept("capex_resolved")

    def one(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()[0]

    def concept(self, name):
        self.conn.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) "
            "values (%s,'cash_flow','first_match') on conflict do nothing",
            (name,),
        )
        return self.one("select id from analytics.canonical_concept where name=%s", name)

    def filing(self, accession):
        core = self.one(
            "insert into core.filing (company_id, accession_number, form, filing_date) "
            "values (%s,%s,'10-K','2019-05-01') returning id",
            self.co,
            accession,
        )
        fsn = self.one(
            "insert into fsn.filing (accession, company_id, cik, form, filed, fsn_set) "
            "values (%s,%s,%s,'10-K','2019-05-01','t') returning id",
            accession,
            self.co,
            self.cik,
        )
        return core, fsn

    def period(self, year):
        return self.one(
            "insert into core.period (company_id, start_date, end_date, period_type, fiscal_year, fiscal_period) "
            "values (%s,%s,%s,'duration',%s,'FY') returning id",
            self.co,
            date(year, 1, 1),
            date(year, 12, 31),
            year,
        )

    def line(self, fsn, tag, label, line, report=5, stmt="CF"):
        self.conn.execute(
            "insert into fsn.tag (tag, version) values (%s,'2018') on conflict do nothing",
            (tag,),
        )
        tag_id = self.one("select id from fsn.tag where tag=%s and version='2018'", tag)
        self.conn.execute(
            "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
            "values (%s,%s,%s,%s,false,%s,%s,false)",
            (fsn, report, line, stmt, tag_id, label),
        )
        return tag_id

    def fsn_value(self, fsn, tag_id, value):
        return self.one(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx) "
            "values (%s,%s,%s,'2017-12-31',4,'USD',0,%s,0) returning id",
            fsn,
            self.co,
            tag_id,
            Decimal(value),
        )

    def fact(self, core, period, tag, value):
        self.conn.execute(
            "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) on conflict do nothing",
            (tag,),
        )
        concept = self.one("select id from core.concept where taxonomy='us-gaap' and tag=%s", tag)
        if tag == PPE:
            self.conn.execute(
                "insert into analytics.concept_mapping (canonical_concept_id, concept_id, priority, confidence) "
                "values (%s,%s,1,'approved') on conflict do nothing",
                (self.capex, concept),
            )
        return concept, self.one(
            "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, "
            "raw_object_id) values (%s,%s,%s,%s,%s,%s,true,%s) returning id",
            self.co,
            concept,
            self.unit,
            period,
            core,
            Decimal(value),
            self.raw,
        )

    def resolve(self):
        mapping = resolve._load_concept_mappings(self.conn)
        stats = resolve.resolve_for_company(
            self.conn, self.co, mapping, {self.capex}, {self.capex, self.resolved}
        )
        return self.served("capex"), stats

    def served(self, name):
        return dict(
            self.conn.execute(
                "select p.end_date, f.value from analytics.canonical_fact f "
                "join core.period p on p.id = f.period_id join analytics.canonical_concept c "
                "on c.id = f.canonical_concept_id where f.company_id=%s and c.name=%s",
                (self.co, name),
            ).fetchall()
        )


@pytest.fixture
def world(isolated_database_url, monkeypatch):
    with psycopg.connect(isolated_database_url) as conn:
        monkeypatch.setattr(conn, "commit", lambda: None)  # nothing outlives the test
        yield _World(conn)
        conn.rollback()


@pytest.mark.integration
def test_nxt_net_line_holds(world):
    core, fsn = world.filing("0001654954-19-005027")
    period = world.period(2017)
    world.line(fsn, PPE, NXT_CAPTION, 1)
    world.fact(core, period, PPE, "-3133532")
    served, stats = world.resolve()
    assert served == {}
    assert stats["capex_net_of_disposals"] == 1


@pytest.mark.integration
def test_separate_purchase_line_keeps_serving(world):
    core, fsn = world.filing("x272-separate")
    period = world.period(2017)
    world.line(fsn, PPE, "Purchases of property and equipment", 1)
    world.line(fsn, "ProceedsFromSaleOfPropertyPlantAndEquipment", "Proceeds from sale of property and equipment", 2)
    world.fact(core, period, PPE, "900")
    served, stats = world.resolve()
    assert served == {date(2017, 12, 31): Decimal("900")}
    assert "capex_net_of_disposals" not in stats


@pytest.mark.integration
def test_note_purchase_amount_is_served_and_keeps_its_source(world):
    """SYNTHETIC shape."""
    core, fsn = world.filing("x272-note")
    period = world.period(2017)
    world.line(fsn, PPE, "Purchases of property and equipment, net of proceeds from sales", 1)
    tag_id = world.line(fsn, PRODUCTIVE, "Purchases of property and equipment", 1, report=30, stmt="UN")
    value_id = world.fsn_value(fsn, tag_id, "1000")
    world.fact(core, period, PPE, "700")
    served, _ = world.resolve()
    assert served == {date(2017, 12, 31): Decimal("1000")}
    resolve_capex_with_software(world.conn)
    assert world.conn.execute(
        "select f.value, f.source_value_ids from analytics.canonical_fact f "
        "where f.company_id=%s and f.canonical_concept_id=%s",
        (world.co, world.resolved),
    ).fetchall() == [(Decimal("1000"), [value_id])]


@pytest.mark.integration
def test_tag_map_write_point_holds_with_the_reason(world):
    core, fsn = world.filing("0001654954-19-005027")
    period = world.period(2017)
    world.line(fsn, PPE, NXT_CAPTION, 1)
    _, fact_id = world.fact(core, period, PPE, "-3133532")
    cells = [
        {
            "canonical_concept_id": world.capex,
            "period_id": period,
            "value": Decimal("-3133532"),
            "source_fact_ids": [fact_id],
            "source_value_ids": [],
        }
    ]
    stats = {"held": [], "blanks": []}
    apply_print_gates(
        world.conn,
        world.co,
        cells,
        stats,
        {period: (date(2017, 1, 1), date(2017, 12, 31), "duration")},
        {world.capex: ("capex", "cash_flow")},
        lambda *_: "fy",
        "t.r@1",
    )
    assert cells == []
    assert [b["reason_code"] for b in stats["blanks"]] == [CAPEX_NET_OF_DISPOSALS]
    assert stats["capex_net_held"] == 1
