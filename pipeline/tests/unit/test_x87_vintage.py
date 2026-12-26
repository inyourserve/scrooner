"""Decision 12 / X87: which later filing is a later print of a year-end (X233)."""

from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from scrooner_pipeline.common.authority import (
    FaceIndex,
    Figure,
    precise_print,
    rounding_tolerance,
    filing_places,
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


def test_an_unchanged_repeat_in_an_amendment_keeps_the_originals_place_aifc():
    ix, end = _index(AIFC, AIFC_VALUES)
    assert ix.statement_filing("BS", None, end, "instant") == "K17"


def test_a_changed_figure_counts_at_the_amendments_own_place():
    ix, end = _index(AIFC, AIFC_VALUES | {"QA": 1200000})
    assert ix.statement_filing("BS", None, end, "instant") == "QA"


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
    assert ix.statement_filing("BS", None, end, "instant") == "0000047217-23-000075"
    # the same amendment repeating the old figure would not: the latest 10-Q is the later print
    ix, end = _index(HP, {a: old for a, *_ in HP}, "StockholdersEquity", end)
    assert ix.statement_filing("BS", None, end, "instant") == "0000047217-23-000038"


def test_a_column_labelled_restated_is_never_an_unchanged_repeat():
    ix, end = _index(AIFC, AIFC_VALUES)
    value, dcml, n, _ = ix.values[("QA", "InventoryNet")][(end, 0)]
    ix.values[("QA", "InventoryNet")][(end, 0)] = (value, dcml, n, True)
    assert ix.statement_filing("BS", None, end, "instant") == "QA"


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
@pytest.mark.parametrize("form", ["10-Q/A", "10-K/A"])
def test_both_amendment_forms_follow_one_rule(form):
    base = form.removesuffix("/A")
    end = date(2016, 12, 31)
    por = date(2017, 9, 30) if base == "10-Q" else end
    rows = [
        ("O", base, por, date(2017, 4, 1)),
        ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
        ("A", form, por, date(2018, 11, 13)),
    ]
    repeat, _ = _index(rows, {"O": 16, "K17": 1, "A": 16})
    assert repeat.statement_filing("BS", None, end, "instant") == "K17"
    changed, _ = _index(rows, {"O": 16, "K17": 1, "A": 15})
    assert changed.statement_filing("BS", None, end, "instant") == "A"


def test_a_restated_print_counts_at_its_own_date_and_loses_to_a_later_filing():
    later = AIFC + [("LATER", "10-Q", date(2018, 1, 31), date(2019, 3, 1))]
    ix, end = _index(later, AIFC_VALUES | {"LATER": 1200000})
    value, dcml, n, _ = ix.values[("QA", "InventoryNet")][(end, 0)]
    ix.values[("QA", "InventoryNet")][(end, 0)] = (value, dcml, n, True)
    assert ix.statement_filing("BS", None, end, "instant") == "LATER"
    # without that later filing the restated amendment wins at its own date over the FY2017 10-K
    ix, end = _index(AIFC, AIFC_VALUES)
    cols = ix.values[("QA", "InventoryNet")]
    cols[(end, 0)] = (*cols[(end, 0)][:3], True)
    assert ix.statement_filing("BS", None, end, "instant") == "QA"


def test_a_column_the_original_never_printed_is_no_correction_2216():
    # company 2216 receivables 2021-10-31: the 10-K/A repeats 9,299,978; a Q2 10-Q/A of the same day prints 7,408,905
    # (the October 2020 balance) under an October 2021 column its original 10-Q never had
    end = date(2021, 10, 31)
    rows = [
        ("0001493152-22-002765", "10-K", end, date(2022, 1, 31), 9299978),
        ("Q2", "10-Q", date(2021, 4, 30), date(2021, 6, 14), None),
        ("0001493152-23-007986", "10-Q/A", date(2021, 4, 30), date(2023, 3, 17), 7408905),
        ("0001493152-23-007990", "10-K/A", end, date(2023, 3, 17), 9299978),
    ]  # fmt: skip
    ix = FaceIndex(
        filings={a: (f, por, (d, 0.0)) for a, f, por, d, _v in rows},
        prints={(a, "AR"): [("BS", end, 0)] for a, _f, _p, _d, v in rows if v},
        values={
            (a, "AR"): {(end, 0): (Decimal(v), 0, 0, False)}
            for a, _f, _p, _d, v in rows
            if v
        },
    )
    assert ix.statement_filing("BS", None, end, "instant") == "0001493152-23-007990"
    # labelled restated or not, it never displaces the 10-K's print
    cols = ix.values[("0001493152-23-007986", "AR")]
    cols[(end, 0)] = (*cols[(end, 0)][:3], True)
    ix._by_acc = None
    assert ix.statement_filing("BS", None, end, "instant") == "0001493152-23-007990"


def test_places_count_a_changed_figure_from_the_version_that_changed_it():
    d = date
    filings = {
        "K": ("10-K", d(2017, 12, 31), d(2018, 3, 1)),
        "KA1": ("10-K/A", d(2017, 12, 31), d(2018, 6, 1)),
        "KA2": ("10-K/A", d(2017, 12, 31), d(2018, 9, 1)),
        "LONE": ("10-K/A", d(2016, 12, 31), d(2019, 1, 1)),
    }
    one = lambda v: Figure((("Assets", Decimal(v), 0),))
    p = filing_places(
        filings, {"K": one(5), "KA1": one(7), "KA2": one(7), "LONE": one(5)}
    )
    assert p["KA1"][0] == p["KA2"][0] == p["KA1"][1]  # repeats the changed one
    assert p["LONE"][0] == p["LONE"][1]  # no original to compare with: its own time
    back = filing_places(filings, {"K": one(5), "KA1": one(7), "KA2": one(5)})
    assert back["KA2"][0] == back["KA2"][1]  # reverting is a change too


def test_the_rule_is_recorded_only_on_cells_it_changes():
    ix, end = _index(AIFC, AIFC_VALUES)
    assert ix.amendment_superseded("BS", None, end, "instant")
    plain, _ = _index(
        [
            ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
            ("Q", "10-Q", date(2018, 9, 30), date(2018, 11, 13)),
        ]
    )
    assert not plain.amendment_superseded("BS", None, end, "instant")
    assert rules_used(SimpleNamespace(amendment_reordered=True), {}).get(
        "amendment_place"
    )
    assert "amendment_place" not in rules_used(
        SimpleNamespace(data_point_name="inventory"), {}
    )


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
