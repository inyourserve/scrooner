"""Error-rate math in Decimal (never float).

* ``wilson_upper``: upper end of the two-sided 95% Wilson score interval.
* ``clopper_pearson_upper``: exact one-sided 95% upper bound (the largest error rate still consistent with seeing
  ``errors`` or fewer in ``n``), found by bisection on the binomial CDF. With 0 errors it equals 1 - 0.05**(1/n),
  e.g. 0.01494 for n = 199, the same draw size the pipeline's certification gate uses.
* ``cohen_kappa``: agreement between two reviewers beyond chance.
"""
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal, localcontext

Z_95_TWO_SIDED = Decimal("1.959963984540054")
ONE = Decimal(1)
ZERO = Decimal(0)


def _check(errors, n):
    if not isinstance(errors, int) or not isinstance(n, int):
        raise TypeError("errors and n must be integers")
    if n < 0 or errors < 0 or errors > n:
        raise ValueError("need 0 <= errors <= n")


def error_rate(errors, n):
    _check(errors, n)
    return None if n == 0 else Decimal(errors) / Decimal(n)


def wilson_upper(errors, n, z=Z_95_TWO_SIDED):
    _check(errors, n)
    if n == 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        n_d = Decimal(n)
        p = Decimal(errors) / n_d
        z2 = z * z
        centre = p + z2 / (2 * n_d)
        spread = z * (p * (ONE - p) / n_d + z2 / (4 * n_d * n_d)).sqrt()
        upper = (centre + spread) / (ONE + z2 / n_d)
        return min(upper, ONE)


def _binom_cdf(x, n, p):
    """P(X <= x) for X ~ Binomial(n, p), Decimal."""
    if p <= ZERO:
        return ONE
    if p >= ONE:
        return ONE if x >= n else ZERO
    q = ONE - p
    term = q ** n
    total = term
    ratio = p / q
    for k in range(x):
        term = term * Decimal(n - k) / Decimal(k + 1) * ratio
        total += term
    return total


def clopper_pearson_upper(errors, n, alpha=Decimal("0.05")):
    _check(errors, n)
    if n == 0:
        return None
    if errors == n:
        return ONE
    with localcontext() as ctx:
        ctx.prec = 50
        if errors == 0:
            return ONE - alpha ** (ONE / Decimal(n))
        lo, hi = Decimal(errors) / Decimal(n), ONE
        for _ in range(120):
            mid = (lo + hi) / 2
            if _binom_cdf(errors, n, mid) > alpha:
                lo = mid
            else:
                hi = mid
        return hi


def pct(value, places=2):
    if value is None:
        return None
    return (value * 100).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def rate_summary(errors, n):
    return {
        "errors": errors,
        "n": n,
        "rate_pct": pct(error_rate(errors, n)),
        "wilson_upper_pct": pct(wilson_upper(errors, n)),
        "cp_upper_pct": pct(clopper_pearson_upper(errors, n)),
    }


def cohen_kappa(pairs):
    """pairs: iterable of (label_a, label_b). Returns (n, observed_agreement, kappa) with Decimals or None."""
    pairs = list(pairs)
    n = len(pairs)
    if n == 0:
        return 0, None, None
    with localcontext() as ctx:
        ctx.prec = 40
        n_d = Decimal(n)
        observed = Decimal(sum(1 for a, b in pairs if a == b)) / n_d
        left = Counter(a for a, _ in pairs)
        right = Counter(b for _, b in pairs)
        expected = sum((Decimal(left[k]) / n_d) * (Decimal(right[k]) / n_d) for k in set(left) | set(right))
        kappa = None if expected == ONE else (observed - expected) / (ONE - expected)
        return n, observed, kappa
