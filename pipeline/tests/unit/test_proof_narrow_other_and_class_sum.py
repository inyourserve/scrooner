"""Stored sums that are wrong for a reason the signs cannot repair: GBTG FY2021 and BIIB FY2015 other income (the map
takes interest out of a narrow "Other" line that never held it) and MKLY's share count (the member that already
includes Class A is added to Class A again). None stays PROVEN, and no re-derived figure becomes a value."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.fsn_store.pilot import blank_disagreements
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.prove import UNCHECKED, Claim, Shown, prove_cell

FIX = json.loads(
    (
        Path(__file__).parents[1] / "fixtures/sign_vintage/other_income_gbtg_biib.json"
    ).read_text()
)


def _other_income(name, value):
    f = FIX[name]
    end = date.fromisoformat(f["end"])
    st = FilingStructure(f["accession"], "1", "10-K", None, end)
    for parent, children in f["calc"].items():
        for child, weight in children.items():
            st.calc_children[parent].append((child, weight < 0))
            st.calc_parents[child].add(parent)
    for tag, v in f["values"].items():
        st.num[(tag, end, 4)].append(
            NumValue(tag, "us-gaap/2023", end, 4, "USD", Decimal(v), f["dcml"])
        )
    parts = tuple((s, t) for s, t in f["parts"])
    shown = Shown(
        1,
        "other_income_expense_net",
        "FY",
        date(end.year, 1, 1),
        end,
        Decimal(value),
        (),
        st.adsh,
        (),
        claim=Claim("component", "UN", parts=parts, part_stmts=("UN",) * len(parts)),
    )
    return prove_cell(shown, st, "q")


@pytest.mark.parametrize("name", ["GBTG", "BIIB"])
@pytest.mark.parametrize("which", ["stored", "x244_sum", "correct"])
def test_narrow_other_base_is_never_proven_and_derives_no_figure(name, which):
    # neither the stored figure nor the sum of the filing-signed parts: interest has no claimed total to leave
    p = _other_income(name, FIX[name][which])
    assert p.verdict == UNCHECKED, p.reason_text
    assert p.reason_text.startswith("sign_not_established")
    assert p.position_value is None


def test_a_disagree_blanks_the_cell_and_never_writes_the_proofs_figure():
    row = {
        "company_id": 1,
        "data_point_name": "other_income_expense_net",
        "period_grain": "FY",
        "fsn_end": "2021-12-31",
        "value": FIX["GBTG"]["stored"],
        "state": "value",
    }
    disagree = {
        "id": 7,
        "company_id": 1,
        "data_point_name": "other_income_expense_net",
        "period_grain": "FY",
        "period_end": date(2021, 12, 31),
        "shown_value": Decimal(FIX["GBTG"]["stored"]),
        "position_value": Decimal(FIX["GBTG"]["x244_sum"]),
    }
    loaded, unmatched = blank_disagreements([row], [disagree])
    assert not unmatched
    assert [(r["value"], r["state"]) for r in loaded] == [(None, "defect")]


# MKLY 0001213900-26-021733, balance sheet date 2025-12-31
MKLY = {
    "CommonClassB": "6543103",
    "ClassAOrdinarySharesIncludingSubjectToPossibleRedemption": "17801250",
    "CommonClassA": "551250",
}


@pytest.mark.parametrize("shown_value", [24895603, 24344353])
def test_a_member_that_includes_class_a_is_never_proven_added_to_class_a(shown_value):
    end = date(2025, 12, 31)
    st = FilingStructure("a", "0002067592", "10-K", None, end)
    st.pre.append(
        PreLine(4, 1, "BS", "CommonStockSharesOutstanding", "v", "shares", False)
    )
    for member, v in MKLY.items():
        st.dim_num[
            ("CommonStockSharesOutstanding", end, 0, f"ClassOfStock={member};")
        ].append(
            NumValue(
                "CommonStockSharesOutstanding", "v", end, 0, "shares", Decimal(v), 0
            )
        )
    parts = tuple((1, f"CommonStockSharesOutstanding[ClassOfStock={m}]") for m in MKLY)
    shown = Shown(
        4713,
        "shares_outstanding_resolved",
        "I",
        end,
        end,
        Decimal(shown_value),
        (),
        "a",
        (),
        claim=Claim("component", "UN", parts=parts, part_stmts=("UN",) * 3),
    )
    p = prove_cell(shown, st, "q")
    assert p.verdict == UNCHECKED, (p.verdict, p.reason_text)
    assert p.checks["component_parts"]["missing"] == []
    assert p.reason_text.startswith("sign_not_established")
