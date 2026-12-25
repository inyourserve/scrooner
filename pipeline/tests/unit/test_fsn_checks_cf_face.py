"""cf_parts_eq_change on real cash-flow faces (FSN face copies; X164 verification 2026-12-25). Each case lists the
printed lines of one column in order; values in millions unless noted."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from scrooner_pipeline.fsn_store import checks

D = date(2019, 12, 31)
CFO = "NetCashProvidedByUsedInOperatingActivities"
CFI = "NetCashProvidedByUsedInInvestingActivities"
CFF = "NetCashProvidedByUsedInFinancingActivities"
FX = "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
FX_TOTAL = FX + "IncludingDisposalGroupAndDiscontinuedOperations"
FX_DISC = FX + "DisposalGroupIncludingDiscontinuedOperations"
CHANGE = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect"
SHORT = "CashAndCashEquivalentsPeriodIncreaseDecrease"


def _run(lines, instants=(), tree=()):
    """lines: (tag, millions[, negating[, label]]); instants: tags the filer tagged as balances, not durations."""
    col, values, face = {}, {}, []
    for tag, v, *rest in lines:
        negating = rest[0] if rest else False
        label = rest[1] if len(rest) > 1 else ""
        pr = checks.Print(tag, "v", Decimal(v) * 1_000_000, -5, None)
        if tag in instants:
            values[(tag, D, 0)] = pr
        else:
            col.setdefault((tag, "v"), pr)
        face.append((1, tag, "v", negating, label))
    groups = {(str(p), "v", 1): [(c, "v", 1) for c in kids] for p, kids in tree}
    return checks.cf_change_check(col, groups, checks.face_column(face, col, values, D))


SECTIONS_APH = [(CFO, "1144.2"), (CFI, "-380.2"), (CFF, "-140.1")]


@pytest.mark.unit
def test_aph_total_fx_tag():
    # 0001558370-20-000728 R8, FY2017
    got = _run([*SECTIONS_APH, (FX_TOTAL, "60.6"), (CHANGE, "684.5")])
    assert got["ok"] and got["detail"]["fx_tag"] == FX_TOTAL


@pytest.mark.unit
def test_aiz_total_fx_preferred_over_continuing_only():
    # 0001267238-22-000006 R11:69-71, FY2019: -1.6 continuing, +0.3 discontinued, -1.3 total
    got = _run(
        [
            (CFO, "1413.4"),
            (CFI, "-619.8"),
            (CFF, "-179.2"),
            (FX + "ContinuingOperations", "-1.6"),
            (FX_DISC, "0.3"),
            (FX_TOTAL, "-1.3"),
            (CHANGE, "613.1"),
        ]
    )
    assert got["ok"] and got["detail"]["fx_tag"] == FX_TOTAL


@pytest.mark.unit
def test_et_discontinued_line_after_the_sections():
    # 0001276187-18-000011 R7:63, FY2015
    disc = "NetCashProvidedByUsedInDiscontinuedOperations"
    got = _run(
        [(CFO, "2979"), (CFI, "-9735"), (CFF, "6785"), (disc, "-283"), (SHORT, "-254")]
    )
    assert got["ok"] and got["detail"]["between"] == [disc]


@pytest.mark.unit
@pytest.mark.parametrize(
    "cfo,cfi,cff,fx,held,change",
    [
        ("1908", "-887", "-946", "12", "61", "26"),
        ("31", "-1137", "698", "54", "-96", "-258"),
    ],
)
def test_jci_held_for_sale_line_tagged_as_instant(cfo, cfi, cff, fx, held, change):
    # 0000833444-18-000053 R6:46-49: negating label, value tagged as a balance
    hfs = "CashAndCashEquivalentsHeldForSale"
    lines = [
        (CFO, cfo),
        (CFI, cfi),
        (CFF, cff),
        ("EffectOfExchangeRateOnCashAndCashEquivalents", fx),
        (hfs, held, True, "Change in cash held for sale"),
        (SHORT, change),
    ]
    assert _run(lines, instants={hfs})["ok"]


@pytest.mark.unit
def test_clf_subtotal_and_less_line():
    # 0000764065-19-000025 R6:34-37, FY2016: 38.2 is a subtotal; the "LESS:" line is subtracted
    got = _run(
        [
            (CFO, "303.0"),
            (CFI, "-57.9"),
            (CFF, "-206.4"),
            ("EffectOfExchangeRateOnCashAndCashEquivalents", "-0.5"),
            ("IncreaseDecreaseinCashIncludingDiscontinuedOperations", "38.2"),
            (
                "IncreaseDecreaseinCashofDiscontinuedOperations",
                "35.3",
                True,
                "LESS: INCREASE (DECREASE) IN CASH FROM DISCONTINUED OPERATIONS",
            ),
            (SHORT, "73.5"),
        ]
    )
    assert got["ok"] and got["rhs"] == Decimal("73500000")


@pytest.mark.unit
def test_hsic_misprinted_change_stays_failing_though_its_calc_tree_foots():
    # 0001000228-20-000018 R8, FY2017: prints 224.554, but 115.335 + (3.058) = 112.277; the filer's calc tree
    # adds the two changes on top of the sections and foots the misprint
    cont = CHANGE + "ContiuningOperations"
    disc = "Cashcashequivalentsrestrictedcashperiodincreasedecreasedisposalgroup"
    lines = [
        (CFO, "545.515"),
        (CFI, "-342.276"),
        (CFF, "-112.551"),
        (FX, "26.985"),
        (FX_DISC, "-5.396"),
        (cont, "115.335"),
        (disc, "-3.058"),
        (CHANGE, "224.554"),
    ]
    tree = [(CHANGE, (CFF, CFI, CFO, FX, FX_DISC, cont, disc))]
    got = _run(lines, tree=tree)
    assert not got["ok"]
    assert got["rhs"] == Decimal("112277000")


@pytest.mark.unit
def test_a_face_that_does_not_add_up_stays_failing():
    got = _run(
        [*SECTIONS_APH, ("CashReclassifiedToHeldForSale", "-5"), (CHANGE, "684.5")]
    )
    assert not got["ok"]


@pytest.mark.unit
def test_total_fx_named_when_continuing_only_also_ties():
    got = _run(
        [
            *SECTIONS_APH,
            (FX + "ContinuingOperations", "60.6"),
            (FX_TOTAL, "60.6"),
            (CHANGE, "684.5"),
        ]
    )
    assert got["ok"] and got["detail"]["fx_tag"] == FX_TOTAL
