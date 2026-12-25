"""X198 (resolver .112): the operating-income to pretax bridge of one year comes from one filing's column, every line or none; X199 flags a
year that does not; X213 InterestCostsIncurred is never interest_expense. Fixtures are the rows the bridge pass receives (TKR, IREN, NXT, UAL;
popdiff 2026-12-25) with their face rows. TKR FY2016: the FY2018 10-K restates it (ASU 2017-07 moves 69.9M of non-service pension cost below
operating income); the FY2018 opex row that gives the elements already cites the FY2020 10-K."""

import json
import os
import sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all as RA

A16, A18 = "0000098362-17-000031", "0000098362-19-000038"
Y = "2016-12-31"
MONEY = (
    "operating_income",
    "other_income_expense_net",
    "interest_expense",
    "interest_income",
    "income_before_tax",
)


def _load(name="tkr"):
    with open(os.path.join(HERE, f"fixture_x198_{name}.json")) as h:
        x = json.load(h)
    for r in x["rows"]:
        r["value"] = None if r["value"] is None else D(r["value"])
    return x["rows"], x["filings"], x["compfacts"]


def _year(rows, y=Y):
    return {r["data_point"]: r for r in rows if r["period_end"] == y}


def _state(rows):
    return [
        (r["data_point"], r["period_end"], r["value"], r["accession"]) for r in rows
    ]


def _gap(c):
    v = lambda k: c[k]["value"] if c.get(k) and c[k]["value"] is not None else D(0)
    return (
        v("operating_income")
        + v("other_income_expense_net")
        - v("interest_expense")
        + v("interest_income")
        - v("income_before_tax")
    )


def _apply(rows, filings, comp):
    return RA.apply_bridge_vintage(RA.apply_interest_incurred_hold(rows), filings, comp)


def test_tkr_fy2016_bridge_is_the_latest_column():
    rows, filings, comp = _load()
    c = _year(_apply(rows, filings, comp))
    want = dict(
        gross_profit=706300000,
        operating_income=244400000,
        operating_expenses=461900000,
        other_income_expense_net=-11200000,
        interest_expense=33500000,
        interest_income=1900000,
        income_before_tax=201600000,
    )
    assert {k: c[k]["value"] for k in want} == {k: D(v) for k, v in want.items()}
    assert {c[k]["accession"] for k in want} == {A18}
    assert _gap(c) == 0
    assert "bridge_vintage" in c["other_income_expense_net"]["flags"].split(";")
    assert (
        "ContinuedDumpingAndSubsidyOffsetActReceiptNetOfExpenses=59600000"
        in c["other_income_expense_net"]["nodes"]
    )


def test_iren_every_line_moves_a_finer_print_of_a_round_sum_is_a_restatement():
    rows, filings, comp = _load("iren")
    y = "2024-06-30"
    c = _year(_apply(rows, filings, comp), y)
    assert {c[k]["accession"] for k in MONEY} == {"0001878848-26-000052"}
    assert c["other_income_expense_net"]["value"] == D(-3966000)
    assert _gap(c) == 0


def test_nxt_a_column_that_would_break_the_identity_moves_nothing():
    rows, filings, comp = _load("nxt")
    before = _state(rows)
    assert _state(_apply(rows, filings, comp)) == before
    assert _gap(_year(rows, "2023-03-31")) == 0


def test_ual_interest_incurred_column_moves_nothing():
    rows, filings, comp = _load("ual")
    year = lambda rs: _state([r for r in rs if r["period_end"] == "2017-12-31"])
    before = year(rows)
    after = _apply(rows, filings, comp)
    assert before and year(after) == before
    assert _year(after, "2017-12-31")["interest_expense"]["value"] == D(643000000)


def test_interest_costs_incurred_is_never_interest_expense():
    row = dict(
        data_point="interest_expense",
        status="mapped",
        value=D(626000000),
        flags="band",
        nodes="InterestCostsIncurred=626000000.0000 [R2.htm:27] | why: w",
    )
    read = dict(row, flags="filing_read")
    out = RA.apply_interest_incurred_hold([dict(row), read])
    assert (out[0]["status"], out[0]["value"]) == (
        "not_presented",
        None,
    ) and "gross_interest_incurred" in out[0]["flags"].split(";")
    assert out[1]["value"] == D(626000000)


def test_a_year_no_later_filing_restates_is_untouched():
    rows, filings, comp = _load()
    before = _state([r for r in rows if r["period_end"] == "2018-12-31"])
    after = _state(
        [r for r in _apply(rows, filings, comp) if r["period_end"] == "2018-12-31"]
    )
    assert before and before == after


def test_a_column_that_does_not_tie_changes_nothing():
    rows, filings, comp = _load()
    comp = dict(
        comp,
        **{
            A18: comp[A18].replace(
                "OtherNonoperatingIncomeExpense|4|-900000",
                "OtherNonoperatingIncomeExpense|4|-7900000",
            )
        },
    )
    before = _state(rows)
    assert _state(_apply(rows, filings, comp)) == before


def test_a_reviewed_filing_read_is_kept_and_the_year_flagged():
    rows, filings, comp = _load()
    _year(rows)["other_income_expense_net"]["flags"] += ";filing_read"
    c = _year(RA.flag_bridge_mixed_vintage(_apply(rows, filings, comp)))
    assert (
        c["other_income_expense_net"]["value"] == D(58700000)
        and c["other_income_expense_net"]["accession"] == A16
    )
    assert "bridge_mixed_vintage" in c["other_income_expense_net"]["flags"].split(";")


def test_mixed_vintage_is_flagged_before_the_fix_and_not_after():
    rows, filings, comp = _load()
    key = ("0000098362", Y)
    assert set(RA.bridge_mixed_vintage(rows)[key].values()) == {A16, A18}
    assert key not in RA.bridge_mixed_vintage(_apply(rows, filings, comp))


def test_the_bridge_moves_whole_or_not_at_all():
    rows, filings, comp = _load()
    comp = dict(
        comp,
        **{
            A18: "~".join(
                s
                for s in comp[A18].split("~")
                if not s.startswith("SellingGeneralAndAdministrativeExpense|")
            )
        },
    )
    before = _state(rows)
    assert _state(_apply(rows, filings, comp)) == before


def test_a_line_the_column_only_prints_rounded_holds_the_whole_bridge():
    rows, filings, comp = _load()
    r = _year(rows)["interest_income"]
    r["value"], r["nodes"] = (
        D(1940000),
        r["nodes"].replace("=1900000.0000", "=1940000.0000"),
    )
    before = _state(rows)
    assert _state(_apply(rows, filings, comp)) == before


def test_a_cell_never_moves_back_to_an_older_filing():
    rows, filings, comp = _load()
    newer = "0000098362-20-000045"
    filings = filings + [dict(filings[0], a=newer, p="2019-12-31", lines="", calc="")]
    _year(rows)["operating_income"]["accession"] = newer
    before = _state(rows)
    assert _state(_apply(rows, filings, comp)) == before


def test_ual_column_on_interest_incurred_is_refused_even_without_the_identity_guard(
    monkeypatch,
):
    rows, filings, comp = _load("ual")
    monkeypatch.setattr(RA, "_bridge_worse", lambda before, after: False)
    year = lambda rs: _state([r for r in rs if r["period_end"] == "2017-12-31"])
    before = year(rows)
    assert year(RA.apply_bridge_vintage(rows, filings, comp)) == before
