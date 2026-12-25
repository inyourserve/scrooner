"""Which filing a computed quarter came from, and what a prior year-to-date may be read from.

AES dividends Q2: H1 172 - Q1 86 = 86 equals the Q1 fact, so the cell was taken as a stated Q1-filing value and could
not be proven. MKTX Q4 2016: FY (10-K, Feb 2017) - 9M restated in a later 10-Q was proven against that later 10-Q,
which prints no FY column. MKTX 2016 cash flows: the original 10-Q prints the TOTAL element, the 10-K ...Continuing
Operations. Mutation: drop either computed clause, the at_end carriers, or the alias and a test fails."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import prove as pv
from scrooner_pipeline.proof import runner
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.shown import derived_and_source

CFO = "NetCashProvidedByUsedInOperatingActivities"
CONT = CFO + "ContinuingOperations"


def _src(facts, periods):
    ids = list(facts)
    return [facts[i] for i in ids], ids, facts, periods


def _fact(acc, filed, value):
    return ("T", acc, filed, False, Decimal(value))


def test_a_quarter_equal_to_the_other_input_is_computed_and_comes_from_the_year_to_date_filing():
    facts = {
        1: _fact("q1", date(2018, 5, 8), 86),
        2: _fact("q2", date(2018, 8, 7), 172),
    }
    periods = {
        1: (date(2018, 1, 1), date(2018, 3, 31)),
        2: (date(2018, 1, 1), date(2018, 6, 30)),
    }
    got = derived_and_source(
        "Q", Decimal(86), date(2018, 6, 30), *_src(facts, periods), False
    )
    assert got == (True, "q2", True)


def test_a_stated_quarter_with_two_copies_stays_direct():
    facts = {
        1: _fact("q2", date(2018, 8, 7), 86),
        2: _fact("q2-next", date(2019, 8, 7), 86),
    }
    periods = {i: (date(2018, 4, 1), date(2018, 6, 30)) for i in facts}
    got = derived_and_source(
        "Q", Decimal(86), date(2018, 6, 30), *_src(facts, periods), False
    )
    assert got == (False, "q2-next", False)


def test_a_fourth_quarter_comes_from_the_annual_filing_not_from_a_later_nine_months():
    facts = {
        1: _fact("q3-17", date(2017, 10, 27), 33140),
        2: _fact("k16", date(2017, 2, 21), 80289),
    }
    periods = {
        1: (date(2016, 1, 1), date(2016, 9, 30)),
        2: (date(2016, 1, 1), date(2016, 12, 31)),
    }
    got = derived_and_source(
        "Q", Decimal(47149), date(2016, 12, 31), *_src(facts, periods), False
    )
    assert got == (True, "k16", True)


def _filing(adsh, form, tag, values):
    st = FilingStructure(adsh, "0000000001", form, date(2017, 1, 1), date(2016, 9, 30))
    st.pre.append(PreLine(6, 9, "CF", tag, "us-gaap/2016", tag, False))
    for (end, qtrs), value in values.items():
        st.num[(tag, end, qtrs)].append(
            NumValue(tag, "us-gaap/2016", end, qtrs, "USD", Decimal(value), -3)
        )
    return st


def _q4(value):
    k = _filing("k16", "10-K", CONT, {(date(2016, 12, 31), 4): "80289000"})
    q3 = _filing("q3-16", "10-Q", CFO, {(date(2016, 9, 30), 3): "23974000"})
    shown = pv.Shown(
        1, "cfo_resolved", "Q", date(2016, 10, 1), date(2016, 12, 31), Decimal(value), (CONT,), "k16", (1,), True, 3
    )  # fmt: skip
    total = runner._with_total_element(q3, shown.tags)
    assert (
        total is not None and q3.value(CONT, date(2016, 9, 30), 3) is None
    )  # the original is not touched
    return pv.prove_cell(shown, k, "2017q1", total)


def test_the_original_total_line_is_the_prior_year_to_date_and_judges_the_value():
    assert _q4("56315000").verdict == pv.PROVEN  # 80,289 - 23,974
    mixed = _q4("47149000")  # 80,289 - a later restated 33,140
    assert (mixed.verdict, mixed.reason_code) == (
        pv.DISAGREE,
        "derived_quarter_differs_from_inputs",
    )


def test_no_total_element_alias_when_the_prior_filing_has_discontinued_cash_flows():
    q3 = _filing("q3-16", "10-Q", CFO, {(date(2016, 9, 30), 3): "1"})
    q3.pre.append(
        PreLine(
            6,
            10,
            "CF",
            CFO.replace("Operating", "Operating") + "DiscontinuedOperations",
            "x",
            "d",
            False,
        )
    )
    assert runner._with_total_element(q3, (CONT,)) is None


def test_an_opening_equity_balance_on_the_equity_statement_is_presented():
    st = FilingStructure(
        "k18", "0000000001", "10-K/A", date(2019, 3, 18), date(2018, 12, 31)
    )
    st.pre.append(
        PreLine(
            2, 30, "BS", "StockholdersEquity", "us-gaap/2018", "Total equity", False
        )
    )
    st.pre.append(
        PreLine(7, 3, "EQ", "StockholdersEquity", "us-gaap/2018", "Balance", False)
    )
    d = date(2015, 12, 31)
    st.num[("StockholdersEquity", d, 0)].append(
        NumValue(
            "StockholdersEquity", "us-gaap/2018", d, 0, "USD", Decimal("390713000"), -3
        )
    )
    for end in (date(2017, 12, 31), date(2018, 12, 31)):
        st.num[("Assets", end, 0)].append(
            NumValue("Assets", "us-gaap/2018", end, 0, "USD", Decimal(1), -3)
        )
    shown = pv.Shown(
        1, "stockholders_equity_resolved", "I", d, d, Decimal("390713000"), ("StockholdersEquity",), "k18", (1,),
        False, 3,
    )  # fmt: skip
    p = pv.prove_cell(shown, st, "2019q1", None)
    assert (
        p.verdict == pv.PROVEN
        and p.checks["equity_statement_column"]["status"] == "pass"
    )
