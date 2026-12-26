"""X232: shown share counts on the latest split basis; EPS / DPS unchanged and badged (mapper/split_basis.py)."""

from datetime import date
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import pytest

from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.mapper import split_basis as sb
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.metrics.registry import badge_matches, load_data_points

NVDA_4 = sb.Split(Fraction(4), date(2021, 8, 20), "0001045810-21-000131")
NVDA_10 = sb.Split(Fraction(10), date(2024, 8, 28), "0001045810-24-000264")
NFLX = (
    sb.Split(Fraction(7), date(2015, 7, 17), "0001065280-15-000017"),
    sb.Split(Fraction(10), date(2026, 1, 23), "0001065280-26-000034"),
)
AAPL_4 = sb.Split(Fraction(4), date(2020, 10, 30), "0000320193-20-000096")


def _print(tag, start, end, value, filed, acc="0000000000-00-000000"):
    return sb.Print(tag, start, end, Decimal(value), filed, acc)


def _company(splits, *prints, dates=None):
    by_end = {}
    for p in prints:
        by_end.setdefault(p.end, []).append(p)
    return sb.Company(
        tuple(splits),
        {k: tuple(v) for k, v in by_end.items()},
        {**{p.accession: p.filing_date for p in prints}, **(dates or {})},
    )


def _row(dp, end, value, badge="as_printed", grain=None, **extra):
    r = {
        "company_id": 1,
        "data_point": dp,
        "period_end": end,
        "shown_value": value,
        "display": "SHOWN_VALUE",
        "_badge": badge,
        "badge": badge,
    }
    if grain:
        r["_grain"] = grain
    r.update(extra)
    return r


BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
NVDA_FY22 = (date(2021, 2, 1), date(2022, 1, 30))


def _nvda(*extra):
    return _company(
        (NVDA_4, NVDA_10),
        _print(BASIC, *NVDA_FY22, "2496000000", date(2022, 3, 18), "A-22"),
        *extra,
    )


def test_nvda_fy2022_basic_is_multiplied_not_only_badged():
    r = _row(
        "weighted_basic_shares",
        "2022-01-30",
        "2496000000",
        badge="derived:split_rebased(10, 0001045810-25-000023)",
    )
    restated = _print(BASIC, *NVDA_FY22, "24960000000", date(2025, 2, 26), "A-25")
    assert sb.apply_row(r, _nvda(restated)) == "rebased"
    assert r["shown_value"] == "24960000000"
    assert r["badge"] == "derived:split_rebased(10, 0001045810-24-000264)"


def test_a_count_printed_post_split_is_not_multiplied_again():
    r = _row("weighted_basic_shares", "2022-01-30", "24960000000")
    co = _nvda(_print(BASIC, *NVDA_FY22, "24960000000", date(2025, 2, 26), "A-25"))
    assert sb.apply_row(r, co) == ""
    assert r["shown_value"] == "24960000000" and r["badge"] == "as_printed"


def test_the_latest_filing_printing_the_value_sets_its_basis():
    # the same figure printed before and after the split (a filer that did not restate it) is on the later basis
    r = _row("weighted_basic_shares", "2022-01-30", "2496000000")
    co = _nvda(_print(BASIC, *NVDA_FY22, "2496000000", date(2025, 2, 26), "A-25"))
    assert sb.apply_row(r, co) == ""
    assert r["shown_value"] == "2496000000"


def test_nflx_2014_and_2015_counts_take_both_splits():
    co = _company(
        NFLX,
        _print(
            "CommonStockSharesOutstanding",
            None,
            date(2015, 3, 31),
            "60620721",
            date(2015, 4, 17),
        ),
        _print(
            BASIC, date(2014, 1, 1), date(2014, 12, 31), "59000000", date(2015, 1, 29)
        ),
    )
    q = _row("shares_outstanding", "2015-03-31", "60620721", grain="I")
    fy = _row("weighted_basic_shares", "2014-12-31", "59000000")
    assert sb.apply([q, fy], {1: co}) == {"rebased": 2}
    assert q["shown_value"] == str(60620721 * 70)
    assert fy["shown_value"] == str(59000000 * 70)
    assert q["badge"] == "derived:split_rebased(70, 0001065280-15-000017)" or q[
        "badge"
    ].startswith("derived:split_rebased(70, ")


