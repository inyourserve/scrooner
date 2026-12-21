"""total_debt perimeter completion (doc 02 founder 2026-11-04 item 5: debt includes finance leases, note ones too).
The resolver completes its composition with proof/perimeter.complete_claim, the same definition the proof's perimeter
post-pass checks: leases and face current lines are added, nothing is counted twice."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.mapper import concept_fallback as cf
from scrooner_pipeline.proof import perimeter as pm
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine

ADSH = "0000107815-23-000100"
END = date(2022, 12, 31)
M = 1_000_000


def struct(
    face: dict[str, int], notes: dict[str, int] | None = None, calc=None
) -> FilingStructure:
    s = FilingStructure(ADSH, "0000107815", "10-K", date(2023, 2, 24), END)
    for i, tag in enumerate(face):
        s.pre.append(PreLine(2, i, "BS", tag, "us-gaap/2022", tag, False))
    for tag, v in {**face, **(notes or {})}.items():
        s.num[(tag, END, 0)].append(
            NumValue(tag, "us-gaap/2022", END, 0, "USD", Decimal(v * M), -5)
        )
    for parent, kids in (calc or {}).items():
        for k in kids:
            s.calc_children[parent].append((k, False))
            s.calc_parents[k].add(parent)
    return s


def facts(values: dict[str, int], acc: str = ADSH) -> dict:
    return {
        t: (Decimal(v * M), i + 1, acc, date(2023, 2, 24), END)
        for i, (t, v) in enumerate(values.items())
    }


@pytest.mark.unit
def test_perimeter_tags_are_one_definition():
    assert tuple(cf.PERIMETER_TAGS) == pm.PERIMETER_TAGS


@pytest.mark.unit
def test_note_finance_lease_is_added():
    s = struct(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 900},
        {"FinanceLeaseLiability": 50},
    )
    assert pm.complete_claim(
        s, {"LongTermDebtCurrent", "LongTermDebtNoncurrent"}, END
    ) == {
        "LongTermDebtCurrent",
        "LongTermDebtNoncurrent",
        "FinanceLeaseLiability",
    }


@pytest.mark.unit
def test_lease_inside_a_debt_line_by_calc_is_not_added_twice():
    # 6da603da0 (SCHW): calc LongTermDebtNoncurrent = notes + FinanceLeaseLiability: the lease is inside the line
    s = struct(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 950},
        {"FinanceLeaseLiability": 50},
        calc={"LongTermDebtNoncurrent": ["FinanceLeaseLiability"]},
    )
    claim = {"LongTermDebtCurrent", "LongTermDebtNoncurrent"}
    assert pm.complete_claim(s, claim, END) == claim


@pytest.mark.unit
def test_face_current_line_replaces_a_note_total_including_current_maturities():
    # COR: face DebtCurrent + LongTermDebtNoncurrent; the composition took the note LongTermDebt (incl. current)
    s = struct(
        {"DebtCurrent": 280, "LongTermDebtNoncurrent": 11_000}, {"LongTermDebt": 11_200}
    )
    assert pm.complete_claim(s, {"LongTermDebt"}, END) == {
        "DebtCurrent",
        "LongTermDebtNoncurrent",
    }


@pytest.mark.unit
def test_note_total_with_no_face_noncurrent_line_is_not_guessed():
    s = struct({"DebtCurrent": 280, "Liabilities": 20_000}, {"LongTermDebt": 11_200})
    assert pm.complete_claim(s, {"LongTermDebt"}, END) is None


@pytest.mark.unit
def test_unknown_face_debt_line_is_not_guessed():
    s = struct(
        {"DebtCurrent": 280, "SeniorNotesNoncurrent": 9_000}, {"LongTermDebt": 9_200}
    )
    assert pm.complete_claim(s, {"LongTermDebt"}, END) is None


@pytest.mark.unit
def test_resolver_completes_its_composition_with_fact_ids():
    s = struct(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 900},
        {"FinanceLeaseLiability": 50},
    )
    f = facts(
        {
            "LongTermDebtCurrent": 100,
            "LongTermDebtNoncurrent": 900,
            "FinanceLeaseLiability": 50,
        }
    )
    base = cf.compute_total_debt(
        {t: (v[0], v[1]) for t, v in f.items() if t in cf.TOTAL_DEBT_TAGS}
    )
    assert base is not None and base[0] == Decimal(1000 * M)
    assert cf.needs_perimeter(f, base)
    got = cf.complete_total_debt(f, base, {ADSH: s})
    assert got is not None
    assert (
        got[0] == Decimal(1050 * M)
        and sorted(got[1]) == [1, 2, 3]
        and got[2].endswith("+perimeter")
    )


@pytest.mark.unit
def test_resolver_keeps_composition_when_the_part_is_not_a_fact():
    # the filing prints the lease but core.fact has no authoritative fact of it: no fact id, nothing added
    s = struct(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 900},
        {"FinanceLeaseLiability": 50},
    )
    f = facts(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 900, "DebtCurrent": 100}
    )
    base = cf.compute_total_debt(
        {t: (v[0], v[1]) for t, v in f.items() if t in cf.TOTAL_DEBT_TAGS}
    )
    assert cf.complete_total_debt(f, base, {ADSH: s}) is None


@pytest.mark.unit
def test_completed_composition_passes_the_proof_perimeter():
    from scrooner_pipeline.proof.prove import PROVEN, Shown, prove_cell

    s = struct(
        {"LongTermDebtCurrent": 100, "LongTermDebtNoncurrent": 900},
        {"FinanceLeaseLiability": 50},
    )
    tags = tuple(
        sorted(
            pm.complete_claim(s, {"LongTermDebtCurrent", "LongTermDebtNoncurrent"}, END)
        )
    )
    sh = Shown(
        1,
        "total_debt_resolved",
        "I",
        END,
        END,
        Decimal(1050 * M),
        tags,
        ADSH,
        (1, 2, 3),
    )
    p = prove_cell(sh, s, "2023q1")
    pm.apply_perimeter([p], {ADSH: s})
    assert p.verdict == PROVEN, (p.reason_code, p.reason_text, p.checks)
    assert p.checks["perimeter"]["status"] == "pass"
