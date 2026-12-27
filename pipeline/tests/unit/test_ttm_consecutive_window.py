"""ttm.consecutive_window@1 is THE rule for every TTM metric (doc 02, 2026-12-27): four consecutive quarters ending at the
current one, held when any of the four is held or missing. Synthetic values, no database."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from scrooner_pipeline.common import fx_convert, rule_flags as flags, usd_guard
from scrooner_pipeline.mapper import (
    expanded_metrics,
    price_metrics,
    rule_flags,
    ttm,
    ttm_guards,
)
from scrooner_pipeline.mapper.ttm_guards import QuarterRow
from scrooner_pipeline.metrics import registry, usd_layer

import test_ttm_guards as tg
from test_price_metrics import CONCEPT_IDS as PRICE_CONCEPTS
from test_price_metrics import METRIC_IDS as PRICE_IDS
from test_price_metrics import PriceConnection

D = Decimal
RULE = "ttm.consecutive_window@1"

# Six calendar quarters, newest first: (fiscal year, label, start, end)
QUARTERS = [
    (2026, "Q2", date(2026, 4, 1), date(2026, 6, 30)),
    (2026, "Q1", date(2026, 1, 1), date(2026, 3, 31)),
    (2025, "Q4", date(2025, 10, 1), date(2025, 12, 31)),
    (2025, "Q3", date(2025, 7, 1), date(2025, 9, 30)),
    (2025, "Q2", date(2025, 4, 1), date(2025, 6, 30)),
    (2025, "Q1", date(2025, 1, 1), date(2025, 3, 31)),
]


class _FixedDate(date):
    @classmethod
    def today(cls):
        return date(2026, 7, 31)


def _rows(value="5", drop=(), old="1000"):
    """The six quarters less the held ones; the two older than four back carry a value that shows if it is pulled in."""
    return [
        QuarterRow(D(value if i < 4 else old), s, e, fp, (i + 1,))
        for i, (_fy, fp, s, e) in enumerate(QUARTERS)
        if i not in drop
    ]


def _series(value="5", drop=(), old="1000"):
    """The same quarters as the real loader returns them."""
    keyed = [
        ((fy, fp), QuarterRow(D(value if i < 4 else old), s, e, fp, (i + 1,)))
        for i, (fy, fp, s, e) in enumerate(QUARTERS)
        if i not in drop
    ]
    out = price_metrics.QuarterFacts((k, (r.value, list(r.fact_ids))) for k, r in keyed)
    out.end_dates = {k: r.end for k, r in keyed}
    out.derived_keys = set()
    out.rows = keyed
    return out


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(usd_guard, "enforce", lambda conn, company_id: 0)
    monkeypatch.setattr(expanded_metrics, "date", _FixedDate)
    monkeypatch.delenv(flags.ENV_ENABLED, raising=False)
    monkeypatch.delenv(flags.ENV_DRYRUN, raising=False)
    rule_flags.DECISIONS.drain()
    yield
    rule_flags.DECISIONS.drain()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(flags.ENV_ENABLED, RULE)


# ---------------------------------------------------------------- the window


def test_four_consecutive_quarters_sum_and_older_ones_are_not_pulled_in():
    d = ttm_guards.contiguous_ttm_window(_rows(), date(2026, 6, 30))
    assert d.ok and d.total == D("20") and len(d.window) == 4


@pytest.mark.parametrize("held", [1, 2, 3])
def test_a_held_quarter_holds_and_the_fifth_quarter_is_not_used(held):
    rows = _rows(drop=(held,))
    assert ttm_guards.legacy_total(rows) == D("1015")  # the defect: an older quarter
    d = ttm_guards.contiguous_ttm_window(rows, date(2026, 6, 30))
    assert not d.ok and d.total is None and d.failure == ttm_guards.WINDOW_GAP


def test_a_held_newest_quarter_holds_instead_of_moving_the_window_back():
    rows = _rows(drop=(0,), old="5")
    assert ttm_guards.contiguous_ttm_window(rows).ok  # consecutive, but not trailing
    d = ttm_guards.contiguous_ttm_window(rows, date(2026, 6, 30))
    assert not d.ok and d.failure == ttm_guards.WINDOW_NEWEST_HELD


def test_53_week_year_and_16_week_quarter_are_consecutive():
    for rows in (tg.APPLE_53, tg.COST):
        assert ttm_guards.contiguous_ttm_window(rows, rows[0].end).ok
    # one newest end a few days off (52/53-week against a month end) is the same quarter
    assert ttm_guards.contiguous_ttm_window(
        tg.APPLE_53, tg.APPLE_53[0].end + timedelta(days=7)
    ).ok


def test_one_quarter_stored_under_two_start_dates_is_one_quarter():
    """52/53-week filer: the quarter to Dec 27 is stored from Sep 28 and from Oct 1."""
    rows = _rows()
    twin = QuarterRow(D("5"), rows[2].start - timedelta(days=3), rows[2].end, "Q4")
    d = ttm_guards.contiguous_ttm_window([*rows, twin], date(2026, 6, 30))
    assert d.ok and d.total == D("20")
    other = QuarterRow(D("6"), twin.start, twin.end, "Q4")
    d = ttm_guards.contiguous_ttm_window([*rows, other], date(2026, 6, 30))
    assert not d.ok and d.failure == ttm_guards.WINDOW_DUPLICATE


def test_a_fiscal_year_change_stub_is_not_a_quarter():
    stub = [
        QuarterRow(D("5"), date(2026, 5, 1), date(2026, 7, 31), "Q1"),
        QuarterRow(D("5"), date(2026, 2, 1), date(2026, 4, 30), "Q4"),
        QuarterRow(D("5"), date(2025, 11, 1), date(2026, 1, 31), "Q3"),
        QuarterRow(D("2"), date(2025, 10, 1), date(2025, 10, 31), "Q2"),
        QuarterRow(D("5"), date(2025, 7, 1), date(2025, 9, 30), "Q1"),
    ]
    d = ttm_guards.contiguous_ttm_window(stub, date(2026, 7, 31))
    assert not d.ok and d.failure == ttm_guards.WINDOW_DURATION


def test_current_quarter_ignores_future_and_non_quarter_rows():
    rows = _rows() + [
        QuarterRow(D("1"), date(2104, 10, 1), date(2104, 12, 31), "Q4"),
        QuarterRow(D("1"), date(2025, 7, 1), date(2026, 7, 31), "Q2"),
    ]
    assert ttm_guards.newest_quarter_end(rows, date(2026, 10, 22)) == date(2026, 6, 30)


# ------------------------------------------------- expanded_metrics.py


def _expanded(monkeypatch, *, metric=None, **facts):
    """All expanded metrics; every input is six clean quarters of 5 unless given."""
    metric = metric or {}
    conn = tg._conn(
        {
            tg.EBITDA_ID: metric.get("ebitda", _rows()),
            tg.FCF_ID: metric.get("fcf", _rows()),
        }
    )
    series = {
        203: facts.get("revenue", _series()),
        204: facts.get("share_buybacks", _series()),
        206: facts.get("dividends_paid", _series()),
    }
    real_patch = monkeypatch.setattr

    def patch(target, name, value):  # keep _company_run's stubs, swap its quarters
        if name == "_load_quarterly_facts":
            value = lambda _c, _co, concept: series[concept]  # noqa: E731
        real_patch(target, name, value)

    class _Patch:
        setattr = staticmethod(patch)

    _stats, rows = tg._company_run(_Patch, conn)
    return rows


NAMED = ("fcf_per_share", "share_repurchases_pct_fcf", "dividends_pct_fcf")
CONSUMERS = [
    (inp, m)
    for inp, metrics in expanded_metrics.WINDOW_CONSUMERS.items()
    for m in metrics
]


def _held_input(monkeypatch, name, drop):
    if name in ("ebitda", "fcf"):
        return _expanded(monkeypatch, metric={name: _rows(drop=drop)})
    return _expanded(monkeypatch, **{name: _series(drop=drop)})


def test_every_expanded_ttm_metric_has_a_value_on_four_consecutive_quarters(
    monkeypatch, on
):
    rows = _expanded(monkeypatch)
    for _inp, name in CONSUMERS:
        assert rows[name]["value"] is not None, name
    assert rows["fcf_per_share"]["value"] == D("0.2")  # 20 / 100 shares
    assert rows["share_repurchases_pct_fcf"]["value"] == D("1")
    assert rows["dividends_pct_fcf"]["value"] == D("1")


@pytest.mark.parametrize("drop", [(0,), (1,), (2,), (3,)])
@pytest.mark.parametrize("name", NAMED)
def test_the_three_named_metrics_hold_on_a_held_fcf_quarter(
    monkeypatch, on, name, drop
):
    row = _held_input(monkeypatch, "fcf", drop)[name]
    assert row["value"] is None
    assert row["is_null_reason"] == "guard:non_contiguous_ttm_window:fcf"


@pytest.mark.parametrize("name", NAMED)
def test_flag_off_still_steps_over_the_held_quarter(monkeypatch, name):
    assert _held_input(monkeypatch, "fcf", (1,))[name]["value"] is not None


@pytest.mark.parametrize(("inp", "name"), CONSUMERS)
def test_every_expanded_consumer_holds_on_its_held_input(monkeypatch, on, inp, name):
    row = _held_input(monkeypatch, inp, (0,))[name]
    assert row["value"] is None
    assert row["is_null_reason"] == f"guard:non_contiguous_ttm_window:{inp}"


def test_a_filed_quarter_held_in_every_input_is_still_the_current_quarter(
    monkeypatch, on
):
    """Only the latest filing (period 2026-06-30) knows the quarter: every input lacks it."""
    shifted = {
        n: _series(drop=(0,), old="5")
        for n in ("revenue", "share_buybacks", "dividends_paid")
    }
    old = _rows(drop=(0,), old="5")
    rows = _expanded(
        monkeypatch,
        metric={"ebitda": old, "fcf": old},
        **shifted,
    )
    assert {rows[n]["value"] for _i, n in CONSUMERS} == {None}


def test_total_shareholder_yield_never_prices_a_held_component_as_zero(monkeypatch, on):
    rows = _expanded(monkeypatch, share_buybacks=_series(drop=(1,)))
    assert rows["total_shareholder_yield"]["value"] is None
    # a company with no buyback quarters at all is not this rule's case (composite.unknown_not_zero@1)
    rows = _expanded(monkeypatch, share_buybacks={})
    assert rows["total_shareholder_yield"]["value"] == D("0.02")
    assert rows["buyback_yield"]["is_null_reason"] == "missing:share_buybacks_ttm"


# --------------------------------------------------- price_metrics.py


def _price(monkeypatch, filed=date(2026, 6, 30), **drops):
    monkeypatch.setattr(ttm_guards, "expected_period_end", lambda *_a: filed)
    base = {
        "diluted_eps": "2",
        "revenue": "25",
        "dividends_per_share": "0.25",
        "cfo": "10",
        "capex": "2",
        "net_income": "30",
    }
    by_concept = {
        PRICE_CONCEPTS[n]: _series(v, drops.get(n, ())) for n, v in base.items()
    }
    monkeypatch.setattr(
        price_metrics, "_load_latest_price", lambda *_a: (D("10"), date.today())
    )
    monkeypatch.setattr(
        price_metrics, "_load_latest_diluted_weighted_shares", lambda *_a: None
    )
    monkeypatch.setattr(
        price_metrics, "_load_shares_outstanding_fallback", lambda *_a: None
    )
    monkeypatch.setattr(
        price_metrics, "_load_quarterly_facts", lambda _c, _co, cid: by_concept[cid]
    )
    monkeypatch.setattr(
        price_metrics,
        "_latest_instant_fact",
        lambda *_a: (D("100"), [150], date.today() - timedelta(days=90)),
    )
    conn = PriceConnection()
    price_metrics.calculate_price_metrics_for_company(
        conn, 1, PRICE_IDS, PRICE_CONCEPTS
    )
    return {
        n: next(r for r in conn.rows if r["metric_definition_id"] == i)
        for n, i in PRICE_IDS.items()
    }


def test_price_metrics_are_the_same_on_and_off_for_clean_quarters(monkeypatch):
    off = _price(monkeypatch)
    monkeypatch.setenv(flags.ENV_ENABLED, RULE)
    assert _price(monkeypatch) == off
    assert off["price_to_sales"]["value"] == D("10")


@pytest.mark.parametrize("held", [0, 1, 2, 3])
@pytest.mark.parametrize(
    ("inp", "name"),
    [
        ("revenue", "price_to_sales"),
        ("dividends_per_share", "dividend_yield"),
        ("cfo", "fcf_yield"),
        ("capex", "fcf_yield"),
    ],
)
def test_price_metrics_hold_on_a_held_quarter(monkeypatch, on, inp, name, held):
    row = _price(monkeypatch, **{inp: (held,)})[name]
    assert row["value"] is None
    assert row["is_null_reason"] == f"guard:non_contiguous_ttm_window:{inp}"


def test_pe_uses_net_income_over_the_current_window_when_eps_is_held(monkeypatch, on):
    rows = _price(monkeypatch, diluted_eps=(0,))
    assert rows["trailing_pe"]["value"] == D("1000") / D("120")
    assert rows["price_to_sales"]["value"] == D("10")  # not moved back with EPS
    held = _price(monkeypatch, diluted_eps=(0,), net_income=(0,))["trailing_pe"]
    assert held["value"] is None
    assert held["is_null_reason"] == "guard:non_contiguous_ttm_window:net_income"


def test_price_metrics_hold_when_the_latest_filed_quarter_has_no_input(monkeypatch, on):
    """The newest 10-Q is filed but none of its lines are served: last year's sum is not trailing."""
    rows = _price(monkeypatch, filed=date(2026, 9, 30))
    for name in ("trailing_pe", "price_to_sales", "dividend_yield", "fcf_yield"):
        assert rows[name]["value"] is None, name