def test_aapl_quarter_end_count_no_longer_goes_down_and_up():
    co = _company(
        (AAPL_4,),
        _print(
            "CommonStockSharesOutstanding",
            None,
            date(2019, 12, 28),
            "4384959000",
            date(2020, 1, 29),
        ),
    )
    r = _row("shares_outstanding", "2019-12-28", "4384959000", grain="I")
    sb.apply_row(r, co)
    assert r["shown_value"] == "17539836000"


def test_eps_and_dps_are_unchanged_and_state_the_pre_split_basis():
    co = _company(
        (AAPL_4,),
        _print(
            "EarningsPerShareBasic",
            date(2018, 9, 30),
            date(2019, 9, 28),
            "11.97",
            date(2019, 10, 31),
        ),
        _print(
            "CommonStockDividendsPerShareDeclared",
            date(2018, 9, 30),
            date(2019, 9, 28),
            "3.00",
            date(2019, 10, 31),
        ),
    )
    eps = _row("basic_eps", "2019-09-28", "11.97")
    dps = _row("dividends_per_share", "2019-09-28", "3.00")
    sb.apply([eps, dps], {1: co})
    assert (eps["shown_value"], dps["shown_value"]) == ("11.97", "3.00")
    for r in (eps, dps):
        assert (
            r["badge"]
            == "as_printed:pre-split basis (split 4 reported from 2020-10-30)"
        )


def test_eps_restated_after_the_split_carries_no_basis_badge():
    co = _company(
        (AAPL_4,),
        _print(
            "EarningsPerShareBasic",
            date(2018, 9, 30),
            date(2019, 9, 28),
            "2.99",
            date(2020, 10, 30),
        ),
    )
    r = _row(
        "basic_eps",
        "2019-09-28",
        "2.99",
        badge=sb.PRE_SPLIT_PREFIX + "4 reported from x)",
    )
    sb.apply_row(r, co)
    assert r["shown_value"] == "2.99" and r["badge"] == "as_printed"


def test_a_zero_dividend_has_no_share_basis():
    r = _row("dividends_per_share", "2019-09-28", "0", accession="A-19")
    co = _company((AAPL_4,), dates={"A-19": date(2019, 10, 31)})
    assert sb.apply_row(r, co) == "" and r["badge"] == "as_printed"


def test_a_derived_dps_on_a_pre_split_basis_is_open():
    r = _row(
        "dividends_per_share",
        "2019-09-28",
        "0.77",
        badge="derived:fy_dps-9m_dps",
        accession="A-19",
    )
    co = _company((AAPL_4,), dates={"A-19": date(2019, 10, 31)})
    assert sb.apply_row(r, co) == sb.UNSTATED
    assert r["display"] == "OPEN" and r["shown_value"] == "0.77"


def test_a_count_no_filing_prints_is_open_not_guessed():
    r = _row("weighted_basic_shares", "2022-01-30", "2500000000")
    assert sb.apply_row(r, _nvda()) == sb.UNVERIFIED
    assert r["display"] == "OPEN"


def test_a_class_sum_takes_the_basis_of_its_parts_filing():
    r = _row(
        "weighted_basic_shares",
        "2022-01-30",
        "2500000000",
        parts=f"{BASIC}=2400000000@0001045810-22-000036#R3;{BASIC}=100000000@0001045810-22-000036#R3",
    )
    co = _company((NVDA_10,), dates={"0001045810-22-000036": date(2022, 3, 18)})
    assert sb.apply_row(r, co) == "rebased"
    assert r["shown_value"] == "25000000000"


def test_a_factor_the_latest_restatement_contradicts_is_open():
    r = _row("weighted_basic_shares", "2022-01-30", "2496000000")
    co = _nvda(_print(BASIC, *NVDA_FY22, "9984000000", date(2025, 2, 26), "A-25"))
    assert sb.apply_row(r, co) == sb.CONFLICT
    assert r["display"] == "OPEN"


def test_a_count_before_an_unconfirmed_split_is_open():
    r = _row("weighted_basic_shares", "2022-01-30", "2496000000")
    co = _company(
        (sb.Split(Fraction(10), date(2024, 8, 28), "x", confirmed=False),),
        _print(BASIC, *NVDA_FY22, "2496000000", date(2022, 3, 18)),
    )
    assert sb.apply_row(r, co) == sb.REVIEW


