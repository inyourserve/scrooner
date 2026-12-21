"""Rule component_part_not_presented (proof/absent_parts.py): a component part the shown filing prints on no face
statement contributes nothing; the cell is re-proved without it and taken only when PROVEN."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.proof import prove as pv
from scrooner_pipeline.proof.absent_parts import CHECK_KEY, apply_absent_parts
from scrooner_pipeline.proof.fsn import NumValue, PreLine
from scrooner_pipeline.proof.shown import claim_for
from tests.unit.test_cell_proof import ADSH, DDATE, FY_END, structure

ERA = date(2015, 1, 1)
PARTS = ("LongTermDebtNoncurrent", "LongTermDebtCurrent")


def _claim():
    rows = [
        (i, "component", "BS", t, None, "total_debt_resolved", 1, ERA, None)
        for i, t in enumerate(PARTS, 1)
    ]
    return claim_for(rows, "total_debt_resolved", FY_END)


def _world(current_on_face: bool):
    s = structure()
    s.pre.append(
        PreLine(4, 20, "BS", "LongTermDebtNoncurrent", "us-gaap/2025", "LTD", False)
    )
    if (
        current_on_face
    ):  # the line is printed (e.g. for the prior year) but has no value at this column
        s.pre.append(
            PreLine(
                4, 19, "BS", "LongTermDebtCurrent", "us-gaap/2025", "Current", False
            )
        )
    s.num[("LongTermDebtNoncurrent", DDATE, 0)].append(
        NumValue(
            "LongTermDebtNoncurrent",
            "us-gaap/2025",
            DDATE,
            0,
            "USD",
            Decimal("6e10"),
            -6,
        )
    )
    return s


def _proof(value, s):
    sh = pv.Shown(
        3,
        "total_debt_resolved",
        "I",
        FY_END,
        FY_END,
        Decimal(value),
        ("x",),
        ADSH,
        (1,),
        False,
        6,
        claim=_claim(),
    )
    return pv.prove_cell(sh, s, "q")


@pytest.mark.unit
def test_part_on_no_face_is_absent_and_the_printed_parts_prove_the_cell():
    s = _world(current_on_face=False)
    p = _proof("60000000000", s)
    assert p.verdict == pv.UNCHECKED and "component sum not provable" in p.reason_text
    assert apply_absent_parts([p], {ADSH: s}) == 1
    assert p.verdict == pv.PROVEN
    assert p.checks[CHECK_KEY]["parts"] == ["LongTermDebtCurrent"]
    assert p.checks["component_parts"]["evidence"] == "part_not_presented_in_filing"


@pytest.mark.unit
def test_never_demotes_and_never_lifts_a_printed_line():
    # the sum of the printed parts does not equal the shown value: the cell stays as it was
    s = _world(current_on_face=False)
    p = _proof("64000000000", s)
    assert apply_absent_parts([p], {ADSH: s}) == 0
    assert p.verdict == pv.UNCHECKED
    # the missing part IS a face line of the filing (a blank column): not this rule's absence
    s = _world(current_on_face=True)
    p = _proof("60000000000", s)
    assert apply_absent_parts([p], {ADSH: s}) == 0
    assert p.verdict == pv.UNCHECKED
