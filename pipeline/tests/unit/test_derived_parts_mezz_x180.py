"""X180 in the mapper's derivation and the proof (population audit 2026-12-25, MCK 2026-03-31, 0000927653-26-000069 R5).
Mutation check: without mezzanine_band the band is empty and the first test fails."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.mapper import derived_cells as dc
from scrooner_pipeline.mapper import top100_coverage as tc

END = date(2026, 3, 31)
MCK = [
    (20, "LiabilitiesCurrent", "Total current liabilities", 67017),
    (25, "OtherLiabilitiesNoncurrent", "Other non-current liabilities", 2659),
    (26, "CommitmentsAndContingencies", "Commitments and contingent liabilities", None),
    (27, "RedeemableNoncontrollingInterestEquityCommonCarryingAmount", "Redeemable noncontrolling interests", 943),
    (28, "StockholdersEquityAbstract", "McKesson Corporation stockholders deficit", None),
    (37, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Total deficit", -1777),
]  # fmt: skip


def test_the_band_is_read_from_the_filing_face_rows():
    rows = [
        ("A", 5, ln, t, lb, END if v is not None else None, v) for ln, t, lb, v in MCK
    ]
    got = dc.face_mezz_from_rows(rows, {7: (END, END, "instant")})
    assert got == {
        7: {
            "A": [
                ("RedeemableNoncontrollingInterestEquityCommonCarryingAmount", D(943))
            ]
        }
    }


# X182 display: a resolver row carrying a hold flag opens the cell with its reason
def test_x182_the_held_cell_is_open_on_the_display():
    r = dict(
        display=tc.SHOWN_VALUE,
        ticker="DQWS",
        data_point="operating_expenses",
        period_end="2021-12-31",
        shown_value="500588",
    )
    steps = {
        ("DQWS", "operating_expenses"): [
            (
                date(2021, 12, 31),
                dict(
                    decision="no_role",
                    flags="x;face_identity_hold",
                    nodes=" | why: held: line",
                ),
            )
        ]
    }
    tc.attach_badges([r], steps)
    assert (
        r["display"] == tc.OPEN
        and r["reason_code"] == "face_identity_failed"
        and r["reason"] == "held: line"
    )


def test_x195_gross_profit_over_a_cost_that_excludes_da_is_badged_before_da():
    from datetime import date

    from scrooner_pipeline.mapper import top100_coverage as tc

    r = {
        "ticker": "DIS",
        "data_point": "gross_profit",
        "period_end": "2016-09-30",
        "display": tc.SHOWN_VALUE,
        "shown_value": "25639",
        "_sector": "general",
        "parts": "revenue - cost of revenue",
        "tag": "",
    }
    gp = {
        "decision": "derived_not_printed",
        "flags": "derived:revenue-cost_of_revenue",
        "value": "25639",
    }
    cor = {
        "decision": "component_sum",
        "flags": "cor_band;cor_excludes_da",
        "value": "29993",
    }
    end = date(2016, 9, 30)
    tc.attach_badges(
        [r],
        {
            ("DIS", "gross_profit"): [(end, gp)],
            ("DIS", "cost_of_revenue"): [(end, cor)],
        },
    )
    assert r["badge"] == tc.COR_BEFORE_DA_BADGE and r["display"] == tc.SHOWN_VALUE