def _stale(value, resolver_value):
    hit = {
        "decision": "derived_not_printed",
        "flags": "split_basis_derived",
        "value": resolver_value,
    }
    badge = "derived:split_rebased(10, 0001045810-25-000023)"
    return _row(
        "weighted_basic_shares",
        "2022-01-30",
        value,
        display="OPEN",
        _badge=None,
        badge="",
        _split_stale=badge,
        _resolver_hit=hit,
        reason_code="no_registry_step",
        reason="stale_value",
    )


def test_a_cell_held_as_stale_is_shown_when_the_rebased_count_is_the_resolvers():
    r = _stale("2496000000", "24960000000")
    assert sb.apply_row(r, _nvda()) == "rebased"
    assert r["display"] == "SHOWN_VALUE" and r["shown_value"] == "24960000000"


def test_a_cell_stale_for_another_reason_stays_open():
    r = _stale("2496000000", "30000000000")
    assert sb.apply_row(r, _nvda()) == ""
    assert r["display"] == "OPEN" and r["shown_value"] == "2496000000"


def test_an_already_rebased_served_value_is_left():
    hit = {"flags": "split_basis_derived", "value": "24960000000"}
    r = _row(
        "weighted_basic_shares",
        "2022-01-30",
        "24960000000",
        badge="derived:split_rebased(10, a)",
        _resolver_hit=hit,
        parts=f"{BASIC}=2496000000@A-22#R3",
    )
    assert sb.apply_row(r, _nvda()) == ""
    assert r["shown_value"] == "24960000000"


def test_events_from_share_basis_keep_only_confirmed_and_review():
    def fact(tag, value, filed, acc):
        return SimpleNamespace(
            tag=tag,
            value=Decimal(value),
            filing_date=filed,
            accession=acc,
            is_derived=False,
            period_type="instant",
            start_date=None,
            end_date=date(2015, 3, 31),
        )

    f = fact("CommonStockSharesOutstanding", "60620721", date(2015, 4, 17), "q1")
    new = fact("CommonStockSharesOutstanding", "1", date(2015, 7, 17), "new")

    def event(status):
        return SimpleNamespace(
            status=status,
            ratio=Fraction(7),
            basis_date=date(2015, 7, 17),
            pairs=[],
            steps=[],
            disclosures=[SimpleNamespace(fact=new)],
        )

    assert (
        sb.company_from_facts(
            SimpleNamespace(events=[event("rejected"), event("pending")]), [f]
        )
        is None
    )
    got = sb.company_from_facts(SimpleNamespace(events=[event("confirmed")]), [f])
    assert got.splits == (sb.Split(Fraction(7), date(2015, 7, 17), "new"),)


def test_attach_badges_hands_a_split_stale_cell_to_the_split_step():
    r = {
        "company_id": 1,
        "ticker": "NVDA",
        "data_point": "weighted_basic_shares",
        "period_end": "2022-01-30",
        "shown_value": "2496000000",
        "display": "SHOWN_VALUE",
        "parts": "",
        "tag": BASIC,
        "_sector": "general",
    }
    why = (
        "why: split basis (X142): filed 2022-03-18 before 1 stock split(s) (10-for-1 between 2024-02-21 and "
        "2025-02-26 [fact:0001045810-25-000023]): the mapped value 2496000000 x 10 = 24960000000 on the post-split basis"
    )
    steps = {
        ("NVDA", "weighted_basic_shares"): [
            (
                date(2022, 1, 30),
                {
                    "decision": "derived_not_printed",
                    "flags": "split_basis_derived",
                    "nodes": why,
                    "locator": "",
                    "value": "24960000000",
                },
            )
        ]
    }
    t100.attach_badges([r], steps)
    assert r["display"] == "OPEN"  # never a badge beside the unmultiplied count
    sb.apply([r], {1: _nvda()})
    assert r["display"] == "SHOWN_VALUE" and r["shown_value"] == "24960000000"
    assert r["badge"].startswith("derived:split_rebased(10, ")


def _face(dp, pe, value, ticker):
    return _row(dp, pe, value, ticker=ticker, accession="x")


@pytest.mark.parametrize(
    "ticker,dp,pe,xbrl,face",
    [
        ("WRB", "weighted_diluted_shares", "2022-12-31", "419192", "419192000"),
        ("DLR", "weighted_basic_shares", "2020-12-31", "260099.0000", "260099000"),
    ],
)
def test_an_exact_scale_error_serves_the_face_value_and_says_so(
    ticker, dp, pe, xbrl, face
):
    r = _face(dp, pe, xbrl, ticker)
    assert sb.apply_faces([r], sb.load_faces(), {}) == {"scale_corrected": 1}
    assert r["shown_value"] == face and r["display"] == "SHOWN_VALUE"
    assert r["badge"].startswith("as_printed:filer XBRL scale corrected x1000 (")


