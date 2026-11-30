"""mapper/cell_rules: the authority rule (decision 12, 2026-11-29). The cell shows the value of the LATEST filing that prints the period
as a face column; a note-only figure never changes a cell. The face test is display_cert.restate_decisions, read here, not copied."""

from decimal import Decimal as D

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.mapper import cell_rules as cr


def _rp(tag, value, later="L1", pe="2016-12-31", q=4, acc="B0", dcml=-6):
    return (
        acc,
        tag,
        pe,
        q,
        later,
        "2019-02-25",
        None if value is None else D(value),
        dcml,
    )


def _copies(rows, cell):
    return cr.authoritative_copies(
        [cell], dc.BundleFactSource({"restate_prints": rows})
    )


def test_mo_opex_fy2016_takes_the_latest_face_filing_identity():
    parts = [
        ("AssetImpairmentandBusinessExitCosts", "", 1),
        ("MarketingAdministrationandResearchCosts", "", 1),
        ("OtherOperatingExpensesIncomeTaxSharingAgreement", "", 1),
    ]
    rows = [
        _rp("AssetImpairmentandBusinessExitCosts", "149000000"),
        _rp("MarketingAdministrationandResearchCosts", "2662000000"),
        _rp("OtherOperatingExpensesIncomeTaxSharingAgreement", None),
        _rp("GrossProfit", "11572000000"),
        _rp("OperatingIncomeLoss", "8761000000"),
        _rp("GrossProfit", "11581000000", "B0"),
        _rp("OperatingIncomeLoss", "8752000000", "B0"),
    ]
    cell = ("operating_expenses", "2016", "2016-12-31", 4, "B0", parts, D("2829000000"))
    (w,) = _copies(rows, cell).values()
    assert (w.value, w.accession, w.shown) == (D("2811000000"), "L1", D("2829000000"))
    assert w.used == (("GrossProfit", 1), ("OperatingIncomeLoss", -1))
    assert w.note.startswith("restated:")
    # the same cell already at the authoritative copy is left alone
    same = cell[:6] + (D("2811000000"),)
    assert _copies(rows, same) == {}


def test_ba_comprehensive_income_fy2016_takes_the_later_print():
    one = [("ComprehensiveIncomeNetOfTax", "", 1)]
    cell = ("comprehensive_income", "2016", "2016-12-31", 4, "B0", one, D("4020000000"))
    (w,) = _copies([_rp("ComprehensiveIncomeNetOfTax", "4159000000")], cell).values()
    assert w.value == D("4159000000") and w.accession == "L1"
    # a negative shown value keeps its sign
    neg = cell[:6] + (D("-4020000000"),)
    (n,) = _copies([_rp("ComprehensiveIncomeNetOfTax", "4159000000")], neg).values()
    assert n.value == D("-4159000000")


def test_mrk_goodwill_note_only_figure_must_not_change():
    one = [("Goodwill", "", 1)]
    cell = ("goodwill", "2019", "2019-12-31", 0, "B0", one, D("19425000000"))
    # the FY2021 10-K prints 18,069 only in a note: no face filing, no row, no decision
    assert _copies([], cell) == {}
    # a later filing printing the SAME figure at the coarser precision is rounding, not a restatement
    assert (
        _copies([_rp("Goodwill", "19400000000", pe="2019-12-31", q=0, dcml=-8)], cell)
        == {}
    )


def test_review_and_dimensioned_cells_never_replace_a_value():
    parts = [("A", "", 1), ("B", "", 1)]
    cell = ("goodwill", "2019", "2019-12-31", 0, "B0", parts, D("5000000"))
    # a part missing and no identity for the data point: REVIEW, the shown value stays
    rows = [
        _rp("A", "1000000", q=0, pe="2019-12-31"),
        _rp("B", None, q=0, pe="2019-12-31"),
    ]
    assert _copies(rows, cell) == {}
    dim = ("goodwill", "2019", "2019-12-31", 0, "B0", [("A", "X=Y", 1)], D("5"))
    assert _copies([_rp("A", "9", q=0, pe="2019-12-31")], dim) == {}


def test_later_filing_wins_over_an_older_one():
    one = [("Revenues", "", 1)]
    cell = ("revenue", "2018", "2018-12-31", 4, "B0", one, D("100000000"))
    rows = [
        _rp("Revenues", "90000000", later="L1", pe="2018-12-31"),
        (
            "B0",
            "Revenues",
            "2018-12-31",
            4,
            "L2",
            "2021-02-25",
            D("80000000"),
            -6,
        ),
    ]
    (w,) = _copies(rows, cell).values()
    assert (w.accession, w.value) == ("L2", D("80000000"))
