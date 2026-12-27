"""X145 in the cell proof: a tag match alone never proves a cell whose printed line label names another line (C cost_of_revenue
FY2017-20 was PROVEN on CostOfRevenue = 'Total provisions for credit losses and for benefits and claims'). The proof and the
resolver's fallback call ONE function (common/role_label.py). Mutation-checked: without the proof's call the mistag case is PROVEN;
without the shared call in the resolver, patching the function does not reach it."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from scrooner_pipeline.common import role_label
from scrooner_pipeline.proof import prove as pv

from tests.unit.test_cell_proof import FY_END, shown, structure

MISTAG = "Total provisions for credit losses and for benefits and claims"


def _cor_cell():
    return shown(
        "cost_of_revenue_resolved",
        "220000000000",
        "FY",
        tags=("CostOfGoodsAndServicesSold",),
    )


def _with_label(label: str):
    s = structure()
    s.pre = [
        replace(x, label=label) if x.tag == "CostOfGoodsAndServicesSold" else x
        for x in s.pre
    ]
    return s


@pytest.mark.unit
def test_a_cost_line_proves_and_the_mistagged_provisions_line_does_not():
    ok = pv.prove_cell(_cor_cell(), _with_label("Cost of sales"), "2025q4")
    assert ok.verdict == pv.PROVEN, (ok.verdict, ok.reason_code)
    bad = pv.prove_cell(_cor_cell(), _with_label(MISTAG), "2025q4")
    assert (bad.verdict, bad.reason_code) == (pv.DISAGREE, "role_label_misfit")
    assert MISTAG in bad.reason_text and bad.fsn_label == MISTAG


@pytest.mark.unit
def test_a_data_point_without_label_rules_is_not_judged():
    cell = shown("total_assets_resolved", "359241000000", "I")
    assert pv.prove_cell(cell, structure(), "2025q4").verdict == pv.PROVEN
    assert not role_label.label_misfit("total_assets_resolved", MISTAG)
    assert role_label.label_misfit("cost_of_revenue_resolved", MISTAG)
    assert not role_label.label_misfit(
        "cost_of_revenue", "Purchased crude oil and products"
    )


@pytest.mark.unit
def test_resolver_and_proof_share_one_function(monkeypatch):
    tools = (
        Path(__file__).resolve().parents[3]
        / "data-team"
        / "tags"
        / "line_map"
        / "tools"
    )
    sys.path.insert(0, str(tools))
    import resolve_all
    import test_x145_fallback_label as fx

    monkeypatch.setattr(role_label, "misfit", lambda fit, notfit, label: False)
    cor = fx._cor(fx._run(fx.C_IS))
    assert cor["status"] == "mapped"  # the resolver goes through role_label.misfit
    monkeypatch.undo()
    cor = fx._cor(fx._run(fx.C_IS))
    assert cor["status"] != "mapped"
    assert resolve_all.fallback_label_misfit is not None


@pytest.mark.unit
def test_revenue_read_from_a_profit_line_does_not_prove():
    """X274: MPLX FY2017-21 revenue was PROVEN on 'Income from operations': the claim comes from the company's own map."""
    base = structure()
    line = next(x for x in base.pre if x.tag.startswith("Revenue"))
    value = next(
        str(v.value)
        for (t, _d, q), vs in base.num.items()
        if t == line.tag and q == 4
        for v in vs
    )
    cell = shown("revenue_sanity_resolved", value, "FY", tags=(line.tag,))

    def proof(label: str):
        s = structure()
        s.pre = [replace(x, label=label) if x.tag == line.tag else x for x in s.pre]
        return pv.prove_cell(cell, s, "2025q4")

    assert proof("Net sales").verdict == pv.PROVEN
    bad = proof("Income from operations")
    assert (bad.verdict, bad.reason_code) == (pv.DISAGREE, "revenue_is_a_profit_line")
