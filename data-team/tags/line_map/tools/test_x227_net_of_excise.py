"""Resolver rule X227: a printed gross revenue, then the excise taxes, then net revenue: the net line is revenue.
Fixtures: Canopy Growth (CIK 1737927) income statements R4.htm, CAD in thousands as printed, read from sec.gov 2026-12-25:
FY2026 10-K 0001193125-26-270260 (latest) and FY2024 10-K 0000950170-24-066240 (the year served gross before the rule).
Elements and labels as the R pages print them. Run: python3 -m pytest data-team/tags/line_map/tools/test_x227_net_of_excise.py.
Mutation-checked: with net_of_excise returning None both Canopy tests fail on the gross figure."""

import os
import sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve  # noqa: E402

GROSS = "RevenueFromContractWithCustomerIncludingAssessedTax"
NET = "RevenueFromContractWithCustomerExcludingAssessedTax"


def _lines(rows):
    return "~".join(
        f"IS|4|{i}|{tag}|0|0|terseLabel|{label}|{'' if v is None else v * 1000}"
        for i, (tag, label, v) in enumerate(rows, 1)
    )


def _revenue(rows):
    out = resolve.resolve(dict(cik="0001737927", a="x", p="2026-03-31", fd="2026-05-29", lines=_lines(rows), calc=""))
    return (out[0] if isinstance(out, tuple) else out)["revenue"]


def _canopy(gross, tax, net, cogs, gm):
    return [
        (GROSS, "Revenue", gross),
        ("ExciseAndSalesTaxes", "Excise taxes", tax),
        (NET, "Net revenue", net),
        ("CostOfGoodsAndServicesSold", "Cost of goods sold", cogs),
        ("GrossProfit", "Gross margin", gm),
    ]


def test_canopy_latest_10k_serves_net_revenue():
    r = _revenue(_canopy(346827, 62224, 284603, 214933, 69670))
    assert (r["tags"], r["value"]) == (NET, D(284603000)) and "X227" in r["path"], r


def test_canopy_fy2024_10k_serves_net_revenue():
    r = _revenue(_canopy(343934, 46788, 297146, 216264, 80882))
    assert (r["tags"], r["value"]) == (NET, D(297146000)), r


def test_several_tax_lines_before_the_net_line():
    rows = [("Revenues", "Sales", 100), ("ExciseAndSalesTaxes", "Excise taxes", -10),
            ("us_SalesTaxes", "Sales taxes", -5), ("SalesRevenueNet", "Net sales", 85)]
    assert _revenue(rows)["value"] == D(85000)


def test_no_change_when_the_arithmetic_or_the_net_line_is_missing():
    # excise sits in the cost block (MO): the line after it is not gross less tax
    mo = [("Revenues", "Net revenues", 100), ("ExciseAndSalesTaxes", "Excise taxes on products", 30),
          ("CostOfGoodsAndServicesSold", "Cost of sales", 40), ("GrossProfit", "Gross profit", 30)]
    assert _revenue(mo)["value"] == D(100000)
    # no net revenue line: a gross profit line that happens to equal gross less tax is not revenue
    gp = [("Revenues", "Sales", 100), ("ExciseAndSalesTaxes", "Excise taxes", 30), ("GrossProfit", "Gross profit", 70)]
    assert _revenue(gp)["value"] == D(100000)


def test_the_arithmetic_must_hold_at_real_scale():
    # non-round figures: 'Net sales' 292,146 is 5,000 off 343,934 - 46,788 = 297,146 and is refused
    rows = [(GROSS, "Revenue", 343934), ("ExciseAndSalesTaxes", "Excise taxes", 46788), (NET, "Net sales", 292146)]
    assert _revenue(rows)["value"] == D(343934000)


def test_an_expense_line_equal_to_gross_less_tax_is_never_revenue():
    # constructed: the line after the taxes equals gross less tax exactly but is a selling expense
    for tag, label in (
        ("SellingAndMarketingExpense", "Sales and marketing"),
        ("SalesAndMarketing", "Sales and marketing"),  # custom element: the label alone refuses it
        ("SellingExpense", "Net sales"),  # expense element: the element alone refuses it
        ("CustomLine", "Sales commissions"),
    ):
        rows = [(GROSS, "Revenue", 343934), ("ExciseAndSalesTaxes", "Excise taxes", 46788), (tag, label, 297146)]
        assert _revenue(rows)["value"] == D(343934000), (tag, label)