def test_a_label_that_lies_about_its_dates_is_not_consecutive(monkeypatch, on):
    """Labels run Q2, Q1, Q4, Q3 but the Q4 row carries another year's dates."""
    s = _series("25")
    s.rows = [
        (k, QuarterRow(r.value, r.start - timedelta(days=365), r.end - timedelta(days=365), r.label, r.fact_ids))
        if k == (2025, "Q4")
        else (k, r)
        for k, r in s.rows
    ]  # fmt: skip
    assert price_metrics._ttm_sum(s, 2026, "Q2")[0] == D("100")  # labels alone pass
    assert price_metrics._windowed_ttm(
        price_metrics._dated_rows(s), date(2026, 6, 30)
    ) == (None, [])


def test_usd_layer_keeps_the_dated_rows(monkeypatch):
    monkeypatch.setattr(
        usd_layer,
        "_conv",
        lambda v, _c, _u, _k, end, _t, _d=0: (
            None if end == date(2026, 3, 31) else v * 2
        ),
    )
    out = usd_layer.quarterly_to_usd(
        _series(), "EUR", fx_convert.build_table([]), "money"
    )
    assert [r.value for r in price_metrics._dated_rows(out)][:2] == [D("10"), D("10")]
    # the quarter with no rate is missing, so the window holds
    assert price_metrics._windowed_ttm(
        price_metrics._dated_rows(out), date(2026, 6, 30)
    ) == (None, [])


