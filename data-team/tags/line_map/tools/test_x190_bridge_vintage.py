"""X190 (resolver .105): the operating-income to pretax bridge of one year comes from one filing's column; X191 flags a year that does not.
Fixture: TKR (Timken) FY2016, its own 10-K and the FY2018 10-K that restates the year (ASU 2017-07 moves 69.9M of non-service pension cost
below operating income). Mutation check: with apply_bridge_vintage returning rows untouched the TKR tests fail; with bridge_mixed_vintage
returning {} the X191 test fails."""

import json, os, sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all as RA

A16, A18 = "0000098362-17-000031", "0000098362-19-000038"
Y = "2016-12-31"


def _load():
    x = json.load(open(os.path.join(HERE, "fixture_x190_tkr.json")))
    for r in x["rows"]:
        r["value"] = None if r["value"] is None else D(r["value"])
    return x["rows"], x["filings"], x["compfacts"]


def _year(rows, y=Y):
    return {r["data_point"]: r for r in rows if r["period_end"] == y}


def test_tkr_fy2016_bridge_is_the_latest_column():
    rows, filings, comp = _load()
    c = _year(RA.apply_bridge_vintage(rows, filings, comp))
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
    assert (
        c["operating_income"]["value"]
        + c["other_income_expense_net"]["value"]
        - c["interest_expense"]["value"]
        + c["interest_income"]["value"]
        == c["income_before_tax"]["value"]
    )
    assert "bridge_vintage" in c["other_income_expense_net"]["flags"].split(";")
    assert (
        "-NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent=69900000"
        in c["other_income_expense_net"]["nodes"]
    )


def test_a_year_no_later_filing_restates_is_untouched():
    rows, filings, comp = _load()
    before = {
        k: (r["value"], r["accession"]) for k, r in _year(rows, "2018-12-31").items()
    }
    after = {
        k: (r["value"], r["accession"])
        for k, r in _year(
            RA.apply_bridge_vintage(rows, filings, comp), "2018-12-31"
        ).items()
    }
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
    before = [(r["value"], r["accession"]) for r in rows]
    assert [
        (r["value"], r["accession"])
        for r in RA.apply_bridge_vintage(rows, filings, comp)
    ] == before


def test_a_reviewed_filing_read_is_kept_and_the_year_flagged():
    rows, filings, comp = _load()
    _year(rows)["other_income_expense_net"]["flags"] += ";filing_read"
    c = _year(
        RA.flag_bridge_mixed_vintage(RA.apply_bridge_vintage(rows, filings, comp))
    )
    assert (
        c["other_income_expense_net"]["value"] == D(58700000)
        and c["other_income_expense_net"]["accession"] == A16
    )
    assert "bridge_mixed_vintage" in c["other_income_expense_net"]["flags"].split(";")


def test_mixed_vintage_is_flagged_before_the_fix_and_not_after():
    rows, filings, comp = _load()
    key = ("0000098362", Y)
    assert set(RA.bridge_mixed_vintage(rows)[key].values()) == {A16, A18}
    assert key not in RA.bridge_mixed_vintage(
        RA.apply_bridge_vintage(rows, filings, comp)
    )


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
    before = [(r["value"], r["accession"]) for r in rows]
    assert [
        (r["value"], r["accession"])
        for r in RA.apply_bridge_vintage(rows, filings, comp)
    ] == before


def test_a_cell_never_moves_back_to_an_older_filing():
    rows, filings, comp = _load()
    newer = "0000098362-20-000045"
    filings = filings + [dict(filings[1], a=newer, p="2019-12-31", lines="", calc="")]
    _year(rows)["operating_income"]["accession"] = newer
    before = [(r["value"], r["accession"]) for r in rows]
    assert [
        (r["value"], r["accession"])
        for r in RA.apply_bridge_vintage(rows, filings, comp)
    ] == before
