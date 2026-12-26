"""Rule face_label_count (2026-12-26): the proof re-reads a redeemable common count printed only in the face line's label.

Fixture, FILING-CHECKED 2026-12-26: LWAC 10-K 0001213900-26-036692 R3."""

from decimal import Decimal

from scrooner_pipeline.proof import prove
from scrooner_pipeline.proof.fsn import FilingStructure, PreLine

LINE = "Class A ordinary shares subject to possible redemption, 21,562,500 shares at redemption value of $10.21 per share"
TAG = "TemporaryEquityCarryingAmountAttributableToParent"


def _structure(*labels):
    return FilingStructure(
        adsh="0001213900-26-036692",
        cik="2061379",
        form="10-K",
        filed=None,
        period=None,
        pre=[PreLine(3, 27 + i, "BS", TAG, "us-gaap/2025", label, False) for i, label in enumerate(labels)],
    )


def test_the_count_is_read_from_the_one_redeemable_line():
    read = prove.face_label_value(_structure(LINE))
    assert read == {"value": Decimal("21562500"), "report": 3, "line": 27, "label": LINE}


def test_no_value_from_two_lines_or_a_label_without_a_count():
    assert prove.face_label_value(_structure(LINE, LINE)) is None
    assert prove.face_label_value(_structure("Class A ordinary shares subject to possible redemption")) is None