# -------------------------------------------- ttm.py (margins, ROIC, ROE, ROA)


def _periods(drop=(), durations=()):
    out = ttm.FactsByPeriod(
        ((fy, fp), (D("5"), [i + 1], s, e))
        for i, (fy, fp, s, e) in enumerate(QUARTERS)
        if i not in drop
    )
    out.durations = list(durations)
    return out


def test_ttm_module_sums_the_same_window(on):
    assert ttm._ttm_sum(_periods(), 2026, "Q2") == (D("20"), [4, 3, 2, 1])


@pytest.mark.parametrize("held", [0, 1, 2, 3])
def test_ttm_module_holds_on_a_held_quarter(on, held):
    assert ttm._ttm_sum(_periods(drop=(held,)), 2026, "Q2") == (None, [])


TAG, USD, EUR = 9, 1, 2
YTD_26, FY_25, YTD_25 = (
    (date(2026, 1, 1), date(2026, 6, 30)),
    (date(2025, 1, 1), date(2025, 12, 31)),
    (date(2025, 1, 1), date(2025, 6, 30)),
)
FY_24 = (date(2024, 1, 1), date(2024, 12, 31))
Q2_25, K_25, Q2_26 = (
    (51, date(2025, 8, 1)),
    (52, date(2026, 2, 1)),
    (53, date(2026, 8, 1)),
)