def test_a_million_fold_scale_error_is_corrected_too():
    faces = {
        ("X", "weighted_basic_shares", "2023-12-31"): sb.Face(
            Decimal("727.9"), Decimal(727900000), "a"
        )
    }
    r = _face("weighted_basic_shares", "2023-12-31", "727.9", "X")
    sb.apply_faces([r], faces, {})
    assert r["shown_value"] == "727900000" and "x1000000 " in r["badge"]


def test_a_mismatch_that_is_not_an_exact_scale_is_open():
    r = _face("weighted_basic_shares", "2017-12-31", "61000", "DDOG")
    assert sb.apply_faces([r], sb.load_faces(), {}) == {sb.FACE_DIFFERS: 1}
    assert r["display"] == "OPEN" and r["shown_value"] == "61000"
    assert r["reason_code"] == "filer_xbrl_value_differs"


@pytest.mark.parametrize(
    "ticker,pe,value", [("VLTO", "2022-12-31", "100"), ("FTV", "2015-12-31", "100")]
)
def test_a_nominal_pre_spin_count_is_open(ticker, pe, value):
    r = _face("shares_outstanding", pe, value, ticker)
    sb.apply_faces([r], sb.load_faces(), {})
    assert r["display"] == "OPEN" and r["reason_code"] == "pre_spin_nominal_shares"
    assert r["evidence"].startswith("pre_spin_nominal_shares:")


def test_a_cell_holding_another_value_is_left_alone():
    r = _face("weighted_diluted_shares", "2022-12-31", "419192000", "WRB")
    assert sb.apply_faces([r], sb.load_faces(), {}) == {}
    assert r["badge"] == "as_printed"


def test_a_corrected_count_is_not_touched_by_the_split_step():
    r = _face("weighted_diluted_shares", "2022-12-31", "419192", "WRB")
    co = _company(
        (sb.Split(Fraction(3, 2), date(2024, 8, 2), "s"),),
        dates={"0000011544-25-000005": date(2025, 2, 24)},
    )
    sb.apply_faces([r], sb.load_faces(), {1: co})
    assert sb.apply([r], {1: co}) == {}
    assert r["display"] == "SHOWN_VALUE" and r["shown_value"] == "419192000"


def _reverse(value, printed):
    r = _row("weighted_diluted_shares", "2020-12-31", printed)
    co = _company(
        (sb.Split(Fraction(1, 3), date(2026, 8, 4), "s"),),
        _print(
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            date(2020, 1, 1),
            date(2020, 12, 31),
            printed,
            date(2021, 2, 12),
        ),
    )
    sb.apply_row(r, co)
    assert r["shown_value"] == value
    return r["badge"]


def test_a_reverse_split_badge_states_its_rounding_and_certification_accepts_it():

    badge = _reverse("245166667", "735500000")
    assert badge.endswith(", rounded to a whole share)")
    cell = SimpleNamespace(value=Decimal(245166667), badge=badge)
    assert dck.filed_value(cell) == Decimal(
        735500000
    )  # the precision the filing prints
    assert dck.prints_as(Decimal(735500000), cell)
    assert not dck.prints_as(Decimal(735600000), cell)
    exact = _reverse("245000000", "735000000")
    assert "rounded" not in exact


def _face_row(dp, end, shown, accession="0001564590-20-006422", ticker="DDOG"):
    return dict(
        ticker=ticker,
        company_id=1,
        data_point=dp,
        period_end=end,
        display="SHOWN_VALUE",
        shown_value=shown,
        accession=accession,
        _badge="as_printed",
        badge="as_printed",
    )


