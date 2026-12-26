"""Ritwik 2026-12-26: a share sum of disjoint classes is all-positive; a sum in which a part holds another stays UNCHECKED.

Fixtures, FILING-CHECKED 2026-12-26: CCXI 10-K 0001213900-26-034863 (class A 500,000, class B 13,800,000, redeemable
41,400,000) and MKLY 10-K 0001213900-26-021733 (class A 551,250, class B 6,543,103, and a member 17,801,250 that
already holds class A and the 17,250,000 redeemable)."""

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.proof.filing_signs import share_class_signs
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue
from scrooner_pipeline.proof.prove import (
    PROVEN,
    UNCHECKED,
    Claim,
    Proof,
    Shown,
    prove_component,
)

END = date(2025, 12, 31)
CSSO = "CommonStockSharesOutstanding"
TEMP = "TemporaryEquitySharesOutstanding"
INCLUDING = "ClassAOrdinarySharesIncludingSubjectToPossibleRedemption"


def _part(member):
    return f"{CSSO}[ClassOfStock={member}]"


def _values(*parts):
    return [(t, t.split("[")[0], Decimal(v)) for t, v in parts]


def _prove(members, temp=None):
    st = FilingStructure("A", "1", "10-K", None, END)
    parts, total = [], Decimal(0)
    for member, v in members:
        st.dim_num[(CSSO, END, 0, f"ClassOfStock={member};")].append(
            NumValue(CSSO, "us-gaap/2025", END, 0, "shares", Decimal(v), 0)
        )
        parts.append((1, _part(member)))
        total += Decimal(v)
    if temp:
        st.num[(TEMP, END, 0)].append(
            NumValue(TEMP, "us-gaap/2025", END, 0, "shares", Decimal(temp), 0)
        )
        parts.append((1, TEMP))
        total += Decimal(temp)
    shown = Shown(
        company_id=1,
        data_point_name="shares_outstanding_resolved",
        period_grain="I",
        period_start=END,
        period_end=END,
        value=total,
        tags=(),
        accession="A",
        source_fact_ids=(),
        claim=Claim(
            "component", "BS", parts=tuple(parts), part_stmts=("UN",) * len(parts)
        ),
    )
    return prove_component(shown, st, Proof(shown, UNCHECKED))


def test_disjoint_classes_and_their_redeemable_count_are_proven():
    p = _prove([("CommonClassA", "500000"), ("CommonClassB", "13800000")], "41400000")
    assert p.verdict == PROVEN, p.reason_text


def test_mkly_with_a_member_that_includes_the_others_stays_unchecked():
    p = _prove(
        [
            ("CommonClassB", "6543103"),
            (INCLUDING, "17801250"),
            ("CommonClassA", "551250"),
        ]
    )
    assert p.verdict == UNCHECKED and "sign_not_established" in p.reason_text


@pytest.mark.parametrize(
    "parts",
    [
        ((_part(INCLUDING), "17801250"), (_part("CommonClassB"), "6543103")),
        (
            (_part("CommonClassAAndCommonClassB"), "438600000"),
            (_part("CommonClassB"), "15836724"),
        ),
        (
            (_part("CommonStockSubjectToRedemption"), "7187500"),
            (_part("CommonClassB"), "10625000"),
        ),
        (
            (_part("CommonClassA"), "25589480"),
            (_part("CommonClassB"), "25500000"),
            (_part("CommonClassC"), "89480"),
        ),
        ((_part("CommonClassA"), "100"), (_part("ClassAOrdinaryShares"), "90")),
        ((_part("CommonClassA"), "22000000"), (TEMP, "17250000")),
        ((CSSO, "100"), (_part("CommonClassB"), "90")),
        ((_part("CommonClassA"), "100"), ("-TreasuryStockShares", "5")),
    ],
)
def test_parts_that_are_not_shown_disjoint_are_unsigned(parts):
    assert share_class_signs("shares_outstanding_resolved", _values(*parts)) == {}


def test_only_a_share_count_is_read_this_way():
    parts = ((_part("CommonClassA"), "1"), (_part("CommonClassB"), "2"))
    assert share_class_signs("revenue_resolved", _values(*parts)) == {}
    assert share_class_signs("shares_outstanding", _values(*parts)) == {CSSO: 1}