def _copy(fact_id, filing, span, value, derived=False, unit=USD, auth=True):
    return (fact_id, *filing, unit, *span, D(value), derived, auth)


# amounts are far above the $1 rounding slack of SAME_BASIS
# one basis: each later filing re-prints an earlier period unchanged
COPIES = [
    _copy(23, Q2_25, YTD_25, "10000"),
    _copy(30, Q2_25, FY_24, "18000"),
    _copy(22, K_25, FY_25, "20000"),
    _copy(31, K_25, FY_24, "18000"),
    _copy(21, Q2_26, YTD_26, "11000"),
    _copy(32, Q2_26, YTD_25, "10000"),
]
DURATIONS = [
    (*YTD_26, D("11000"), [21], TAG),
    (*FY_25, D("20000"), [22], TAG),
    (*YTD_25, D("10000"), [23], TAG),
]


def _route(copies=COPIES, held=(), durations=DURATIONS, drop=(2,)):
    facts = _periods(drop=drop, durations=durations)
    facts.copies = lambda src: list(copies) if src == TAG else []
    facts.held_cells = lambda: set(held)
    return facts


def _swap(*rows):
    """COPIES with the rows of the same fact id replaced."""
    ids = {r[0]: r for r in rows}
    return [ids.get(r[0], r) for r in COPIES]


