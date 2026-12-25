"""X215/X216/X217 (mixed-vintage causes 1-3, .114): a year without an operating-income line is proven by the pretax calc tree; opex
the own-year elements do not give is built from the column's printed lines; a year whose cell was filled from a later 10-K takes the
whole bridge from that filing. Fixtures are the rows the bridge pass receives (AFL FY2015, AA FY2016, TEX FY2018, CTAS FY2023) with
their face rows."""

import json
import os
import sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all as RA


def _load(name):
    with open(os.path.join(HERE, f"fixture_{name}.json")) as h:
        x = json.load(h)
    for r in x["rows"]:
        r["value"] = None if r["value"] is None else D(r["value"])
    return x["rows"], x["filings"], x["compfacts"]


def _served(rows, y):
    return {
        r["data_point"]: r
        for r in rows
        if r["period_end"] == y
        and r["data_point"] in RA.BRIDGE_DPS
        and r["status"] in RA.BRIDGE_SERVED
        and r["value"] not in (None, "")
    }


def _run(name, y, edit=None):
    rows, filings, comp = _load(name)
    if edit:
        edit(_served(rows, y), filings, comp)
    before = {k: (r["value"], r["accession"]) for k, r in _served(rows, y).items()}
    RA.apply_bridge_vintage(
        RA.apply_interest_incurred_hold(rows, filings), filings, comp
    )
    after = _served(rows, y)
    return before, {k: (r["value"], r["accession"]) for k, r in after.items()}


AFL = ("x215_afl", "2015-12-31")
AA = ("x215_aa", "2016-12-31")
TEX = ("x216_tex", "2018-12-31")
CTAS = ("x217_ctas", "2023-05-31")


def _one_accession(cells):
    return {a for _, a in cells.values()}


def test_insurer_bridge_without_operating_income_is_one_filing():
    before, after = _run(*AFL)
    assert "operating_income" not in after
    assert len(_one_accession(before)) == 2
    assert _one_accession(after) == {"0000004977-18-000054"}
    assert {k: v for k, (v, _) in after.items()} == {
        k: v for k, (v, _) in before.items()
    }


def test_single_step_pretax_and_interest_move_to_the_column_of_other_income():
    before, after = _run(*AA)
    assert len(_one_accession(before)) > 1
    assert _one_accession(after) == {"0001564590-19-004171"}
    assert after["income_before_tax"][0] == D("-162000000")


def test_a_pretax_the_column_calc_tree_does_not_give_moves_nothing():
    def untie(cells, filings, comp):
        a = "0000004977-18-000054"
        parts = comp[a].split("~")
        i = next(i for i, x in enumerate(parts) if x.startswith("Revenues|4|"))
        t, q, v, d = parts[i].split("|")
        parts[i] = "|".join((t, q, str(D(v) + 10000000), d))
        comp[a] = "~".join(parts)

    before, after = _run(*AFL, edit=untie)
    assert after == before


def test_an_element_the_served_cell_does_not_cite_moves_nothing():
    def other_definition(cells, filings, comp):
        r = cells["operating_expenses"]
        r["nodes"] = r["nodes"].replace(
            r["nodes"].split("=")[0], "SomeOtherExpenseTotal", 1
        )

    before, after = _run(*AFL, edit=other_definition)
    assert after == before


def test_opex_is_built_from_the_latest_columns_printed_lines():
    before, after = _run(*TEX)
    assert before["operating_expenses"][0] == D("673500000")
    assert after["operating_expenses"][0] == D("549400000")
    assert _one_accession(after) == {"0000097216-21-000030"}
    assert (
        after["gross_profit"][0] - after["operating_expenses"][0]
        == after["operating_income"][0]
    )


def test_opex_its_own_filing_does_not_build_is_not_rebuilt():
    def other_figure(cells, filings, comp):
        cells["operating_expenses"]["value"] += 1000000

    before, after = _run(*TEX, edit=other_figure)
    assert after == before


def test_a_filled_cell_takes_the_bridge_from_its_filing():
    before, after = _run(*CTAS)
    assert len(_one_accession(before)) == 2
    assert _one_accession(after) == {"0000723254-25-000017"}
    assert {k: v for k, (v, _) in after.items()} == {
        k: v for k, (v, _) in before.items()
    }


def test_a_cell_filled_from_the_next_year_takes_it_when_the_year_after_restates_nothing():
    def filled_next_year(cells, filings, comp):
        cells["gross_profit"]["accession"] = "0000723254-24-000036"

    before, after = _run(*CTAS, edit=filled_next_year)
    assert _one_accession(after) == {"0000723254-24-000036"}


def test_the_next_year_never_brings_a_figure_the_year_after_does_not_print():
    def only_next_year_differs(cells, filings, comp):
        cells["gross_profit"]["accession"] = "0000723254-24-000036"
        a = "0000723254-24-000036"
        # operating income and pretax both 1.0M higher: the column still ties and no identity widens
        for dp in ("operating_income", "income_before_tax"):
            v = f"|4|{cells[dp]['value']:.4f}|"
            assert v in comp[a]
            comp[a] = comp[a].replace(v, f"|4|{cells[dp]['value'] + 1000000:.4f}|")

    before, after = _run(*CTAS, edit=only_next_year_differs)
    assert after == before


def _own_other_income(cells, filings, comp):
    r = cells["other_income_expense_net"]
    r["value"] += 1000000
    r["accession"] = "0000004977-16-000259"
    r["flags"] = "latest_print"


def test_a_changed_other_income_without_operating_income_needs_the_cost_total_tie():
    def top_line_not_revenue(cells, filings, comp):
        _own_other_income(cells, filings, comp)
        for f in filings:
            for k in ("lines", "calc"):
                f[k] = f[k].replace("Revenues", "TotalTopLine")
        for a in comp:
            comp[a] = comp[a].replace("Revenues|", "TotalTopLine|")

    before, after = _run(*AFL, edit=_own_other_income)
    assert (
        after["other_income_expense_net"][0]
        == before["other_income_expense_net"][0] - 1000000
    )
    before, after = _run(*AFL, edit=top_line_not_revenue)
    assert after == before


def test_without_operating_income_a_sign_only_difference_is_not_a_restatement():
    def flipped(cells, filings, comp):
        _own_other_income(cells, filings, comp)
        r = cells["other_income_expense_net"]
        r["value"] = -(r["value"] - 1000000)

    before, after = _run(*AFL, edit=flipped)
    assert after == before
