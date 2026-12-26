"""Decision 12 / X87: which later filing is a later print of a year-end (X233)."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from scrooner_pipeline.common.authority import (
    FaceIndex,
    precise_print,
    rounding_tolerance,
    superseded_amendment,
)
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.proof.rules import rules_used


def _index(filings):
    end = date(2016, 12, 31)
    return FaceIndex(
        filings={a: (f, por, (filed, 0.0)) for a, f, por, filed in filings},
        prints={(a, "InventoryNet"): [("BS", end, 0)] for a, *_ in filings},
    ), end


def test_a_10qa_filed_after_a_later_periods_10k_is_no_later_print_aifc_2016():
    # AIFC (ARCA): the FY2017 10-K recast Dec 2016 inventory to 1,119K; the Q3-2017 10-Q/A filed five months later repeats 16,291K
    ix, end = _index(
        [
            ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
            ("QA", "10-Q/A", date(2017, 9, 30), date(2018, 11, 13)),
        ]
    )
    assert ix.statement_filing("BS", None, end, "instant") == "K17"


def test_a_10ka_and_an_original_10q_are_still_later_prints():
    # Optimum FY2025: the 10-K/A restates and is the latest print; a later 10-Q comparative wins over the 10-K it follows
    end = date(2025, 12, 31)
    for form, por in (("10-K/A", end), ("10-Q", date(2026, 9, 30))):
        filings = {
            "K": ("10-K", end, (date(2026, 2, 13), 0.0)),
            "L": (form, por, (date(2026, 11, 6), 0.0)),
        }
        ix = FaceIndex(
            filings=filings,
            prints={(a, "StockholdersEquity"): [("BS", end, 0)] for a in filings},
        )
        assert ix.statement_filing("BS", None, end, "instant") == "L", form


def test_a_10qa_filed_before_the_annual_report_or_with_none_is_not_superseded():
    annual = [(date(2017, 12, 31), date(2018, 6, 12))]
    assert not superseded_amendment(
        "10-Q/A", date(2017, 9, 30), date(2018, 1, 5), annual
    )
    assert not superseded_amendment("10-Q/A", date(2017, 9, 30), date(2018, 11, 13), [])


def test_the_rule_is_recorded_only_on_cells_it_changes():
    ix, end = _index(
        [
            ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
            ("QA", "10-Q/A", date(2017, 9, 30), date(2018, 11, 13)),
        ]
    )
    assert ix.amendment_superseded("BS", None, end, "instant")
    plain, _ = _index(
        [
            ("K17", "10-K", date(2017, 12, 31), date(2018, 6, 12)),
            ("Q", "10-Q", date(2018, 9, 30), date(2018, 11, 13)),
        ]
    )
    assert not plain.amendment_superseded("BS", None, end, "instant")
    assert rules_used(SimpleNamespace(amendment_superseded=True), {}).get(
        "superseded_amendment"
    )
    assert "superseded_amendment" not in rules_used(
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
