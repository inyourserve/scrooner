"""One cell per (concept, period) before the canonical_fact write (WDC/KLAC UniqueViolation, 2026-12-06)."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper.company_tag_map import (
    DUPLICATE_KEY_HOLD,
    one_cell_per_key,
)


def _cell(cid, pid, value, acc=None, filed=None, **flags):
    return {
        "canonical_concept_id": cid,
        "period_id": pid,
        "value": Decimal(value),
        "_accession": acc,
        **({"_filed": filed} if filed else {}),
        **flags,
    }


def _stats():
    return {"held": []}


def test_later_filing_wins_a_printed_pair_restated_column():
    old = _cell(1, 10, "100", "a-old")
    new = _cell(1, 10, "110", "a-new", date(2025, 3, 1), _structural_direct=True)
    other = _cell(2, 10, "5", "a-old")
    st = _stats()
    out = one_cell_per_key([old, other, new], st, {"a-old": date(2024, 3, 1)})
    assert out == [other, new]
    assert st["duplicate_keys_dropped"] == 1
    assert st["duplicate_keys"][0]["kept"] == Decimal(110)


def test_printed_beats_derived_and_equal_copies_collapse():
    printed = _cell(1, 10, "40", "a", date(2024, 3, 1))
    # a derived-not-printed copy from a LATER filing still loses to the printed line
    derived = _cell(1, 10, "41", "z", date(2025, 1, 1), _derived_not_printed=True)
    same = _cell(2, 11, "7", "a", date(2024, 3, 1))
    same2 = _cell(2, 11, "7.0", "b", date(2023, 3, 1), _structural_direct=True)
    st = _stats()
    out = one_cell_per_key([derived, printed, same2, same], st)
    assert out == [printed, same]  # same: later filing (a) wins the equal pair
    assert st["held"] == []


def test_disagreeing_derived_copies_are_held_never_picked():
    a = _cell(1, 10, "40", None, _derived_quarter=True)
    b = _cell(1, 10, "45", None, _derived_quarter=True)
    st = _stats()
    assert one_cell_per_key([a, b], st) == []
    assert st["held"] == [
        {"canonical_concept_id": 1, "period_id": 10, "reason": DUPLICATE_KEY_HOLD}
    ]


def test_winner_does_not_depend_on_input_order():
    cells = [
        _cell(1, 10, "100", "x-1", date(2024, 1, 1)),
        _cell(1, 10, "101", "x-2", date(2024, 1, 1), _structural_direct=True),
        _cell(1, 10, "102", "x-0", date(2024, 1, 1)),
        _cell(1, 10, "99", None, _derived_quarter=True),
    ]
    winners = set()
    for seed in range(20):
        c = cells[:]
        random.Random(seed).shuffle(c)
        out = one_cell_per_key(c, _stats())
        assert len(out) == 1
        winners.add(out[0]["value"])
    assert winners == {Decimal(101)}  # same filing date: the resolver's direct cell
