"""Decision 12 / X87: which later filing is a later print of a year-end (X233)."""

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from scrooner_pipeline.common.authority import (
    FaceIndex,
    precise_print,
    filing_places,
    line_label,
    rounding_tolerance,
)
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.proof.rules import rules_used


def _index(filings, values=None, tag="InventoryNet", end=date(2016, 12, 31)):
    values = values or {}
    return FaceIndex(
        filings={a: (f, por, (filed, 0.0)) for a, f, por, filed in filings},
        prints={(a, tag): [("BS", end, 0)] for a, *_ in filings},
        values={
            (a, tag): {(end, 0): (Decimal(values.get(a, 1)), 0, 0, False)}
            for a, *_ in filings
        },
    ), end


# AIFC (ARCA): the FY2017 10-K (accepted 2018-06-12) recast Dec 2016 inventory to 1,119K; the Q3-2017 10-Q/A
# (accepted 2018-11-13) repeats the 16,291K of the original Q3 10-Q
AIFC = [
    ("Q", "10-Q", date(2017, 9, 30), date(2017, 11, 14)),
    ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
    ("QA", "10-Q/A", date(2017, 9, 30), date(2018, 11, 13)),
]
AIFC_VALUES = {"Q": 16291000, "K17": 1119000, "QA": 16291000}


def test_an_amendment_takes_its_originals_place_aifc_recast_stands():
    ix, end = _index(AIFC, AIFC_VALUES)
    assert ix.statement_filing("BS", None, end, "instant") == "K17"


def test_a_later_filing_beats_the_original_and_its_amendment_restated_or_not():
    ix, end = _index(AIFC, AIFC_VALUES | {"QA": 1200000})
    cols = ix.values[("QA", "InventoryNet")]
    cols[(end, 0)] = (*cols[(end, 0)][:3], True)
    assert ix.statement_filing("BS", None, end, "instant") == "K17"


def test_an_amendment_beats_its_own_original_when_nothing_later_reprints():
    # on a tie the lower accession wins, so the amendment's sorts after the original's
    ix, end = _index(
        [("A", *AIFC[0][1:]), ("B", *AIFC[2][1:])], {"A": 16291000, "B": 15000000}
    )
    assert ix.statement_filing("BS", None, end, "instant") == "B"


# HP (47217) stockholders' equity 2022-10-31: the 10-K/A corrects (2,918)M to (3,025)M after two 10-Qs repeated the old
# figure
HP = [
    ("0000047217-22-000068", "10-K", date(2022, 10, 31), date(2022, 12, 6)),
    ("0000047217-23-000019", "10-Q", date(2023, 1, 31), date(2023, 3, 1)),
    ("0000047217-23-000038", "10-Q", date(2023, 4, 30), date(2023, 5, 30)),
    ("0000047217-23-000075", "10-K/A", date(2022, 10, 31), date(2023, 9, 11)),
]


def test_hp_equity_the_corrected_number_wins():
    old, new = -2918000000, -3025000000
    values = {acc: old for acc, *_ in HP} | {"0000047217-23-000075": new}
    ix, end = _index(HP, values, "StockholdersEquity", date(2022, 10, 31))
    assert ix.statement_filing("BS", None, end, "instant") == "0000047217-23-000038"
    # the 10-K/A takes the 10-K's place: the 10-Qs filed after it are later prints
    assert ix.places(None, None, end, "instant")["0000047217-23-000075"][0][0] == date(
        2022, 12, 6
    )


# Lument Finance Trust (2819) FY2015 investing cash flow. Both 10-K/As were filed 2018-11-13: the FY2016 one (09:33)
# repeats the old 191,297,042 under another element than its original; the FY2017 one (16:27) repeats 188,071,035
CONT = "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"
TOTAL = "NetCashProvidedByUsedInInvestingActivities"
LFT = [
    ("0001144204-17-015145", "10-K", 2016, datetime(2017, 3, 16, 17, 10), CONT, 191297042),
    ("0001628280-18-003315", "10-K", 2017, datetime(2018, 3, 16, 16, 56), CONT, 188071035),
    ("0001144204-18-059025", "10-K/A", 2016, datetime(2018, 11, 13, 9, 33), TOTAL, 191297042),
    ("0001628280-18-014272", "10-K/A", 2017, datetime(2018, 11, 13, 16, 27), CONT, 188071035),
]  # fmt: skip


