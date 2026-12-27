"""X275. A line is capex only when its PRINTED caption is capex-type; the element never makes it capex.

Real cases, FILING-CHECKED 2026-12-27 (statement of cash flows, USD thousands unless said):
- InvenTrust (CIK 1307748) printed 'Other liabilities' / 'Other (assets) liabilities' tagged
  PaymentsForProceedsFromProductiveAssets and summed into capex; the capex lines are 'Capital expenditures and tenant
  improvements' and 'Investment in development projects'. In the older 10-Qs FSN stores only the element's label.
- Ambow 0001144204-18-021186 (RMB thousands): capex 640 came from 'Purchase of other non-current assets'."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
import test_x272_capex_net as x272
from scrooner_pipeline.common import printed_captions
from scrooner_pipeline.common.print_rules import (
    CAPEX_CAPTION_NOT_PURCHASE,
    CAPTION_UNREAD,
    CAPEX_NET_OF_DISPOSALS,
    capex_type_caption,
)
from scrooner_pipeline.mapper import cell_rules, print_gates
from scrooner_pipeline.mapper.print_gates import apply_print_gates

PPE = x272.PPE
world = x272.world  # the same company and filings
PRODUCTIVE = "PaymentsForProceedsFromProductiveAssets"
STANDARD = "Payments for (Proceeds from) Productive Assets"
IMPROVE = "PaymentsForCapitalImprovements"
IMPROVE_CAPTION = "Capital expenditures and tenant improvements"
DEVELOP = "PaymentsToDevelopRealEstateAssets"
DEVELOP_CAPTION = "Investment in development projects"


@pytest.mark.parametrize(
    "caption",
    [
        IMPROVE_CAPTION,
        DEVELOP_CAPTION,
        "Purchases of property and equipment",
        "Capital expenditures, net of sales",
        "Capitalized software development costs",
        "Property and equipment",
        "Capital spending",
        "Real estate improvements",
        "Construction in progress",
        "PP&E additions",
        "Payments to acquire fixed and intangible assets",
        "Purchase of tangible and intangible assets",
        "Cash paid for property and equipment",
        # a net line names a purchase beside the sale: X272 judges it, not X275
        "Net proceeds from sale and purchase of property and equipment",
    ],
)
def test_capex_type_captions(caption):
    assert capex_type_caption(caption)


@pytest.mark.parametrize(
    "caption",
    [
        "Other liabilities",
        "Other (assets) liabilities",
        "Other liabilities (assets)",
        "Other assets",
        "Purchase of other non-current assets",
        "Purchase of intangible assets",
        "Purchases of fixed maturities",
        "Proceeds from sale of property and equipment",
        "Dispositions of operating lease equipment",
        "Payments on finance lease obligations",
        "Principal payments on capital leases",
        "Investments in unconsolidated real estate joint ventures",
        "Return of capital from equity investments",
        None,
    ],
)
def test_captions_that_are_not_capex(caption):
    assert not capex_type_caption(caption)


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setattr(print_gates, "CAPEX_CAPTION_GATE", True)


@pytest.fixture
def derived_on(monkeypatch, gate_on):
    monkeypatch.setattr(print_gates, "CAPEX_CAPTION_SERVE_DERIVED", True)


def _filing(world, accession, lines, end, quarters):
    """lines: (element, caption stored in FSN, value[, heading line above it]). Returns the cited fsn.value ids."""
    _, fsn = world.filing(accession)
    ids = []
    for n, (tag, caption, value, *heading) in enumerate(lines, 1):
        if heading:
            head = world.line(fsn, f"Heading{n}Abstract", heading[0], 10 * n - 1)
            world.conn.execute("update fsn.tag set abstract=true where id=%s", (head,))
        tag_id = world.line(fsn, tag, caption, 10 * n)
        if caption == STANDARD:
            world.conn.execute(
                "update fsn.tag set tlabel=%s where id=%s", (STANDARD, tag_id)
            )
        ids.append(
            world.one(
                "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx) "
                "values (%s,%s,%s,%s,%s,'USD',0,%s,0) returning id",
                fsn,
                world.co,
                tag_id,
                end,
                quarters,
                Decimal(value),
            )
        )
    return ids


def _gate(world, start, end, value, value_ids):
    period = world.one(
        "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') "
        "returning id",
        world.co,
        start,
        end,
    )
    cells = [
        {
            "canonical_concept_id": world.resolved,
            "period_id": period,
            "value": Decimal(value),
            "source_fact_ids": [],
            "source_value_ids": list(value_ids),
            "value_source": "fsn_xbrl",
        }
    ]
    stats = {"held": [], "blanks": []}
    for _ in range(2):  # the write path runs the gates twice
        apply_print_gates(
            world.conn,
            world.co,
            cells,
            stats,
            {period: (start, end, "duration")},
            {world.resolved: ("capex_resolved", "cash_flow")},
            lambda *_: "fy",
            "t.r@1",
        )
    return (cells[0] if cells else None), stats


def _reasons(stats):
    return [b["reason_code"] for b in stats["blanks"]]


# (accession, months, period end, improvements, development, the other line's caption as stored, its value, capex)
IVT = [
    ("15-000012", 3, date(2015, 3, 31), 15336, 34624, STANDARD, -1064, 49960),
    ("15-000022", 9, date(2015, 9, 30), 21768, 85744, STANDARD, -2350, 107512),
    ("16-000059", 3, date(2016, 3, 31), 1091, 29003, STANDARD, 10481, 30094),
    ("15-000008", 12, date(2014, 12, 31), 66623, 108986, "Other liabilities (assets)", -16420, 175609),
    ("16-000031", 12, date(2015, 12, 31), 27192, 115686, "Other (assets) liabilities", 3176, 142878),
    ("16-000096", 6, date(2016, 6, 30), 3843, 50423, "Other (assets) liabilities", 11333, 54266),
    ("16-000120", 9, date(2016, 9, 30), 4200, 53077, "Other (assets) liabilities", 8911, 57277),
    ("18-000032", 12, date(2017, 12, 31), 15910, 3630, "Other assets", -10061, 19540),
    ("18-000075", 3, date(2018, 3, 31), 3171, 1022, "Other liabilities", 108, 4193),
    ("18-000092", 6, date(2018, 6, 30), 9433, 1650, "Other liabilities", -486, 11083),
    ("18-000114", 9, date(2018, 9, 30), 17636, 2028, "Other liabilities", 330, 19664),
    ("19-000025", 12, date(2018, 12, 31), 27233, 3796, "Other liabilities", -257, 31029),
]  # fmt: skip


def _ivt(world, case):
    accession, months, end, improve, develop, caption, other, _ = case
    ids = _filing(
        world,
        f"0001307748-{accession}",
        [
            (IMPROVE, IMPROVE_CAPTION, improve * 1000),
            (DEVELOP, DEVELOP_CAPTION, develop * 1000),
            (PRODUCTIVE, caption, other * 1000),
        ],
        end,
        months // 3,
    )
    start = date(end.year, 1, 1)
    return start, end, (improve + develop + other) * 1000, ids


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
@pytest.mark.parametrize("case", IVT, ids=[c[0] for c in IVT])
def test_ivt_serves_the_two_capex_lines(world, case):
    start, end, served, ids = _ivt(world, case)
    cell, stats = _gate(world, start, end, served, ids)
    assert cell["value"] == case[-1] * 1000
    assert cell["value_source"] == "derived_not_printed"
    assert cell["source_value_ids"] == ids[:2] and cell["source_fact_ids"] == []
    assert IMPROVE_CAPTION in cell["serve_note"]
    assert DEVELOP_CAPTION in cell["serve_note"]
    assert stats["capex_caption_derived"] == 1 and stats["blanks"] == []


@pytest.mark.integration
@pytest.mark.usefixtures("gate_on")
def test_derived_sum_is_held_until_switched_on(world):
    cell, stats = _gate(world, *_ivt(world, IVT[0]))
    assert cell is None
    assert _reasons(stats) == [CAPEX_CAPTION_NOT_PURCHASE]
    assert CAPEX_CAPTION_NOT_PURCHASE in cell_rules.HELD_REASONS


@pytest.mark.integration
def test_both_switches_are_off(world):
    assert print_gates.CAPEX_CAPTION_GATE is False
    assert print_gates.CAPEX_CAPTION_SERVE_DERIVED is False
    start, end, served, ids = _ivt(world, IVT[0])
    cell, stats = _gate(world, start, end, served, ids)
    assert cell["value"] == 48896000 and stats["blanks"] == []


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_derived_quarter_drops_the_line_from_both_filings(world):
    first = _filing(
        world,
        "x275-h1",
        [(IMPROVE, IMPROVE_CAPTION, 100), (PRODUCTIVE, "Other liabilities", 7)],
        date(2022, 6, 30),
        2,
    )
    third = _filing(
        world,
        "x275-9m",
        [(IMPROVE, IMPROVE_CAPTION, 250), (PRODUCTIVE, "Other liabilities", 9)],
        date(2022, 9, 30),
        3,
    )
    cell, _ = _gate(world, date(2022, 7, 1), date(2022, 9, 30), 152, third + first)
    assert (cell["value"], cell["value_source"]) == (150, "derived_quarter")
    assert cell["source_value_ids"] == [third[0], first[0]]


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_single_non_capex_line_holds_whatever_the_element(world):
    ids = _filing(
        world,
        "x275-other",
        [(PPE, "Other liabilities", 500)],
        date(2022, 12, 31),
        4,
    )
    cell, stats = _gate(world, date(2022, 1, 1), date(2022, 12, 31), 500, ids)
    assert cell is None and _reasons(stats) == [CAPEX_CAPTION_NOT_PURCHASE]


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_ambow_fy2017_holds(world):
    """640 = the other-assets line plus two printed zeros; the filing's 'Purchase of property and equipment' 7,745 is on
    a custom element the cell does not cite. Nothing positive is left to serve."""
    ids = _filing(
        world,
        "0001144204-18-021186",
        [
            (PPE, "Prepayment for acquisition of property", 0),
            (
                "PaymentsToAcquireOtherProductiveAssets",
                "Purchase of other non-current assets",
                640000,
            ),
        ],
        date(2017, 12, 31),
        4,
    )
    cell, stats = _gate(world, date(2017, 1, 1), date(2017, 12, 31), 640000, ids)
    assert cell is None and _reasons(stats) == [CAPEX_CAPTION_NOT_PURCHASE]


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
@pytest.mark.parametrize(
    "accession,caption,value",
    [
        # RDN: the page prints 'Purchases of property and equipment', FSN stores the element label; the read is stored
        ("0000890926-21-000102", STANDARD, 14723000),
        ("x275-plain", "Purchases of property and equipment", 14723000),
    ],
)
def test_rdn_plain_purchases_unchanged(world, accession, caption, value):
    ids = _filing(
        world, accession, [(PRODUCTIVE, caption, value)], date(2020, 9, 30), 3
    )
    cell, stats = _gate(world, date(2020, 1, 1), date(2020, 9, 30), value, ids)
    assert (cell["value"], cell["value_source"]) == (value, "fsn_xbrl")
    assert stats["blanks"] == []


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_element_label_with_no_read_holds_as_unread(world):
    ids = _filing(
        world, "x275-unread", [(PRODUCTIVE, STANDARD, 500)], date(2022, 12, 31), 4
    )
    cell, stats = _gate(world, date(2022, 1, 1), date(2022, 12, 31), 500, ids)
    assert cell is None and _reasons(stats) == [CAPTION_UNREAD]
    assert CAPTION_UNREAD in cell_rules.HELD_REASONS
    assert stats["capex_caption_unread"] == 1


def test_a_machine_read_row_counts_only_on_the_lines_own_figure(tmp_path, monkeypatch):
    head = "accession,cik,tag,printed_caption,header,row,face_row,source\n"
    (tmp_path / "printed_caption.csv").write_text(
        head + "a-reviewed,1,T,Reviewed words,h,1,Reviewed words | 5,u\n"
    )
    import gzip

    with gzip.open(tmp_path / "printed_caption_read.csv.gz", "wt") as fh:
        fh.write(head)
        fh.write('a-machine,1,T,Machine words,h,1,"Machine words | (9,500)",u\n')
        fh.write('a-reviewed,1,T,Other words,h,1,"Other words | 5",u\n')
    monkeypatch.setattr(printed_captions, "RULES", tmp_path)
    printed_captions._store.cache_clear()
    try:
        read = printed_captions.read_captions
        assert read("a-machine", "T", Decimal(9500000)) == [("Machine words", "h")]
        assert read("a-machine", "T", Decimal(9400000)) == []
        assert read("a-reviewed", "T", Decimal(5)) == [("Reviewed words", "h")]
    finally:
        printed_captions._store.cache_clear()


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_fibk_net_of_sales_holds_as_net_no_gross(world):
    """FSN stores the element label; the printed line, read in the filing, is net of sales."""
    ids = _filing(
        world,
        "0000860413-22-000134",
        [(PRODUCTIVE, STANDARD, 9500000)],
        date(2022, 3, 31),
        1,
    )
    cell, stats = _gate(world, date(2022, 1, 1), date(2022, 3, 31), 9500000, ids)
    assert cell is None and _reasons(stats) == [CAPEX_NET_OF_DISPOSALS]


@pytest.mark.integration
@pytest.mark.usefixtures("gate_on")
def test_companyfacts_path_holds(world):
    core, fsn = world.filing("x275-cf")
    period = world.period(2017)
    world.line(fsn, PPE, "Other liabilities", 1)
    world.fact(core, period, PPE, "500")
    served, stats = world.resolve()
    assert served == {}
    assert stats["capex_caption_not_purchase"] == 1
    assert "capex_net_of_disposals" not in stats


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
@pytest.mark.parametrize(
    "capex_caption,served",
    [
        # the served figure is not the sum of the cited lines: nothing to take the line out of
        (IMPROVE_CAPTION, 999),
        # the line kept has no printed caption, so it is not known to be capex
        (STANDARD, 107),
    ],
    ids=["not_the_sum", "kept_line_unread"],
)
def test_derived_needs_the_plain_sum_of_read_lines(world, capex_caption, served):
    ids = _filing(
        world,
        "x275-sum",
        [(PRODUCTIVE, capex_caption, 100), (PPE, "Other liabilities", 7)],
        date(2022, 12, 31),
        4,
    )
    cell, stats = _gate(world, date(2022, 1, 1), date(2022, 12, 31), served, ids)
    assert cell is None and _reasons(stats) == [CAPEX_CAPTION_NOT_PURCHASE]


@pytest.mark.parametrize(
    "caption",
    [
        "Purchases of long-lived assets",
        "Purchase of long-lived assets and intangibles",
        "Payments for hotel investments",
        "Investment in hotel, net",
        "Improvements and additions to hotel properties",
        "Purchases of hotel furniture and equipment",
        "Capitalized software",
        "Cash paid for licenses and capitalized software",
        "Intangibles, including internally developed software costs",
        "Acquisition of property and equipment",
        # the singular is ordinary capex wording (Ambow), not the purchase of a hotel or of properties
        "Prepayment for acquisition of property",
    ],
)
def test_ruled_in(caption):
    assert capex_type_caption(caption) is True


@pytest.mark.parametrize(
    "caption",
    [
        "Purchases of other assets",
        "Purchase of other non-current assets",
        "Acquisition of hotel properties and assets, net of cash and restricted cash acquired",
        "Purchase of AC Hotel",
        "Acquisition of hotel brand",
        "Acquisition of properties",
        "Acquisition of rental property",
        "Purchases of investment properties",
        "Capitalized patent costs",
        "Acquisition of spectrum licenses",
        "Purchases of intangible assets",
    ],
)
def test_ruled_out(caption):
    assert capex_type_caption(caption) is False


@pytest.mark.parametrize(
    "heading,meaning",
    [
        ("Premises and equipment:", True),
        ("Rental equipment:", True),
        ("Capital expenditures:", True),
        ("Available-for-sale investment securities:", False),
        ("Investments:", False),
        ("Cash Flows from Investing Activities", None),
        ("Loans held-for-investment:", False),
        (None, None),
    ],
)
def test_bare_purchases_takes_its_parent_heading(heading, meaning):
    assert capex_type_caption("Purchases", heading) is meaning


def _year(world, accession, tag, caption, value, heading=None):
    line = (tag, caption, value) + ((heading,) if heading else ())
    ids = _filing(world, accession, [line], date(2018, 12, 31), 4)
    return _gate(world, date(2018, 1, 1), date(2018, 12, 31), value, ids)


# East West Bancorp 10-K 0001069157-19-000016, statement of cash flows (USD thousands): 'Purchases' 13,787 under
# 'Premises and equipment:' and 888,673 under 'Available-for-sale investment securities:'. FILING-CHECKED 2026-12-27.
@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_ewbc_bare_purchases_under_premises_and_equipment(world):
    cell, stats = _year(
        world,
        "0001069157-19-000016",
        PPE,
        "Purchases",
        13787000,
        "Premises and equipment:",
    )
    assert cell["value"] == 13787000 and stats["blanks"] == []


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
@pytest.mark.parametrize("heading", ["Available-for-sale investment securities:", None])
def test_ewbc_bare_purchases_elsewhere_holds(world, heading):
    cell, stats = _year(
        world, "0001069157-19-000016", PPE, "Purchases", 888673000, heading
    )
    assert cell is None and _reasons(stats) == [CAPEX_CAPTION_NOT_PURCHASE]


# Vistra 10-Q 0001692819-18-000022: 'Nuclear fuel purchases' (11), USD millions. FILING-CHECKED 2026-12-27.
@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
@pytest.mark.parametrize("sic,served", [("4911", True), ("7372", False)])
def test_nuclear_fuel_is_capex_for_a_utility(world, sic, served):
    world.conn.execute(
        "update core.company set sic_code=%s where id=%s", (sic, world.co)
    )
    cell, _ = _year(
        world,
        "0001692819-18-000022",
        "PaymentsForProceedsFromNuclearFuel",
        "Nuclear fuel purchases",
        11000000,
    )
    assert (cell is not None) is served


# Ashford Hospitality Trust 10-K 0001232582-23-000032 (USD thousands): 'Improvements and additions to hotel
# properties' (103,751) is capex; 'Acquisition of hotel properties and assets, net of cash ...' (1,113, FY2020) is not.
# FILING-CHECKED 2026-12-27.
@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_hotel_additions_serve_and_the_acquisition_is_dropped(world):
    ids = _filing(
        world,
        "0001232582-23-000032",
        [
            (
                IMPROVE,
                "Improvements and additions to hotel properties",
                103751000,
            ),
            (
                PPE,
                "Acquisition of hotel properties and assets, net of cash and restricted cash acquired",
                1113000,
            ),
        ],
        date(2022, 12, 31),
        4,
    )
    cell, _ = _gate(world, date(2022, 1, 1), date(2022, 12, 31), 104864000, ids)
    assert cell["value"] == 103751000 and cell["source_value_ids"] == ids[:1]


@pytest.mark.integration
@pytest.mark.usefixtures("derived_on")
def test_a_zero_line_never_holds_a_cell(world):
    ids = _filing(
        world,
        "x275-zero",
        [(IMPROVE, IMPROVE_CAPTION, 100), (PRODUCTIVE, STANDARD, 0)],
        date(2022, 12, 31),
        4,
    )
    cell, stats = _gate(world, date(2022, 1, 1), date(2022, 12, 31), 100, ids)
    assert cell["value"] == 100 and stats["blanks"] == []
