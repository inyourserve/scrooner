"""One perimeter for cash-flow metrics (doc 02, rulings of 2026-12-26, items 6 and 7).

MRK figures in $ millions as printed (0000310158-22-000003 R9, 0000310158-21-000032 R6): it prints cash flows for
continuing and discontinued operations apart, and capex only for continuing operations. The other two companies are
synthetic controls: discontinued capex printed, and no discontinued operations at all.
"""

from datetime import date
from decimal import Decimal as D

import pytest

from scrooner_pipeline.mapper import (
    calculate,
    expanded_metrics,
    price_metrics,
    quality_flags,
    ttm,
)
from scrooner_pipeline.mapper import perimeter as cp
from scrooner_pipeline.metrics.generate import formula_shapes

pytestmark = pytest.mark.unit

FY = (date(2021, 1, 1), date(2021, 12, 31))
Q4 = (date(2021, 10, 1), date(2021, 12, 31))
NINE = (date(2021, 1, 1), date(2021, 9, 30))
OCF = "NetCashProvidedByUsedInOperatingActivities"
ICF = "NetCashProvidedByUsedInInvestingActivities"
FCF_ = "NetCashProvidedByUsedInFinancingActivities"
NET = cp.NET_CHANGE[0]
FX = "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"


def facts(rows, **kwargs):
    """rows: (tag, span, value, filing_id). Every row can also be named as a served figure's source (ids 1..n)."""
    rows = list(rows)
    prints = [
        cp.Fact(tag, span[0], span[1], D(value), i, filing)
        for i, (tag, span, value, filing) in enumerate(rows, 1)
    ]
    return cp.Facts(
        prints,
        sources={
            i: cp.Source(span[0], span[1], filing, False, tag)
            for i, (tag, span, _v, filing) in enumerate(rows, 1)
        },
        reprints=prints,
        faces=kwargs.get("faces"),
    )


def src(f, value):
    """Source id of the fact with this value."""
    return [x.fact_id for xs in f._by_tag.values() for x in xs if x.value == D(value)][
        :1
    ]


def mrk(with_fx=True, with_printed=True):
    rows = []
    for span, filing, cont, disc in (
        (FY, 1, (13122, -16421, 3097), (987, -134, -504)),
        (NINE, 2, (8027, -4372, -2110), (1051, -134, -504)),
    ):
        for tag, c, d, section in zip(
            (OCF, ICF, FCF_), cont, disc, ("Operating", "Investing", "Financing")
        ):
            rows.append((tag + "ContinuingOperations", span, c, filing))
            rows.append(
                (
                    f"CashProvidedByUsedIn{section}ActivitiesDiscontinuedOperations",
                    span,
                    d,
                    filing,
                )
            )
    rows += [
        ("IncomeLossFromContinuingOperations", FY, 12345, 1),
        ("Revenues", FY, 48704, 1),
        ("Revenues", NINE, 35183, 2),
        ("Revenues", FY, 55000, 9),  # the pre-spin total print of the same year
    ]
    if with_printed:
        rows += [(NET, FY, 14, 1), (NET, NINE, 1893, 2)]
    if with_fx:
        rows += [(FX, FY, -133, 1), (FX, NINE, -65, 2)]
    return facts(rows)


def plain():
    """No discontinued operations."""
    return facts([(OCF, FY, 100, 1), (NET, FY, 7, 1), ("Revenues", FY, 400, 1)])


# ---- fcf ----


def test_mrk_fcf_is_continuing_cfo_minus_continuing_capex_whichever_cfo_is_served():
    for served in (13122, 14109):  # before and after the X228 recast
        choice = cp.fcf(mrk(), *FY, D(served), D(4448))
        assert (choice.values, choice.badge, choice.reason) == (
            (D(13122), D(4448)),
            cp.CONTINUING_BADGE,
            None,
        )


def test_mrk_q4_continuing_cfo_is_year_less_nine_months():
    choice = cp.fcf(mrk(), *Q4, D(5031), D(1208))
    assert choice.values == (D(5095), D(1208))
    assert choice.badge == cp.CONTINUING_BADGE