def test_lft_fy2015_investing_cash_flow_across_two_elements():
    end = date(2015, 12, 31)
    start = date(2015, 1, 1)
    ix = FaceIndex(
        filings={
            a: (
                f,
                date(y, 12, 31),
                (at.date(), at.replace(tzinfo=timezone.utc).timestamp()),
            )
            for a, f, y, at, _t, _v in LFT
        },
        prints={(a, t): [("CF", end, 4)] for a, _f, _y, _at, t, _v in LFT},
        values={
            (a, t): {(end, 4): (Decimal(v), 0, 0, False)}
            for a, _f, _y, _at, t, v in LFT
        },
    )
    picked = ix.statement_filing("CF", start, end, "duration", [CONT, TOTAL])
    assert picked == "0001628280-18-014272"
    assert ix.figure(picked, [CONT], start, end, "duration").values[0][1] == 188071035


def _day(filed, accepted):
    return (filed, accepted.replace(tzinfo=timezone.utc).timestamp())


def test_equal_filing_dates_are_ordered_by_acceptance_lft_2018_11_13():
    # the two 10-K/As alone (no originals: each at its own place), both filed 2018-11-13. Ties of the key go to the
    # lower accession, which is the earlier-accepted one: only the acceptance picks 188,071,035
    p = filing_places(
        {
            a: (f, date(y, 12, 31), _day(at.date(), at))
            for a, f, y, at, _t, _v in LFT[2:]
        }
    )
    assert max(p, key=p.get) == "0001628280-18-014272"


def test_acceptance_does_not_reorder_different_filing_dates():
    p = filing_places(
        {
            "late": (
                "10-K",
                date(2017, 12, 31),
                _day(date(2018, 3, 11), datetime(2018, 3, 1, 9)),
            ),
            "early": (
                "10-Q",
                date(2018, 3, 31),
                _day(date(2018, 3, 10), datetime(2018, 3, 10, 9)),
            ),
        }
    )
    assert p["early"] < p["late"]


# AIFC's amendment is a 10-Q/A: it follows the same rule as a 10-K/A
# The data verifier's filing-checked cells (2026-12-26): the value the latest filing prints. (accession, form, period of
# report, filed, printed value)
PRINTS = {
    "2243 shares 2023-12-31": (date(2023, 12, 31), 63242173, [
        ("0001814287-24-000028", "10-K", date(2023, 12, 31), date(2024, 3, 21), 63242173),
        ("0001814287-24-000034", "10-Q", date(2024, 3, 31), date(2024, 5, 13), 63388823),
        ("0001814287-24-000035", "10-K/A", date(2023, 12, 31), date(2024, 5, 30), 63242173),
        ("0001814287-25-000006", "10-K", date(2024, 12, 31), date(2025, 3, 28), 63242173),
    ]),
    "1768 current liabilities 2016-12-31": (date(2016, 12, 31), 304000, [
        ("0001171843-17-001524", "10-K", date(2016, 12, 31), date(2017, 3, 15), 304000),
        ("0001171843-17-005009", "10-Q", date(2017, 6, 30), date(2017, 8, 14), 1304000),
        ("0001171843-17-006393", "10-K/A", date(2016, 12, 31), date(2017, 10, 30), 304000),
        ("0001171843-18-001546", "10-K", date(2017, 12, 31), date(2018, 2, 28), 304000),
    ]),
    "4518 current liabilities 2024-04-30": (date(2024, 4, 30), 167597, [
        ("0001640334-24-001128", "10-K", date(2024, 4, 30), date(2024, 7, 17), 167597),
        ("0001640334-24-001413", "10-Q", date(2024, 7, 31), date(2024, 9, 13), 174570),
        ("0001640334-24-001453", "10-K/A", date(2024, 4, 30), date(2024, 9, 26), 167597),
        ("0001640334-25-001165", "10-K", date(2025, 4, 30), date(2025, 7, 11), 167597),
    ]),
    "3335 current assets 2022-12-31": (date(2022, 12, 31), 1148249, [
        ("0001213900-23-019613", "10-K", date(2022, 12, 31), date(2023, 3, 13), 1148249),
        ("0001213900-23-066121", "10-Q", date(2023, 6, 30), date(2023, 8, 11), 207504476),
        ("0001213900-23-069844", "10-K/A", date(2022, 12, 31), date(2023, 8, 22), 1148249),
        ("0001213900-24-027570", "10-K", date(2023, 12, 31), date(2024, 3, 29), 1148249),
    ]),
    "2430 receivables change FY2023": (date(2023, 12, 31), 143587, [
        ("0001493152-24-014702", "10-K", date(2023, 12, 31), date(2024, 4, 16), 143587),
        ("0001493152-24-050056", "10-Q", date(2024, 9, 30), date(2024, 12, 16), -377101),
        ("0001493152-24-050075", "10-K/A", date(2023, 12, 31), date(2024, 12, 16), 143587),
        ("0001641172-25-009550", "10-K", date(2024, 12, 31), date(2025, 5, 12), 143587),
    ]),
}  # fmt: skip


