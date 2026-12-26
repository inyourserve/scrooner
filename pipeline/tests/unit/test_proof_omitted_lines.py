"""X252: a total whose filing prints a line the claim leaves out is not PROVEN. Fixtures are the balance sheets of the
two FILING-CHECKED filings (CACC 2017-12-31 senior notes 542.8M; DKS 2018-05-05 revolver 280.1M)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.omitted_lines import apply_omitted_lines
from scrooner_pipeline.proof.prove import (
    PROVEN,
    UNCHECKED,
    Claim,
    Proof,
    Shown,
)

FIX = json.loads(
    (Path(__file__).parents[1] / "fixtures/omitted_lines/cacc_dks.json").read_text()
)
CASES = {
    "cacc": (("LineOfCredit", "SecuredDebt"), "SeniorLongTermNotes"),
    "dks": (
        (
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "LongTermDebtAndCapitalLeaseObligations",
        ),
        "LongTermLineOfCredit",
    ),
}


def _structure(case):
    f = FIX[case]
    st = FilingStructure(f["accession"], "1", "10-K", None, None)
    dd = date.fromisoformat(f["ddate"])
    for stmt, tag, label, neg, line, report, version in f["lines"]:
        st.pre.append(PreLine(report, line, stmt, tag, version, label, neg))
    for tag, v in f["values"].items():
        st.num[(tag, dd, 0)].append(NumValue(tag, "v", dd, 0, "USD", Decimal(v), -5))
    for parent, kids in f["calc"].items():
        for child, neg in kids:
            st.calc_children[parent].append((child, neg))
            st.calc_parents[child].add(parent)
    return st


def _proof(case, value, tags, dp="total_debt_resolved"):
    end = date.fromisoformat(FIX[case]["period_end"])
    shown = Shown(
        company_id=1,
        data_point_name=dp,
        period_grain="I",
        period_start=end,
        period_end=end,
        value=Decimal(value),
        tags=tags,
        accession=FIX[case]["accession"],
        source_fact_ids=(),
        presentation_scale=5,
        claim=Claim("component", "BS", parts=tuple((1, t) for t in tags)),
    )
    return Proof(shown=shown, verdict=PROVEN, position_accession=shown.accession)


def _run(case, proof, st=None):
    st = st or _structure(case)
    apply_omitted_lines([proof], {st.adsh: st})
    return proof


@pytest.mark.parametrize("case", CASES)
def test_the_served_value_that_leaves_a_line_out_stops_being_proven(case):
    tags, left_out = CASES[case]
    p = _run(case, _proof(case, FIX[case]["served"], tags))
    assert p.verdict == UNCHECKED and p.reason_code is None
    assert [o["tag"] for o in p.checks["omitted_lines"]["omitted"]] == [left_out]


@pytest.mark.parametrize("case", CASES)
def test_the_whole_claim_stays_proven(case):
    tags, left_out = CASES[case]
    p = _run(case, _proof(case, FIX[case]["correct"], (*tags, left_out)))
    assert p.verdict == PROVEN, p.reason_text
    assert p.checks["omitted_lines"]["status"] == "pass"


def test_a_line_inside_a_claimed_total_is_excluded_with_its_reason():
    case = "cacc"
    p = _run(
        case,
        _proof(case, FIX[case]["correct"], ("DebtLongtermAndShorttermCombinedAmount",)),
    )
    assert p.verdict == PROVEN
    assert {
        e["reason"].split(":")[0] for e in p.checks["omitted_lines"]["excluded"]
    } == {"inside_claimed_total"}


def test_a_calc_child_of_the_printed_total_left_out_keeps_it_open():
    end = date(2023, 12, 31)
    st = FilingStructure("a", "1", "10-K", None, end)
    for child in (
        "ResearchAndDevelopmentExpense",
        "SellingGeneralAndAdministrativeExpense",
        "CostOfRevenue",
    ):
        st.pre.append(PreLine(3, 1, "IS", child, "v", child, False))
        st.calc_children["CostsAndExpenses"].append((child, False))
        st.calc_parents[child].add("CostsAndExpenses")
        st.num[(child, end, 4)].append(
            NumValue(child, "v", end, 4, "USD", Decimal(10), 0)
        )

    st.pre.append(PreLine(3, 9, "IS", "CostsAndExpenses", "v", "Total costs", False))

    def proof(tags):
        shown = Shown(
            1,
            "operating_expenses_resolved",
            "FY",
            date(2023, 1, 1),
            end,
            Decimal(10),
            tags,
            "a",
            (),
            claim=Claim("component", "IS", parts=tuple((1, t) for t in tags)),
        )
        p = Proof(shown=shown, verdict=PROVEN, position_accession="a")
        apply_omitted_lines([p], {"a": st})
        return p

    short = proof(("SellingGeneralAndAdministrativeExpense",))
    assert short.verdict == UNCHECKED
    assert [o["tag"] for o in short.checks["omitted_lines"]["omitted"]] == [
        "ResearchAndDevelopmentExpense"
    ]
    full = proof(
        ("SellingGeneralAndAdministrativeExpense", "ResearchAndDevelopmentExpense")
    )
    assert full.verdict == PROVEN
    assert (
        full.checks["omitted_lines"]["excluded"][0]["reason"]
        == "cost_of_revenue_not_operating_expense"
    )


def test_a_note_total_and_an_equity_line_are_no_omission():
    end = date(2023, 12, 31)
    st = FilingStructure("a", "1", "10-K", None, end)
    st.pre.append(PreLine(2, 1, "BS", "LineOfCredit", "v", "Line of credit", False))
    st.pre.append(
        PreLine(
            2,
            2,
            "BS",
            "TemporaryEquityCarryingAmountAttributableToParent",
            "v",
            "Convertible notes equity",
            False,
        )
    )
    for child in ("LineOfCredit", "DebtInstrumentUnamortizedDiscount"):
        st.calc_children["LongTermDebt"].append((child, False))
        st.calc_parents[child].add("LongTermDebt")
    for tag in (
        "LineOfCredit",
        "DebtInstrumentUnamortizedDiscount",
        "TemporaryEquityCarryingAmountAttributableToParent",
    ):
        st.num[(tag, end, 0)].append(NumValue(tag, "v", end, 0, "USD", Decimal(10), 0))
    for tag in ("LineOfCredit", "TemporaryEquityCarryingAmountAttributableToParent"):
        st.calc_children["LiabilitiesAndStockholdersEquity"].append((tag, False))
        st.calc_parents[tag].add("LiabilitiesAndStockholdersEquity")
    st.pre.insert(0, PreLine(2, 0, "BS", "Assets", "v", "Total assets", False))
    shown = Shown(
        1,
        "total_debt_resolved",
        "I",
        end,
        end,
        Decimal(10),
        ("LineOfCredit",),
        "a",
        (),
        claim=Claim("component", "BS", parts=((1, "LineOfCredit"),)),
    )
    p = Proof(shown=shown, verdict=PROVEN, position_accession="a")
    apply_omitted_lines([p], {"a": st})
    assert p.verdict == PROVEN, p.reason_text
