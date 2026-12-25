"""Rule filer_calc_omits_face_line (Dhairya ruling 2026-12-25): a filer's L&SE calc group that leaves out the printed
redeemable / noncontrolling lines is checked against the face-complete sum. Face and figures: AES FY2017 10-K
0000874761-18-000014, balance sheet lines 41-62 (USD millions).
Mutation: each guard of face_gap_tie, apply_face_gaps or mark_face_gaps removed makes a test fail."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.common.filer_calc_lift import CheckRow, face_gap_tie
from scrooner_pipeline.proof import identities as ids
from scrooner_pipeline.proof.prove import DISAGREE, PROVEN, Proof, Shown
from scrooner_pipeline.proof.rules import rules_used

ACC, US, M = "0000874761-18-000014", "us-gaap/2017", Decimal(1_000_000)
LSE = "LiabilitiesAndStockholdersEquity"
GROUP = f"calc:{LSE}:7"
CHILDREN = ("LiabilitiesCurrent", "LiabilitiesNoncurrent", "StockholdersEquity")
REDEEMABLE = "RedeemableNoncontrollingInterestEquityCarryingAmount"
FACE = [
    (2, 41, "LiabilitiesCurrent"),
    (2, 47, "OtherLiabilitiesNoncurrent"),
    (2, 49, "LiabilitiesNoncurrent"),
    (2, 50, "CommitmentsAndContingencies"),
    (2, 51, REDEEMABLE),
    (2, 58, "TreasuryStockValue"),
    (2, 59, "StockholdersEquity"),
    (2, 60, "MinorityInterest"),
    (2, 61, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    (2, 62, LSE),
]
FY16 = {  # 2016-12-31 column: 36,124 = 5,277 + 24,365 + 2,794 + 782 + 2,906
    "LiabilitiesCurrent": 5277,
    "OtherLiabilitiesNoncurrent": 2327,
    "LiabilitiesNoncurrent": 24365,
    REDEEMABLE: 782,
    "TreasuryStockValue": 1904,
    "StockholdersEquity": 2794,
    "MinorityInterest": 2906,
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 5700,
    LSE: 36124,
}
D16, D17 = date(2016, 12, 31), date(2017, 12, 31)


def _row(total=36124, calc=32436, stmt="BS", check_id=GROUP) -> CheckRow:
    return CheckRow(stmt, check_id, False, total * M, calc * M, 2 * M, CHILDREN)


def _face(extra=()):
    return [(r, n, t, t, False) for r, n, t in FACE] + list(extra)


def _values(col=FY16):
    return lambda t: None if t not in col else col[t] * M


def test_the_residual_equals_the_printed_mezzanine_and_nci_lines():
    found = face_gap_tie(_row(), _face(), _values())
    assert found["omitted_face_lines"] == {
        REDEEMABLE: str(782 * M),
        "MinorityInterest": str(2906 * M),
    }


def test_a_residual_that_needs_a_non_face_line_stays_failed():
    # 3,688 + 2,327: adding a liability sub-line (or anything not between liabilities and equity) would tie
    assert face_gap_tie(_row(total=36124 + 2327), _face(), _values()) is None
    # ties only with an amount the balance sheet does not print (a footnote's 14)
    assert face_gap_tie(_row(total=36124 + 14), _face(), _values()) is None
    # only one of the two printed lines: the face-complete sum does not tie
    assert face_gap_tie(_row(total=36124 - 2906), _face(), _values()) is None


def test_a_line_already_inside_a_child_is_not_added_twice():
    assert face_gap_tie(_row(), _face(), _values(), {"MinorityInterest"}) is None


def test_only_the_balance_sheet_total_group_is_judged():
    ni = CheckRow(
        "IS", "is_ni_total_minus_nci_eq_parent", False, -1161 * M, -1175 * M, 2 * M
    )
    assert (
        face_gap_tie(ni, _face(), _values()) is None
    )  # FY2017 net income: the 14M gap stays failed
    other = _row(check_id="calc:Liabilities:7")
    assert face_gap_tie(other, _face(), _values()) is None


class _Cur:
    """load_filing_checks reads, in order: check rows, face lines, values, calc arcs."""

    def __init__(self):
        fail = [
            ["LiabilitiesCurrent", 1],
            ["LiabilitiesNoncurrent", 1],
            ["StockholdersEquity", 1],
        ]
        checks = []
        for d, total, calc in ((D16, 36124, 32436), (D17, 33112, 29895)):
            checks.append(
                (ACC, d, 0, "BS", GROUP, False, total * M, calc * M, 2 * M, fail)
            )
        ni = (
            ACC,
            D17,
            4,
            "IS",
            "is_ni_total_minus_nci_eq_parent",
            False,
            -1161 * M,
            -1175 * M,
            2 * M,
            None,
        )
        checks.append(ni)
        fy17 = {
            REDEEMABLE: 837,
            "MinorityInterest": 2380,
            "StockholdersEquity": 2465,
            LSE: 33112,
        }
        values = [
            (ACC, t, d, v * M)
            for d, col in ((D16, FY16), (D17, fy17))
            for t, v in col.items()
        ]
        face = [(ACC, r, n, t, t, US) for r, n, t in FACE]
        arcs = [(ACC, "StockholdersEquity", "TreasuryStockValue")]
        self.results = [checks, face, values, arcs]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self

    def execute(self, *_a, **_k):
        return self

    def fetchall(self):
        return self.results.pop(0)


def _proof(name, value, grain, end, tag) -> Proof:
    start = end if grain == "I" else date(end.year, 1, 1)
    s = Shown(1696, name, grain, start, end, value * M, (tag,), ACC, (1,))
    return Proof(shown=s, verdict=PROVEN)


def test_aes_current_liabilities_2016_and_equity_2017_are_proven_and_say_why():
    checks = ids.load_filing_checks(_Cur(), 1696)
    bs16, bs17 = checks[(ACC, D16, 0)][0], checks[(ACC, D17, 0)][0]
    assert bs16.ok and bs17.ok
    # the authority pool reads the same rows (shown.check_failed): the FY2017 10-K is no longer excluded
    assert (
        ids.failing_unlifted([bs16], "current_liabilities", ("LiabilitiesCurrent",))
        == []
    )
    cl = _proof("current_liabilities_resolved", 5277, "I", D16, "LiabilitiesCurrent")
    eq = _proof("stockholders_equity_resolved", 2465, "I", D17, "StockholdersEquity")
    ni = _proof("net_income_resolved", -1161, "FY", D17, "NetIncomeLoss")
    ids.apply_identities([cl, eq, ni], checks=checks)
    for p in (cl, eq):
        assert p.verdict == PROVEN and p.reason_code is None
        assert p.reason_text.startswith("filer_calc_omits_face_line:")
        assert rules_used(p.shown, p.checks)["filer_calc_omits_face_line"] == 1
    # FY2017 net income: 14M of redeemable-stock share is on no balance-sheet line; the IS check stays failed
    assert (ni.verdict, ni.reason_code) == (DISAGREE, "filer_arithmetic_fails")
    assert "filer_calc_omits_face_line" not in ni.checks