HELD = (None, [])


def test_ytd_route_fills_a_missing_quarter_from_printed_inputs_of_one_vintage(on):
    assert ttm._ttm_sum(_route(), 2026, "Q2") == (D("21000"), [21, 22, 23])


def test_ytd_route_is_not_used_when_the_four_quarters_are_there(on):
    assert ttm._ttm_sum(_route(drop=()), 2026, "Q2") == (D("20"), [4, 3, 2, 1])


@pytest.mark.parametrize(
    "copies",
    [
        # the newest 10-Q restates the prior-year half: FY2025 is still on the old basis
        _swap(_copy(32, Q2_26, YTD_25, "9000")),
        # the 10-K restates an earlier year: a break between the 2025 10-Q and the 10-K
        _swap(_copy(31, K_25, FY_24, "17000")),
        # a 10-Q between the 10-K and the newest one restates the year
        [*COPIES, _copy(33, (54, date(2026, 5, 1)), FY_25, "19000")],
    ],
    ids=["prior_ytd_restated", "earlier_year_restated", "year_restated_between"],
)
def test_ytd_route_holds_on_mixed_vintage(on, copies):
    assert ttm._ttm_sum(_route(copies), 2026, "Q2") == HELD


def test_ytd_route_holds_when_nothing_ties_the_filings_together(on):
    """No witness: the newest filing re-prints no earlier period, so one basis is not shown."""
    assert ttm._ttm_sum(_route([c for c in COPIES if c[0] != 32]), 2026, "Q2") == HELD


def test_ytd_route_takes_inputs_that_are_all_on_the_restated_basis(on):
    """The newest filing restated the prior half, but all three inputs come from filings after the restatement."""
    recast = (55, date(2026, 8, 15))
    copies = [
        *_swap(_copy(32, Q2_26, YTD_25, "9000")),
        _copy(41, recast, YTD_26, "11000"),
        _copy(42, recast, FY_25, "19000"),
        _copy(43, recast, YTD_25, "9000"),
    ]
    durations = [
        (*YTD_26, D("11000"), [41], TAG),
        (*FY_25, D("19000"), [42], TAG),
        (*YTD_25, D("9000"), [43], TAG),
    ]
    facts = _route(copies, durations=durations)
    assert ttm._ttm_sum(facts, 2026, "Q2") == (D("21000"), [41, 42, 43])


def test_ytd_route_holds_on_a_held_year(on):
    assert ttm._ttm_sum(_route(held=[("FY", FY_25[1])]), 2026, "Q2") == HELD


