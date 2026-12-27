"""The filing read of 2026-12-27 (20 cells, seed 20261227; .runs/2026-12-27-authority-flip-filing-read.json): the copy
dedupe leaves authoritative must print the value read in the filings. The fixture is the database copies of each cited
fact's key, with the face lines and decimals of their filings. WTRG (another registrant's statements in an 8-K) is a
separate class and not in the fixture."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.common.authority import FaceIndex
from scrooner_pipeline.normalizer.dedupe import plan_authority

CASES = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "dedupe_filing_read_2026_12_27.json"
    ).read_text()
)


def _d(x):
    return date.fromisoformat(x) if x else None


def _plan(case):
    rows, promoted = [], {}
    for r in case["rows"]:
        (fid, value, filed, filing_id, form, auth, derived, por, accn, created, supersedes, place, end, ptype, start,
         rule, resolved) = r  # fmt: skip
        rows.append((fid, 1, 1, 1, Decimal(value), _d(filed), filing_id, form, auth, derived, _d(por), accn,
                     datetime.fromisoformat(created), supersedes, _d(place), _d(end), ptype, _d(start), case["tag"]))  # fmt: skip
        if rule and not rule.startswith(("demoted", "precision")):
            promoted[fid] = datetime.fromisoformat(resolved)
    faces = FaceIndex()
    for accn, form, por in case["judged"]:
        faces.filings[accn] = (form, _d(por), (date.min, 0.0))
    for accn, stmt, ddate, qtrs in case["faces"]:
        if ddate:
            faces.prints.setdefault((accn, case["tag"]), []).append(
                (stmt, _d(ddate), qtrs)
            )
    dcml = {
        r[0]: d
        for r in case["rows"]
        for accn, ddate, qtrs, d in case["dcml"]
        if accn == r[8] and ddate == r[12]
    }
    plan = plan_authority(rows, dcml=dcml, promoted=promoted, faces=faces)
    state = {r[0]: r[8] for r in rows}
    state.update({f: True for f in plan.set_true})
    state.update({f: False for f in plan.set_false})
    return sorted(r[4] for r in rows if state[r[0]])


@pytest.mark.unit
@pytest.mark.parametrize(
    "case", CASES, ids=[f"{c['ticker']}-{c['concept']}" for c in CASES]
)
def test_the_authoritative_copy_prints_what_the_filing_read_found(case):
    assert _plan(case) == [Decimal(case["want_value"])]


@pytest.mark.unit
def test_sofi_fy2020_equity_is_the_operating_company_not_the_shell():
    (sofi,) = [c for c in CASES if c["ticker"] == "SOFI"]
    assert _plan(sofi) == [Decimal("-120115000")]
