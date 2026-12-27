"""ONE note-finance-lease decision for the resolver (line_map tools/total_debt.py) and the proof (proof/perimeter.py):
common/debt_perimeter. Founder 2026-11-04 (doc 02 item 5): debt includes note finance leases; an unknown location adds."""

from __future__ import annotations

from decimal import Decimal

import pytest

from scrooner_pipeline.common import debt_perimeter as dp
from scrooner_pipeline.proof.perimeter import apply_perimeter
from scrooner_pipeline.proof.prove import DISAGREE, PROVEN

from test_proof_perimeter import ADSH, B, END, proof, struct

FACE = {"LongTermDebtCurrent": 3, "LongTermDebtNoncurrent": 40}
PARTS = ["LongTermDebtCurrent", "LongTermDebtNoncurrent"]


@pytest.mark.unit
def test_unknown_location_is_owed():
    assert (
        dp.note_lease_inside(extensible_list=None, calc_parents=(), debt_lines=())
        is None
    )


@pytest.mark.unit
def test_evidence_kinds_in_order():
    n = dp.note_lease_inside
    assert n(extensible_list="out", calc_parents={"D"}, debt_lines={"D"}) is None
    assert n(extensible_list=None, calc_parents={"X"}, debt_lines=set()) is None
    assert n(extensible_list="in", calc_parents=(), debt_lines=()) == "extensible_list"
    assert (
        n(extensible_list=None, calc_parents={"D"}, debt_lines={"D"}) == "calc_parent"
    )
    assert (
        n(extensible_list=None, calc_parents=(), debt_lines=(), ltd_tie=True)
        == "ltd_tie"
    )
    assert (
        n(extensible_list=None, calc_parents=(), debt_lines=(), equals_debt_line=True)
        == "equals_debt_line"
    )
    assert (
        n(
            extensible_list=None,
            calc_parents=(),
            debt_lines=(),
            debt_and_lease_total=True,
        )
        == "debt_and_lease_total"
    )


@pytest.mark.unit
def test_resolver_flag_round_trip():
    assert (
        dp.extensible_list_in_flags("total_debt;" + dp.flag("extensible_list")) == "in"
    )
    assert dp.extensible_list_in_flags(dp.flag("calc_parent")) is None
    assert dp.extensible_list_in_flags(None) is None


def _run(parts, value, face, notes, flags=None):
    p = proof(parts, value)
    apply_perimeter([p], {ADSH: struct(face, notes)}, resolver_flags=flags)
    return p


@pytest.mark.unit
def test_proof_reads_the_resolver_location_list():
    # LH/ONB/DUK shape: the instance's ExtensibleList says 'in'; FSN does not keep it, the resolver row records it
    lease = {"FinanceLeaseLiability": 5}
    assert _run(PARTS, 43, FACE, lease).verdict == DISAGREE
    p = _run(PARTS, 43, FACE, lease, {END: dp.flag("extensible_list")})
    assert p.verdict == PROVEN
    assert p.checks["perimeter"]["resolved_by"] == "note_lease_inside:extensible_list"


@pytest.mark.unit
def test_proof_lease_inside_by_ltd_tie_and_equal_line():
    # face LTD 3 + 45 = note LongTermDebt 43 + lease 5
    face = {"LongTermDebtCurrent": 3, "LongTermDebtNoncurrent": 45}
    p = _run(PARTS, 48, face, {"FinanceLeaseLiability": 5, "LongTermDebt": 43})
    assert p.verdict == PROVEN, p.checks
    # the lease equals a claimed face debt line (COF 'Other borrowings')
    p = _run(PARTS, 43, FACE, {"FinanceLeaseLiability": 3})
    assert p.verdict == PROVEN, p.checks


@pytest.mark.unit
def test_face_current_line_inside_a_claimed_total_including_current_maturities():
    # VST FY2022: claim STB + LTDACLO incl. current 11,971; face prints LTD current 38 + noncurrent 11,933
    face = {
        "ShortTermBorrowings": 650,
        "LongTermDebtCurrent": 38,
        "LongTermDebtNoncurrent": 11933,
    }
    incl = "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"
    p = _run(["ShortTermBorrowings", incl], 12621, face, {incl: 11971})
    assert p.verdict == PROVEN, p.checks
    # a figure that does not tie leaves the face current line owed
    p = _run(["ShortTermBorrowings", incl], 12621, face, {incl: 11900})
    assert p.verdict == DISAGREE
    assert dp.current_inside_total(
        Decimal(38 * B), [Decimal(11933 * B)], Decimal(11971 * B), Decimal(0)
    )


@pytest.mark.unit
def test_proof_reads_the_company_location_list_from_the_resolver_row():
    # ONB/COF/STRL shape: no list in this filing, the company's other filings say 'in' (the filing's words agree)
    lease = {"FinanceLeaseLiability": 5}
    p = _run(PARTS, 43, FACE, lease, {END: dp.flag("company_extensible_list")})
    assert p.verdict == PROVEN
    assert (
        p.checks["perimeter"]["resolved_by"]
        == "note_lease_inside:company_extensible_list"
    )
    assert (
        dp.note_lease_inside(
            extensible_list=None,
            calc_parents=(),
            debt_lines=(),
            company_extensible_list=True,
        )
        == "company_extensible_list"
    )


def test_the_filers_debt_total_holding_the_lease_beats_a_non_debt_calc_parent():
    evidence = dict(
        extensible_list=None,
        calc_parents={"LongTermDebt"},
        debt_lines={"LongTermDebtNoncurrent"},
    )
    assert dp.note_lease_inside(**evidence) is None
    assert dp.note_lease_inside(**evidence, debt_total=True) == "debt_total"
    assert dp.debt_total_in_flags(dp.flag("debt_total")) and not dp.debt_total_in_flags(
        dp.flag("calc_parent")
    )
    # the filer saying the lease is outside beats any arithmetic
    assert (
        dp.note_lease_inside(**dict(evidence, extensible_list="out"), debt_total=True)
        is None
    )