def test_served_cfo_on_neither_perimeter_is_blank():
    choice = cp.fcf(mrk(), *FY, D(12000), D(4448))
    assert choice.reason == cp.CFO_NEITHER


def test_quarter_with_no_continuing_split_for_the_prior_year_to_date_is_blank():
    rows = [
        (OCF + "ContinuingOperations", FY, 8884, 1),
        ("CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", FY, 4556, 1),
    ]
    choice = cp.fcf(facts(rows), *Q4, D(4794), D(1033))
    assert choice.reason == cp.NO_CFO_SPLIT


def both_totals():
    """Synthetic: discontinued capex printed apart (30), capex line continuing (200), cfo 900 + 100."""
    return facts(
        [
            (OCF + "ContinuingOperations", FY, 900, 1),
            (
                "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations",
                FY,
                100,
                1,
            ),
            (
                "CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations",
                FY,
                -30,
                1,
            ),
            ("CapitalExpenditureDiscontinuedOperations", FY, 30, 1),
            ("Revenues", FY, 4000, 1),
        ]
    )


def test_with_totals_for_both_fcf_uses_totals():
    for served in (900, 1000):
        choice = cp.fcf(both_totals(), *FY, D(served), D(200))
        assert (choice.values, choice.badge) == ((D(1000), D(230)), cp.TOTAL_BADGE)
    # the served capex already holds the discontinued line: not added twice
    inside = cp.fcf(both_totals(), *FY, D(1000), D(230), capex_fact_ids=[4])
    assert inside.values == (D(1000), D(230))
    # revenue is continuing only, so the margin has no total denominator
    f = both_totals()
    assert cp.fcf_margin_revenue(f, inside, src(f, 4000)) == cp.REVENUE_OTHER


def test_undivided_investing_section_means_capex_is_already_total():
    rows = [
        (OCF + "ContinuingOperations", FY, 900, 1),
        ("CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", FY, 100, 1),
    ]
    choice = cp.fcf(facts(rows), *FY, D(1000), D(200))
    assert (choice.values, choice.badge) == ((D(1000), D(200)), cp.TOTAL_BADGE)


def test_no_discontinued_operations_changes_nothing():
    assert cp.fcf(plain(), *FY, D(100), D(30)) == cp.Choice((D(100), D(30)))
    assert cp.ocf_to_net_income(plain(), *FY, D(100), D(50)) == cp.Choice(
        (D(100), D(50))
    )


def test_fcf_margin_needs_revenue_on_the_same_perimeter():
    f = mrk()
    choice = cp.fcf(f, *FY, D(14109), D(4448))
    assert cp.fcf_margin_revenue(f, choice, src(f, 48704)) is None
    assert cp.fcf_margin_revenue(f, choice, src(f, 55000)) == cp.REVENUE_OTHER


def test_continuing_fcf_refuses_a_total_print_of_capex():
    f = mrk()
    choice = cp.fcf(f, *FY, D(14109), D(4448), capex_fact_ids=src(f, 55000))
    assert choice.reason == cp.CAPEX_NOT_CONTINUING


# ---- net income over revenue, and windows ----


def quarters(n=4):
    return [(date(2019, m, 1), date(2019, m + 2, 28)) for m in (1, 4, 7, 10)][:n]


def window(restated, recast=True):
    """Four quarters of a year with discontinued operations (the FY print says so). The first `restated` quarters were
    reprinted on the continuing basis (their filing prints a discontinued line); the rest only on the total basis."""
    year = (date(2019, 1, 1), date(2019, 12, 31))
    rows = [("IncomeLossFromDiscontinuedOperationsNetOfTax", year, 40, 1)]
    if recast:  # the year as first printed, and on the continuing basis
        rows += [("Revenues", year, 4000, 1), ("Revenues", year, 4600, 200)]
    for i, q in enumerate(quarters()):
        filing = 100 + i
        rows.append(("Revenues", q, 1000 + i, filing))
        if i < restated:
            rows += [
                ("IncomeLossFromDiscontinuedOperationsNetOfTax", q, 10, filing),
                ("IncomeLossFromContinuingOperations", q, 80, filing),
            ]
    f = facts(rows)
    return f, [src(f, 1000 + i)[0] for i in range(4)]


