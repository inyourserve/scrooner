"""Plain-language template filters for CFA reviewers (review/templatetags/review_tags.py)."""
from decimal import Decimal

from django.template import Context, Template

from review.templatetags.review_tags import (badge_label, dp_label, fsn_stmt_label, grain_label, position_source_label,
                                             scaled, unit_label)


def test_data_point_labels():
    assert dp_label("accounts_payable") == "Accounts payable"
    assert dp_label("eps_diluted") == "EPS diluted"
    assert dp_label("ppe_net") == "PP&E net"
    assert dp_label("total_assets", {"total_assets": "Total Assets"}) == "Total Assets"  # the stock page label wins
    assert dp_label("combined: cash, short_term_investments") == "Combined: Cash, Short term investments"
    assert dp_label(None) == "" and dp_label("") == ""


def test_grain_badge_position_and_statement_phrases():
    assert [grain_label(g) for g in ("FY", "Q", "I", "TTM")] == ["Fiscal year", "Quarter", "As of date", "Trailing 12 months"]
    assert badge_label("as_printed") == "As printed in the filing"
    assert badge_label("derived:q4_subtraction") == "Derived by Scrooner (q4 subtraction)"
    assert badge_label(None) == ""
    assert position_source_label("fsn_pre_calc").startswith("Found by the filing's own presentation")
    assert position_source_label("face_total") == "The total printed on the statement face"
    assert position_source_label("slot_record").startswith("Found by the pipeline's slot record")
    assert fsn_stmt_label("UN") == "Note / detail table" and fsn_stmt_label("bs") == "Balance sheet" and fsn_stmt_label(None) == ""


def test_units_and_scaled_values():
    assert unit_label("USD", Decimal("359241000000")) == "$ millions"
    assert unit_label("USD", [Decimal("12"), None]) == "$"
    assert unit_label("shares", "15004697000") == "shares millions"
    assert unit_label("USD/shares", Decimal("6.11")) == "$ per share"
    assert unit_label("pure") == "ratio"
    M = Decimal(1_000_000)
    assert scaled(Decimal("359241000000"), M) == "359,241"
    assert scaled(Decimal("416161000000.12"), M) == "416,161"
    assert scaled(Decimal("1250000"), M) == "1.3"
    assert scaled(Decimal("-6.11"), Decimal(1)) == "-6.11"
    assert scaled(None, M) == ""


def test_filters_load_in_a_template():
    out = Template("{% load review_tags %}{{ dp|dp_label }} · {{ g|grain_label }} · {{ v|scaled:s }} {{ u|unit_label:v }}").render(
        Context({"dp": "accounts_payable", "g": "I", "v": Decimal("69860000000"), "s": Decimal(1_000_000), "u": "USD"}))
    assert out == "Accounts payable · As of date · 69,860 $ millions"
