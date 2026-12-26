"""Decision 12 / X87: which later filing is a later print of a year-end (X228)."""

from datetime import date
from types import SimpleNamespace

from scrooner_pipeline.common.authority import FaceIndex, superseded_amendment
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
