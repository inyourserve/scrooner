"""X251: a debt line printed on a 10-Q's own balance sheet is a total_debt component of that period, although the
year-end 10-Ks the company's map was built from print no such line (a revolver that is zero at year end).

FILING-CHECKED fixtures (.runs/2026-12-26-cacc-dks-debt-read.md): DKS 0001089063-15-000086 R4 served 6,052, filing
348,452; 0001089063-18-000069 R4 served 63,953, filing 344,053."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.common import debt_perimeter as dp
from scrooner_pipeline.mapper.company_tag_map import Fact, MapRow, build_cells
from scrooner_pipeline.proof.prove import Claim
from scrooner_pipeline.proof.shown import claim_with_interim_face_debt

CUR = "LongTermDebtAndCapitalLeaseObligationsCurrent"
NON = "LongTermDebtAndCapitalLeaseObligations"
REV = "LongTermLineOfCredit"
LABELS = {
    CUR: "Current portion of other long-term debt and leasing obligations",
    REV: "Revolving credit borrowings",
    NON: "Other long-term debt and leasing obligations",
    "AccountsPayableCurrent": "Accounts payable",
    "LiabilitiesCurrent": "Total current liabilities",
    "Liabilities": "Total liabilities",
}
ARCS = {
    ("Liabilities", "LiabilitiesCurrent"),
    ("LiabilitiesCurrent", CUR),
    ("LiabilitiesCurrent", "AccountsPayableCurrent"),
    ("Liabilities", REV),
    ("Liabilities", NON),
}
DEBT_ID = 187
INFO = {DEBT_ID: ("total_debt_resolved", "balance_sheet")}

CASES = [
    ("0001089063-15-000086", date(2015, 10, 31), 575000, 342400000, 5477000, 348452000),
    ("0001089063-18-000069", date(2018, 5, 5), 5184000, 280100000, 58769000, 344053000),
]


def _column(end, cur, rev, non):
    ddate = date(end.year, 10, 31) if end.month == 10 else date(2018, 4, 30)
    values = {CUR: cur, REV: rev, NON: non, "AccountsPayableCurrent": 900000000}
    return {(t, ddate): Decimal(v) for t, v in values.items()}


@pytest.mark.parametrize(("acc", "end", "cur", "rev", "non", "total"), CASES)
def test_company_tag_map_sum_takes_the_revolver_the_10q_prints(
    acc, end, cur, rev, non, total
):
    rows = [
        MapRow(
            "us-gaap", t, "BS", "component", None, DEBT_ID, 1, date(2015, 2, 1), None
        )
        for t in (CUR, NON)
    ]
    facts = {
        ("us-gaap", CUR): {7: Fact(Decimal(cur), 1, end, False, 10, acc)},
        ("us-gaap", NON): {7: Fact(Decimal(non), 2, end, False, 10, acc)},
    }
    periods = {7: (end, end, "instant")}
    before, _ = build_cells(rows, facts, INFO, {}, {}, periods)
    after, stats = build_cells(
        rows,
        facts,
        INFO,
        {},
        {},
        periods,
        interim_face={acc: (LABELS, ARCS, _column(end, cur, rev, non))},
        interim_facts={(acc, REV, end): (3, Decimal(rev))},
    )
    assert [c["value"] for c in before] == [Decimal(cur + non)]
    assert [c["value"] for c in after] == [Decimal(total)]
    assert after[0]["source_fact_ids"] == [1, 2, 3]
    assert "X251" in after[0]["serve_note"]
    # a printed line with no authoritative fact: the sum would be known short, so the cell is held
    held, stats = build_cells(
        rows,
        facts,
        INFO,
        {},
        {},
        periods,
        interim_face={acc: (LABELS, ARCS, _column(end, cur, rev, non))},
    )
    assert held == []
    assert [h["reason"] for h in stats["held"]] == [
        "component_without_authoritative_fact"
    ]


@pytest.mark.parametrize(("acc", "end", "cur", "rev", "non", "total"), CASES)
def test_proof_claim_holds_the_revolver(acc, end, cur, rev, non, total):
    claim = Claim(
        "component", "BS", parts=((1, CUR), (1, NON)), part_stmts=("BS", "BS")
    )
    evidence = {acc: (LABELS, ARCS, _column(end, cur, rev, non))}
    got, added = claim_with_interim_face_debt(
        claim, "total_debt_resolved", acc, end, evidence
    )
    assert added == (REV,)
    assert got.parts == ((1, CUR), (1, NON), (1, REV))
    assert got.part_stmts == ("BS", "BS", "BS")
    # not a 10-Q (no evidence), or another data point: unchanged
    assert (
        claim_with_interim_face_debt(claim, "total_debt_resolved", acc, end, {})[0]
        is claim
    )
    assert (
        claim_with_interim_face_debt(claim, "revenue_resolved", acc, end, evidence)[0]
        is claim
    )


def _lines(claimed, labels, arcs, values):
    return dp.face_debt_lines_outside_claim(
        claimed, labels, arcs, {t: Decimal(v) for t, v in values.items()}
    )


VALUES = {CUR: 575, REV: 342400, NON: 5477, "AccountsPayableCurrent": 900}


def test_only_the_missed_debt_line_is_added():
    assert _lines([CUR, NON], LABELS, ARCS, VALUES) == [REV]
    assert _lines([CUR, NON, REV], LABELS, ARCS, VALUES) == []
    assert _lines([CUR, NON], LABELS, ARCS, {**VALUES, REV: 0}) == []


@pytest.mark.parametrize(
    ("claimed", "labels", "arcs"),
    [
        # no calc tree: the structure does not say the line is a liability
        ([CUR, NON], LABELS, set()),
        # the claim holds a note total the balance sheet does not print: it may already hold the line
        (["LongTermDebt"], LABELS, ARCS),
        ([CUR, "DebtInstrumentCarryingAmount"], LABELS, ARCS),
        # the line sits under a claimed subtotal
        ([NON, "LiabilitiesCurrent"], LABELS, ARCS | {("LiabilitiesCurrent", REV)}),
        # not a debt caption
        ([CUR, NON], {**LABELS, REV: "Accrued revolving program costs"}, ARCS),
        ([CUR, NON], {**LABELS, REV: "Interest payable on debt"}, ARCS),
        # an asset-side line
        ([CUR, NON], LABELS, {a for a in ARCS if a[1] != REV} | {("Assets", REV)}),
    ],
)
def test_no_structural_evidence_nothing_is_added(claimed, labels, arcs):
    assert _lines(claimed, labels, arcs, VALUES) == []


@pytest.mark.parametrize(
    ("tag", "label", "parent"),
    [
        # temporary and permanent equity carrying debt words (population check 2026-12-26)
        (
            "TemporaryEquityCarryingAmountAttributableToParent",
            "Redeemable convertible notes",
            "LiabilitiesAndStockholdersEquity",
        ),
        (
            "ConvertibleDebtEquity",
            "Redeemable convertible notes",
            "LiabilitiesAndStockholdersEquity",
        ),
        (
            "AccumulatedOtherComprehensiveIncomeLossNetOfTax",
            "Net unrealized debt securities gains",
            "StockholdersEquity",
        ),
        (
            "CustomReserve",
            "Net unrealized debt securities gains",
            "LiabilitiesAndStockholdersEquity",
        ),
    ],
)
def test_an_equity_line_with_a_debt_word_is_not_debt(tag, label, parent):
    labels = {**LABELS, tag: label}
    arcs = ARCS | {
        ("LiabilitiesAndStockholdersEquity", "StockholdersEquity"),
        (parent, tag),
    }
    assert _lines([CUR, NON], labels, arcs, {**VALUES, tag: 5}) == [REV]


def test_a_line_added_straight_into_total_liabilities_and_equity_counts():
    arcs = {a for a in ARCS if a[1] != REV} | {
        ("LiabilitiesAndStockholdersEquity", REV)
    }
    assert _lines([CUR, NON], LABELS, arcs, VALUES) == [REV]


def test_a_deposit_taker_is_left_alone():
    assert _lines([CUR, NON], {**LABELS, "Deposits": "Deposits"}, ARCS, VALUES) == []


@pytest.mark.parametrize(
    ("tag", "label"),
    [
        # trade payables and derivatives are not debt lines (population check 2026-12-26)
        ("CustomTradeAndNotes", "Accounts and notes payable"),
        ("AccountsPayableAndNotesPayableCurrent", "Notes payable and trade"),
        ("DerivativeLiabilitiesCurrent", "Crypto asset borrowings"),
    ],
)
def test_trade_payables_and_derivatives_are_not_debt_lines(tag, label):
    labels = {**LABELS, tag: label}
    arcs = ARCS | {("LiabilitiesCurrent", tag)}
    assert _lines([CUR, NON], labels, arcs, {**VALUES, tag: 5}) == [REV]
