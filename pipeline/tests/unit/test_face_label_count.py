"""Rule face_label_count (2026-12-26): the proof re-reads a redeemable common count printed only in the face line's label.

Fixture, FILING-CHECKED 2026-12-26: LWAC 10-K 0001213900-26-036692 R3."""

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import prove
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine

LINE = "Class A ordinary shares subject to possible redemption, 21,562,500 shares at redemption value of $10.21 per share"
TAG = "TemporaryEquityCarryingAmountAttributableToParent"


def _structure(*labels):
    return FilingStructure(
        adsh="0001213900-26-036692",
        cik="2061379",
        form="10-K",
        filed=None,
        period=None,
        pre=[
            PreLine(3, 27 + i, "BS", TAG, "us-gaap/2025", label, False)
            for i, label in enumerate(labels)
        ],
    )


END = date(2025, 12, 31)


def _confirmed(structure, tag, value):
    structure.num[(tag, END, 0)].append(
        NumValue(tag, "us-gaap/2025", END, 0, "shares", Decimal(value), 0)
    )
    return structure


def test_the_count_is_read_from_the_one_redeemable_line_when_a_tagged_count_says_it():
    st = _confirmed(_structure(LINE), "TemporaryEquitySharesOutstanding", "21562500")
    read = prove.face_label_value(st, END)
    assert read == {
        "value": Decimal("21562500"),
        "report": 3,
        "line": 27,
        "label": LINE,
        "status": "agrees",
    }


def test_an_unconfirmed_or_contradicted_label_count_is_not_read():
    assert prove.face_label_value(_structure(LINE), END) is None
    st = _confirmed(_structure(LINE), "CommonStockOtherSharesOutstanding", "21562000")
    assert prove.face_label_value(st, END) is None


def test_no_value_from_two_lines_or_a_label_without_a_count():
    assert prove.face_label_value(_structure(LINE, LINE)) is None
    assert (
        prove.face_label_value(
            _structure("Class A ordinary shares subject to possible redemption")
        )
        is None
    )
