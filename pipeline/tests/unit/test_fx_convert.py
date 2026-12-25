"""USD layer conversion rules (decision 2026-12-25). Mutation checks (each must fail the test named): instant uses an average
-> test_instant_*; duration uses the end rate -> test_duration_*; invert before averaging -> test_duration_inverts_after_mean;
convert shares -> test_shares_never_convert; badge rate differs from the applied rate -> test_badge_reproduces_the_value."""

from datetime import date, datetime
from decimal import Decimal as D

import pytest

from scrooner_pipeline.common import fx_convert as fc


def R(d, ccy, rate, basis="usd_per_ccy", at=None):
    return fc.Rate(date.fromisoformat(d), ccy, D(rate), basis, at)


EUR = [  # 2025-10-27 Mon .. 2025-10-31 Fri, plus the weekend gap
    R("2025-10-27", "EUR", "1.00"),
    R("2025-10-28", "EUR", "1.10"),
    R("2025-10-29", "EUR", "1.20"),
    R("2025-10-30", "EUR", "1.30"),
    R("2025-10-31", "EUR", "1.40"),
]
JPY = [R(f"2025-10-{d}", "JPY", r, "ccy_per_usd") for d, r in (("27", "100"), ("28", "125"), ("29", "200"), ("30", "100"), ("31", "100"))]
T = fc.build_table(EUR + JPY)


def test_instant_uses_the_period_end_rate_not_an_average():
    c = fc.convert(D("1000"), "EUR", "money", "instant", T, date(2025, 10, 29))
    assert c.rate == D("1.2") and c.usd_value == D("1200.0")
    assert c.badge == "converted:EUR→USD@1.2 (Federal Reserve H.10 2025-10-29)"


def test_instant_falls_back_to_nearest_prior_business_day():
    c = fc.convert(D("10"), "EUR", "money", "instant", T, date(2025, 11, 2))  # Sunday
    assert c.rate == D("1.4") and c.badge.endswith("(Federal Reserve H.10 2025-10-31)")


def test_instant_never_uses_a_stale_or_future_rate():
    with pytest.raises(fc.FxUnavailable):
        fc.convert(D("10"), "EUR", "money", "instant", T, date(2025, 11, 20))
    with pytest.raises(fc.FxUnavailable):
        fc.convert(D("10"), "EUR", "money", "instant", T, date(2025, 10, 20))  # nothing on or before
    with pytest.raises(fc.FxUnavailable):
        fc.convert(D("10"), "CHF", "money", "instant", T, date(2025, 10, 29))  # currency not stored


def test_duration_is_the_average_over_the_period_not_the_end_rate():
    c = fc.convert(D("100"), "EUR", "money", "duration", T, date(2025, 10, 31), date(2025, 10, 27))
    assert c.rate == D("1.2") and c.usd_value == D("120.0")  # mean of 1.0..1.4; the end rate would give 140
    assert c.badge == "converted:EUR→USD@1.2 (Federal Reserve H.10 avg of 5 daily rates 2025-10-27..2025-10-31)"


def test_duration_inverts_after_mean():
    # JPY per USD: mean(100,125,200,100,100)=125 -> 0.008 USD per JPY; mean of the inverses would be 0.0089
    c = fc.convert(D("1250000"), "JPY", "money", "duration", T, date(2025, 10, 31), date(2025, 10, 27))
    assert c.rate == D("0.008") and c.usd_value == D("10000.000")


def test_instant_inverts_ccy_per_usd():
    c = fc.convert(D("25000"), "JPY", "money", "instant", T, date(2025, 10, 28))
    assert c.rate == D("0.008") and c.usd_value == D("200.000")


def test_per_share_converts_like_money():
    c = fc.convert(D("2.00"), "EUR", "per_share", "duration", T, date(2025, 10, 31), date(2025, 10, 27))
    assert c.usd_value == D("2.40")


def test_shares_never_convert():
    with pytest.raises(ValueError):
        fc.convert(D("5"), "EUR", "shares", "instant", T, date(2025, 10, 29))


def test_usd_passes_through_without_badge():
    c = fc.convert(D("7"), "USD", "money", "instant", T, date(2025, 10, 29))
    assert c.usd_value == D("7") and c.badge == "" and c.rate == 1


def test_money_must_be_decimal():
    with pytest.raises(TypeError):
        fc.convert(1000.0, "EUR", "money", "instant", T, date(2025, 10, 29))  # type: ignore[arg-type]


def test_duration_needs_coverage_and_both_ends():
    with pytest.raises(fc.FxUnavailable):  # a year of rates needs ~130 observations
        fc.convert(D("1"), "EUR", "money", "duration", T, date(2025, 12, 31), date(2025, 1, 1))
    with pytest.raises(fc.FxUnavailable):
        fc.convert(D("1"), "EUR", "money", "duration", T, date(2025, 10, 31), date(2025, 10, 10))  # start not reached
    with pytest.raises(ValueError):
        fc.convert(D("1"), "EUR", "money", "duration", T, date(2025, 10, 31))
    with pytest.raises(ValueError):
        fc.convert(D("1"), "EUR", "money", "weird", T, date(2025, 10, 31))


def test_latest_fetch_wins_for_a_revised_day():
    t = fc.build_table(
        [R("2025-10-29", "EUR", "1.20", at=datetime(2025, 11, 1)), R("2025-10-29", "EUR", "1.25", at=datetime(2025, 11, 5))]
    )
    assert fc.instant_rate(t, "EUR", date(2025, 10, 29))[0] == D("1.25")


def test_badge_reproduces_the_value():
    c = fc.convert(D("123456"), "JPY", "money", "instant", T, date(2025, 10, 29))  # 1/200 = 0.005 exactly
    rate = D(c.badge.split("@")[1].split(" ")[0])
    assert c.usd_value == D("123456") * rate == D("617.280")
    odd = fc.build_table([R("2025-10-29", "JPY", "161.64", "ccy_per_usd")])
    c = fc.convert(D("1000000"), "JPY", "money", "instant", odd, date(2025, 10, 29))
    assert c.usd_value == D("1000000") * D(c.badge.split("@")[1].split(" ")[0])  # the rounded rate IS the applied rate