@pytest.mark.parametrize("cell", PRINTS)
def test_the_latest_filing_that_prints_the_period_is_served(cell):
    end, expected, rows = PRINTS[cell]
    # "FY" cells are annual flows, the rest instants: the eligibility window differs
    flow = "FY" in cell
    q, start = (4, date(end.year, 1, 1)) if flow else (0, None)
    stmt, ptype = ("CF", "duration") if flow else ("BS", "instant")
    ix = FaceIndex(
        filings={a: (f, por, (filed, 0.0)) for a, f, por, filed, _v in rows},
        prints={(a, "X"): [(stmt, end, q)] for a, *_ in rows},
        values={(a, "X"): {(end, q): (Decimal(v), 0, 0, False)} for a, *_, v in rows},
    )
    picked = ix.statement_filing(stmt, start, end, ptype)
    assert ix.values[(picked, "X")][(end, q)][0] == expected


def _f2(tag, filings, values, q, end, stmt, equity=None):
    """filings: (accession, form, period, filed); values: accession -> {(end, qtrs): value}."""
    return FaceIndex(
        filings={a: (f, por, (filed, 0.0)) for a, f, por, filed in filings},
        prints={
            (a, t): [(stmt, d, n) for d, n in cols] for (a, t), cols in values.items()
        },
        values={
            k: {c: (Decimal(v), 0, 0, False) for c, v in cols.items()}
            for k, cols in values.items()
        },
        equity_shares={a: {end: Decimal(v)} for a, v in (equity or {}).items()},
    )


def _served(ix, tag, stmt, start, end, ptype):
    acc = ix.statement_filing(stmt, start, end, ptype, [tag])
    return acc, next(v[0] for (d, _q), v in ix.values[(acc, tag)].items() if d == end)


def test_an_eps_off_the_filings_own_share_count_does_not_tie_brown_and_brown():
    # company 1036, Q3 2016 basic EPS: both 10-Ks tag the quarter's EPS 0.0051 (net income 71.5M); their annual columns
    # imply about 140M shares
    q3, fy16 = date(2016, 9, 30), date(2016, 12, 31)
    filings = [
        ("Q16", "10-Q", q3, date(2016, 11, 8)),
        ("K16", "10-K", fy16, date(2017, 2, 24)),
        ("K17", "10-K", date(2017, 12, 31), date(2018, 2, 28)),
    ]
    values = {("Q16", "EarningsPerShareBasic"): {(q3, 1): "0.51"}}
    for acc in ("K16", "K17"):
        values[(acc, "EarningsPerShareBasic")] = {(q3, 1): "0.0051", (fy16, 4): "1.84"}
        values[(acc, "NetIncomeLoss")] = {(q3, 1): 71545000, (fy16, 4): 257491000}
    ix = _f2("EarningsPerShareBasic", filings, values, 1, q3, "IS")
    tag, start = "EarningsPerShareBasic", date(2016, 7, 1)
    assert _served(ix, tag, "IS", start, q3, "duration") == ("Q16", Decimal("0.51"))
    assert set(ix.does_not_tie([tag], start, q3, "duration")) == {"K16", "K17"}


