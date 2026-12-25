"""X213 (resolver .113, Dhairya 2026-12-25): the face label and position decide, not the element. InterestCostsIncurred is interest_expense
when it is the income statement's interest line (LUV, WMB, BKH); it is refused only when the face prints it gross with capitalized interest
deducted before a net interest line, or when another vintage reads it for a year whose own face prints another element (UAL FY2017)."""

import json
import os
import sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all as RA


def _load(name):
    with open(os.path.join(HERE, name)) as h:
        x = json.load(h)
    for r in x["rows"]:
        r["value"] = None if r["value"] in (None, "") else D(r["value"])
    return x["rows"], x["filings"]


def _cell(rows, ticker, year):
    return next(
        r
        for r in rows
        if r["ticker"] == ticker
        and r["period_end"][:4] == year
        and r["data_point"] == "interest_expense"
    )


def _hold(rows, filings):
    return RA.apply_interest_incurred_hold(rows, filings)


def test_the_income_statement_interest_line_is_served():
    rows, filings = _load("fixture_x213_interest.json")
    out = _hold(rows, filings)
    for ticker, year, value in (
        ("LUV", "2023", 259000000),
        ("WMB", "2023", 1236000000),
        ("BKH", "2023", 180000000),
        ("BKH", "2014", 73017000),
    ):
        r = _cell(out, ticker, year)
        assert (r["status"], r["value"]) == ("mapped", D(value)), (
            ticker,
            year,
            r["status"],
        )


def test_gross_then_capitalized_then_net_is_refused():
    rows, filings = _load("fixture_x213_interest.json")
    r = _cell(rows, "LUV", "2023")
    f = next(f for f in filings if f["a"] == r["accession"])
    lines = f["lines"].split("~")
    i = next(
        i for i, x in enumerate(lines) if "|InterestCostsCapitalizedAdjustment|" in x
    )
    q = lines[i].split("|")
    lines.insert(
        i + 1,
        "|".join(
            q[:3]
            + [
                "InterestExpenseNet",
                "0",
                "0",
                "totalLabel",
                "Interest expense, net",
                "236000000.0000",
            ]
        ),
    )
    for n in range(i + 1, len(lines)):  # keep the face in line order
        p = lines[n].split("|")
        p[2] = str(int(q[2]) + n - i)
        lines[n] = "|".join(p)
    f["lines"] = "~".join(lines)
    out = _cell(_hold(rows, filings), "LUV", "2023")
    assert (out["status"], out["value"]) == (
        "not_presented",
        None,
    ) and "gross_interest_incurred" in out["flags"].split(";")


def test_another_vintages_element_is_refused():
    with open(os.path.join(HERE, "fixture_x198_ual.json")) as h:
        x = json.load(h)
    y = "2017-12-31"
    own = next(
        r
        for r in x["rows"]
        if r["data_point"] == "interest_expense" and r["period_end"] == y
    )
    misread = dict(
        own,
        value=D(626000000),
        accession="0000100517-20-000010",
        nodes="InterestCostsIncurred=626000000.0000 [R2.htm:27@0000100517-20-000010]",
    )
    out = _hold([misread], x["filings"])[0]
    assert (out["status"], out["value"]) == ("not_presented", None)


def test_a_reviewed_filing_read_stays():
    with open(os.path.join(HERE, "fixture_x198_ual.json")) as h:
        x = json.load(h)
    r = dict(
        cik="0000100517",
        data_point="interest_expense",
        period_end="2017-12-31",
        status="mapped",
        value=D(626000000),
        accession="0000100517-20-000010",
        flags="filing_read",
        nodes="InterestCostsIncurred=626000000.0000 [R2.htm:27]",
    )
    assert _hold([r], x["filings"])[0]["value"] == D(626000000)