def test_restated_revenue_pairs_continuing_income():
    f, revenue_ids = window(4)
    spans = [(a, b, D(90)) for a, b in quarters()]
    choice = cp.net_income_over_revenue(f, spans, revenue_ids)
    assert (choice.values, choice.badge) == (
        (D(320),),
        cp.CONTINUING_PAIR_BADGE,
    )  # not the total 360
    assert f.window_reason(revenue_ids) is None


def test_original_revenue_pairs_total_income():
    f, revenue_ids = window(0)
    choice = cp.net_income_over_revenue(
        f, [(a, b, D(90)) for a, b in quarters()], revenue_ids
    )
    assert (choice.values, choice.badge, choice.reason) == (
        (D(360),),
        cp.ORIGINAL_BADGE,
        None,
    )


def test_a_window_on_two_bases_is_hidden():
    f, revenue_ids = window(2)
    assert f.window_reason(revenue_ids) == cp.MIXED_WINDOW
    spans = [(a, b, D(90)) for a, b in quarters()]
    assert cp.net_income_over_revenue(f, spans, revenue_ids).reason == cp.MIXED_WINDOW


def test_a_derived_quarter_needs_both_sides_restated():
    year, nine = (
        (date(2019, 1, 1), date(2019, 12, 31)),
        (date(2019, 1, 1), date(2019, 9, 30)),
    )
    disc = "IncomeLossFromDiscontinuedOperationsNetOfTax"
    fourth = {7: cp.Source(date(2019, 10, 1), date(2019, 12, 31), 1, True, "Revenues")}
    reprints = [
        cp.Fact("Revenues", *year, D(4000), 11, 1),
        cp.Fact("Revenues", *year, D(4600), 12, 200),
    ]
    mixed = cp.Facts(
        [cp.Fact(disc, *year, D(40), 1, 1)], sources=fourth, reprints=reprints
    )
    assert mixed.window_reason([7]) == cp.MIXED_WINDOW
    both = cp.Facts(
        [cp.Fact(disc, *year, D(40), 1, 1), cp.Fact(disc, *nine, D(30), 2, 2)],
        sources=fourth,
        reprints=reprints,
    )
    assert both.window_reason([7]) is None


def test_an_unreprinted_quarter_of_a_discontinued_year_is_on_the_total_basis():
    f, revenue_ids = window(
        1
    )  # only the first quarter was reprinted; no print ends with the other three
    assert f.basis(revenue_ids) == {"continuing", "original"}
    assert f.basis([revenue_ids[1]]) == {"original"}  # the second quarter alone


def test_continuing_income_must_be_on_the_total_attribution():
    disc = "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity"
    incl = "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest"
    base = [("NetIncomeLoss", FY, 340, 1), (disc, FY, 40, 1)]
    assert facts(base + [(incl, FY, 300, 1)]).continuing_income(*FY).value == D(300)
    assert (
        facts(base + [(incl, FY, 380, 1)]).continuing_income(*FY) is None
    )  # holds the noncontrolling share


def test_balance_sheet_ratios_take_total_income():
    rows = [
        ("IncomeLossFromDiscontinuedOperationsNetOfTax", FY, 40, 1),
        ("IncomeLossFromContinuingOperations", FY, 300, 1),
        ("NetIncomeLoss", FY, 340, 1),
    ]
    assert cp.total_net_income(facts(rows), *FY, D(300)).values == (D(340),)
    assert cp.total_net_income(facts(rows), *FY, D(340)) == cp.Choice((D(340),))


# ---- ocf_to_net_income ----


def test_mrk_ocf_to_net_income_pairs_total_with_total():
    choice = cp.ocf_to_net_income(mrk(), *FY, D(13122), D(13049))
    assert choice.values == (D(14109), D(13049))
    assert round(choice.values[0] / choice.values[1], 4) == D("1.0812")
    q4 = cp.ocf_to_net_income(mrk(), *Q4, D(5095), D(3758))
    assert round(q4.values[0] / q4.values[1], 4) == D("1.3387")


def test_ocf_to_net_income_is_blank_when_no_total_can_be_formed():
    # the year prints both parts, nine months do not: the quarter has no total
    rows = [
        (OCF + "ContinuingOperations", FY, 900, 1),
        ("CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", FY, 100, 1),
    ]
    choice = cp.ocf_to_net_income(facts(rows), *Q4, D(300), D(350))
    assert choice.reason == cp.NO_CFO_SPLIT