def test_a_share_count_its_own_equity_statement_contradicts_does_not_tie_1664():
    end = date(2021, 12, 31)
    filings = [
        ("K21", "10-K", end, date(2022, 4, 1)),
        ("K22", "10-K", date(2022, 12, 31), date(2023, 4, 17)),
    ]
    tag = "CommonStockSharesOutstanding"
    values = {("K21", tag): {(end, 0): 2827410}, ("K22", tag): {(end, 0): 2847410}}
    ix = _f2(tag, filings, values, 0, end, "BS", equity={"K22": 2827410})
    assert _served(ix, tag, "BS", None, end, "instant")[1] == 2827410
    # an equity balance no other filing agrees with is a presentation, not a contradiction
    ix = _f2(tag, filings, values, 0, end, "BS", equity={"K22": 2900000})
    assert _served(ix, tag, "BS", None, end, "instant")[1] == 2847410


def test_one_flow_figure_under_two_years_does_not_tie_1754():
    y23, y24 = date(2023, 12, 31), date(2024, 12, 31)
    filings = [
        ("K23", "10-K", y23, date(2024, 9, 27)),
        ("K25", "10-K", date(2025, 12, 31), date(2026, 8, 17)),
    ]
    tag = "NetIncomeLoss"
    values = {
        ("K23", tag): {(y23, 4): -61795279},
        ("K25", tag): {(y23, 4): -59900372, (y24, 4): -59900372},
    }
    ix = _f2(tag, filings, values, 4, y23, "IS")
    got = _served(ix, tag, "IS", date(2023, 1, 1), y23, "duration")
    assert got == ("K23", Decimal(-61795279))


def test_an_issued_count_is_not_served_where_a_filing_prints_the_outstanding_one_3841():
    # Travelzoo 2021-12-31: the Q1 10-Q tags "issued and outstanding" 12,056K as issued; later reports print 12,551K
    # issued with 495K in treasury
    end = date(2021, 12, 31)
    filings = [
        ("Q1", "10-Q", date(2022, 3, 31), date(2022, 5, 12)),
        ("Q3", "10-Q", date(2022, 9, 30), date(2022, 11, 14)),
    ]
    issued, treasury = "CommonStockSharesIssued", "TreasuryStockShares"
    values = {
        ("Q1", issued): {(end, 0): 12056000},
        ("Q3", issued): {(end, 0): 12551000},
        ("Q3", treasury): {(end, 0): 495000},
    }
    ix = _f2(issued, filings, values, 0, end, "BS")
    assert _served(ix, issued, "BS", None, end, "instant") == ("Q1", 12056000)
    # no filing prints the outstanding count under the element: issued is what was asked for
    values[("Q1", issued)] = {(end, 0): 12500000}
    ix = _f2(issued, filings, values, 0, end, "BS")
    assert _served(ix, issued, "BS", None, end, "instant") == ("Q3", 12551000)


def _bs(prints):
    """accession -> (form, period_of_report, filed, value, decimals, calc children, label flag) of one BS total."""
    end = date(2025, 12, 31)
    return FaceIndex(
        filings={
            a: (f, por, (filed, 0.0)) for a, (f, por, filed, *_r) in prints.items()
        },
        prints={(a, "Liabilities"): [("BS", end, 0)] for a in prints},
        values={
            (a, "Liabilities"): {(end, 0): (Decimal(v), d, n, r)}
            for a, (_f, _p, _x, v, d, n, r) in prints.items()
        },
    ), end


def _xxi(children=2, label=False, dcml=-3):
    return _bs(
        {
            "K": (
                "10-K",
                date(2025, 12, 31),
                date(2026, 3, 31),
                "486808272",
                0,
                2,
                False,
            ),
            "Q": (
                "10-Q",
                date(2026, 9, 30),
                date(2026, 11, 13),
                "486809000",
                dcml,
                children,
                label,
            ),
        }
    )


def test_a_footed_reprint_in_thousands_keeps_the_10k_value_xxi():
    ix, end = _xxi()
    assert ix.rounding_kept("Liabilities", None, end, "instant") == (
        frozenset({"Q"}),
        "K",
    )


def test_the_later_print_stands_without_a_calc_footing_with_a_label_or_without_decimals():
    # 728 is over the strict half unit (500): no calc linkbase children, so no footing allowance
    for kw in ({"children": 0}, {"label": True}, {"dcml": None}, {"dcml": 32767}):
        ix, end = _xxi(**kw)
        assert ix.rounding_kept("Liabilities", None, end, "instant") is None, kw


