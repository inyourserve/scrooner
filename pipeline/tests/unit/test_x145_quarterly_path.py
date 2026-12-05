"""X145 on the quarterly/YTD path (Tag Expert ruling X144 finding, C cost_of_revenue 2026-12-05).

C's quarterly and YTD cost_of_revenue rows in canonical_fact come from analytics.company_tag_map era rows (one per fiscal year,
rule company_tag_map.structural@1) that the structural loader derives from the resolver's FY cells; no quarterly cell is read
from a filing line of its own. So the label-fit guard of the resolver (resolve_all.fallback_label_misfit) reaches the quarters
through the map: (1) a fallback line whose label does not fit loads no claim; (2) when the company's cost_of_revenue concept still
has other claims (not_presented years), the loader deletes the company's earlier structural era rows of the concept, so the
mistagged 2017-2020 eras go and the quarters in them are no longer mapped; the next tag-map rebuild (--apply) deletes
the canonical_fact rows it no longer produces. Mutation-checked: without the guard (1) loads a concept claim, and (2) is not reached.
Fixture: Citigroup FY2020 10-K income statement R2.htm:22 (data-team/tags/line_map/tools/test_x145_fallback_label.py)."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "data-team" / "tags" / "line_map" / "tools"
sys.path.insert(0, str(TOOLS))
import resolve_all  # noqa: E402
import test_x145_fallback_label as fx  # noqa: E402

from scrooner_pipeline.mapper import structural_loader as sl  # noqa: E402
from test_structural_loader_nodes import _row, _write  # noqa: E402

TAGS = {"CostOfRevenue": "us-gaap"}
CONCEPT = {"cost_of_revenue": 7}


def _resolver_row(lines: str) -> dict:
    r = fx._cor(fx._run(lines))
    dec = {"derived": "derived_not_printed"}.get(r["status"], r["status"])
    return _row(
        cik="0000831001",
        ticker="C",
        data_point="cost_of_revenue",
        period_end="2020-12-31",
        decision=dec,
        accession=fx.ACC,
        nodes=(r["nodes"] or "") + " | why: " + r["why"],
        value="" if r["value"] is None else str(r["value"]),
        flags=r["flags"] or "",
    )


def _claims(tmp_path: Path, lines: str):
    return sl.read_claims(_write(tmp_path, _resolver_row(lines)))[0]


def test_a_rejected_fallback_loads_no_claim_and_a_fitting_one_does(tmp_path: Path):
    assert (
        _claims(tmp_path, fx.C_IS) == []
    )  # the mistag: no concept claim, no map row, no quarters
    fit = fx.C_IS.replace(
        "Total provisions for credit losses and for benefits and claims",
        "Total cost of revenue",
    )
    (c,) = _claims(tmp_path, fit)
    assert c.decision == "mapped"


def _existing(i: int, year: int) -> dict:
    return {
        "id": i,
        "rule_id": sl.RULE_ID,
        "decided_by": "structural_resolver",
        "era_from": date(year, 1, 1),
        "era_to": date(year, 12, 31),
        "canonical_concept_id": 7,
        "parent_concept_id": None,
        "decision": "concept",
        "taxonomy": "us-gaap",
        "tag": "CostOfRevenue",
        "sign": 1,
        "components": None,
        "reason_class": None,
        "serve_note": None,
        "evidence_adsh": "0000831001-21-000042",
    }


def test_the_loader_drops_the_mistagged_era_rows_when_the_concept_has_other_claims(
    tmp_path: Path,
):
    existing = [_existing(10 + i, 2017 + i) for i in range(4)]  # live C rows 1572022-25
    np_row = _row(
        cik="0000831001",
        ticker="C",
        data_point="cost_of_revenue",
        period_end="2021-12-31",
        decision="not_presented",
        accession="0000831001-22-000036",
        nodes=" | why: the income statement has no cost_of_revenue node",
    )
    (c,) = sl.read_claims(_write(tmp_path, np_row))[0]
    rows = sl.build_rows(
        c,
        date(2021, 1, 1),
        date(2021, 12, 31),
        1,
        "0000831001",
        "cost_of_revenue",
        {"cost_of_revenue": "income_statement"},
        TAGS,
    )
    rows = [sl.normalize(r, {}, CONCEPT, sl.RULE_ID, []) for r in rows]
    plan = sl.plan_company(
        existing,
        [(c, date(2021, 1, 1), date(2021, 12, 31), rows)],
        {7: "cost_of_revenue"},
    )
    assert sorted(plan.own_delete) == [10, 11, 12, 13]
    assert not [r for r in plan.inserts if r.get("tag") == "CostOfRevenue"]
