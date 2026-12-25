"""X219 (Dhairya 2026-12-25): the bridge may take a note-printed interest or other-income figure from the column filing when its face
prints the line combined or not at all: same filing, undimensioned, same period, the whole identity ties, badged derived:note.
Fixtures: BIIB FY2017 (both interest lines only in the FY2019 10-K's note facts) and XYL FY2016 (the note's 2M interest income is
already inside the other-income line)."""

import json
import os
import sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all as RA

BIIB_B = "0000875045-20-000005"
Y = "2017-12-31"
NOTE = ("InterestExpense", "InvestmentIncomeInterest")


def _load(name="biib"):
    with open(os.path.join(HERE, f"fixture_x219_{name}.json")) as h:
        x = json.load(h)
    for r in x["rows"]:
        r["value"] = None if r["value"] is None else D(r["value"])
    return x["rows"], x["filings"], x["compfacts"]


def _cells(rows, y=Y):
    return {
        r["data_point"]: r
        for r in rows
        if r["period_end"] == y
        and r["data_point"] in RA.BRIDGE_DPS
        and r["status"] in RA.BRIDGE_SERVED
        and r["value"] not in (None, "")
    }


def _run(edit=None, name="biib", y=Y):
    rows, filings, comp = _load(name)
    if edit:
        edit(comp)
    before = {k: (r["value"], r["accession"]) for k, r in _cells(rows, y).items()}
    RA.apply_bridge_vintage(rows, filings, comp)
    cells = _cells(rows, y)
    return before, {k: (r["value"], r["accession"]) for k, r in cells.items()}, cells


def _note_facts(comp, a):
    return [x for x in comp[a].split("~") if x.split("|")[0] in NOTE]


def test_note_interest_lines_join_the_column_and_are_badged():
    before, after, cells = _run()
    assert len({a for _, a in before.values()}) == 2
    assert {a for _, a in after.values()} == {BIIB_B}
    for dp, tag in zip(("interest_expense", "interest_income"), NOTE):
        flags = cells[dp]["flags"].split(";")
        assert f"derived:note {tag}" in flags and "note_only" in flags
        assert f"[NOTE@{BIIB_B}]" in cells[dp]["nodes"]
        assert after[dp][0] == before[dp][0]


def test_a_dimensioned_note_fact_is_refused():
    def dimensioned(comp):
        for x in _note_facts(comp, BIIB_B):
            t, rest = x.split("|", 1)
            comp[BIIB_B] = comp[BIIB_B].replace(x, f"{t}[Segment=Member]|{rest}")

    before, after, _ = _run(dimensioned)
    assert after == before


def test_a_note_fact_of_another_filing_is_refused():
    def elsewhere(comp):
        other = next(a for a in comp if a != BIIB_B)
        moved = _note_facts(comp, BIIB_B)
        comp[BIIB_B] = "~".join(x for x in comp[BIIB_B].split("~") if x not in moved)
        comp[other] = "~".join([comp[other], *moved])

    before, after, _ = _run(elsewhere)
    assert after == before


def test_a_note_figure_that_breaks_the_identity_moves_no_line():
    def off(comp):
        comp[BIIB_B] = comp[BIIB_B].replace(
            "InterestExpense|4|250800000.0000|", "InterestExpense|4|240800000.0000|"
        )

    before, after, _ = _run(off)
    assert after == before


def test_a_note_figure_already_inside_another_line_moves_no_line():
    before, after, _ = _run(name="xyl", y="2016-12-31")
    assert after == before


def test_the_identity_is_judged_even_where_it_was_already_broken():
    v = dict(
        operating_income=D("5345800000"),
        other_income_expense_net=D("-44700000"),
        interest_expense=D("250800000"),
        interest_income=D("78500000"),
        income_before_tax=D("5128800000"),
    )
    taken = ["interest_expense", "interest_income"]
    assert RA._note_ties(v, taken)
    assert not RA._note_ties(dict(v, interest_expense=D("240800000")), taken)


def _released(name, y):
    rows, filings, comp = _load(name)
    RA.apply_bridge_vintage(rows, filings, comp)
    return {r["data_point"]: r for r in rows if r["period_end"] == y}


def _assert_only_interest_expense_is_open(cells, values, accession):
    ie = cells["interest_expense"]
    assert ie["status"] == "combined" and ie["value"] is None
    assert ie["why"].startswith("OPEN: note_tie_failed")
    assert "note_tie_failed" in ie["flags"].split(";")
    for dp, v in values.items():
        assert (cells[dp]["value"], cells[dp]["accession"]) == (D(v), accession), dp


def test_a_failed_note_tie_withholds_only_the_note_cell_hpq():
    """HPQ FY2014-15: the own filings include HPE; .113's continuing-operations figures stay."""
    for name, y, opex, pt in (
        ("hpq", "2014-10-31", "6964000000", "3863000000"),
        ("hpq15", "2015-10-31", "6019000000", "3532000000"),
    ):
        _assert_only_interest_expense_is_open(
            _released(name, y),
            {"operating_expenses": opex, "income_before_tax": pt},
            "0000047217-16-000093",
        )


def test_a_failed_note_tie_withholds_only_the_note_cell_aci():
    cells = _released("aci", "2018-02-28")
    _assert_only_interest_expense_is_open(
        cells,
        {
            "operating_expenses": "16417700000",
            "operating_income": "-56600000",
            "income_before_tax": "-917500000",
        },
        "0001646972-20-000022",
    )


def test_a_note_figure_printed_on_the_face_is_served_as_printed():
    """Dhairya 2026-12-26: the same element and value on a face statement of the column filing is not note-derived; the tie rule
    does not withhold it (NI FY2022, CRS FY2023: 'Interest expense, net' on the income statement)."""
    for name, y, value, accession in (
        ("ni", "2022-12-31", "361600000", "0001111711-25-000008"),
        ("crs", "2023-06-30", "54100000", "0000017843-25-000021"),
    ):
        cell = _released(name, y)["interest_expense"]
        assert (cell["value"], cell["accession"]) == (D(value), accession), name
        flags = cell["flags"].split(";")
        assert "as_printed" in flags, name
        assert not [f for f in flags if f.startswith(("note_", "derived:note"))], name
        assert ".htm:" in cell["nodes"] and "[NOTE" not in cell["nodes"], name


def test_an_equal_number_on_another_face_line_is_not_a_print():
    """HPE FY2018: interest income 104 and the loss from discontinued operations 104 are different facts."""
    cand = dict(parts=[(1, "InvestmentIncomeInterest", D("104"), "NOTE")])
    facts = {"InvestmentIncomeInterest": {D("104")}, "DiscontinuedOperationsLoss": {D("104")}}
    other = [dict(tag="DiscontinuedOperationsLoss", st="IS")]
    assert RA._face_print(cand, facts, other) is None
    same = other + [dict(tag="InvestmentIncomeInterest", st="CF")]
    assert RA._face_print(cand, facts, same) == same[1]
