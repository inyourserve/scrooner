"""Ritwik 2026-12-26: debt that only a note carries is not PROVEN while the note's own print is not read."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.note_debt import apply_note_only_debt
from scrooner_pipeline.proof.prove import (
    DISAGREE,
    PROVEN,
    UNCHECKED,
    Shown,
    prove_cell,
)

END = date(2025, 9, 30)


def struct(face, notes=None, arcs=()):
    s = FilingStructure("a", "1", "10-K", date(2025, 11, 5), END)
    for i, tag in enumerate(face):
        s.pre.append(PreLine(2, i, "BS", tag, "us-gaap/2025", tag, False))
    for tag, v in {**face, **(notes or {})}.items():
        s.num[(tag, END, 0)].append(
            NumValue(tag, "us-gaap/2025", END, 0, "USD", Decimal(v), 0)
        )
    for parent, child in arcs:
        s.calc_children[parent].append((child, False))
        s.calc_parents[child].add(parent)
    return s


def run(tags, value, s, dp="total_debt_resolved"):
    ids = tuple(range(1, len(tags) + 1))
    sh = Shown(1, dp, "I", END, END, Decimal(value), tags, "a", ids)
    p = prove_cell(sh, s, "2025q4")
    before = p.verdict
    apply_note_only_debt([p], {"a": s})
    return before, p


FACE = {"LongTermDebtCurrent": 120, "LongTermDebtNoncurrent": 8826}


@pytest.mark.unit
def test_debt_on_the_balance_sheet_stays_proven():
    _before, p = run(tuple(FACE), 8946, struct(FACE))
    assert p.verdict == PROVEN
    assert "note_only_debt" not in p.checks


@pytest.mark.unit
def test_a_note_amount_signed_by_a_note_calc_arc_is_not_proven():
    s = struct(
        {"Liabilities": 20000},
        {"LongTermDebt": 8946},
        arcs=[("Liabilities", "LongTermDebt")],
    )
    before, p = run(("LongTermDebt",), 8946, s)
    assert before == PROVEN
    assert p.verdict == UNCHECKED
    assert p.checks["note_only_debt"]["note_only"] == ["LongTermDebt"]
    assert p.reason_text.startswith("note_print_not_read")


@pytest.mark.unit
def test_one_note_part_beside_face_parts_is_enough_and_a_zero_one_is_not():
    arcs = [("Liabilities", t) for t in (*FACE, "ShortTermBorrowings")]
    for note, verdict in ((5, UNCHECKED), (0, PROVEN)):
        s = struct(FACE, {"ShortTermBorrowings": note}, arcs)
        _before, p = run((*FACE, "ShortTermBorrowings"), 8946 + note, s)
        assert p.verdict == verdict, p.reason_text


@pytest.mark.unit
def test_a_wrong_note_sum_stays_disagree():
    s = struct(
        {"Liabilities": 20000},
        {"LongTermDebt": 8946},
        arcs=[("Liabilities", "LongTermDebt")],
    )
    _before, p = run(("LongTermDebt",), 9000, s)
    assert p.verdict == DISAGREE


@pytest.mark.unit
def test_other_data_points_are_not_touched():
    s = struct({"Liabilities": 20000}, {"LongTermDebt": 8946})
    sh = Shown(1, "accounts_payable", "I", END, END, Decimal(1), (), "a", ())
    p = prove_cell(sh, s, "2025q4")
    p.verdict, p.position_tag = PROVEN, "LongTermDebt"
    assert apply_note_only_debt([p], {"a": s}) == 0