def test_a_held_cell_that_is_not_an_input_does_not_hold(on):
    held = [("Q", FY_25[1]), ("FY", FY_24[1]), ("Q", YTD_26[1])]
    assert ttm._ttm_sum(_route(held=held), 2026, "Q2")[0] == D("21000")


@pytest.mark.parametrize("absent", [0, 1, 2])
def test_ytd_route_holds_when_an_input_has_no_served_value(on, absent):
    durations = [d for i, d in enumerate(DURATIONS) if i != absent]
    assert ttm._ttm_sum(_route(durations=durations), 2026, "Q2") == HELD


@pytest.mark.parametrize("row", [COPIES[0], COPIES[2], COPIES[4]], ids=lambda r: r[0])
def test_ytd_route_holds_on_a_derived_input(on, row):
    copies = [*(c for c in COPIES if c[0] != row[0]), (*row[:7], True, True)]
    # an equal printed copy in the same filing keeps the basis itself intact
    copies.append((90, *row[1:]))
    assert ttm._ttm_sum(_route(copies), 2026, "Q2") == HELD


@pytest.mark.parametrize("row", [COPIES[0], COPIES[2], COPIES[4]], ids=lambda r: r[0])
def test_ytd_route_holds_on_a_non_authoritative_input(on, row):
    copies = [*(c for c in COPIES if c[0] != row[0]), (*row[:8], False)]
    # an equal authoritative copy exists, but it is not the fact the input rests on: no fallback
    copies.append((90, *row[1:]))
    assert ttm._ttm_sum(_route(copies), 2026, "Q2") == HELD


def test_a_non_authoritative_copy_still_shows_a_restatement(on):
    may_10q = (54, date(2026, 5, 1))
    copies = [*COPIES, _copy(33, may_10q, FY_25, "19000", auth=False)]
    assert ttm._ttm_sum(_route(copies), 2026, "Q2") == HELD


def test_ytd_route_holds_when_an_input_is_not_one_printed_fact(on):
    two = [DURATIONS[0], (*FY_25, D("20000"), [22, 31], TAG), DURATIONS[2]]
    other = [DURATIONS[0], (*FY_25, D("20500"), [22], TAG), DURATIONS[2]]
    for durations in (two, other):
        assert ttm._ttm_sum(_route(durations=durations), 2026, "Q2") == HELD


def test_ytd_route_holds_on_two_currencies(on):
    copies = _swap(_copy(22, K_25, FY_25, "20000", unit=EUR))
    assert ttm._ttm_sum(_route(copies), 2026, "Q2") == HELD


def test_ytd_route_needs_its_evidence_and_never_serves_per_share_values(on):
    bare = _periods(drop=(2,), durations=DURATIONS)
    assert ttm._ttm_sum(bare, 2026, "Q2") == HELD
    per_share = _route()
    per_share.per_share = True
    assert ttm._ttm_sum(per_share, 2026, "Q2") == HELD


def _q4(held=()):
    """Anchor Q4 2025 with Q3 missing: the route is the filed fiscal year itself."""
    q4 = (date(2025, 10, 1), date(2025, 12, 31))
    facts = ttm.FactsByPeriod({(2025, "Q4"): (D("5"), [1], *q4)})
    facts.durations = [(*FY_25, D("20000"), [22], TAG)]
    facts.copies = lambda _src: COPIES
    facts.held_cells = lambda: set(held)
    return facts


def test_ytd_route_at_the_fourth_quarter_is_the_printed_year_unless_held(on):
    assert ttm._ttm_sum(_q4(), 2025, "Q4") == (D("20000"), [22])
    assert ttm._ttm_sum(_q4([("FY", FY_25[1])]), 2025, "Q4") == HELD


def test_ytd_route_reads_a_first_quarter_as_a_quarter_cell(on):
    row = _copy(1, Q2_26, (date(2026, 1, 1), date(2026, 3, 31)), "5")
    assert ttm._any_held([row], {("Q", date(2026, 3, 31))})
    assert not ttm._any_held([row], {("FY", date(2026, 3, 31))})


def test_two_values_for_one_quarter_are_not_filled(on):
    facts = _route(drop=())
    facts.alts = {k: [v] for k, v in facts.items()}
    key = next(iter(facts.alts))
    facts.alts[key].append((D("6"), [99], *facts.alts[key][0][2:]))
    assert ttm._ttm_sum(facts, 2026, "Q2") == HELD


