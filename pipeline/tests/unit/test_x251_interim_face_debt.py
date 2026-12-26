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
from scrooner_pipeline.mapper.top100_coverage import proof_perimeter, with_perimeter
from scrooner_pipeline.proof.prove import Claim
from scrooner_pipeline.proof.shown import (
    claim_with_chapter11,
    claim_with_interim_face_debt,
    perimeter_names,
)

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


# --- Chapter 11 (doc 02 e0e3dfa60) and the perimeter badge (doc 02 VIE ruling) ---------------------------------------

LSTC = "LiabilitiesSubjectToCompromise"
DIP = "DebtorInPossessionFinancingBorrowingsOutstanding"
# WFRD 10-Q 0001603923-19-000095, 2019-09-30 (FILING-CHECKED, .runs/2026-12-26-x249-x251-verify.md)
WFRD_LABELS = {
    "DebtCurrent": "Short-term borrowings and current portion of long-term debt",
    "LongTermDebtAndCapitalLeaseObligations": "Long-term debt",
    DIP: "Outstanding borrowings",
    "Liabilities": "Total liabilities not subject to compromise",
    LSTC: "Liabilities subject to compromise",
}
WFRD = {
    "DebtCurrent": 320,
    "LongTermDebtAndCapitalLeaseObligations": 59,
    DIP: 1386,
    LSTC: 7634,
    "LiabilitiesSubjectToCompromiseDebtAndAccruedInterest": 7634,
}
# EXE 10-K FY2020: the LSTC note states the debt alone
EXE = {
    "LongTermDebtCurrent": 1929,
    LSTC: 8643,
    "LiabilitiesSubjecttoCompromiseDebt": 7166,
}


def _dec(values):
    return {t: Decimal(v) for t, v in values.items()}


def test_wfrd_q3_2019_debt_subject_to_compromise_is_not_itemized():
    claimed = ["DebtCurrent", "LongTermDebtAndCapitalLeaseObligations", DIP]
    assert dp.chapter11_debt(claimed, WFRD_LABELS, _dec(WFRD)) == ("hold", [])
    # not in Chapter 11 (balance 0, or only the 'not subject to compromise' total): the rule does not apply
    assert dp.chapter11_debt(claimed, WFRD_LABELS, _dec({**WFRD, LSTC: 0}))[0] == "none"


def test_exe_fy2020_itemized_debt_is_added_with_dip():
    labels = {
        "DebtCurrent": "Current debt",
        DIP: "DIP borrowings",
        LSTC: "Liabilities subject to compromise",
    }
    state, add = dp.chapter11_debt(["DebtCurrent"], labels, _dec({**EXE, DIP: 100}))
    assert (state, add) == ("add", [DIP, "LiabilitiesSubjecttoCompromiseDebt"])
    # a claimed figure off the face may already hold the compromised debt: held, never added twice
    assert (
        dp.chapter11_debt(["DebtInstrumentCarryingAmount"], labels, _dec(EXE))[0]
        == "hold"
    )
    # two debt-only totals that disagree: held
    two = {
        **EXE,
        "LiabilitiesSubjectToCompromiseDebtExcludingDebtIssuanceCostsAndDiscountPremium": 9000,
    }
    assert dp.chapter11_debt(["LongTermDebtCurrent"], labels, _dec(two))[0] == "hold"


@pytest.mark.parametrize(
    ("form_end", "values", "want"),
    [
        (date(2019, 9, 30), WFRD, None),
        (date(2020, 12, 31), EXE, 9095),
    ],
)
def test_company_tag_map_chapter11(form_end, values, want):
    tag = next(iter(values))
    rows = [
        MapRow(
            "us-gaap", tag, "BS", "component", None, DEBT_ID, 1, date(2015, 2, 1), None
        )
    ]
    facts = {
        ("us-gaap", tag): {7: Fact(Decimal(values[tag]), 1, form_end, False, 10, "a")}
    }
    elem = "LiabilitiesSubjecttoCompromiseDebt"
    labels = {t: WFRD_LABELS.get(t, t) for t in (tag, LSTC)}
    ev = {"a": (labels, {(t, form_end): Decimal(v) for t, v in values.items()}, set())}
    cells, stats = build_cells(
        rows,
        facts,
        INFO,
        {},
        {},
        {7: (form_end, form_end, "instant")},
        debt_ev=ev,
        interim_facts={("a", elem, form_end): (2, Decimal(values.get(elem, 0)))},
    )
    if want is None:
        assert cells == []
        assert [h["reason"] for h in stats["held"]] == ["lstc_debt_unitemized"]
    else:
        assert [c["value"] for c in cells] == [Decimal(want)]


