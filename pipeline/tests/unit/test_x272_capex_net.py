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

from scrooner_pipeline.common import print_rules
from scrooner_pipeline.common.print_rules import (
    CAPEX_NET_OF_DISPOSALS,
    capex_net_of_disposals,
    caption_sales,
)
from scrooner_pipeline.mapper import cell_rules, print_gates, resolve
from scrooner_pipeline.mapper.concept_fallback import resolve_capex_with_software
from scrooner_pipeline.mapper.derived_quarters import add_derived_quarters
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


AXP_10Q = "Purchase of premises and equipment, net of sales: 2022, $1; 2021, $41"
AXP_10K = (
    "Purchase of premises and equipment, net of sales: 2022, $1; 2021, $88; 2020, $1"
)


def test_caption_sales_by_year():
    assert caption_sales(AXP_10K, 2021) == (Decimal("88"), "")
    assert caption_sales("Purchases, net of sales: 2023, $1; 2022, nil", 2022) == (
        Decimal("0"),
        "",
    )
    assert caption_sales(AXP_10K, 2019) is None
    assert (
        caption_sales(
            "Capital expenditures, net of non-cash of $46 in fiscal 2013, 2012", 2013
        )
        is None
    )


def _lane_capex(*investing):
    """The quarter lane (scripts/slot_records/cf_da_capex_variants, also the FSN store detector) on one column."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "scripts/slot_records"))
    import cf_da_capex_variants as lane

    rows = [
        (
            "NetCashProvidedByUsedInOperatingActivities",
            "Net cash used in operating activities",
            "-5464679",
        ),
        *investing,
        (
            "NetCashProvidedByUsedInInvestingActivities",
            "Net cash from investing activities",
            "3117858",
        ),
    ]
    face = [
        {
            "stmt": "CF",
            "report": 5,
            "line": i,
            "tag": t,
            "plabel": label,
            "negating": False,
            "custom": False,
        }
        for i, (t, label, _) in enumerate(rows, 1)
    ]
    f = {
        "adsh": "a",
        "ticker": "NXT",
        "cik": "1009922",
        "form": "10-K",
        "face": face,
        "cal": [],
        "values": {"20171231|4": {t: v for t, _, v in rows}},
    }
    return next(
        c for c in lane.evaluate("1009922", "20171231", 4, f) if c["family"] == "capex"
    )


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
        self.unit = self.one(
            "insert into core.unit (unit_name) values ('USD_x272') returning id"
        )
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
        return self.one(
            "select id from analytics.canonical_concept where name=%s", name
        )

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
        concept = self.one(
            "select id from core.concept where taxonomy='us-gaap' and tag=%s", tag
        )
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
    world.line(
        fsn,
        "ProceedsFromSaleOfPropertyPlantAndEquipment",
        "Proceeds from sale of property and equipment",
        2,
    )
    world.fact(core, period, PPE, "900")
    served, stats = world.resolve()
    assert served == {date(2017, 12, 31): Decimal("900")}
    assert "capex_net_of_disposals" not in stats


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


@pytest.mark.integration
def test_element_label_is_not_a_caption_rdn(world):
    """RDN 0000890926-21-000092: the page prints 'Purchases of property and equipment', FSN stores the element label."""
    core, fsn = world.filing("0000890926-21-000092")
    period = world.period(2017)
    world.line(fsn, PPE, "Payments for (Proceeds from) Productive Assets", 1)
    world.fact(core, period, PPE, "10594")
    served, stats = world.resolve()
    assert served == {date(2017, 12, 31): Decimal("10594")}
    assert "capex_net_of_disposals" not in stats


@pytest.fixture
def derived_on(monkeypatch):
    monkeypatch.setattr(print_gates, "CAPEX_NET_SERVE_DERIVED", True)


class _Capex:
    """Filings of one company as FSN stores them, gated through the tag-map write point."""

    def __init__(self, world, year=2022):
        self.w, self.year = world, year

    def filing(self, accession, fp, caption, values, fye="1231", tag=PPE):
        """values: {(year, quarters): net}; returns the fsn filing id."""
        _, fsn = self.w.filing(accession)
        self.w.conn.execute(
            "update fsn.filing set fp=%s, fye=%s where id=%s", (fp, fye, fsn)
        )
        tag_id = self.w.line(fsn, tag, caption, 2, report=8)
        self.ids = {k: self.value(fsn, tag_id, k, v) for k, v in values.items()}
        return fsn

    def value(self, fsn, tag_id, key, value):
        year, qtrs = key
        month = 12 if qtrs == 4 else 3 * qtrs
        end = date(year, month, 31 if month in (3, 12) else 30)
        return self.w.one(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx, dcml) "
            "values (%s,%s,%s,%s,%s,'USD',0,%s,0,-6) returning id",
            fsn,
            self.w.co,
            tag_id,
            end,
            qtrs,
            Decimal(value) * 10**6,
        )

    def other(
        self, fsn, tag, caption, key, value, line=1, report=9, stmt="CF", inpth=True
    ):
        tag_id = self.w.line(fsn, tag, caption, line, report=report, stmt=stmt)
        self.w.conn.execute(
            "update fsn.line set inpth=%s where filing_id=%s and report=%s and line=%s",
            (inpth, fsn, report, line),
        )
        return self.value(fsn, tag_id, key, value)

    def gate(self, start, end, value, value_ids):
        period = self.w.one(
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') "
            "returning id",
            self.w.co,
            start,
            end,
        )
        cells = [
            {
                "canonical_concept_id": self.w.capex,
                "period_id": period,
                "value": Decimal(value) * 10**6,
                "source_fact_ids": [],
                "source_value_ids": value_ids,
                "value_source": "fsn_xbrl",
            }
        ]
        stats = {"held": [], "blanks": []}
        for _ in range(
            2
        ):  # the write path runs the gate twice: the second pass changes nothing
            apply_print_gates(
                self.w.conn,
                self.w.co,
                cells,
                stats,
                {period: (start, end, "duration")},
                {self.w.capex: ("capex", "cash_flow")},
                lambda *_: "fy",
                "t.r@1",
            )
        return (cells[0]["value"] / 10**6, cells[0]) if cells else (None, None)


YEAR = (date(2022, 1, 1), date(2022, 12, 31))
Q4 = (date(2022, 10, 1), date(2022, 12, 31))
SALES = "ProceedsFromSaleOfPropertyPlantAndEquipment"


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_axp_year_and_derived_q4(world):
    """Stored FSN figures of 0000004962-23-000006 (10-K) and 0000004962-22-000054 (10-Q, nine months)."""
    c = _Capex(world)
    c.filing("0000004962-23-000006", "FY", AXP_10K, {(2022, 4): 1855})
    fy = c.ids[(2022, 4)]
    c.filing("0000004962-22-000054", "Q3", AXP_10Q, {(2022, 3): 1342})
    m9 = c.ids[(2022, 3)]
    value, cell = c.gate(*YEAR, 1855, [fy])
    assert value == 1856 and cell["value_source"] == "derived_not_printed"
    assert "0000004962-23-000006 caption" in cell["serve_note"]
    value, cell = c.gate(*Q4, 513, [fy, m9])  # (1855 + 1) - (1342 + 1), not 513 + 1
    assert value == 513 and cell["value_source"] == "derived_quarter"
    assert (
        "0000004962-22-000054" in cell["serve_note"]
        and "0000004962-23-000006" in cell["serve_note"]
    )


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_quarter_takes_each_periods_own_sales(world):
    c = _Capex(world)
    c.filing(
        "x-k", "FY", "Purchase of premises, net of sales: 2022, $10", {(2022, 4): 1855}
    )
    fy = c.ids[(2022, 4)]
    c.filing(
        "x-q", "Q3", "Purchase of premises, net of sales: 2022, $4", {(2022, 3): 1342}
    )
    assert c.gate(*Q4, 513, [fy, c.ids[(2022, 3)]])[0] == 519


@pytest.mark.integration
@pytest.mark.parametrize(
    "nine_month_caption",
    [
        "Purchase of premises, net of sales",  # no amount: an annual amount is never added to a quarter
        "Purchase of premises, net of sales: 2021, $4",  # a different year only
    ],
)
@pytest.mark.usefixtures("derived_on")
def test_quarter_holds_when_one_input_has_no_sales(world, nine_month_caption):
    c = _Capex(world)
    c.filing("x-k", "FY", AXP_10K, {(2022, 4): 1855})
    fy = c.ids[(2022, 4)]
    c.filing("x-q", "Q3", nine_month_caption, {(2022, 3): 1342})
    assert c.gate(*Q4, 513, [fy, c.ids[(2022, 3)]]) == (None, None)


@pytest.mark.integration
@pytest.mark.parametrize(
    "caption,net,fye",
    [
        (
            "Purchase of premises, net of sales: 2021, $41",
            700,
            "1231",
        ),  # a different year only
        (
            "Purchase of premises, net of sales: 2022, $(5)",
            700,
            "1231",
        ),  # opposite sign
        (
            "Purchase of premises, net of sales: 2022, $5",
            -700,
            "1231",
        ),  # an inflow larger than the sales
        (
            "Purchase of premises, net of sales: 2022, $5",
            700,
            "0630",
        ),  # the year cannot be tied to the period
    ],
)
@pytest.mark.usefixtures("derived_on")
def test_caption_amount_that_cannot_be_used_holds(world, caption, net, fye):
    c = _Capex(world)
    c.filing("x-k", "FY", caption, {(2022, 4): net}, fye=fye)
    assert c.gate(*YEAR, net, [c.ids[(2022, 4)]]) == (None, None)


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_a_year_to_date_caption_amount_is_not_applied_to_another_length(world):
    """A third-quarter report's caption states nine-month sales; its twelve-month column gets none of them."""
    c = _Capex(world)
    c.filing(
        "x-q", "Q3", "Purchase of premises, net of sales: 2022, $5", {(2022, 4): 700}
    )
    assert c.gate(*YEAR, 700, [c.ids[(2022, 4)]]) == (None, None)