def test_a_reclassified_comparative_wins_vnme():
    ix, end = _bs(
        {
            "K": ("10-K", date(2025, 12, 31), date(2026, 3, 27), "169138", 0, 0, False),
            "Q": ("10-Q", date(2026, 9, 30), date(2026, 11, 13), "71164", 0, 0, False),
        }
    )
    assert ix.rounding_kept("Liabilities", None, end, "instant") is None


def test_tolerance_is_capped_and_a_real_change_is_never_jumped():
    assert rounding_tolerance(-3, 0) == 500
    assert rounding_tolerance(-3, 1) == 1000
    assert rounding_tolerance(-3, 9) == 1500
    assert all(rounding_tolerance(d, 2) is None for d in (None, 32767, -32768))
    k = lambda v, d: (Decimal(v), d, 0, False)
    # latest rounds the middle print, which restated the original: keep the middle one, not the original
    assert precise_print([k(101000, -3), k(100600, 0), k(98000, 0)]) == 1
    assert precise_print([k(100000, -3), k(105000, 0), k(100000, 0)]) == 0
    # a coarse repeat of the latest is walked over
    assert precise_print([k(100000, -3), k(100000, -3), k(100400, 0)]) == 2


def test_the_precision_rule_is_recorded_only_where_it_applied():
    assert rules_used(SimpleNamespace(rounding_reprint=True), {}).get(
        "rounding_reprint"
    )
    assert "rounding_reprint" not in rules_used(
        SimpleNamespace(data_point_name="x"), {}
    )


def test_the_mapper_serves_the_precise_print_in_place_of_the_coarse_one(monkeypatch):
    ix, end = _xxi()
    key, periods = ("us-gaap", "Liabilities"), {1: (None, end, "instant")}

    def fact(accession, value):
        return ctm.Fact(Decimal(value), 1, end, False, -1, accession, source="fsn_xbrl")

    coarse, fine = fact("Q", "486809000"), fact("K", "486808272")
    monkeypatch.setattr(
        ctm, "_load_fsn_vintages", lambda *a: {key: {1: [coarse, fine]}}
    )
    facts = {key: {1: coarse}}
    assert ctm._keep_precise_prints(None, 7, facts, ix, periods) == 1
    assert facts[key][1] is fine
    other = {key: {1: fine}}
    assert ctm._keep_precise_prints(None, 7, other, ix, periods) == 0


# Right values from the filings read 2026-12-26: 1712 amortization Q2 2015 is 63,000,000 (the Q2 2016 10-Q and 10-Q/A
# face; 64,000,000 is the earlier 10-K's note); 3841 shares outstanding 2021-12-31 is 12,056,000.
def test_1712_serves_the_latest_face_print():
    end = date(2015, 6, 30)
    rows = [
        ("0001628280-16-011978", "10-K", date(2015, 12, 31), date(2016, 2, 29), 64000000),
        ("0000877212-16-000015", "10-Q", date(2016, 6, 30), date(2016, 8, 9), 63000000),
        ("0000877212-16-000023", "10-K/A", date(2015, 12, 31), date(2016, 11, 14), 64000000),
        ("0000877212-16-000025", "10-Q/A", date(2016, 6, 30), date(2016, 11, 15), 63000000),
    ]  # fmt: skip
    tag = "AmortizationOfIntangibleAssets"
    ix = _f2(
        tag,
        [r[:4] for r in rows],
        {(r[0], tag): {(end, 1): r[4]} for r in rows},
        1,
        end,
        "IS",
    )
    got = _served(ix, tag, "IS", date(2015, 4, 1), end, "duration")
    assert got == ("0000877212-16-000025", Decimal(63000000))


