"""Redeemable common in temporary equity (SPAC perimeter): CSTAF 10-K 0001213900-25-027555 served shares_outstanding 7,750,000
for 2024-12-31 and left out the 2,367,684 public Class A shares (TemporaryEquitySharesOutstanding, ClassOfStock=CommonClassA).
Mutation checks: drop the hold call in apply_display, the preferred-member explanation, or the SIC clause and these fail."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.common import redeemable_common as rc
from scrooner_pipeline.mapper import top100_coverage as t100

D24 = date(2024, 12, 31)
# real CSTAF facts of the 10-K, balance-sheet date 2024-12-31 (fsn.value, company 2652)
CSTAF = [
    (D24, "CommonStockSharesOutstanding", "ClassOfStock=CommonClassA;", D(7600000)),
    (D24, "CommonStockSharesOutstanding", "ClassOfStock=CommonClassB;", D(150000)),
    (D24, "TemporaryEquitySharesOutstanding", "ClassOfStock=CommonClassA;", D(2367684)),
    (D24, "TemporaryEquityCarryingAmountAttributableToParent", "", D(28123011)),
]


def test_cstaf_signal_fires_on_the_class_a_member_fact():
    s = rc.signal_at(CSTAF, "6770", D24)
    assert s and "2,367,684" in s


def test_copies_of_one_fact_in_several_filings_are_not_summed():
    s = rc.signal_at(CSTAF * 3, "6770", D24)
    assert s and "2,367,684" in s and "7,103,052" not in s


def test_signal_does_not_fire_on_other_dates():
    assert rc.signal_at(CSTAF, "6770", date(2023, 12, 31)) is None


def test_redeemable_preferred_does_not_fire_stks():
    # STKS 0001104659-26-092751: 160,000 twice, undimensioned and with the preferred members
    d = date(2026, 3, 31)
    facts = [
        (d, rc.SHARES_TAG, "", D(160000)),
        (
            d,
            rc.SHARES_TAG,
            "ClassOfStock=SeriesAPreferredStockMember;EquityComponents=PreferredStockMember;",
            D(160000),
        ),
        (d, "TemporaryEquityCarryingAmountAttributableToParent", "", D(210554000)),
    ]
    assert rc.signal_at(facts, "3714", d) is None


def test_undimensioned_count_fires_for_a_blank_check_only():
    d = date(2026, 6, 30)
    f = [(d, rc.SHARES_TAG, "", D(31510000))]
    assert rc.signal_at(f, "6770", d)
    assert rc.signal_at(f, None, d) is None


def test_spcx_convertible_preferred_undimensioned_does_not_fire():
    # SPCX 10-Q 0001628280-26-052535: TemporaryEquitySharesOutstanding 135,000,000, "Convertible preferred stock", no member
    d = date(2026, 3, 31)
    f = [
        (d, rc.SHARES_TAG, "", D(135000000)),
        (d, "TemporaryEquityCarryingAmountAttributableToParent", "", D(7049000000)),
    ]
    assert rc.signal_at(f, "7370", d) is None


def test_series_member_without_preferred_in_its_name_does_not_fire():
    d = date(2025, 12, 31)
    f = [(d, rc.SHARES_TAG, "ClassOfStock=SeriesAConvertibleStockMember;", D(5))]
    assert rc.signal_at(f, "7372", d) is None


def test_sic_6770_amount_signal_needs_the_blank_check_sic():
    d = date(2022, 12, 31)
    amt = [(d, "TemporaryEquityCarryingAmountAttributableToParent", "", D(314517268))]
    assert rc.signal_at(amt, "6770", d)
    assert rc.signal_at(amt, "3714", d) is None


def test_sic_6770_alone_never_fires():
    assert rc.signal_at([], "6770", D24) is None


def _cell(dp, **kw):
    r = {
        "company_id": 2652,
        "rank": 1,
        "ticker": "CSTAF",
        "data_point": dp,
        "fiscal_year": 2024,
        "period_end": "2024-12-31",
        "class": "DERIVED",
        "reason_code": "",
        "reason": "",
        "shown_value": "7750000",
        "accession": "",
        "r_page": "",
        "evidence": "",
        "_parts_blank": 0,
    }
    r.update(kw)
    return r


def test_cstaf_shares_outstanding_is_held_not_shown():
    signals = rc.company_signals({2652: CSTAF}, {2652: "6770"})
    rows = [
        _cell("shares_outstanding"),
        _cell("shares_outstanding", period_end="2023-12-31"),  # no signal at that date
        _cell("total_assets"),  # not a share perimeter data point
    ]
    t100.attach_redeemable_common(rows, signals)
    t100.apply_display(rows)
    held, other_year, assets = rows
    assert held["display"] != t100.SHOWN_VALUE
    assert held["reason_code"] == rc.REASON and held["class"] == "HELD"
    assert held["display"] != t100.HIDDEN_ROW  # open work, never a hidden row
    assert other_year["display"] == t100.SHOWN_VALUE
    assert assets["display"] == t100.SHOWN_VALUE


def test_mezzanine_units_do_not_fire_mdln():
    # MDLN 2025-12-31: TemporaryEquitySharesOutstanding on ClassAMezzanineUnits 128,000,000 (units, not common shares)
    d = date(2025, 12, 31)
    f = [(d, rc.SHARES_TAG, "ClassOfStock=ClassAMezzanineUnits;", D(128000000))]
    assert rc.signal_at(f, "3841", d) is None


def test_operating_company_with_a_common_member_in_temporary_equity_does_not_fire():
    # CRWV 10-Q 2025-06-30 RedeemableClassACommonStock 29,874,000; VNO, WMS, RYTM file common-sounding members too
    d = date(2025, 6, 30)
    f = [(d, rc.SHARES_TAG, "ClassOfStock=RedeemableClassACommonStock;", D(29874000))]
    assert rc.signal_at(f, "7372", d) is None
    assert rc.signal_at(f, "6770", d)


# real ADAC facts, 10-K 0001104659-26-037084, balance-sheet date 2025-12-31: the resolver sums four classes, one of them the
# redeemable 23,000,000, so the 28,750,000 shown omits nothing (certificate withdrawn 2026-12-25 over this hold)
D25 = date(2025, 12, 31)
ADAC_NODES = (
    "CommonStockSharesOutstanding[ClassOfStock=ClassCommonStockNotSubjectToPossibleRedemption]=0 [R3.htm:30]; "
    "CommonStockSharesOutstanding[ClassOfStock=ClassCommonStockSubjectToPossibleRedemption]=23000000 [R3.htm:30]; "
    "CommonStockSharesOutstanding[ClassOfStock=CommonClassB]=5750000 [R3.htm:30] | why: class sum"
)
CSTAF_NODES = (
    "CommonStockSharesOutstanding[ClassOfStock=CommonClassA]=7600000 [R3.htm:1]; "
    "CommonStockSharesOutstanding[ClassOfStock=CommonClassB]=150000 [R3.htm:2] | why: class sum"
)


def _held(dp, nodes, shown, redeemable, period="2025-12-31"):
    facts = [(D25, rc.SHARES_TAG, "ClassOfStock=CommonClassA;", D(redeemable))]
    signals = rc.company_signals({2652: facts}, {2652: "6770"})
    steps = {
        ("CSTAF", "shares_outstanding"): [
            (D25, {"nodes": nodes, "flags": "class_sum", "decision": "component_sum"})
        ]
    }
    row = _cell(dp, period_end=period, shown_value=shown)
    t100.attach_redeemable_common([row], signals, steps)
    return "_redeemable_common" in row


def test_a_share_count_that_already_adds_the_redeemable_class_is_not_held():
    assert not _held("shares_outstanding", ADAC_NODES, "28750000.0000", 23000000)


def test_the_hold_stays_where_the_sum_omits_the_redeemable_shares():
    assert _held("shares_outstanding", CSTAF_NODES, "7750000.0000", 2367684)
    # the redeemable part must be the tagged count, and the parts must add to the number shown
    assert _held("shares_outstanding", ADAC_NODES, "28750000", 24000000)
    assert _held("shares_outstanding", ADAC_NODES, "5750000", 23000000)
    # a class of the same size that is not the redeemable one proves nothing
    plain = ADAC_NODES.replace(
        "ClassCommonStockSubjectToPossibleRedemption]", "CommonClassA]"
    )
    assert _held("shares_outstanding", plain, "28750000", 23000000)
    # a per-share figure built on the count stays held (the card's default)
    assert _held("book_value_per_share", ADAC_NODES, "28750000", 23000000)