# ---- net change in cash ----


def test_mrk_q4_net_change_is_the_printed_line_with_fx():
    choice = cp.net_change_in_cash(mrk(), *Q4, D(5031), D(-12049), D(5207))
    assert choice.values == (D(-1879),)  # cfo+cfi+cff alone is -1,811
    assert choice.badge == cp.CHANGE_YTD_BADGE
    fy = cp.net_change_in_cash(mrk(), *FY, D(13122), D(-16421), D(3097))
    assert (fy.values, fy.badge) == ((D(14),), None)


def test_without_a_printed_line_the_sum_takes_total_flows_and_fx():
    choice = cp.net_change_in_cash(
        mrk(with_printed=False), *FY, D(13122), D(-16421), D(3097)
    )
    assert choice.values == (D(14),)
    assert choice.badge == cp.CHANGE_SUM_BADGE


def test_without_the_statement_structure_a_missing_fx_print_is_not_assumed_zero():
    f = facts([(FX, NINE, -65, 2)])
    assert cp.net_change_in_cash(f, *FY, D(1), D(2), D(3)).reason == cp.NO_STRUCTURE
    none = cp.net_change_in_cash(plain_without_line(), *FY, D(1), D(2), D(3))
    assert (none.values, none.badge) == ((D(6),), cp.CHANGE_NO_FX_BADGE)


def plain_without_line():
    return facts([(OCF, FY, 100, 1)])


# ---- a quarter that was only never reprinted is not another basis ----


def test_quarters_the_filer_never_printed_differently_are_one_basis():
    f, revenue_ids = window(2, recast=False)
    assert f.basis(revenue_ids) == {"continuing"}
    assert f.window_reason(revenue_ids) is None


def test_a_quarter_reprinted_unchanged_is_not_recast_by_its_year():
    year = (date(2019, 1, 1), date(2019, 12, 31))
    first = quarters()[0]
    f = facts(
        [
            ("IncomeLossFromDiscontinuedOperationsNetOfTax", year, 40, 1),
            ("IncomeLossFromDiscontinuedOperationsNetOfTax", first, 10, 2),
            ("Revenues", year, 4000, 1),
            ("Revenues", year, 4600, 200),
            ("Revenues", first, 1000, 2),
            ("Revenues", first, 1000, 300),
        ]
    )
    assert not f.recast(["Revenues"], *first)
    assert f.recast(["Revenues"], *quarters()[1])


def test_a_wholly_original_window_is_served_with_a_badge():
    f, revenue_ids = window(0)
    assert (f.window_reason(revenue_ids), f.window_badge(revenue_ids)) == (
        None,
        cp.ORIGINAL_BADGE,
    )


def test_continuing_income_is_derived_from_total_less_discontinued():
    rows = [
        ("Revenues", FY, 4000, 1),
        ("Revenues", FY, 4600, 200),
        ("NetIncomeLoss", FY, 340, 1),
        ("IncomeLossFromDiscontinuedOperationsNetOfTax", FY, 40, 1),
    ]
    f = facts(rows)
    choice = cp.net_income_over_revenue(f, [(*FY, D(340))], src(f, 4000))
    assert (choice.values, choice.badge) == ((D(300),), cp.CONTINUING_DERIVED_BADGE)
    with_minority = facts(rows + [("ProfitLoss", FY, 400, 1)])
    assert with_minority.derived_continuing_income(*FY) is None


# ---- no discontinued line in the period ----


Q2 = (date(2021, 4, 1), date(2021, 6, 30))


def recast_year(*extra):
    return facts(
        [
            ("Revenues", FY, 4000, 1),
            ("Revenues", FY, 4600, 200),
            ("Revenues", Q2, 1000, 1),
            ("NetIncomeLoss", Q2, 90, 1),
            *extra,
        ]
    )


