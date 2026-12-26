"""mapper.partial_sum_complete@1: a component sum that counts an absent part as 0 is held when the filing's column
prints a line the sum does not hold. Face lines and values of the four fixtures are FILING-CHECKED (R pages opened
2026-12-26): CVX 0000093410-18-000016 R5, TEX 0000097216-21-000234 R3, MA 0001141391-24-000087 R2, TAP
0000024545-23-000020 R2; calc arcs of MA and TAP from fsn.calc_arc."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.common.authority import FaceIndex
from scrooner_pipeline.mapper.cell_rules import partial_sum_gap
from scrooner_pipeline.mapper.company_tag_map import Fact, MapRow, build_cells

TARGET, OTHER = 1, 2
ERA = date(2015, 1, 1)
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
TAP_PENSION = "Totalothernonservicepensionandpostretirementcostbenefitsnet"

# name: (concept, statement, end, period type, served parts {tag: value}, claimed absent {tag: calc parent},
#        printed beside them {tag: claimed as another concept?}, calc arcs, unclaimed line that must be named)
FIXTURES = {
    "CVX": (
        "total_debt_resolved",
        "balance_sheet",
        date(2018, 3, 31),
        "instant",
        {"ShortTermBorrowings": "8601000000"},
        {
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": "Liabilities"
        },
        {
            "LongTermDebtNoncurrent": False,  # 31,054
            "CapitalLeaseObligationsNoncurrent": False,  # 90
            "AccruedLiabilitiesCurrent": False,
            "Liabilities": False,
        },
        set(),
        "LongTermDebtNoncurrent",
    ),
    "TEX": (
        "total_debt_resolved",
        "balance_sheet",
        date(2021, 6, 30),
        "instant",
        {"DebtCurrent": "5700000"},
        {"LongTermDebtAndCapitalLeaseObligations": "Liabilities"},
        {"LongTermDebtNoncurrent": False, "Liabilities": False},  # 888.5
        set(),
        "LongTermDebtNoncurrent",
    ),
    "MA": (
        "other_income_expense_net",
        "income_statement",
        date(2024, 3, 31),
        "duration",
        {"OtherNonoperatingIncomeExpense": "3000000"},
        {
            "EquitySecuritiesFVNIAndWithoutReadilyDeterminableFairValueGainLoss": "NonoperatingIncomeExpense"
        },
        {
            "InvestmentIncomeNet": True,
            "InterestExpense": True,
            "EquitySecuritiesFvNiGainLoss": False,  # 6
            "NonoperatingIncomeExpense": False,
        },
        {
            ("NonoperatingIncomeExpense", t)
            for t in (
                "OtherNonoperatingIncomeExpense",
                "InterestExpense",
                "EquitySecuritiesFvNiGainLoss",
                "InvestmentIncomeNet",
            )
        },
        "EquitySecuritiesFvNiGainLoss",
    ),
    "TAP": (
        "other_income_expense_net",
        "income_statement",
        date(2022, 9, 30),
        "duration",
        {"OtherNonoperatingIncomeExpense": "-13200000"},
        {
            "NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent": PRETAX
        },
        {
            "OperatingIncomeLoss": True,
            "InterestIncomeExpenseNonoperatingNet": True,
            TAP_PENSION: False,  # 14.8, custom element
            PRETAX: False,
        },
        {
            (PRETAX, t)
            for t in (
                "OperatingIncomeLoss",
                "OtherNonoperatingIncomeExpense",
                "InterestIncomeExpenseNonoperatingNet",
                TAP_PENSION,
            )
        },
        TAP_PENSION,
    ),
}


# the rule judges balance-sheet sums only: MA and TAP (other_income) stay as served today, known wrong and not covered
HELD = ("CVX", "TEX")
NOT_JUDGED = ("MA", "TAP")
NOT_HELD_CELLS = json.loads(
    (Path(__file__).parent / "partial_sum_not_held_cells.json").read_text()
)


def build(name: str, mode: str, omit: frozenset[str] = frozenset()):
    concept, statement, end, ptype, parts, absent, beside, arcs, _ = FIXTURES[name]
    stmt = {"balance_sheet": "BS", "income_statement": "IS"}[statement]
    start = None if ptype == "instant" else date(end.year, end.month - 2, 1)
    qtrs = 0 if ptype == "instant" else 1
    acc = f"A-{name}"

    def row(tag, parent=None, decision="component", cid=TARGET):
        comp = decision == "component"
        return MapRow(
            "us-gaap",
            tag,
            stmt,
            decision,
            None if comp else cid,
            cid if comp else None,
            1,
            ERA,
            None,
            parent,
        )

    rows = [row(t, p) for t, p in absent.items()]
    rows += [row(t, next(iter(absent.values()))) for t in parts]
    rows += [
        row(t, decision="concept", cid=OTHER)
        for t, claimed in beside.items()
        if claimed
    ]
    printed = [*parts, *(t for t in beside if t not in omit)]
    face = FaceIndex(
        filings={acc: ("10-Q", end, (end, 0.0))},
        prints={(acc, t): [(stmt, end, qtrs)] for t in printed},
    )
    facts = {
        ("us-gaap", t): {7: Fact(Decimal(v), i, end, False, 10, acc)}
        for i, (t, v) in enumerate(parts.items(), 1)
    }
    ties = {(acc, p): [(end, qtrs, True)] for p in absent.values()}
    return build_cells(
        rows,
        facts,
        {TARGET: (concept, statement), OTHER: ("another", statement)},
        {acc: arcs},
        {},
        {7: (start or end, end, ptype)},
        face=face,
        ties=ties,
        partial_sum_mode=mode,
    )


@pytest.mark.parametrize("name", HELD)
def test_filed_line_outside_the_sum_holds_the_cell(name):
    cells, stats = build(name, "on")
    assert cells == []
    assert [h["reason"] for h in stats["held"]] == ["component_set_incomplete"]
    assert FIXTURES[name][8] in stats["partial_sum_gaps"][0]["gap"]


@pytest.mark.parametrize("name", FIXTURES)
def test_complete_sum_is_still_served(name):
    # the same filing without the unclaimed debt / income lines: the parts are all there is
    unclaimed = frozenset(
        t
        for t, claimed in FIXTURES[name][6].items()
        if not claimed and t not in ("Liabilities", "NonoperatingIncomeExpense", PRETAX)
    )
    cells, stats = build(name, "on", omit=unclaimed)
    assert [c["value"] for c in cells] == [
        sum(map(Decimal, FIXTURES[name][4].values()))
    ]
    assert stats["held"] == [] and stats["partial_sum_gaps"] == []


@pytest.mark.parametrize("name", NOT_JUDGED)
def test_income_statement_sums_are_not_judged(name):
    cells, stats = build(name, "on")
    assert [c["value"] for c in cells] == [
        sum(map(Decimal, FIXTURES[name][4].values()))
    ]
    assert stats["held"] == [] and stats["partial_sum_gaps"] == []


@pytest.mark.parametrize(
    "cell",
    NOT_HELD_CELLS,
    ids=lambda c: f"{c['concept']}-{c['company_id']}-{c['period_end']}",
)
def test_replayed_capex_and_da_cells_are_not_held(cell):
    # the 20 capex and 8 D&A cells the unnarrowed rule held, with the printed lines it named
    parts = set(cell["parts"])
    printed = parts | set(cell["printed_beside"])
    assert partial_sum_gap(cell["concept"], parts, printed, set(), set()) is None


def test_a_debt_line_printed_as_zero_is_not_missing():
    day = date(2016, 4, 30)
    face = FaceIndex(
        prints={
            ("A", t): [("BS", day, 0)] for t in ("UnsecuredLongTermDebt", "DebtCurrent")
        }
    )
    args = ("A", {"UnsecuredLongTermDebt"}, None, day, "instant")
    assert "DebtCurrent" in face.printed_beside(*args)
    face.zeros.add(("A", "DebtCurrent", day, 0))
    printed = face.printed_beside(*args)
    assert printed == {"UnsecuredLongTermDebt"}
    assert partial_sum_gap("total_debt", args[1], printed, set(), set()) is None


@pytest.mark.parametrize("mode", ["off", "dry_run"])
def test_off_and_dry_run_serve_today_value(mode):
    cells, stats = build("CVX", mode)
    assert [c["value"] for c in cells] == [Decimal("8601000000")]
    assert bool(stats["partial_sum_gaps"]) is (mode == "dry_run")


def test_no_printed_subtotal_above_a_part_is_not_shown_complete():
    assert partial_sum_gap("accounts_payable", {"A"}, {"A"}, set(), set())


def test_balance_sheet_subtotal_with_an_unclaimed_child_is_held():
    arcs = {("Total", "A"), ("Total", "B")}
    args = ("accounts_payable", {"A"}, {"A", "B", "Total"}, arcs)
    assert partial_sum_gap(*args, set()).endswith(": B")
    assert partial_sum_gap(*args, {"B"}) is None


def test_subtotals_and_breakdowns_of_a_debt_part_are_not_missing_parts():
    printed = {
        "LongTermDebt",
        "LongTermDebtCurrent",
        "DebtCurrent",
        "DebtInstrumentCarryingAmount",
    }
    arcs = {("DebtCurrent", "LongTermDebt"), ("LongTermDebt", "LongTermDebtCurrent")}
    assert partial_sum_gap("total_debt", {"LongTermDebt"}, printed, arcs, set()) is None
