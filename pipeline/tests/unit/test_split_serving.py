"""X220: shown share counts on the latest split basis; EPS / DPS unchanged and badged (mapper/split_basis.py)."""

from datetime import date
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

from scrooner_pipeline.mapper import split_basis as sb
from scrooner_pipeline.mapper import top100_coverage as t100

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


def test_per_share_metrics_read_the_rebased_share_count():
    from scrooner_pipeline.mapper import calculate

    end = date(2019, 12, 28)

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            assert "split_rebased(" in sql and params == (1,)

        def fetchall(self):
            return [(7, 70, Decimal("17539836000"))]

    filed = (Decimal("4384959000"), [5])
    facts = {
        "by_period_id": {7: {70: filed}},
        "by_end_date": {7: {end: filed}},
        "periods": {70: (end, end, "Q1")},
    }
    calculate._rebase_share_counts(SimpleNamespace(cursor=Cursor), 1, facts)
    assert facts["by_period_id"][7][70] == (Decimal("17539836000"), [5])
    assert facts["by_end_date"][7][end] == (Decimal("17539836000"), [5])