def test_a_period_with_no_discontinued_line_takes_net_income_as_continuing():
    year_only = ("IncomeLossFromDiscontinuedOperationsNetOfTax", FY, 40, 1)
    # the quarter's filing prints discontinued cash flows, so its revenue is the continuing print, but no income line
    flows = ("CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations", Q2, -5, 1)
    f = recast_year(year_only, flows)
    choice = cp.net_income_over_revenue(f, [(*Q2, D(90))], src(f, 1000))
    assert (choice.values, choice.reason) == ((D(90),), None)
    assert f.basis(src(f, 1000)) == {"continuing"}
    printed = recast_year(
        year_only,
        flows,
        ("IncomeLossFromDiscontinuedOperationsNetOfTax", Q2, 10, 1),
        ("ProfitLoss", Q2, 99, 1),
    )
    hidden = cp.net_income_over_revenue(printed, [(*Q2, D(90))], src(printed, 1000))
    assert hidden.reason == cp.NO_CONTINUING_INCOME


# ---- the face statement ----


def lines(*tags, custom=()):
    return [(t, "us-gaap/2021", None) for t in tags] + [
        (t, "0000000000-21-000001", caption) for t, caption in custom
    ]


def arcs(parent, *children):
    return [(parent, c, D(1)) for c in children]


def test_face_reads_fx_and_investing_from_the_statement():
    total = cp.face_from_rows(
        lines(OCF, ICF, "PaymentsToAcquirePropertyPlantAndEquipment"),
        arcs(ICF, "PaymentsToAcquirePropertyPlantAndEquipment"),
    )
    assert (total.has_fx_line, total.capex_split) == (False, False)
    split = cp.face_from_rows(
        lines(
            FX,
            "PaymentsToAcquirePropertyPlantAndEquipment",
            custom=[("OtherFlows", "Net cash used in discontinued operations")],
        ),
        [],
    )
    assert (split.has_fx_line, split.capex_split) == (True, True)
    under = cp.face_from_rows(
        lines("PaymentsToAcquirePropertyPlantAndEquipment"),
        arcs(
            ICF + "ContinuingOperations", "PaymentsToAcquirePropertyPlantAndEquipment"
        ),
    )
    assert under.capex_split
    apart = cp.face_from_rows(
        lines("CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations"), []
    )
    assert apart.capex_split
    own = cp.face_from_rows(
        lines(
            custom=[
                (
                    "CurrencyOnCash",
                    "Effect of exchange rate changes on cash",
                )
            ]
        ),
        [],
    )
    assert own.custom_fx == ("CurrencyOnCash",)


def test_face_total_capex_section_outranks_the_element_names():
    f = mrk()
    for filing in (1, 2):
        f._faces[filing] = cp.Face(capex_split=False)
    served = src(f, 48704)  # any source from filing 1
    choice = cp.fcf(f, *FY, D(14109), D(4448), capex_fact_ids=served)
    assert (choice.values, choice.badge) == ((D(14109), D(4448)), cp.TOTAL_BADGE)


def cash_year(face, *extra):
    return facts([(OCF, FY, 100, 1), *extra], faces={1: face})


def test_no_fx_line_on_the_face_means_no_fx_term():
    f = cash_year(cp.Face(), (FX, NINE, -65, 2))
    choice = cp.net_change_in_cash(f, *FY, D(100), D(-60), D(-33))
    assert (choice.values, choice.badge) == ((D(7),), cp.CHANGE_NO_FX_BADGE)


def test_an_fx_line_without_a_readable_value_is_not_zero():
    for face in (cp.Face(standard_fx=True), cp.Face(custom_fx=("CurrencyOnCash",))):
        choice = cp.net_change_in_cash(cash_year(face), *FY, D(1), D(2), D(3))
        assert choice.reason == cp.FX_UNREADABLE


def test_a_custom_fx_value_is_added():
    face = cp.Face(
        custom_fx=("CurrencyOnCash",),
        values={("CurrencyOnCash", FY[1], 4): D(-2)},
    )
    choice = cp.net_change_in_cash(cash_year(face), *FY, D(1), D(2), D(3))
    assert (choice.values, choice.badge) == ((D(4),), cp.CHANGE_SUM_BADGE)


