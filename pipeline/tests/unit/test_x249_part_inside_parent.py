"""X249: a component already inside a printed parent line of the same filing is not added again. One decision
(common/debt_perimeter.parts_inside_parents) for the company tag map's sum, the structural resolver and the proof.

FILING-CHECKED fixtures: LSTR 0001193125-22-133032 (R2, R46, R49): served 239,561, the filing's debt is 172,272.
WST 0000105770-23-000012 (R6, R20, R57, R67): served 211,100, the filing's debt is 208,900."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.common import debt_perimeter as dp
from scrooner_pipeline.mapper.company_tag_map import Fact, MapRow, build_cells
from scrooner_pipeline.proof.prove import Claim
from scrooner_pipeline.proof.shown import claim_without_inside_parts

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[3]
        / "data-team"
        / "tags"
        / "line_map"
        / "tools"
    ),
)
import total_debt  # noqa: E402

LSTR_ACC = "0001193125-22-133032"
LSTR_LABELS = {
    "FinanceLeaseLiabilityCurrent": "Current maturities of long-term debt",
    "LiabilitiesCurrent": "Total current liabilities",
    "LongTermDebtAndCapitalLeaseObligations": "Long-term debt, excluding current maturities",
}
LSTR_ARCS = {("LiabilitiesCurrent", "FinanceLeaseLiabilityCurrent")}
LSTR_PARTS = (
    ("FinanceLeaseLiabilityCurrent", Decimal(34983000)),
    ("LongTermDebtAndCapitalLeaseObligations", Decimal(137289000)),
    ("FinanceLeaseLiabilityNoncurrent", Decimal(67289000)),
)
WST_ACC = "0000105770-23-000012"
WST_LABELS = {
    "NotesPayableAndOtherDebtCurrent": "Notes payable and other current debt",
    "LongTermDebtNoncurrent": "Long-term debt",
}


def _parts(rows, labels):
    return [dp.Part(t, v, t in labels) for t, v in rows]


def _sum_without(rows, inside):
    return sum(v for i, (_t, v) in enumerate(rows) if i not in inside)


def test_lstr_noncurrent_finance_lease_is_inside_the_long_term_debt_line():
    inside = dp.parts_inside_parents(
        _parts(LSTR_PARTS, LSTR_LABELS), LSTR_LABELS, LSTR_ARCS
    )
    assert inside == {2: ("element", "LongTermDebtAndCapitalLeaseObligations")}
    assert _sum_without(LSTR_PARTS, inside) == Decimal(172272000)


def test_wst_note_current_portion_is_the_face_current_debt_line():
    rows = (
        ("NotesPayableAndOtherDebtCurrent", Decimal(2200000)),
        ("LongTermDebtNoncurrent", Decimal(206700000)),
        ("LongTermDebtCurrent", Decimal(2200000)),
    )
    inside = dp.parts_inside_parents(_parts(rows, WST_LABELS), WST_LABELS, set())
    assert inside == {2: ("current_portion", "NotesPayableAndOtherDebtCurrent")}
    assert _sum_without(rows, inside) == Decimal(208900000)


@pytest.mark.parametrize(
    ("line", "label"),
    [
        # stated by the label, the element silent
        (
            "LongTermDebtNoncurrent",
            "Long-term debt, including finance lease obligations",
        ),
        ("LongTermDebtNoncurrent", "Long-term debt and capital leases"),
    ],
)
def test_a_line_that_states_the_lease_holds_it(line, label):
    rows = ((line, Decimal(500)), ("FinanceLeaseLiabilityNoncurrent", Decimal(40)))
    inside = dp.parts_inside_parents(_parts(rows, {line: label}), {line: label}, set())
    assert inside == {1: ("label", line)}


def test_a_calc_child_of_another_part_is_inside_it():
    rows = (("DebtCurrent", Decimal(90)), ("CommercialPaper", Decimal(60)))
    labels = {"DebtCurrent": "Short-term debt", "CommercialPaper": "Commercial paper"}
    arcs = {("DebtCurrent", "CommercialPaper")}
    assert dp.parts_inside_parents(_parts(rows, labels), labels, arcs) == {
        1: ("calc_child", "DebtCurrent")
    }


def test_a_note_rollup_putting_current_debt_under_a_noncurrent_line_is_no_evidence():
    # CBRE FY2019: a calc role puts ShortTermBorrowings under LongTermDebtNoncurrent
    rows = (
        ("LongTermDebtNoncurrent", Decimal(1761)),
        ("ShortTermBorrowings", Decimal(981)),
    )
    labels = {
        "LongTermDebtNoncurrent": "Long-term debt, net of current maturities",
        "ShortTermBorrowings": "Short-term borrowings",
    }
    arcs = {("LongTermDebtNoncurrent", "ShortTermBorrowings")}
    assert dp.parts_inside_parents(_parts(rows, labels), labels, arcs) == {}


@pytest.mark.parametrize(
    "case",
    [
        # PBF FY2022: finance leases are their own captions; 'Current debt' does not hold the note current lease
        (
            {
                "LongTermDebtAndCapitalLeaseObligationsCurrent": "Current debt",
                "FinanceLeaseLiabilityNoncurrent": "Long-term finance lease liabilities",
            },
            (
                ("LongTermDebtAndCapitalLeaseObligationsCurrent", 524),
                ("FinanceLeaseLiabilityCurrent", 11),
            ),
            None,
        ),
        # TPCS: the lease has its own caption, though it says neither finance nor capital
        (
            {
                "LongTermDebtAndCapitalLeaseObligationsCurrent": "Current portion of long-term debt",
                "FinanceLeaseLiabilityNoncurrent": "Long-term lease liability",
            },
            (
                ("LongTermDebtAndCapitalLeaseObligationsCurrent", 400),
                ("FinanceLeaseLiabilityCurrent", 59),
            ),
            None,
        ),
        # the filer's location list puts the lease outside the debt lines
        (
            {"LongTermDebtAndCapitalLeaseObligations": "Long-term debt"},
            (
                ("LongTermDebtAndCapitalLeaseObligations", 500),
                ("FinanceLeaseLiabilityNoncurrent", 40),
            ),
            "out",
        ),
        # a line smaller than the lease cannot hold it
        (
            {"LongTermDebtAndCapitalLeaseObligations": "Long-term debt"},
            (
                ("LongTermDebtAndCapitalLeaseObligations", 30),
                ("FinanceLeaseLiabilityNoncurrent", 40),
            ),
            None,
        ),
        # no current debt line (AMZN): the note current portion is printed elsewhere and is added
        (
            {"LongTermDebtNoncurrent": "Long-term debt"},
            (("LongTermDebtNoncurrent", 500), ("LongTermDebtCurrent", 40)),
            None,
        ),
        # a current bank loan is not the current portion of long-term debt
        (
            {"NotesPayableBankCurrent": "Bank loans"},
            (("NotesPayableBankCurrent", 70), ("LongTermDebtCurrent", 40)),
            None,
        ),
    ],
)
def test_no_evidence_the_part_is_still_added(case):
    labels, rows, location = case
    parts = _parts(tuple((t, Decimal(v)) for t, v in rows), labels)
    assert dp.parts_inside_parents(parts, labels, set(), location) == {}


DEBT_ID = 187
INFO = {DEBT_ID: ("total_debt_resolved", "balance_sheet")}
END = date(2022, 3, 26)


def test_company_tag_map_sum_drops_the_contained_lease():
    rows = [
        MapRow("us-gaap", t, "UN", "component", None, DEBT_ID, 1, date(2022, 1, 1), END)
        for t, _v in LSTR_PARTS
    ]
    facts = {
        ("us-gaap", t): {7: Fact(v, i, END, False, 10, LSTR_ACC)}
        for i, (t, v) in enumerate(LSTR_PARTS)
    }
    periods = {7: (END, END, "instant")}
    before, _ = build_cells(rows, facts, INFO, {}, {}, periods)
    after, _ = build_cells(
        rows,
        facts,
        INFO,
        {},
        {},
        periods,
        bs_evidence={LSTR_ACC: (LSTR_LABELS, LSTR_ARCS)},
    )
    assert [c["value"] for c in before] == [Decimal(239561000)]
    assert [c["value"] for c in after] == [Decimal(172272000)]
    assert "X249" in after[0]["serve_note"]


def test_proof_claim_is_judged_without_the_contained_lease():
    claim = Claim(
        "component",
        "UN",
        parts=tuple((1, t) for t, _v in LSTR_PARTS),
        part_stmts=("UN", "UN", "UN"),
    )
    copies = [(LSTR_ACC, v, t) for t, v in LSTR_PARTS]
    reduced, inside = claim_without_inside_parts(
        claim,
        "total_debt_resolved",
        LSTR_ACC,
        copies,
        {LSTR_ACC: (LSTR_LABELS, LSTR_ARCS)},
    )
    assert [t for _s, t in reduced.parts] == [t for t, _v in LSTR_PARTS[:2]]
    assert reduced.part_stmts == ("UN", "UN")
    assert [x[0] for x in inside] == ["FinanceLeaseLiabilityNoncurrent"]
    assert (
        claim_without_inside_parts(claim, "revenue_resolved", LSTR_ACC, copies, {})[0]
        is claim
    )


def test_wst_resolver_total_debt_counts_the_current_portion_once():
    lines = [
        ("Assets", "Total assets", 3000000000),
        (
            "NotesPayableAndOtherDebtCurrent",
            "Notes payable and other current debt",
            2200000,
        ),
        ("LiabilitiesCurrent", "Total current liabilities", 400000000),
        ("LongTermDebtNoncurrent", "Long-term debt", 206700000),
        ("LiabilitiesAndStockholdersEquity", "Total", 3000000000),
    ]
    custom = {"NotesPayableAndOtherDebtCurrent"}
    filing = dict(
        cik="105770",
        a=WST_ACC,
        p="2022-12-31",
        fd="2023-02-21",
        calc="",
        lines="~".join(
            f"BS|6|{i + 1}|{t}|{int(t in custom)}|0||{lb}|{v}"
            for i, (t, lb, v) in enumerate(lines)
        ),
    )
    vals = [
        dict(
            cik="105770",
            a=WST_ACC,
            p="2022-12-31",
            vals="LongTermDebtCurrent|0|2022-12-31|2200000",
        )
    ]
    own = next(r for r in total_debt.run([filing], vals, {}) if r["column"] == "own")
    assert Decimal(own["value"]) == Decimal(208900000)
    assert "X249: LongTermDebtCurrent" in own["flags"]


def test_amp_without_a_statement_in_the_stored_filing_the_lease_is_not_dropped():
    """AMP 2021-12-31 (0000820027-22-000016, filing reads R117/R132): correct 5,196; the 40 finance lease is inside
    long-term debt 2,832. The FSN store holds NO statement of that (no calc arc, no lease word on 'Long-term debt', no
    note rows); only the instance's FinanceLeaseLiability...ExtensibleList says it. So X249 changes nothing here: the
    cell needs that instance evidence (note_lease_inside 'extensible_list'), to be tested with the debt-classes branch."""
    line = "LongTermDebt[ConsolidatedEntities=ConsolidatedEntityExcludingVariableInterestEntitiesVIE]"
    labels = {"LongTermDebt": "Long-term debt", line: "Long-term debt"}
    parts = [
        dp.Part(line, Decimal(2832), True),
        dp.Part("FinanceLeaseLiability", Decimal(40), False),
    ]
    assert dp.parts_inside_parents(parts, labels, set()) == {}
    assert (
        dp.note_lease_inside(
            extensible_list="in", calc_parents=set(), debt_lines={line}
        )
        == "extensible_list"
    )
