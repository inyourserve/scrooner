"""X259: a later filing replaces a claim's sum only when it prints the SAME line. Stored facts and calculation links of
BIIB and GBTG (2026-12-26); GD and JEF are the real restatements that must stay restatements."""

from __future__ import annotations

from decimal import Decimal as D

import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.mapper import cell_rules as cr

OTHER, IE, II, BAND = (
    "OtherNonoperatingIncomeExpense",
    "InterestExpense",
    "InvestmentIncomeInterest",
    "NonoperatingIncomeExpense",
)
FX, GAIN = (
    "ForeignCurrencyTransactionGainLossBeforeTax",
    "GainLossOnSaleOfInvestments",
)

# element: (as first filed, later filing); calc: filing -> parent -> {(child, sign)}
BIIB = (
    {
        OTHER: (-123700000, -13800000),
        IE: (95500000, 95500000),
        II: (22100000, 22100000),
    },
    {OTHER: {(FX, 1), (GAIN, 1), (IE, -1), (II, 1), ("ImpairmentOfInvestments", -1)}},
    {BAND: {(FX, 1), (GAIN, 1), (IE, -1), (II, 1), (OTHER, 1)}},
    -50300000,
)
GBTG = (
    {OTHER: (19064316, 8000000), IE: (5465, 53000000), II: (371004, 1000000)},
    {
        OTHER: {
            ("FairValueAdjustmentOfWarrants", -1),
            (IE, -1),
            (II, 1),
            ("OtherNonoperatingExpense", -1),
        }
    },
    {},
    18698777,
)
SIGNS = {OTHER: 1, IE: 1, II: -1}


def _source(parts, base_calc, later_calc):
    rows, lines, calc = [], [], []
    for tag, (was, now) in parts.items():
        rows.append(("B0", tag, "2015-12-31", 4, "B0", "2016-02-03", D(was), -5))
        rows.append(("B0", tag, "2015-12-31", 4, "L1", "2018-02-01", D(now), -5))
        lines.append(("B0", tag, "IS", 2, 1, tag, []))
        lines.append(("L1", tag, "IS", 2, 1, tag, []))
    for acc, links in (("B0", base_calc), ("L1", later_calc)):
        calc += [(acc, p, c, s) for p, kids in links.items() for c, s in kids]
    return dc.BundleFactSource(
        {"restate_prints": rows, "face_lines": lines, "calc_children": calc}
    )


def _cell(parts, shown):
    keys = [(t, "", SIGNS[t]) for t in parts]
    return ("other_income_expense_net", "2015", "2015-12-31", 4, "B0", keys, D(shown))


@pytest.mark.parametrize("parts,base_calc,later_calc,claim", [BIIB])
def test_the_claim_stands_when_the_later_filing_prints_a_narrower_line(
    parts, base_calc, later_calc, claim
):
    # the claim stands; the filing passed over is on record with its value and the differing part (BIIB: 59.6M)
    (f,) = dc.restate_findings(
        [_cell(parts, claim)], _source(parts, base_calc, later_calc)
    )
    assert f.severity == "INFO"
    assert f.detail == (
        f"X259 passed over L1: it gives 59600000 (shown {claim}), but "
        f"{OTHER} has other calculation children there than in B0"
    )
    assert (
        cr.authoritative_copies(
            [_cell(parts, claim)], _source(parts, base_calc, later_calc)
        )
        == {}
    )
    # the judge of a stale value does not take the re-summed figure as the restated column either
    resum = sum(SIGNS[t] * D(now) for t, (_, now) in parts.items())
    face = [("IS", 2, 1, "x", frozenset())]
    args = (
        "other_income_expense_net",
        resum,
        ",".join(parts),
        [(t, D(was)) for t, (was, _) in parts.items()],
        D(claim),
        {t: (D(was), -5) for t, (was, _) in parts.items()},
        {t: (D(now), -5) for t, (_, now) in parts.items()},
        {t: face for t in parts},
        {t: face for t in parts},
    )
    assert not cr.restated_column(*args, None, base_calc, later_calc)
    assert cr.restated_column(*args, None, base_calc, base_calc)


@pytest.mark.parametrize("parts,base_calc,later_calc,claim", [BIIB])
def test_the_same_components_still_restate(parts, base_calc, later_calc, claim):
    (f,) = dc.restate_findings(
        [_cell(parts, claim)], _source(parts, base_calc, base_calc)
    )
    assert f.severity == "FAIL"


def test_gbtg_fy2021_is_not_the_same_line():
    """Only this is asserted for GBTG: neither value of the cell is verified. The claim's filing is the pre-merger shell's
    10-K, a separate source defect (X264)."""
    parts, base_calc, later_calc, _ = GBTG
    assert not dc.same_components(base_calc, later_calc, [(t, t) for t in parts])


def test_a_leaf_part_that_changed_value_is_a_restatement():
    """GD D&A FY2018: Depreciation 493 -> 436 (discontinued operations); neither part sums anything in either filing."""
    m = 1000000
    parts = {
        "Depreciation": (493 * m, 436 * m),
        "AmortizationOfIntangibleAssets": (270 * m, 270 * m),
    }
    keys = [(t, "", 1) for t in parts]
    cell = (
        "depreciation_and_amortization",
        "2018",
        "2015-12-31",
        4,
        "B0",
        keys,
        D(763 * m),
    )
    (f,) = dc.restate_findings([cell], _source(parts, {}, {}))
    assert f.severity == "FAIL"


def test_a_pass_over_is_named_on_the_finding_of_the_filing_that_decides():
    """An older later filing with the same components restates; the newest one printed another line: both are visible."""
    parts, base_calc, later_calc, claim = BIIB
    src = _source(parts, base_calc, later_calc)
    for tag, (was, _) in parts.items():
        now = D(-130000000) if tag == OTHER else D(was)
        src.b["restate_prints"].append(
            ("B0", tag, "2015-12-31", 4, "L0", "2017-02-01", now, -5)
        )
    src.b["calc_children"] += [
        ("L0", p, c, s) for p, kids in base_calc.items() for c, s in kids
    ]
    (f,) = dc.restate_findings([_cell(parts, claim)], src)
    assert (f.severity, "L0" in f.detail) == ("FAIL", True)
    assert "; X259 passed over L1: it gives 59600000" in f.detail
