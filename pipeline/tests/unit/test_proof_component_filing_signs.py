"""X244: a component sum's signs come from the filing's calc arcs, never from company_tag_map. MAN other income FY2023
was PROVEN -163.8M for -4.4M: the map's sign (FY2023 10-K, InterestExpense +79.7) was applied to the FY2025 10-K's
-79.7, and the proof repeated the mapper's arithmetic. The interim hold (cell.hold) is not involved here."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.proof.filing_signs import filing_signs
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.prove import (
    DISAGREE,
    PROVEN,
    UNCHECKED,
    Claim,
    Proof,
    Shown,
    prove_component,
)

FIX = json.loads(
    (
        Path(__file__).parents[1] / "fixtures/sign_vintage/man_other_income.json"
    ).read_text()
)
TAGS = tuple(FIX["component_signs"])
YEARS = {
    "2022": ("0000950170-23-003214", "0000950170-25-023186"),
    "2023": ("0000950170-24-016399", "0001193125-26-064113"),
}
MAP = tuple((s, t) for t, s in FIX["component_signs"].items())


def _structure(adsh, calc, values, end):
    st = FilingStructure(adsh, "1", "10-K", None, end)
    for parent, children in calc.items():
        for child, weight in children.items():
            st.calc_children[parent].append((child, weight < 0))
            st.calc_parents[child].add(parent)
    for tag, v in values.items():
        st.num[(tag, end, 4)].append(
            NumValue(tag, "us-gaap/2023", end, 4, "USD", Decimal(v), -5)
        )
    return st


def _man(year):
    end = date(int(year), 12, 31)
    out = {}
    for adsh in YEARS[year]:
        values = {t: by[adsh] for t, by in FIX["facts"][year].items()}
        out[adsh] = _structure(adsh, FIX["calc"][adsh], values, end)
    for st in out.values():
        st.load_filing = out.get
    return out


def _shown(year, value, accession, own, parts=MAP, dp="other_income_expense_net"):
    return Shown(
        company_id=1,
        data_point_name=dp,
        period_grain="FY",
        period_start=date(int(year), 1, 1),
        period_end=date(int(year), 12, 31),
        value=Decimal(value),
        tags=(),
        accession=accession,
        source_fact_ids=(),
        claim=Claim("component", "IS", parts=parts, part_stmts=("UN",) * len(parts)),
        own_filing=own,
    )


def _prove(shown, structure):
    return prove_component(shown, structure, Proof(shown=shown, verdict=UNCHECKED))


def _flipped(tag):
    return tuple((-s if t == tag else s, t) for s, t in MAP)


@pytest.mark.parametrize("year", ["2022", "2023"])
def test_man_wrong_sum_from_the_later_filing_disagrees(year):
    original, later = YEARS[year]
    filings = _man(year)
    p = _prove(_shown(year, FIX["wrong_served"][year], later, original), filings[later])
    assert p.verdict == DISAGREE
    assert p.position_value == Decimal(FIX["correct"][year])
    assert p.checks["component_signs"]["judged_in"] == original


@pytest.mark.parametrize("year", ["2022", "2023"])
@pytest.mark.parametrize("tag", TAGS)
def test_a_flipped_map_sign_never_changes_what_the_filing_says(year, tag):
    original, _later = YEARS[year]
    filings = _man(year)
    values = {t: Decimal(by[original]) for t, by in FIX["facts"][year].items()}
    parts = _flipped(tag)
    mapper_sum = sum(s * values[t] for s, t in parts)
    wrong = _prove(
        _shown(year, mapper_sum, original, original, parts), filings[original]
    )
    assert wrong.verdict == DISAGREE
    right = _prove(
        _shown(year, FIX["correct"][year], original, original, parts),
        filings[original],
    )
    assert right.verdict == PROVEN


def test_agreeing_signs_stay_proven():
    original, _later = YEARS["2023"]
    p = _prove(
        _shown("2023", FIX["correct"]["2023"], original, original),
        _man("2023")[original],
    )
    assert p.verdict == PROVEN
    assert p.checks["component_signs"]["status"] == "pass"


def test_a_filing_that_states_no_sign_is_never_proven():
    original, later = YEARS["2023"]
    filings = _man("2023")
    # right value, shown from the filing with no note arcs: the other filing may show it wrong, never prove it
    p = _prove(_shown("2023", FIX["correct"]["2023"], later, original), filings[later])
    assert p.verdict == UNCHECKED
    alone = _prove(
        _shown("2023", FIX["wrong_served"]["2023"], later, None), filings[later]
    )
    assert alone.verdict == UNCHECKED
    assert alone.checks["component_signs"]["unsigned"] == [
        "InterestExpense",
        "InterestIncome",
    ]


def test_a_mixed_vintage_sum_is_not_proven():
    original, later = YEARS["2023"]
    filings = _man("2023")
    # the shown filing lacks a part another filing prints: no sum is put together across the two
    del filings[later].num[("InterestExpense", date(2023, 12, 31), 4)]
    p = _prove(_shown("2023", FIX["correct"]["2023"], later, original), filings[later])
    assert p.verdict == UNCHECKED
    assert p.checks["component_parts"]["missing"] == ["InterestExpense"]


def test_a_restated_magnitude_is_not_judged_by_the_original_filing():
    original, later = YEARS["2023"]
    filings = _man("2023")
    end = date(2023, 12, 31)
    filings[later].num[("InterestExpense", end, 4)] = [
        NumValue("InterestExpense", "v", end, 4, "USD", Decimal(-70000000), -5)
    ]
    p = _prove(
        _shown("2023", FIX["wrong_served"]["2023"], later, original), filings[later]
    )
    assert p.verdict == UNCHECKED


SGA = ("SellingAndMarketingExpense", "GeneralAndAdministrativeExpense")


def _sga(total):
    end = date(2023, 12, 31)
    calc = {
        "SellingGeneralAndAdministrativeExpense": {t: 1 for t in SGA},
        "OperatingExpenses": {"SellingGeneralAndAdministrativeExpense": 1},
    }
    values = {SGA[0]: 100, SGA[1]: 50, "SellingGeneralAndAdministrativeExpense": total}
    return _structure("a", calc, values, end)


@pytest.mark.parametrize(
    "total,value,verdict",
    [(150, 150, PROVEN), (170, 150, DISAGREE), (170, 170, DISAGREE)],
)
def test_a_printed_total_wins_and_the_sum_cross_checks_it(total, value, verdict):
    shown = _shown("2023", value, "a", None, tuple((1, t) for t in SGA), "sga_expense")
    st = _sga(total)
    for k in list(st.num):
        st.num[k] = [replace(st.num[k][0], dcml=0)]
    assert _prove(shown, st).verdict == verdict


def test_a_part_inside_another_part_is_taken_out():
    st = _structure(
        "a",
        {
            "CostsAndExpenses": {"CostOfRevenue": 1},
            "OperatingIncomeLoss": {"CostsAndExpenses": -1},
        },
        {},
        date(2023, 12, 31),
    )
    assert filing_signs(
        st, "operating_expenses_resolved", ("CostsAndExpenses", "CostOfRevenue")
    ) == {"CostsAndExpenses": 1, "CostOfRevenue": -1}


def _bare(arcs=None, pre=()):
    st = _structure("a", arcs or {}, {}, date(2023, 12, 31))
    st.pre = [
        PreLine(1, i, stmt, tag, "v", "", neg) for i, (stmt, tag, neg) in enumerate(pre)
    ]
    return st


def test_an_income_statement_negating_label_is_no_sign_a_cash_flow_one_is():
    tags = ("OtherNonoperatingIncome",)
    negated = _bare(pre=[("IS", tags[0], True)])
    assert filing_signs(negated, "other_income_expense_net", tags) == {}
    capex = ("PaymentsToAcquirePropertyPlantAndEquipment",)
    assert filing_signs(_bare(pre=[("CF", capex[0], True)]), "capex", capex) == {
        capex[0]: 1
    }


def test_a_balance_is_never_subtracted():
    tags = ("NotesPayableCurrent",)
    st = _bare({"LiabilitiesCurrent": {tags[0]: -1}})
    assert filing_signs(st, "total_debt", tags) == {}


def test_two_totals_the_arcs_do_not_relate_get_no_sign():
    tags = ("GrossProfit", "OperatingIncomeLoss")
    st = _bare(
        {
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": {
                "OperatingIncomeLoss": 1
            }
        }
    )
    assert filing_signs(st, "operating_expenses", tags) == {}
    linked = _bare(
        {
            "OperatingIncomeLoss": {"GrossProfit": 1},
            "ProfitLoss": {"OperatingIncomeLoss": 1},
        }
    )
    assert filing_signs(linked, "operating_expenses", tags) == {
        "GrossProfit": 1,
        "OperatingIncomeLoss": -1,
    }


def test_interest_with_no_total_to_take_it_from_is_no_part_of_other_income():
    pretax = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    tags = ("OtherNonoperatingIncomeExpense", "InterestExpense")
    st = _bare({pretax: {tags[0]: 1, tags[1]: -1}})
    assert filing_signs(st, "other_income_expense_net", tags) == {tags[0]: 1}


@pytest.mark.parametrize("map_sign", [1, -1])
def test_an_income_statement_negating_label_cell_is_never_proven_through_the_map_sign(
    map_sign,
):
    # Ritwik 2026-12-26, 3a: the filing gives no sign, so whatever the map says (and whichever figure matches its sum)
    # the cell is UNCHECKED; a proof falling back to the map sign would prove it
    tag = "OtherNonoperatingIncome"
    st = _bare(pre=[("IS", tag, True)])
    end = date(2023, 12, 31)
    st.num[(tag, end, 4)] = [NumValue(tag, "v", end, 4, "USD", Decimal(70), 0)]
    p = _prove(_shown("2023", 70 * map_sign, "a", None, ((map_sign, tag),)), st)
    assert p.verdict == UNCHECKED
    assert p.checks["component_signs"]["unsigned"] == [tag]


def _sga_under_operating_income(ga, operating_income):
    end = date(2023, 12, 31)
    calc = {"OperatingIncomeLoss": {"GrossProfit": 1, SGA[0]: -1, SGA[1]: -1}}
    values = {"GrossProfit": 500, SGA[0]: 100, SGA[1]: ga}
    if operating_income is not None:
        values["OperatingIncomeLoss"] = operating_income
    st = _structure("a", calc, values, end)
    for k in list(st.num):
        st.num[k] = [replace(st.num[k][0], dcml=0)]
    return st


@pytest.mark.parametrize(
    "ga,operating_income,shown,verdict",
    [
        (
            -50,
            350,
            50,
            UNCHECKED,
        ),  # G&A tagged negative under a -1 weight: the total does not add up
        (50, 350, 150, PROVEN),
        (-50, None, 50, PROVEN),  # no printed parent: nothing to tie, as before
    ],
)
def test_a_part_tagged_with_the_wrong_sign_is_not_proven_where_the_calc_does_not_tie(
    ga, operating_income, shown, verdict
):
    cell = _shown("2023", shown, "a", None, tuple((1, t) for t in SGA), "sga_expense")
    p = _prove(cell, _sga_under_operating_income(ga, operating_income))
    assert p.verdict == verdict, p.reason_text
    if verdict == UNCHECKED:
        assert p.reason_text.startswith("calc_does_not_tie:")
        assert p.checks["calc_tie"]["why"] == "calc_does_not_tie"


def test_a_total_whose_calc_child_has_no_value_is_a_data_gap_not_a_sign_error():
    st = _sga_under_operating_income(50, 350)
    del st.num[("GrossProfit", date(2023, 12, 31), 4)]
    cell = _shown("2023", 150, "a", None, tuple((1, t) for t in SGA), "sga_expense")
    p = _prove(cell, st)
    assert p.verdict == UNCHECKED
    assert p.reason_text.startswith("calc_child_missing:")
    assert p.checks["calc_tie"] == {
        "status": "n/a",
        "why": "calc_child_missing",
        "parents": ["OperatingIncomeLoss"],
    }