@pytest.mark.integration
@pytest.mark.parametrize(
    "tag,caption",
    [
        # OMER 0001285819-15-000003: a non-cash grant line, not a purchase
        (
            "ReductionX",
            "Reduction of equipment cost basis due to assets purchased with grant funding",
        ),
        # FLG 0001193125-19-289779: a non-cash disclosure below the statement, not proceeds
        ("NoncashX", "Dispositions of premises and equipment"),
    ],
)
@pytest.mark.usefixtures("derived_on")
def test_a_supplemental_line_that_is_neither_purchases_nor_proceeds_holds(
    world, tag, caption
):
    c = _Capex(world)
    fsn = c.filing("x-k", "FY", "Purchases of property, net of sales", {(2022, 4): 700})
    c.other(fsn, tag, caption, (2022, 4), 800)
    assert c.gate(*YEAR, 700, [c.ids[(2022, 4)]]) == (None, None)


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_parenthetical_sale_proceeds_are_added(world):
    c = _Capex(world)
    fsn = c.filing("x-k", "FY", "Purchases of property, net of sales", {(2022, 4): 700})
    c.other(fsn, SALES, "Sales of premises and equipment", (2022, 4), 30)
    value, cell = c.gate(*YEAR, 700, [c.ids[(2022, 4)]])
    assert value == 730 and "note 730" in cell["serve_note"]


