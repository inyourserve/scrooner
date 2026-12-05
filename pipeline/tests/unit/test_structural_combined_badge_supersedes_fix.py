"""A combined-class hand fix does not win a cell the resolver now serves as the combined line with its badge (X143).

MSFT depreciation_and_amortization FY2015-24: the 2026-11-13 reader fixes said `combined`; resolver .96 serves the printed
line 'Depreciation, amortization, and other' with the badge combined:<label>. The fix won the cell, the cell stayed OPEN and
the canary gate failed (open_shown 12 -> 24). Both paths share structural_loader.combined_badge_supersedes_fix. Each
assertion fails with the predicate reverted to `return False`."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from scrooner_pipeline.mapper import structural_direct as sd
from scrooner_pipeline.mapper import structural_loader as sl
from test_structural_loader_nodes import _row, _write

DP = "depreciation_and_amortization"
NODES = (
    "DepreciationAmortizationAndOther=5957000000 [R7.htm:7] | why: the only printed line holding "
    "depreciation_and_amortization is the combined line"
)


def _claim(tmp_path: Path, flags: str) -> sl.Claim:
    p = _write(
        tmp_path,
        _row(data_point=DP, decision="mapped", nodes=NODES, value="5957000000", flags=flags),
    )
    (c,) = sl.read_claims(p)[0]
    return c


BADGED = "roles;face;combined:Depreciation%2C amortization%2C and other"


def test_predicate(tmp_path: Path):
    c = _claim(tmp_path, BADGED)
    assert sl.combined_badge_supersedes_fix([("combined", None)], c)
    assert sl.combined_badge_supersedes_fix(
        [("not_in_template", "line_presented_combined")], c
    )
    # a fix that maps a tag, or a not_in_template for another reason, still wins; so does a claim with no badge or no claim
    assert not sl.combined_badge_supersedes_fix([("concept", None)], c)
    assert not sl.combined_badge_supersedes_fix(
        [("combined", None), ("concept", None)], c
    )
    assert not sl.combined_badge_supersedes_fix(
        [("not_in_template", "structural_not_presented")], c
    )
    assert not sl.combined_badge_supersedes_fix(
        [("combined", None)], _claim(tmp_path, "roles;face")
    )
    assert not sl.combined_badge_supersedes_fix([("combined", None)], None)
    assert not sl.combined_badge_supersedes_fix([], c)


def _fix_maprow(decision: str, reason_class: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        rule_id=sl.HAND_FIX_RULE_ID,
        serve_note="reader fix (company_tag_map.docmap_fix@1)",
        decision=decision,
        reason_class=reason_class,
        tag=None,
        canonical_concept_id=7,
        parent_concept_id=None,
        era_from=date(2015, 1, 1),
        era_to=date(2015, 12, 31),
    )


def test_direct_serving_follows_the_badged_claim(tmp_path: Path):
    end = date(2015, 6, 30)
    fix = [_fix_maprow("combined", None)]
    assert not sd._fix_covers(fix, 7, end, _claim(tmp_path, BADGED))
    assert sd._fix_covers(fix, 7, end, _claim(tmp_path, "roles;face"))
    assert sd._fix_covers(fix, 7, end)


def _fix_row(decision: str) -> dict:
    return {
        "id": 5,
        "rule_id": sl.HAND_FIX_RULE_ID,
        "decided_by": "reader_fix",
        "era_from": date(2015, 1, 1),
        "era_to": date(2015, 12, 31),
        "canonical_concept_id": 7,
        "parent_concept_id": None,
        "decision": decision,
        "taxonomy": "msft",
        "tag": "DepreciationAmortizationAndOther" if decision == "combined" else None,
        "sign": 1,
        "components": [DP, "other_noncash"] if decision == "combined" else None,
        "reason_class": None,
        "serve_note": "reader fix (company_tag_map.docmap_fix@1): a reader's own read of the 10-K",
        "evidence_adsh": "0000789019-15-000001",
    }


def _plan(existing: list[dict], tmp_path: Path, flags: str) -> sl.Plan:
    c = _claim(tmp_path, flags)
    rows = sl.build_rows(
        c,
        date(2015, 1, 1),
        date(2015, 12, 31),
        4,
        "0000789019",
        DP,
        {DP: "cash_flow"},
        {"DepreciationAmortizationAndOther": "msft"},
    )
    rows = [sl.normalize(r, {}, {DP: 7}, sl.RULE_ID, []) for r in rows]
    return sl.plan_company(
        existing, [(c, date(2015, 1, 1), date(2015, 12, 31), rows)], {7: DP}
    )


def test_loader_cuts_the_combined_fix_and_writes_the_claim(tmp_path: Path):
    plan = _plan([_fix_row("combined")], tmp_path, BADGED)
    assert [e["agrees"] for e in plan.exceptions] == ["superseded"]
    assert 5 in plan.deletes
    assert plan.value_cells == 1
    # no badge on the claim: the hand fix wins its cell as before
    kept = _plan([_fix_row("combined")], tmp_path, "roles;face")
    assert [e["agrees"] for e in kept.exceptions] == ["no"]
    assert 5 not in kept.deletes and kept.value_cells == 0