def test_a_printed_line_serves_first_and_a_failed_tie_is_only_a_flag():
    f = cash_year(cp.Face(), (NET, FY, 500, 1))
    off = cp.net_change_in_cash(f, *FY, D(100), D(-60), D(-33))
    assert (off.values, off.badge, off.reason) == ((D(500),), cp.NOT_TIED_BADGE, None)
    face = cp.Face(
        net_children={NET: [(OCF, D(1)), ("Other", D(1))]},
        values={(OCF, FY[1], 4): D(100), ("Other", FY[1], 4): D(400)},
    )
    tied = cp.net_change_in_cash(
        cash_year(face, (NET, FY, 500, 1)), *FY, D(100), D(-60), D(-33)
    )
    assert (tied.values, tied.badge) == ((D(500),), None)
    before_fx = cp.net_change_in_cash(
        cash_year(cp.Face(), (NET, FY, 7, 1), (FX, FY, -3, 1)),
        *FY,
        D(100),
        D(-60),
        D(-33),
    )
    assert (before_fx.values, before_fx.badge) == ((D(4),), cp.CHANGE_FX_ADDED_BADGE)


def test_a_line_that_leaves_restricted_cash_out_says_so():
    old = "CashAndCashEquivalentsPeriodIncreaseDecrease"
    f = cash_year(cp.Face(restricted_in_flows=True), (old, FY, 7, 1))
    choice = cp.net_change_in_cash(f, *FY, D(100), D(-60), D(-33))
    assert (choice.values, choice.badge) == ((D(7),), cp.RESTRICTED_BADGE)


# ---- consumers ----

CONCEPTS = {
    "cfo": 1,
    "capex": 2,
    "revenue": 3,
    "net_income": 4,
    "cash_flow_investing": 5,
    "cash_flow_financing": 6,
}
INPUTS = {
    "fcf": [("cfo", "add"), ("capex", "subtract")],
    "fcf_margin": [("cfo", "add"), ("capex", "subtract"), ("revenue", "denominator")],
    "ocf_to_net_income": [("cfo", "numerator"), ("net_income", "denominator")],
    "net_change_in_cash": [
        ("cfo", "add"),
        ("cash_flow_investing", "add"),
        ("cash_flow_financing", "add"),
    ],
    "net_margin": [("net_income", "numerator"), ("revenue", "denominator")],
}


class Conn:
    def __init__(self):
        self.rows = []

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, *a):
                pass

            def executemany(self, _sql, rows):
                conn.rows.extend(rows)

        return C()

    def commit(self):
        pass


def run_calculate(monkeypatch, cash_facts, served, source_ids=None):
    """served: concept -> FY value. Returns metric name -> (value, badge, reason)."""
    loaded = {
        "by_period_id": {
            CONCEPTS[n]: {10: (D(v), (source_ids or {}).get(n, [900 + CONCEPTS[n]]))}
            for n, v in served.items()
        },
        "by_end_date": {},
        "periods": {10: (*FY, "FY")},
    }
    monkeypatch.setattr(calculate, "_load_facts", lambda *_: loaded)
    monkeypatch.setattr(calculate, "metrics_to_keep", lambda *a: set())
    monkeypatch.setattr(calculate.usd_guard, "enforce", lambda *a: None)
    monkeypatch.setattr(calculate.perimeter, "load", lambda *a: cash_facts)
    targets = [
        {
            "id": i,
            "name": name,
            "inputs": [(c, CONCEPTS[c], role, False) for c, role in inputs],
        }
        for i, (name, inputs) in enumerate(INPUTS.items())
    ]
    conn = Conn()
    calculate.calculate_for_company(conn, 1, targets)
    names = list(INPUTS)
    return {
        names[r["metric_definition_id"]]: (r["value"], r["badge"], r["is_null_reason"])
        for r in conn.rows
    }