def test_3841_serves_the_outstanding_count_not_the_issued_one():
    end = date(2021, 12, 31)
    rows = [
        ("0001133311-22-000022", "10-Q", date(2022, 3, 31), date(2022, 5, 12)),
        ("0001133311-22-000034", "10-Q", date(2022, 9, 30), date(2022, 11, 14)),
        ("0001133311-23-000039", "10-K/A", date(2022, 12, 31), date(2023, 8, 14)),
    ]
    issued, out = "CommonStockSharesIssued", "CommonStockSharesOutstanding"
    values = {(a, issued): {(end, 0): 12551000} for a, *_ in rows}
    values[("0001133311-22-000022", issued)] = {(end, 0): 12056000}
    values[("0001133311-23-000039", out)] = {(end, 0): 12056000}
    for acc in ("0001133311-22-000034", "0001133311-23-000039"):
        values[(acc, "TreasuryStockShares")] = {(end, 0): 495000}
    ix = _f2(issued, rows, values, 0, end, "BS")
    got = _served(ix, issued, "BS", None, end, "instant")
    assert got == ("0001133311-22-000022", Decimal(12056000))


def test_held_prints_lists_the_periods_print_that_does_not_tie():
    y23, y24 = date(2023, 12, 31), date(2024, 12, 31)
    tag = "NetIncomeLoss"
    ix = _f2(
        tag,
        [
            ("K23", "10-K", y23, date(2024, 9, 27)),
            ("K25", "10-K", date(2025, 12, 31), date(2026, 8, 17)),
        ],
        {
            ("K23", tag): {(y23, 4): -61795279},
            ("K25", tag): {(y23, 4): -59900372, (y24, 4): -59900372},
        },
        4,
        y23,
        "IS",
    )
    periods = {7: (date(2023, 1, 1), y23, "duration")}
    assert [(t, p, a) for t, p, a, _why in ix.held_prints({tag}, periods)] == [
        (tag, 7, "K25")
    ]


def test_a_total_that_does_not_foot_its_parts_is_held_5773():
    # company 5773 Dec 2019: the FY2020 10-K prints total current liabilities 31,560,781 over parts of 31,510,781
    end = date(2019, 12, 31)
    filings = [
        ("QA", "10-Q", date(2020, 9, 30), date(2020, 11, 16)),
        ("K20", "10-K", date(2020, 12, 31), date(2021, 4, 15)),
    ]
    total, a, b = "LiabilitiesCurrent", "DerivativeLiabilitiesCurrent", "DebtCurrent"
    values = {
        ("QA", total): {(end, 0): 31570781},
        ("QA", a): {(end, 0): 14221935},
        ("QA", b): {(end, 0): 17348846},
        ("K20", total): {(end, 0): 31560781},
        ("K20", a): {(end, 0): 14221935},
        ("K20", b): {(end, 0): 17288846},
    }
    ix = _f2(total, filings, values, 0, end, "BS")
    parts = [(a, Decimal(1)), (b, Decimal(1))]
    ix.calc = {("QA", total): {1: parts}, ("K20", total): {1: parts}}
    assert _served(ix, total, "BS", None, end, "instant") == ("QA", 31570781)
    # a part the column does not print: no footing test, the latest print stands
    ix.values.pop(("K20", b))
    ix._by_acc = None
    assert _served(ix, total, "BS", None, end, "instant") == ("K20", 31560781)


def test_a_tag_moved_to_the_total_line_is_not_a_later_print_of_the_line_639():
    # IEH FY ended 2022-03: all three filings print "Other income" 2,214,030 and the total 2,214,421; the FY2023 10-K
    # moved OtherNonoperatingIncomeExpense onto the total
    end = date(2022, 3, 31)
    filings = [
        ("K22", "10-K", end, date(2023, 6, 22)),
        ("K23", "10-K", date(2023, 3, 31), date(2023, 10, 6)),
    ]
    moved, old = "OtherNonoperatingIncomeExpense", "OtherNonoperatingIncome"
    values = {
        ("K22", moved): {(end, 4): 2214030},
        ("K23", moved): {(end, 4): 2214421},
        ("K23", old): {(end, 4): 2214030},
    }
    ix = _f2(moved, filings, values, 4, end, "IS")
    ix.labels = {
        ("K22", moved): {line_label("Other income (a)")},
        ("K23", old): {line_label("Other income")},
        ("K23", moved): {line_label("Total other income (expense), net")},
    }
    start = date(2021, 4, 1)
    assert _served(ix, moved, "IS", start, end, "duration") == ("K22", 2214030)
    # the same label on the same line is a restatement and stands
    ix.labels[("K23", moved)] = {line_label("Other income")}
    assert _served(ix, moved, "IS", start, end, "duration") == ("K23", 2214421)


