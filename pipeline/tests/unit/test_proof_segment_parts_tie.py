"""A sum of business-segment lines is PROVEN only when it ties to a printed total (ruling 2026-12-26). PACCAR FY2023 prints a
debt line per segment and no total for them: the parts add up to the shown value by construction, so the cell stays
UNCHECKED (served derived). Ford FY2021 prints segment figures that tie to total liabilities and total current liabilities."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from scrooner_pipeline.proof import prove
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue
from scrooner_pipeline.proof.prove import PROVEN, UNCHECKED, Claim, Shown
from scrooner_pipeline.proof.rules import RULES

FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "data-team/tags/line_map/tools/fixture_debt_primary_facts.json"
)
FX = json.loads(FIXTURE.read_text())


def _structure(f: dict) -> FilingStructure:
    s = FilingStructure(
        adsh=f["a"], cik=f["cik"], form="10-K", filed=None, period=date.fromisoformat(f["p"])
    )
    for rec in f["facts"].split("~"):
        x = rec.split("|")
        d = date.fromisoformat(x[1])
        nv = NumValue(x[0], "us-gaap/2023", d, 0, "USD", Decimal(x[-1]), -5)
        if len(x) == 3:
            s.num[(x[0], d, 0)].append(nv)
        elif not x[3]:
            s.dim_num[(x[0], d, 0, x[4])].append(nv)
    for rec in filter(None, f["calc"].split("~")):
        grp, parent, child, weight = rec.split("|")
        arc = (child, Decimal(weight) < 0)
        if arc not in s.calc_children[parent]:  # as fsn.py loads it: the sign rule reads this
            s.calc_children[parent].append(arc)
        s.calc_groups[parent][grp].append(arc)
        s.calc_parents[child].add(parent)
    return s


def _prove(name: str, parts: list[str]) -> prove.Proof:
    f = FX[name]
    s = _structure(f)
    end = date.fromisoformat(f["p"])
    value = Decimal(0)
    for part in parts:
        tag, segs = prove.split_part(part)
        nv = s.dim_num[(tag, end, 0, segs)] if segs else s.num[(tag, end, 0)]
        value += nv[0].value
    shown = Shown(
        company_id=1,
        data_point_name="total_debt_resolved",
        period_grain="I",
        period_start=None,
        period_end=end,
        value=value,
        tags=tuple(p.split("[")[0] for p in parts),
        accession=f["a"],
        source_fact_ids=(1,),
        presentation_scale=5,
        claim=Claim(
            "component",
            "BS",
            parts=tuple((1, p) for p in parts),
            part_stmts=("BS",) * len(parts),
        ),
    )
    return prove._prove_cell(shown, s, None)


PCAR = [
    "CommercialPaperAndBankLoans[BusinessSegments=FinancialServices]",
    "NotesPayable[BusinessSegments=FinancialServices]",
]
FORD = [
    f"{tag}[BusinessSegments={member},ConsolidationItems=OperatingSegments]"
    for tag in ("DebtCurrent", "LongTermDebtAndCapitalLeaseObligations")
    for member in ("CompanyExcludingFordCredit", "FordCredit")
]


def test_segment_lines_with_no_printed_total_are_never_proven():
    p = _prove("PCAR_2023", PCAR)
    assert p.verdict == UNCHECKED and p.reason_code is None, (p.verdict, p.reason_text)
    assert p.checks["segment_parts_tie"]["status"] == "unchecked"
    assert [c["tag"] for c in p.checks["component_parts"]["found"]] == PCAR


def test_segment_lines_that_tie_to_the_printed_totals_are_proven():
    p = _prove("F_2021", FORD)
    assert p.verdict == PROVEN, (p.verdict, p.reason_text, p.checks)
    assert p.checks["segment_parts_tie"]["status"] == "pass"


def test_the_rule_selects_segment_claims_only():
    plain = Shown.__new__(Shown)
    object.__setattr__(plain, "claim", Claim("component", "BS", parts=((1, "LongTermDebt"),)))
    assert not RULES["segment_parts_tie"].applies(plain)


def test_a_printed_total_that_does_not_equal_the_sum_is_no_tie(monkeypatch):
    f = dict(FX["F_2021"])
    f["facts"] = "~".join(
        x.rsplit("|", 1)[0] + "|1" if x.startswith(("Liabilities|2021", "LiabilitiesCurrent|2021")) else x
        for x in f["facts"].split("~")
    )
    monkeypatch.setitem(FX, "F_wrong_totals", f)
    p = _prove("F_wrong_totals", FORD)
    assert p.verdict == UNCHECKED, (p.verdict, p.reason_text)