def test_calculate_serves_mrk_on_one_perimeter(monkeypatch):
    assert set(INPUTS) <= set(formula_shapes())
    f = mrk()
    served = {
        "cfo": 14109,
        "capex": 4448,
        "revenue": 48704_000000,
        "net_income": 13049,
        "cash_flow_investing": -16555,
        "cash_flow_financing": 2593,
    }
    out = run_calculate(monkeypatch, f, served, {"revenue": src(f, 48704)})
    assert out["fcf"] == (D(8674), cp.CONTINUING_BADGE, None)
    assert out["ocf_to_net_income"][0] == D(14109) / D(13049)
    assert out["net_change_in_cash"] == (D(14), None, None)
    assert out["net_margin"][:2] == (
        D(12345) / D(48704_000000),
        cp.CONTINUING_PAIR_BADGE,
    )
    other = run_calculate(monkeypatch, f, served, {"revenue": src(f, 55000)})
    assert other["fcf_margin"][2] == cp.REVENUE_OTHER
    assert other["net_margin"][0] == D(13049) / D(
        48704_000000
    )  # total revenue, total income


def test_calculate_control_without_discontinued_operations(monkeypatch):
    out = run_calculate(
        monkeypatch,
        plain(),
        {
            "cfo": 100,
            "capex": 30,
            "revenue": 2_000_000,
            "net_income": 50,
            "cash_flow_investing": -60,
            "cash_flow_financing": -33,
        },
    )
    assert out["fcf"] == (D(70), None, None)
    assert out["fcf_margin"][0] == D(70) / D(2_000_000)
    assert out["ocf_to_net_income"] == (D(2), None, None)
    assert out["net_change_in_cash"] == (D(7), None, None)


def test_fcf_yield_window_uses_continuing_cfo():
    quarters = [(date(2021, m, 1), date(2021, m + 2, 28)) for m in (1, 4, 7, 10)]
    rows = []
    for q in quarters:
        rows += [
            (OCF + "ContinuingOperations", q, 100, 1),
            ("CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", q, 10, 1),
            ("CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations", q, -5, 1),
        ]
    keys = [(2021, f"Q{i}") for i in range(1, 5)]
    cfo = price_metrics.QuarterFacts({k: (D(110), [1]) for k in keys})
    cfo.start_dates = dict(zip(keys, (q[0] for q in quarters)))
    cfo.end_dates = dict(zip(keys, (q[1] for q in quarters)))
    cfo.derived_keys = set()
    capex = {k: (D(20), [2]) for k in keys}
    out, badge, reason = price_metrics._fcf_window(
        cfo, capex, (2021, "Q4"), facts(rows)
    )
    assert (badge, reason) == (cp.CONTINUING_BADGE, None)
    assert [out[k][0] for k in keys] == [D(100)] * 4


def test_fcf_gt_net_income_compares_continuing_with_continuing():
    # continuing fcf 8,674 against continuing income 12,345 (total income 8,000 would say yes)
    flag, reason = quality_flags._fcf_beats_net_income(
        mrk(), *FY, D(14109), D(4448), D(8000)
    )
    assert (flag, reason) == (D(0), None)


@pytest.mark.parametrize(
    "restated, expected",
    [
        (4, (D(320) / D(4006), cp.CONTINUING_PAIR_BADGE, None)),
        (2, (None, None, cp.MIXED_WINDOW)),
    ],
)
def test_ttm_net_margin_is_on_one_perimeter(monkeypatch, restated, expected):
    """MRK's trailing margins: restated revenue takes continuing income; a window of both bases is hidden."""
    f, revenue_ids = window(restated)
    keys = [(2019, f"Q{i}") for i in range(1, 5)]
    revenue = ttm.FactsByPeriod(
        {k: (D(1000 + i), [revenue_ids[i]], *quarters()[i]) for i, k in enumerate(keys)}
    )
    income = ttm.FactsByPeriod(
        {k: (D(90), [], *quarters()[i]) for i, k in enumerate(keys)}
    )
    for series in (revenue, income):
        series.durations, series.alts, series.per_share = [], {}, False
    ids = {
        "revenue_sanity_resolved": 1,
        "net_income_resolved": 2,
        "gross_profit_resolved": 3,
        "operating_income_resolved": 4,
    }
    series = {1: revenue, 2: income, 3: revenue, 4: revenue}
    written = []
    monkeypatch.setattr(ttm, "_load_company_facts", lambda _c, _co, cid: series[cid])
    monkeypatch.setattr(ttm.perimeter, "load", lambda *_: f)
    monkeypatch.setattr(
        ttm,
        "_replace_metric_rows",
        lambda _c, _co, _i, rows, period_label=None: (
            written.extend(rows),
            {"rows": rows, "kept": []},
        )[1],
    )
    ttm._compute_ttm_margins_for_company(
        None, 1, {"gross_margin": 1, "operating_margin": 2, "net_margin": 3}, ids
    )
    last = [
        r
        for r in written
        if r["metric_definition_id"] == 3 and r["period_end"] == quarters()[3][1]
    ][0]
    assert (last["value"], last["badge"], last["is_null_reason"]) == expected


