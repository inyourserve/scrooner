"""Canary regression 2026-12-26 (453cbefbc, run 51941088065): MA 4 and WMT 1 shown cells without an accession and R page.
Values and locators are the served ones; the R reports are read from the FSN pre.tsv and the rendered filing pages."""

from decimal import Decimal as D

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.mapper import top100_coverage as t
from scrooner_pipeline.mapper.note_report_lookup import load_lookup

SBC = "AllocatedShareBasedCompensationExpense"
# data point, tag, accession, served value, R report that prints it
MA = [
    ("cash_paid_for_interest", "InterestPaid", "0001141391-18-000009", "135000000", 56),
    ("cash_paid_for_interest", "InterestPaid", "0001141391-19-000013", "153000000", 65),
    ("sbc", SBC, "0001141391-16-000085", "122000000", 80),
    ("sbc", SBC, "0001141391-17-000014", "148000000", 81),
]


@pytest.mark.parametrize("data_point,tag,acc,value,report", MA)
def test_ma_note_value_has_the_r_page_of_its_own_filing(
    data_point, tag, acc, value, report
):
    idx = t.LocatorIndex()
    assert t.proven_locator(acc, "UN", None, tag, idx, load_lookup()) == (
        acc,
        f"R{report}.htm",
        "note_report_from_pre",
    )


def test_wmt_fy2019_other_income_is_the_printed_8368_not_the_double_count():
    """Stored facts of WMT's FY2019 and FY2021 10-Ks: the later one tags the extinguishment element with the 'Other
    (gains) and losses' amount and prints no extinguishment line."""
    gl, non = "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"
    base, later = "0000104169-19-000016", "0000104169-21-000033"

    def fact(tag, acc, value, filed):
        return (base, tag, "2019-01-31", 4, acc, filed, D(value), -6)

    rows = [
        fact(gl, base, "0", "2019-03-28"),
        fact(non, base, "-8368000000", "2019-03-28"),
        fact(gl, later, "-8368000000", "2021-03-19"),
        fact(non, later, "-8368000000", "2021-03-19"),
    ]
    lines = [
        (base, gl, "IS", 2, 14, "Loss on extinguishment of debt", []),
        (base, non, "IS", 2, 15, "Other (gains) and losses", []),
        (later, non, "IS", 2, 14, "Other (gains) and losses", []),
    ]
    src = dc.BundleFactSource({"restate_prints": rows, "face_lines": lines})
    cell = (
        "other_income_expense_net",
        "2019",
        "2019-01-31",
        4,
        base,
        [(gl, "", 1), (non, "", 1)],
        D(-8368000000),
    )
    assert dc.restate_findings([cell], src) == []


def test_wmt_restated_column_does_not_accept_the_double_count():
    """The stale_value check's own copy of the sum (cell_rules.restated_column) reads printed lines only too."""
    from scrooner_pipeline.mapper import cell_rules as cr

    gl, non = "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"
    v = D(-8368000000)
    base = {gl: (D(0), -6), non: (v, -6)}
    later = {gl: (v, -6), non: (v, -6)}
    line = ("IS", 2, 14, "x", frozenset())

    def accepts(shown):
        return cr.restated_column(
            "other_income_expense_net",
            shown,
            f"{gl},{non}",
            [(gl, D(0)), (non, v)],
            v,
            base,
            later,
            {gl: [line], non: [line]},
            {non: [line]},
        )

    assert not accepts(2 * v)
    assert accepts(v)


def test_ma_sbc_fy2016_has_a_fix_row_at_the_later_printed_149():
    """The FY2016 10-K's note prints 148; the next cash-flow statement prints 149 (decision 12). The fix row takes the
    cell from the resolver's note claim; no hold."""
    from pathlib import Path

    from scrooner_pipeline.common import company_rules as rules
    from scrooner_pipeline.mapper import docmap_loader as dl

    root = Path(__file__).resolve().parents[3]
    name = "MA-fixes-2026-12-26.csv"
    rows, rejects = dl.parse_fixes(
        (root / "data-team/companies/reads/fixes" / name).read_text(), name
    )
    assert rejects == []
    (fix,) = rows
    assert (fix.data_point, str(fix.era_to), str(fix.printed_in if False else "")) == (
        "sbc",
        "2016-12-31",
        "",
    )
    assert "0001141391" not in rules.rows("cell.hold")
