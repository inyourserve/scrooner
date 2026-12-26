"""Dhairya 2026-12-26: a face that prints redeemable common shares in temporary equity and tags no count of them must not serve
the count without them (temp_equity_shares_untagged). Gated by the face line, never by SIC.

Fixture, FILING-CHECKED 2026-12-26: Churchill Capital Corp XI (CCXI, SIC 3569) 10-K, accession 0001213900-26-034863.
R3.htm: 'Class A Ordinary Shares subject to possible redemption, 41,400,000 shares at redemption value of $10.00 per share |
414,000,000'; R4.htm tags no shares-outstanding count of them; Class A 500,000 and Class B 13,800,000 outstanding."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.certification import display_cert
from scrooner_pipeline.common import redeemable_common as rc
from scrooner_pipeline.mapper import top100_coverage as cov

ACC = "0001213900-26-034863"
END = date(2025, 12, 31)
LINE = "Class A Ordinary Shares subject to possible redemption, 41,400,000 shares at redemption value of $10.00 per share"
TAG = "TemporaryEquityCarryingAmountAttributableToParent"


def _row(shown="14300000"):
    return {
        "company_id": 1,
        "ticker": "CCXI",
        "data_point": "shares_outstanding",
        "period_end": END.isoformat(),
        "accession": ACC,
        "shown_value": shown,
        "class": "PROVEN",
        "reason_code": "",
        "reason": "",
    }


def _held(lines, facts=(), row=None):
    face = {1: {(f, d): s for (f, d), s in rc.face_signals(lines, facts).items()}}
    r = row or _row()
    cov.attach_temp_equity_short([r], face, {})
    cov.hold_redeemable_common(r)
    return r


def test_an_untagged_redeemable_line_holds_the_short_count():
    r = _held([(ACC, END, TAG, LINE)])
    assert (r["class"], r["reason_code"]) == (
        "HELD",
        "temp_equity_label_count_not_in_sum",
    )


def test_a_preferred_or_combined_line_and_a_count_that_holds_the_shares_are_left_alone():
    for tag, label in (
        (TAG, "Redeemable convertible preferred stock, subject to possible redemption"),
        (
            "RedeemableNoncontrollingInterestEquityCarryingAmount",
            "Redeemable noncontrolling interests",
        ),
        (
            "LiabilitiesAndStockholdersEquity",
            "Total liabilities, Class A shares subject to possible redemption and deficit",
        ),
    ):
        assert _held([(ACC, END, tag, label)])["class"] == "PROVEN", label
    # another filing's line does not hold this cell
    assert _held([("0000000000-00-000000", END, TAG, LINE)])["class"] == "PROVEN"
    tagged = [(ACC, END, rc.SHARES_TAG, "ClassOfStock=CommonClassA;", D("41400000"))]
    assert _held([(ACC, END, TAG, LINE)], tagged, _row("55700000"))["class"] == "PROVEN"


def test_a_tagged_count_larger_than_the_served_one_holds_it():
    tagged = [(ACC, END, rc.SHARES_TAG, "ClassOfStock=CommonClassA;", D("41400000"))]
    r = _held([(ACC, END, TAG, LINE)], tagged)
    assert (r["class"], r["reason_code"]) == ("HELD", rc.REASON)


def test_a_line_that_prints_no_count_stays_untagged_and_the_label_count_is_cited():
    bare = "Class A ordinary shares subject to possible redemption"
    assert (
        _held([(ACC, END, TAG, bare, 3)])["reason_code"]
        == "temp_equity_shares_untagged"
    )
    r = _held([(ACC, END, TAG, LINE, 3)])
    assert ACC in r["reason"] and f'R3 "{LINE}"' in r["reason"]


def test_a_label_another_count_contradicts_is_held_as_a_disagreement():
    other = [(ACC, END, "CommonStockOtherSharesOutstanding", "", D("41399000"))]
    r = _held([(ACC, END, TAG, LINE, 3)], other)
    assert (r["class"], r["reason_code"]) == (
        "HELD",
        "temp_equity_label_count_disagrees",
    )
    assert ACC in r["reason"]


def test_a_face_label_part_cites_its_page_and_line_and_keeps_the_gate():
    checks = {
        "claim": {"kind": "component", "stmt": "BS"},
        "component_parts": {
            "found": [{"tag": rc.FACE_LABEL_PART, "sign": 1, "value": "41400000"}]
        },
        "face_label_count": {"accession": ACC, "report": 3, "line": 23},
    }
    idx = cov.LocatorIndex()
    text, blank = cov.parts_locator(checks, ACC, idx, None, None)
    assert (text, blank) == (f"TemporaryEquitySharesFaceLabel=41400000@{ACC}#R3:23", 0)
    # the certificate's part reader takes the page
    part = display_cert.parse_parts(text)[0]
    assert (part.tag, part.r_page, part.value) == (
        rc.FACE_LABEL_PART,
        "R3",
        D("41400000"),
    )
    row = dict(
        _row("55700000"), display=cov.SHOWN_VALUE, r_page="R3", _parts_blank=blank
    )
    line = cov.summarize([row], [cov.Company(1, "CCXI", 1, "")], {}, END.isoformat())[0]
    assert (line["parts_blank_shown"], line["gate_ready"]) == (0, "yes")