def test_x236_a_note_fact_of_the_same_filing_serves_a_mis_scaled_face_count():
    faces = sb.load_faces()
    rows = [
        _face_row("weighted_basic_shares", "2017-12-31", "61000"),
        _face_row("weighted_diluted_shares", "2018-12-31", "71000"),
        _face_row(
            "weighted_basic_shares", "2019-12-31", "140000"
        ),  # no undimensioned note fact: held
        _face_row(
            "weighted_basic_shares",
            "2018-12-31",
            "71000",
            accession="0001564590-21-000000",
        ),  # another filing
    ]
    sb.apply_faces(rows, faces, {})
    note = "as_printed:note R71 (face XBRL scale error)"
    assert [(r["display"], r["shown_value"], r["badge"]) for r in rows[:2]] == [
        ("SHOWN_VALUE", "61321000", note),
        ("SHOWN_VALUE", "70951000", note),
    ]
    assert rows[0]["_filed_value"] == "61000" and rows[0]["r_page"] == "R71"
    assert [(r["display"], r["reason_code"]) for r in rows[2:]] == [
        ("OPEN", sb.FACE_DIFFERS)
    ] * 2
    defs = load_data_points()
    assert badge_matches(note, defs[("weighted_basic_shares", "general")].badges)


def test_dow_pre_spin_count_is_held():
    rows = [
        _face_row(
            "shares_outstanding", "2017-12-31", "100", "0000029915-18-000007", "DOW"
        )
    ]
    sb.apply_faces(rows, sb.load_faces(), {})
    assert (rows[0]["display"], rows[0]["reason_code"]) == ("OPEN", sb.NOMINAL)


@pytest.mark.parametrize(
    "value, held", [("0", True), ("-891624558", True), ("9999", True), ("10000", False)]
)
def test_an_implausible_share_count_is_held_not_repaired(value, held):
    row = _face_row("shares_outstanding", "2023-12-31", value)
    eps = _face_row("diluted_eps", "2023-12-31", "0")
    assert sb.hold_implausible([row, eps]) == int(held)
    assert (row["display"], row["shown_value"]) == (
        "OPEN" if held else "SHOWN_VALUE",
        value,
    )
    assert eps["display"] == "SHOWN_VALUE"


PARTS_ACC = "0001045810-22-000036"


def _nvda_parts():
    return _company((NVDA_4, NVDA_10), dates={PARTS_ACC: date(2022, 3, 18)})


@pytest.mark.parametrize("hit", [None, {"flags": "", "value": "1"}])
def test_an_already_rebased_value_with_pre_split_parts_is_never_multiplied_again(hit):
    r = _row(
        "weighted_basic_shares",
        "2022-01-30",
        "24960000000",
        parts=f"{BASIC}=2496000000@0001045810-22-000036#R3",
        _resolver_hit=hit,
    )
    assert sb.apply_row(r, _nvda_parts()) == "already_rebased"
    assert r["shown_value"] == "24960000000" and r["_filed_value"] == "2496000000"
    assert r["_basis_factor"] == Decimal(10)
    assert r["badge"] == "derived:split_rebased(10, 0001045810-24-000264)"


def test_parts_that_do_not_reproduce_the_value_say_nothing_about_its_basis():
    r = _row(
        "weighted_basic_shares",
        "2022-01-30",
        "30000000000",
        parts=f"{BASIC}=2496000000@0001045810-22-000036#R3",
    )
    assert sb.apply_row(r, _nvda_parts()) == sb.UNVERIFIED
    assert r["display"] == "OPEN" and r["shown_value"] == "30000000000"


def test_signed_parts_that_add_up_give_the_source_filing():
    r = _row(
        "shares_outstanding",
        "2022-01-30",
        "90",
        parts="CommonStockSharesIssued=100@0001045810-22-000036#R2;-TreasuryStockShares=10@0001045810-22-000036#R2",
    )
    assert sb.parts_total(r, _nvda_parts()) == (Decimal(90), date(2022, 3, 18))
    assert sb.source_filing(r, Decimal(90), [], _nvda_parts()) == date(2022, 3, 18)
    assert sb.source_filing(r, Decimal(900), [], _nvda_parts()) is None


@pytest.mark.parametrize(
    "ratio,printed,shown",
    [
        ("1.5", "60620721", "90931082"),
        ("1.25", "60620721", "75775901"),
        ("1.5", "60621000", "90931500"),
    ],
)
def test_a_forward_fractional_split_certifies_at_the_printed_precision(
    ratio, printed, shown
):
    c = SimpleNamespace(
        value=Decimal(shown),
        badge=f"derived:split_rebased({ratio}, a, rounded to a whole share)",
    )
    assert dck.filed_value(c) == Decimal(printed)
    assert dck.prints_as(Decimal(printed), c)
    assert not dck.prints_as(Decimal(printed) + 1, c)
