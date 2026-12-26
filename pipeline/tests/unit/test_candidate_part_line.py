"""Rule candidate_part_line (M3-cert): of the tags a concept's rows list for one cell, a candidate that is a calc child of
another candidate in its own filing is a part line, never the cell (PFE revenue FY2021). Pure."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper.company_tag_map import _mult
from scrooner_pipeline.mapper.company_tag_map import Fact, MapRow, build_cells

D = date
REV = 1
INFO = {REV: ("revenue_sanity_resolved", "income_statement")}
END = D(2021, 12, 31)
PART, TOTAL = "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"
PERIODS = {7: (D(2021, 1, 1), END, "duration")}


def _sum_as_filed(pairs, concept, end, qtrs):
    """The filings of these fixtures sign the parts as the map rows do (X255: build_cells signs a sum from them)."""
    return sum((f.value * _mult(r) for r, f in pairs), Decimal(0))


def _rows():
    return [
        MapRow("us-gaap", PART, "IS", "concept", REV, None, 1, D(2018, 1, 1), D(2021, 12, 31)),
        MapRow("us-gaap", TOTAL, "IS", "concept", REV, None, 1, D(2022, 1, 1), None),
    ]


def _facts():
    return {
        ("us-gaap", PART): {
            7: Fact(Decimal("73636"), 1, END, False, 12, "A-24", D(2024, 2, 22), por=D(2023, 12, 31))
        },
        ("us-gaap", TOTAL): {
            7: Fact(Decimal("81288"), 2, END, False, 11, "A-23", D(2023, 2, 23), por=D(2022, 12, 31))
        },
    }


def test_a_calc_child_candidate_of_another_candidate_is_no_cell_line():
    arcs = {"A-24": {("us-gaap:Revenues", "us-gaap:" + PART)}}
    cells, _ = build_cells(_rows(), _facts(), INFO, arcs, {}, PERIODS, sum_of=_sum_as_filed)
    assert [(c["value"], c["source_fact_ids"]) for c in cells] == [(Decimal("81288"), [2])]


def test_without_the_calc_arc_the_newest_filing_still_wins():
    cells, _ = build_cells(_rows(), _facts(), INFO, {}, {}, PERIODS, sum_of=_sum_as_filed)
    assert [c["value"] for c in cells] == [Decimal("73636")]


def test_an_arc_in_another_filing_does_not_make_the_print_a_part():
    arcs = {"A-23": {("us-gaap:Revenues", "us-gaap:" + PART)}}
    cells, _ = build_cells(_rows(), _facts(), INFO, arcs, {}, PERIODS, sum_of=_sum_as_filed)
    assert [c["value"] for c in cells] == [Decimal("73636")]


# --- filing_era_sign: one fact under two era rows of one tag with opposite signs (PM other_income_expense_net FY2016)
TAG = "NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent"


def _pm_rows():
    return [
        MapRow("us-gaap", TAG, "IS", "concept", REV, None, 1, D(2021, 1, 1), D(2021, 12, 31)),
        MapRow("us-gaap", TAG, "IS", "concept", REV, None, -1, D(2023, 1, 1), D(2023, 12, 31)),
    ]


def _pm_facts(por):
    return {("us-gaap", TAG): {7: Fact(Decimal("88"), 5, END, False, 12, "A-24", D(2024, 2, 22), por=por)}}


def test_the_filing_era_row_decides_the_sign_of_a_fact_two_rows_share():
    cells, stats = build_cells(_pm_rows(), _pm_facts(D(2023, 12, 31)), INFO, {}, {}, PERIODS, sum_of=_sum_as_filed)
    assert [c["value"] for c in cells] == [Decimal("-88")]
    assert not stats["held"]


def test_a_fact_printed_in_the_period_own_era_keeps_that_rows_sign():
    cells, _ = build_cells(_pm_rows(), _pm_facts(D(2021, 12, 31)), INFO, {}, {}, PERIODS, sum_of=_sum_as_filed)
    assert [c["value"] for c in cells] == [Decimal("88")]