@pytest.mark.parametrize(
    "badges, mixed",
    [
        ((cp.CONTINUING_BADGE, cp.TOTAL_BADGE), True),
        ((cp.CONTINUING_BADGE, None), False),
    ],
)
def test_metric_rows_on_different_perimeters_are_not_added(badges, mixed):
    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            pass

        def fetchall(self):
            return [([], b) for b in badges]

    class Rows:
        def cursor(self):
            return Cursor()

    assert (
        expanded_metrics._metric_window_reason(Rows(), 1, 2, cp.Facts())
        == cp.MIXED_WINDOW
    ) is mixed


def margin_window(monkeypatch, reprinted):
    """Operating margin over four quarters: the first two were reprinted on the continuing basis in their own filing, the
    last two still on the total basis; `reprinted` adds the later filing's restated comparatives for those two."""
    year = (date(2019, 1, 1), date(2019, 12, 31))
    disc = "IncomeLossFromDiscontinuedOperationsNetOfTax"
    income = "OperatingIncomeLoss"
    rows = [
        (disc, year, 40, 1),
        ("Revenues", year, 4000, 1),
        ("Revenues", year, 4600, 900),
        (income, year, 400, 1),
        (income, year, 460, 900),
    ]
    served = []
    for i, q in enumerate(quarters()):
        filing = 100 + i
        rows += [("Revenues", q, 1000 + i, filing), (income, q, 100 + i, filing)]
        served.append((len(rows) - 1, len(rows)))
        if i < 2:
            rows.append((disc, q, 10, filing))
        elif reprinted:
            later = 500 + i
            rows += [
                (disc, q, 10, later),
                ("Revenues", q, 800 + i, later),
                (income, q, 60 + i, later),
            ]
    f = facts(rows)
    keys = [(2019, f"Q{i}") for i in range(1, 5)]

    def series(column, base):
        out = ttm.FactsByPeriod(
            {
                k: (D(base + i), [served[i][column]], *quarters()[i])
                for i, k in enumerate(keys)
            }
        )
        out.durations, out.alts, out.per_share = [], {}, False
        return out

    revenue, operating = series(0, 1000), series(1, 100)
    ids = {
        "revenue_sanity_resolved": 1,
        "net_income_resolved": 2,
        "gross_profit_resolved": 3,
        "operating_income_resolved": 4,
    }
    by_id = {1: revenue, 2: operating, 3: operating, 4: operating}
    written = []
    monkeypatch.setattr(ttm, "_load_company_facts", lambda _c, _co, cid: by_id[cid])
    monkeypatch.setattr(ttm.perimeter, "load", lambda *_: f)
    monkeypatch.setattr(
        ttm,
        "_replace_metric_rows",
        lambda _c, _co, _i, rows, period_label=None: (
            written.extend(rows),
            {"rows": rows, "kept": []},
        )[1],
    )
    ttm._compute_ttm_margins_for_company(
        None, 1, {"gross_margin": 1, "operating_margin": 2, "net_margin": 3}, ids
    )
    last = [
        r
        for r in written
        if r["metric_definition_id"] == 2 and r["period_end"] == quarters()[3][1]
    ][0]
    return last["value"], last["badge"], last["is_null_reason"]


def test_a_mixed_margin_window_is_rebuilt_from_restated_comparatives(monkeypatch):
    value, badge, reason = margin_window(monkeypatch, reprinted=True)
    assert (badge, reason) == (cp.RESTATED_BADGE, None)
    assert value == D(100 + 101 + 62 + 63) / D(1000 + 1001 + 802 + 803)


def test_a_mixed_margin_window_with_no_restated_quarter_stays_hidden(monkeypatch):
    assert margin_window(monkeypatch, reprinted=False) == (None, None, cp.MIXED_WINDOW)