def test_with_the_rule_off_the_route_needs_no_evidence(monkeypatch):
    monkeypatch.delenv(flags.ENV_ENABLED, raising=False)
    facts = _periods(drop=(2,), durations=DURATIONS)
    assert ttm._ttm_sum(facts, 2026, "Q2") == (D("21000"), [21, 22, 23])


def test_margin_and_return_rows_state_the_rule(monkeypatch, on):
    held, clean = _periods(drop=(1,)), _periods()
    instants = ttm.FactsByPeriod(
        ((fy, fp), (D("50"), [90 + i], e, e))
        for i, (fy, fp, _s, e) in enumerate(QUARTERS)
    )
    concepts = {
        n: i
        for i, n in enumerate(
            {n for p in ttm.MARGIN_CONCEPTS.values() for n in p}
            | set(ttm.ROIC_CONCEPTS)
            | set(ttm.ROE_CONCEPTS)
            | set(ttm.INSTANT_CONCEPTS)
            | {"total_assets"}
        )
    }
    by_id = {
        i: held
        if n.startswith(("net_income", "operating_income"))
        else instants
        if n in ttm.INSTANT_CONCEPTS or n == "total_assets"
        else clean
        for n, i in concepts.items()
    }
    monkeypatch.setattr(ttm, "_load_company_facts", lambda _c, _co, cid: by_id[cid])
    written = []
    monkeypatch.setattr(
        ttm,
        "_replace_metric_rows",
        lambda _c, _co, _ids, rows, **_k: written.extend(rows) or {},
    )
    monkeypatch.setattr(ttm, "_stats", lambda _w: {})
    ids = {m: m for m in (*ttm.MARGIN_CONCEPTS, "roic", "roe", "roa")}
    ttm._compute_ttm_margins_for_company(None, 1, ids, concepts)
    ttm._compute_ttm_returns_for_company(None, 1, ids, concepts)
    now = {
        r["metric_definition_id"]: (r["value"], r["is_null_reason"])
        for r in written
        if r["period_end"] == date(2026, 6, 30)
    }
    why = "guard:non_contiguous_ttm_window:"
    assert now == {
        "gross_margin": (D("1"), None),
        "operating_margin": (None, why + "operating_income_resolved"),
        "net_margin": (None, why + "net_income_resolved"),
        "roic": (None, why + "operating_income"),
        "roe": (None, why + "net_income"),
        "roa": (None, why + "net_income"),
    }


# --------------------------------------------------------- no TTM metric bypasses it


def test_every_registry_ttm_metric_is_computed_by_a_module_that_applies_the_rule():
    """A new TTM metric in another calculator fails here until that calculator goes through the shared window."""
    by_ttm_module = {*ttm.MARGIN_CONCEPTS, "roic", "roe", "roa"}
    metrics = registry.load_registry()
    ttm_metrics = {
        n for n, m in metrics.items() if m.ttm_rows or "ttm(" in (m.expression or "")
    }
    assert set(NAMED) <= ttm_metrics
    bypass = {
        n
        for n in ttm_metrics - by_ttm_module
        if metrics[n].calculator
        not in ("mapper/expanded_metrics.py", "mapper/price_metrics.py")
    }
    assert bypass == set()
    # every one of expanded_metrics.py's own is a registered consumer of a guarded input
    expanded = {
        n for n in ttm_metrics if metrics[n].calculator == "mapper/expanded_metrics.py"
    }
    assert expanded <= {m for _i, m in CONSUMERS}


def test_current_quarter_is_the_newer_of_the_filing_and_the_inputs(monkeypatch):
    for filed, want in (
        (date(2026, 9, 30), date(2026, 9, 30)),
        (date(2026, 3, 31), date(2026, 6, 30)),
        (None, date(2026, 6, 30)),
    ):
        monkeypatch.setattr(
            ttm_guards, "expected_period_end", lambda *_a, end=filed: end
        )
        got = ttm_guards.current_quarter_end(None, 1, _rows(), date(2026, 10, 22))
        assert got == want
