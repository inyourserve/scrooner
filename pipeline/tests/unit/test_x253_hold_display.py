"""X253: every X253 hold code reaches the display gate as 'not yet verified' with its reason."""

import pytest

from scrooner_pipeline.mapper import cell_rules, top100_coverage


@pytest.mark.parametrize("code", sorted(cell_rules.X253_REASONS))
def test_an_x253_hold_is_shown_as_not_yet_verified(code):
    cell = {"_x243_hold": code, "class": "VALUE"}
    top100_coverage.hold_x243(cell)
    assert cell["class"] == "HELD" and cell["reason_code"] == code
    assert cell["reason"].startswith("not yet verified:") and code in cell["reason"]


def test_the_lease_classification_hold_carries_its_badge():
    cell = {"_x243_hold": "operating_lease_element_labelled_finance", "class": "VALUE"}
    top100_coverage.hold_x243(cell)
    assert cell["class"] == "HELD"
    assert cell["reason"] == (
        "not yet verified: lease classification unread (operating_lease_element_labelled_finance)"
    )


def test_the_latest_print_hold_is_read_from_the_resolver_rows(tmp_path, monkeypatch):
    rows = [
        dict(
            ticker="PNW",
            data_point="other_income_expense_net",
            period_end="2016-12-31",
            flags=f"band;{cell_rules.LATEST_PRINT_UNAVAILABLE}",
        )
    ]

    class Opened:
        def __enter__(self):
            return iter(rows)

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(top100_coverage.rf, "resolver_files", lambda d: ["x"])
    monkeypatch.setattr(top100_coverage.rf, "open_rows", lambda d, t=None: Opened())
    held = top100_coverage.load_x243_holds(tmp_path)
    assert [c for _, c in held[("PNW", "other_income_expense_net")]] == [
        cell_rules.LATEST_PRINT_UNAVAILABLE
    ]
