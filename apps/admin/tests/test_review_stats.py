"""review.stats: error rate, Wilson and Clopper-Pearson upper bounds, kappa. Decimal only, never float.

Reference values were computed independently of review/stats.py (plain-float bisection on the binomial CDF and the
textbook Wilson formula) and agree with published tables: Wilson 1/10 -> 0.4042, 0/100 -> 0.0370; one-sided 95%
Clopper-Pearson 1/10 -> 0.3942, 1/100 -> 0.0466, 0/199 -> 1 - 0.05**(1/199) = 0.014941.
"""
from decimal import Decimal
from fractions import Fraction
from math import comb

import pytest

from review import stats

TOL = Decimal("0.000001")


def _no_floats(value):
    if isinstance(value, float):
        return False
    if isinstance(value, dict):
        return all(_no_floats(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_no_floats(v) for v in value)
    return True


# ---- error_rate -------------------------------------------------------------------------------------------------
def test_error_rate_edges_and_type():
    assert stats.error_rate(0, 0) is None
    assert stats.error_rate(0, 7) == Decimal(0)
    assert stats.error_rate(7, 7) == Decimal(1)
    rate = stats.error_rate(1, 3)
    assert isinstance(rate, Decimal)
    assert abs(rate - Decimal(1) / Decimal(3)) < Decimal("1e-20")


@pytest.mark.parametrize("errors,n", [(-1, 5), (6, 5), (0, -1)])
def test_invalid_counts_raise(errors, n):
    for fn in (stats.error_rate, stats.wilson_upper, stats.clopper_pearson_upper):
        with pytest.raises(ValueError):
            fn(errors, n)


@pytest.mark.parametrize("errors,n", [(1.0, 10), (1, 10.0), (Decimal(1), 10)])
def test_non_integer_counts_raise(errors, n):
    for fn in (stats.error_rate, stats.wilson_upper, stats.clopper_pearson_upper):
        with pytest.raises(TypeError):
            fn(errors, n)


# ---- Wilson ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("errors,n,expected", [
    (0, 10, "0.277533"),
    (1, 10, "0.404150"),
    (5, 10, "0.763407"),
    (0, 100, "0.036993"),
    (2, 50, "0.134601"),
    (3, 199, "0.043378"),
    (0, 1, "0.793451"),
])
def test_wilson_upper_matches_hand_computed(errors, n, expected):
    upper = stats.wilson_upper(errors, n)
    assert isinstance(upper, Decimal)
    assert abs(upper - Decimal(expected)) < TOL


def test_wilson_edges():
    assert stats.wilson_upper(0, 0) is None
    assert stats.wilson_upper(10, 10) == Decimal(1)
    assert stats.wilson_upper(0, 50) > 0


# ---- Clopper-Pearson (one-sided 95%) ------------------------------------------------------------------------------
@pytest.mark.parametrize("errors,n,expected", [
    (0, 199, "0.014941"),
    (1, 10, "0.394163"),
    (2, 20, "0.282619"),
    (1, 100, "0.046560"),
    (5, 199, "0.052100"),
    (9, 10, "0.994884"),
])
def test_clopper_pearson_upper_matches_hand_computed(errors, n, expected):
    upper = stats.clopper_pearson_upper(errors, n)
    assert isinstance(upper, Decimal)
    assert abs(upper - Decimal(expected)) < TOL


def _exact_cdf(x, n, p):
    return sum(comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(x + 1))


@pytest.mark.parametrize("errors,n", [(1, 10), (3, 40), (7, 199), (0, 30)])
def test_clopper_pearson_upper_is_the_exact_binomial_root(errors, n):
    """Independent exact-rational check: P(X <= errors | p = upper) == alpha, and the bound sits at the crossing."""
    upper = Fraction(str(stats.clopper_pearson_upper(errors, n)))
    assert abs(_exact_cdf(errors, n, upper) - Fraction(1, 20)) < Fraction(1, 10 ** 12)
    eps = Fraction(1, 10 ** 6)
    assert _exact_cdf(errors, n, upper - eps) > Fraction(1, 20) > _exact_cdf(errors, n, upper + eps)