def test_footing_ignores_a_single_child_role_5374():
    end = date(2021, 12, 31)
    filings = [
        ("K21", "10-K", end, date(2022, 3, 30)),
        ("K22", "10-K", date(2022, 12, 31), date(2023, 3, 8)),
    ]
    total, parts = "LiabilitiesCurrent", [f"Part{n}" for n in range(3)]
    lease = "OperatingLeaseLiabilityCurrent"
    values = {
        ("K21", total): {(end, 0): 168936},
        ("K22", total): {(end, 0): 169448},
        ("K21", lease): {(end, 0): 9},
    }
    for p, v in zip(parts, (100000, 60000, 8936)):
        values[("K21", p)] = {(end, 0): v}
    ix = _f2(total, filings[:1] + filings[1:], values, 0, end, "BS")
    roles = {1: [(p, Decimal(1)) for p in parts], 2: [(lease, Decimal(1))]}
    # the face role foots; the revision table's one-child role does not count
    roles_without_a_part = {1: [(p, Decimal(1)) for p in [*parts, "Unprinted"]]}
    # Trulieve's own shape: the face role has a part the column leaves blank, and a note table rolls up fewer parts
    values[("K21", "Blank")] = {(date(2020, 12, 31), 0): 5}
    ix = _f2(total, filings, values, 0, end, "BS")
    blank = {1: [(p, Decimal(1)) for p in [*parts, "Blank"]]}
    note = {3: [(p, Decimal(1)) for p in parts[:2]]}
    for calc in (roles, roles_without_a_part | {2: roles[2]}, blank | note):
        ix.calc = {("K21", total): calc}
        assert ix.does_not_tie([total], None, end, "instant") == {}
    # a face role that cannot be judged (a blank part, the rest short) is not overruled by a narrower note role
    ix.values[("K21", parts[-1])].pop((end, 0))
    ix._by_acc = None
    ix.calc = {("K21", total): blank | note}
    assert ix.does_not_tie([total], None, end, "instant") == {}


def _cash(filings):
    """accession, form, period, filed, value at 2021-12-31, the balance-sheet columns the filing presents."""
    end, tag = date(2021, 12, 31), "CashAndCashEquivalentsAtCarryingValue"
    values, prints = {}, {}
    for acc, _f, por, _d, value, columns in filings:
        values[(acc, tag)] = {(end, 0): (Decimal(value), 0, 0, False)}
        values[(acc, "Assets")] = {(d, 0): (Decimal(1), 0, 0, False) for d in columns}
        prints[(acc, tag)] = [("BS", end, 0), ("BS", por, 0)]
        prints[(acc, "Assets")] = [("BS", d, 0) for d in columns]
    return FaceIndex(
        filings={a: (f, p, (d, 0.0)) for a, f, p, d, _v, _c in filings},
        prints=prints,
        values=values,
    ), (end, tag)


def test_the_latest_balance_sheet_print_of_cash_is_served_5374():
    y21, y22 = date(2021, 12, 31), date(2022, 12, 31)
    ix, (end, tag) = _cash(
        [
            ("K21", "10-K", y21, date(2022, 3, 30), 230646000, [y21]),
            ("K22", "10-K", y22, date(2023, 3, 8), 230085000, [y22, y21]),
        ]
    )
    assert ix.statement_filing("BS", None, end, "instant", [tag]) == "K22"


def test_a_reconciliation_print_never_displaces_the_face_print():
    y21, q2 = date(2021, 12, 31), date(2022, 6, 30)
    # the later report's balance sheet presents only its quarter end; its cash-flow reconciliation gives 2021-12-31
    rows = [
        ("K21", "10-K", y21, date(2022, 3, 30), 230646000, [y21]),
        ("Q2", "10-Q", q2, date(2022, 8, 10), 226631000, [q2]),
    ]
    ix, (end, tag) = _cash(rows)
    assert ix.statement_filing("BS", None, end, "instant", [tag]) == "K21"
    assert ix.figure("Q2", [tag], None, end, "instant") is None
    # the same report presenting the column is a face print and wins as usual
    ix, _ = _cash([rows[0], (*rows[1][:5], [q2, y21])])
    assert ix.statement_filing("BS", None, end, "instant", [tag]) == "Q2"