@pytest.mark.integration
def test_printed_gross_purchases_are_served_and_cited(world):
    c = _Capex(world)
    fsn = c.filing("x-k", "FY", "Purchases of property, net of sales", {(2022, 4): 700})
    gross = c.other(
        fsn,
        "ExpenditureX",
        "Purchases of property and equipment",
        (2022, 4),
        760,
        report=30,
        stmt="UN",
        inpth=False,
    )
    world.conn.execute(
        "insert into fsn.report (filing_id, report, shortname) values (%s, 30, 'Property and Equipment')",
        (fsn,),
    )
    value, cell = c.gate(*YEAR, 700, [c.ids[(2022, 4)]])
    assert (
        value == 760
        and cell["source_value_ids"] == [gross]
        and cell["value_source"] == "fsn_xbrl"
    )


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_fsi_note_equal_to_the_net_line_with_a_gain_on_sale_holds(world):
    """FSI nine months to 2016-09-30 (0001654954-17-010613): segment expenditures equal the net line."""
    c = _Capex(world)
    fsn = c.filing(
        "0001654954-17-010613",
        "Q3",
        "Sale (purchase) of property and equipment",
        {(2016, 3): 101762},
    )
    c.other(
        fsn,
        "GainOnSale",
        "Gain on sale of equipment",
        (2016, 3),
        5,
        report=4,
        stmt="IS",
        inpth=False,
    )
    c.other(
        fsn,
        "PaymentsToAcquireProductiveAssets",
        "Purchases of property and equipment",
        (2016, 3),
        101762,
        report=8,
        line=3,
        inpth=False,
    )
    assert c.gate(date(2016, 1, 1), date(2016, 9, 30), 101762, [c.ids[(2016, 3)]]) == (
        None,
        None,
    )


@pytest.mark.integration
def test_by_default_a_derived_gross_figure_is_held(world):
    """Landing ruling: with the switch off the AXP year and fourth quarter hold, like the resolver lanes."""
    assert print_gates.CAPEX_NET_SERVE_DERIVED is False
    c = _Capex(world)
    c.filing("0000004962-23-000006", "FY", AXP_10K, {(2022, 4): 1855})
    fy = c.ids[(2022, 4)]
    c.filing("0000004962-22-000054", "Q3", AXP_10Q, {(2022, 3): 1342})
    assert c.gate(*YEAR, 1855, [fy]) == (None, None)
    assert c.gate(*Q4, 513, [fy, c.ids[(2022, 3)]]) == (None, None)


def test_a_quarter_with_a_held_input_carries_the_reason():
    periods = {
        1: (date(2022, 1, 1), date(2022, 9, 30), "duration"),
        2: (date(2022, 1, 1), date(2022, 12, 31), "duration"),
        3: (date(2022, 10, 1), date(2022, 12, 31), "duration"),
    }
    reason = print_rules.CAPEX_NET_OF_DISPOSALS
    stats = {
        "held": [
            {"canonical_concept_id": 7, "period_id": p, "reason": reason}
            for p in (1, 2)
        ],
        "blanks": [],
    }
    cells: list[dict] = []
    add_derived_quarters(cells, stats, {7: ("capex", "cash_flow")}, periods)
    assert not cells
    assert [(b["period_id"], b["reason_code"]) for b in stats["blanks"]] == [(3, reason)]