def test_clopper_pearson_zero_errors_closed_form():
    upper = stats.clopper_pearson_upper(0, 199)
    assert abs(upper - (1 - Decimal("0.05") ** (Decimal(1) / Decimal(199)))) < Decimal("1e-25")


def test_clopper_pearson_edges():
    assert stats.clopper_pearson_upper(0, 0) is None
    assert stats.clopper_pearson_upper(10, 10) == Decimal(1)
    assert stats.clopper_pearson_upper(0, 1) == Decimal("0.95")


def test_upper_bounds_are_above_the_point_rate_and_monotone_in_errors():
    n = 60
    previous_cp = previous_w = Decimal(-1)
    for errors in range(n + 1):
        rate = stats.error_rate(errors, n)
        cp = stats.clopper_pearson_upper(errors, n)
        w = stats.wilson_upper(errors, n)
        assert rate <= cp <= 1 and rate <= w <= 1
        assert cp >= previous_cp and w >= previous_w
        previous_cp, previous_w = cp, w


def test_upper_bound_shrinks_with_more_clean_reviews():
    bounds = [stats.clopper_pearson_upper(0, n) for n in (10, 50, 199, 1000)]
    assert bounds == sorted(bounds, reverse=True)


# ---- pct / rate_summary ------------------------------------------------------------------------------------------
def test_pct_rounds_half_up_to_two_places():
    assert stats.pct(Decimal("0.012345")) == Decimal("1.23")
    assert stats.pct(Decimal("0.00125")) == Decimal("0.13")
    assert stats.pct(Decimal(1)) == Decimal("100.00")
    assert stats.pct(None) is None
    assert str(stats.pct(Decimal(0))) == "0.00"


def test_rate_summary_is_decimal_only():
    summary = stats.rate_summary(0, 199)
    assert summary == {"errors": 0, "n": 199, "rate_pct": Decimal("0.00"), "wilson_upper_pct": summary["wilson_upper_pct"],
                       "cp_upper_pct": Decimal("1.49")}
    assert summary["wilson_upper_pct"] == Decimal("1.89")
    assert _no_floats(summary)
    for key in ("rate_pct", "wilson_upper_pct", "cp_upper_pct"):
        assert isinstance(summary[key], Decimal)


def test_rate_summary_empty_and_all_wrong():
    assert stats.rate_summary(0, 0) == {"errors": 0, "n": 0, "rate_pct": None, "wilson_upper_pct": None, "cp_upper_pct": None}
    full = stats.rate_summary(4, 4)
    assert full["rate_pct"] == full["wilson_upper_pct"] == full["cp_upper_pct"] == Decimal("100.00")


# ---- Cohen's kappa ----------------------------------------------------------------------------------------------
def test_cohen_kappa_textbook_example():
    # 50 items: yes/yes 20, yes/no 5, no/yes 10, no/no 15 -> observed 0.70, expected 0.50, kappa 0.40.
    pairs = [("y", "y")] * 20 + [("y", "n")] * 5 + [("n", "y")] * 10 + [("n", "n")] * 15
    n, observed, kappa = stats.cohen_kappa(pairs)
    assert n == 50
    assert observed == Decimal("0.7")
    assert kappa == Decimal("0.4")
    assert isinstance(kappa, Decimal)


def test_cohen_kappa_edges():
    assert stats.cohen_kappa([]) == (0, None, None)
    # Both reviewers always say the same single label: chance agreement is 1, kappa undefined.
    assert stats.cohen_kappa([("correct", "correct")] * 5) == (5, Decimal(1), None)
    n, observed, kappa = stats.cohen_kappa([("a", "b"), ("b", "a")])
    assert (n, observed, kappa) == (2, Decimal(0), Decimal(-1))
