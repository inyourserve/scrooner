"""Narrow hold not_debt_pending_x270 (company_rules.csv cell.hold, Ritwik's condition on X265, 2026-12-27): CIK 1848275's
total_debt holds a customer payable (880,336 in two filings, 646,325), MannKind FY2022 is short by 39,264K. None is served.
Mutation: drop either cell.hold row -> the wrong value is served."""

from datetime import date
from decimal import Decimal

import pytest
from scrooner_pipeline.common import company_rules
from scrooner_pipeline.mapper import company_tag_map as ctm


@pytest.mark.parametrize(
    ("cik", "accession", "end", "value"),
    [
        ("0001848275", "0001213900-25-075728", date(2025, 3, 31), "880336"),
        ("0001848275", "0001213900-26-075954", date(2025, 3, 31), "880336"),
        ("0001848275", "0001213900-26-075954", date(2026, 3, 31), "646325"),
        ("0000899460", "0000950170-24-021423", date(2022, 12, 31), "338303000"),
    ],
)
def test_the_wrong_total_debt_cell_is_held(cik, accession, end, value):
    row = company_rules.rows("cell.hold")[cik]
    periods = {1: (end, end, "instant"), 2: (date(2024, 12, 31),) * 2 + ("instant",)}
    cells = [
        {"canonical_concept_id": 7, "period_id": p, "value": Decimal(value)}
        for p in periods
    ]
    stats: dict = {"held": [], "blanks": []}
    ctm.apply_cell_holds(
        cells, stats, row, periods, {7: ("total_debt", "balance_sheet")}
    )
    assert [c["period_id"] for c in cells] == [2]  # no other year is held
    assert [(b["period_id"], b["reason_code"]) for b in stats["blanks"]] == [
        (1, "not_debt_pending_x270")
    ]


@pytest.mark.parametrize(
    ("cik", "end", "value"),
    [
        ("0001848275", date(2026, 3, 31), "637755"),
        ("0000899460", date(2022, 12, 31), "377567000"),
    ],
)
def test_the_hold_releases_on_the_filing_checked_value(cik, end, value):
    cells = [{"canonical_concept_id": 7, "period_id": 1, "value": Decimal(value)}]
    stats: dict = {"held": [], "blanks": []}
    ctm.apply_cell_holds(
        cells,
        stats,
        company_rules.rows("cell.hold")[cik],
        {1: (end, end, "instant")},
        {7: ("total_debt", "balance_sheet")},
    )
    assert len(cells) == 1 and stats["blanks"] == []