def test_proof_chapter11_holds_wfrd_and_adds_exe():
    claim = Claim("component", "BS", parts=((1, "DebtCurrent"),), part_stmts=("BS",))
    end = date(2019, 9, 30)
    ev = {"a": (WFRD_LABELS, {(t, end): Decimal(v) for t, v in WFRD.items()}, set())}
    assert claim_with_chapter11(claim, "total_debt_resolved", "a", end, ev) == (
        claim,
        True,
        (),
    )
    end = date(2020, 12, 31)
    ev = {
        "a": (
            {"DebtCurrent": "Current debt", LSTC: "Liabilities subject to compromise"},
            {(t, end): Decimal(v) for t, v in EXE.items()},
            set(),
        )
    }
    got, held, added = claim_with_chapter11(claim, "total_debt_resolved", "a", end, ev)
    assert (held, added) == (False, ("LiabilitiesSubjecttoCompromiseDebt",))
    assert got.parts[-1] == (
        1,
        "LiabilitiesSubjecttoCompromiseDebt",
    ) and got.part_stmts == ("BS", "NOTE")
    assert perimeter_names(got, "a", end, ev, (), added) == (dp.CHAPTER11_BADGE_NAME,)


def test_an_absent_mapped_part_evidenced_zero_does_not_stop_the_face_line():
    acc, end, cur, rev, non, total = CASES[0]
    claim = Claim(
        "component", "BS", parts=((1, CUR), (1, NON), (1, "ShortTermBorrowings"))
    )
    ev = {acc: (LABELS, ARCS, _column(end, cur, rev, non))}
    assert claim_with_interim_face_debt(claim, "total_debt", acc, end, ev)[1] == ()
    got, added = claim_with_interim_face_debt(
        claim, "total_debt", acc, end, ev, ("ShortTermBorrowings",)
    )
    assert added == (REV,) and got.parts[-1] == (1, REV)


@pytest.mark.parametrize(
    ("tag", "label", "hit", "name"),
    [
        (
            "LongTermDebtOfConsolidatedInvestmentProducts",
            "Debt of CIP",
            False,
            "Debt of CIP",
        ),
        (
            "LongTermDebtNoncurrent",
            "LONG-TERM DEBT (Note 9) ($657 and $624 related to Altus VIE)",
            False,
            "LONG-TERM DEBT of consolidated variable interest entities",
        ),
        (
            "LongTermDebt",
            "Long-term debt",
            True,
            "Long-term debt of consolidated variable interest entities",
        ),
        ("LongTermDebt", "Long-term debt", False, None),
        ("LongTermDebt", "Long-term debt (excluding VIE debt)", False, None),
    ],
)
def test_vie_and_cip_debt_is_named_for_the_badge(tag, label, hit, name):
    assert dp.vie_names([tag], {tag: label}, {tag} if hit else set()) == (
        [name] if name else []
    )


def test_the_perimeter_badge_reaches_the_shown_cell():
    checks = {"perimeter_badge": {"badge": "perimeter:includes Debt of CIP"}}
    assert with_perimeter(
        "derived:sum(printed debt lines)+finance_leases", proof_perimeter(checks)
    ) == ("perimeter:includes Debt of CIP")
    assert (
        with_perimeter("perimeter:includes A", "perimeter:includes B")
        == "perimeter:includes A + B"
    )
    assert with_perimeter(None, "perimeter:includes B") is None
    assert with_perimeter("as_printed", proof_perimeter({})) == "as_printed"
