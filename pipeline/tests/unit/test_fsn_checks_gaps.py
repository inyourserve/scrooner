"""Checker gaps behind the 438 filer_arithmetic_fails cells (triage 2026-12-25): tags on two statements, NCI
variants, the cash-flow net income the income statement does not tag, and calc trees the printed face corrects.
Values from the filers' own face rows, in millions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from scrooner_pipeline.fsn_store import checks

D = date(2024, 3, 31)
NCI = "NetIncomeLossAttributableToNoncontrollingInterest"
RNCI = "NetIncomeLossAttributableToRedeemableNoncontrollingInterest"
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"


def _pr(tag, v):
    return checks.Print(tag, "v", Decimal(v) * 1_000_000, -6, None)


def _ties(is_rows, cf_rows=()):
    values = {(t, D, 1): _pr(t, v) for t, v in [*is_rows, *cf_rows]}
    on = {"IS": {t for t, _ in is_rows}, "CF": {t for t, _ in cf_rows}}
    return {c["check_id"]: c for *_x, c in checks.check_ties(on, values)}


@pytest.mark.unit
def test_a_tag_on_two_statements_is_in_both_columns():
    # ABBV 0001551152-24-000020: ProfitLoss is on the IS and atop the CF; the IS group needs it
    key = ("ProfitLoss", "v")
    by_col = {
        ("CF", D, 1): {key: _pr("ProfitLoss", "1372")},
        ("IS", D, 1): {
            (NCI, "v"): _pr(NCI, "3"),
            ("NetIncomeLoss", "v"): _pr("NetIncomeLoss", "1369"),
        },
    }
    checks._share_statements(by_col, {}, {}, {key: {"CF": 1, "IS": 14}})
    groups = {("NetIncomeLoss", "v", 5): [("ProfitLoss", "v", 1), (NCI, "v", -1)]}
    stmt_of = {key: "CF", (NCI, "v"): "IS", ("NetIncomeLoss", "v"): "IS"}
    got = checks.check_column("IS", by_col[("IS", D, 1)], groups, stmt_of)
    assert [c["ok"] for c in got] == [True]


@pytest.mark.unit
@pytest.mark.parametrize(
    "total,rnci,nci,parent",
    [
        ("5.540", "0.313", "0.006", "5.221"),  # UDR 0000074208-20-000056
        ("2450.946", "-37.352", "1357.235", "1131.063"),  # KKR 0001404912-19-000006
    ],
)
def test_b_redeemable_nci_is_deducted(total, rnci, nci, parent):
    rows = [("ProfitLoss", total), (RNCI, rnci), (NCI, nci), ("NetIncomeLoss", parent)]
    assert _ties(rows)["is_ni_total_minus_nci_eq_parent"]["ok"]
    wrong = [*rows[:3], ("NetIncomeLoss", "1.000")]
    assert not _ties(wrong)["is_ni_total_minus_nci_eq_parent"]["ok"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "cf,nci_tag,nci,parent",
    [
        ("25.625", NCI, "0.130", "25.495"),  # BRT 0000014846-20-000010
        ("113.578", NCI, "0.080", "113.498"),  # RGLD 0000085535-25-000083
        # FLR 0001628280-24-005451
        (
            "79",
            "IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity",
            "-60",
            "139",
        ),
    ],
)
def test_c_cash_flow_total_net_income_is_parent_plus_nci(cf, nci_tag, nci, parent):
    is_rows = [(nci_tag, nci), ("NetIncomeLoss", parent)]
    assert _ties(is_rows, [("ProfitLoss", cf)])["cross_cf_ni_eq_is_ni"]["ok"]
    assert not _ties(is_rows, [("ProfitLoss", "999")])["cross_cf_ni_eq_is_ni"]["ok"]


@pytest.mark.unit
def test_c_continuing_total_leaves_out_discontinued_operations():
    disc = "IncomeLossFromDiscontinuedOperationsNetOfTax"
    is_rows = [(NCI, "2"), (disc, "10"), ("NetIncomeLoss", "100")]
    assert _ties(is_rows, [("ProfitLoss", "92")])["cross_cf_ni_eq_is_ni"]["ok"]


def _calc(stmt, parent, lines, children):
    """lines: (tag, value or None for a heading, crdr, negating) in printed order."""
    col, face = {}, []
    for tag, v, crdr, negating in lines:
        if v is not None:
            col[(tag, "v")] = _pr(tag, v)
        face.append((1, tag, "v", negating, "", crdr))
    groups = {(parent, "v", 1): [(c, "v", w) for c, w in children]}
    stmt_of = dict.fromkeys(col, stmt)
    out = checks.check_column(
        stmt,
        col,
        groups,
        stmt_of,
        face=checks.face_column(face, col, {}, None),
    )
    return out[0]


def _income(pretax):
    return [
        ("Revenues", "100", "C", False),
        ("CostOfRevenue", "40", "D", False),
        ("GrossProfit", "60", "C", False),
        ("SellingGeneralAndAdministrativeExpense", "20", "D", False),
        ("InterestExpense", "5", "D", False),
        ("OtherNonoperatingIncomeExpense", "-2", "C", False),
        (PRETAX, pretax, "C", False),
    ]


@pytest.mark.unit
def test_d_wrong_weight_passes_only_when_the_printed_lines_sum():
    # the tree adds interest expense instead of subtracting it
    kids = [
        ("GrossProfit", 1),
        ("SellingGeneralAndAdministrativeExpense", -1),
        ("InterestExpense", 1),
        ("OtherNonoperatingIncomeExpense", 1),
    ]
    got = _calc("IS", PRETAX, _income("33"), kids)
    assert got["ok"] and got["detail"]["resolved_by"] == "face_lines"
    # 43 is what the tree's signs give only with another sign choice: never searched
    assert not _calc("IS", PRETAX, _income("47"), kids)["ok"]


@pytest.mark.unit
def test_e_partial_tree_on_a_cash_flow_section():
    cfo = "NetCashProvidedByUsedInOperatingActivities"
    lines = [
        ("ProfitLoss", "500", "C", False),
        ("Depreciation", "100", "D", False),
        ("IncreaseDecreaseInInventories", "70", "C", True),
        ("CustomOtherOperating", "40", None, False),
        (cfo, "570", None, False),
    ]
    kids = [("ProfitLoss", 1), ("Depreciation", 1)]
    assert _calc("CF", cfo, lines, kids)["ok"]
    assert not _calc("CF", cfo, [*lines[:-1], (cfo, "580", None, False)], kids)["ok"]


@pytest.mark.unit
def test_a_change_in_cash_group_is_never_summed_off_the_face():
    # HSIC 0001000228-20-000018: the face lines, subtotals added again, give the misprinted 224.554
    change = "CashAndCashEquivalentsPeriodIncreaseDecrease"
    lines = [
        ("NetCashProvidedByUsedInOperatingActivities", "545.515", None, False),
        ("NetCashProvidedByUsedInInvestingActivities", "-342.276", None, False),
        ("NetCashProvidedByUsedInFinancingActivities", "-112.551", None, False),
        ("EffectOfExchangeRateOnCashAndCashEquivalents", "21.589", None, False),
        ("CashPeriodIncreaseDecreaseContinuing", "115.335", None, False),
        ("CashPeriodIncreaseDecreaseDiscontinued", "-3.058", None, False),
        (change, "224.554", None, False),
    ]
    kids = [(tag, 1) for tag, *_ in lines[:3]]
    assert not _calc("CF", change, lines, kids)["ok"]


@pytest.mark.unit
def test_a_shared_copy_never_adds_a_failing_check():
    key = ("ProfitLoss", "v")
    by_col = {
        ("CF", D, 1): {key: _pr("ProfitLoss", "1372")},
        ("IS", D, 1): {
            (NCI, "v"): _pr(NCI, "3"),
            ("NetIncomeLoss", "v"): _pr("NetIncomeLoss", "1000"),
        },
    }
    checks._share_statements(by_col, {}, {}, {key: {"CF": 1, "IS": 14}})
    groups = {("NetIncomeLoss", "v", 5): [("ProfitLoss", "v", 1), (NCI, "v", -1)]}
    stmt_of = {key: "CF", (NCI, "v"): "IS", ("NetIncomeLoss", "v"): "IS"}
    assert checks.check_column("IS", by_col[("IS", D, 1)], groups, stmt_of) == []
