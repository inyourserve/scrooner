"""ONE tag-equivalence map for the restate check (tag_equivalence.py, data-team/tags/library/tag-equivalence.csv).

Ritwik (run 47564297798, commit a1637b23c): most restate REVIEW findings on PFE, TMO and SCHW were a part tag renamed in a later
filing (TreasuryStockShares -> TreasuryStockCommonShares; TMO 'Long-term Obligations' LongTermDebtAndCapitalLeaseObligations ->
LongTermDebtNoncurrent), so the old print could not be matched to the new one. A map pair is used only when the two filings show
it is the same printed line (same statement and label, or the same calc slot); the old element must be gone from the later face
and the new one absent from the base face. Then the later print decides as for any part: equal -> no finding, different -> FAIL."""

from __future__ import annotations

from decimal import Decimal as D

import psycopg
import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import tag_equivalence as teq
from scrooner_pipeline.mapper import cell_rules as cr

OLD, NEW = "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtNoncurrent"
PE = "2018-12-31"


def _rp(tag, value, later="L1", accepted="2020-02-20"):
    return ("B0", tag, PE, 0, later, accepted, None if value is None else D(value), -6)


def _line(
    acc,
    tag,
    label="Long-term Obligations",
    line=24,
    calc=("LiabilitiesAndStockholdersEquity:1",),
    stmt="BS",
):
    return (acc, tag, stmt, 2, line, label, list(calc))


BASE_LINE = _line("B0", OLD)
LATER_LINE = _line("L1", NEW)


def _stmt_prints(rows, lines):
    """STATEMENT_PRINTS_SQL rows of the later filings: each face line with its value at the date (from the print rows)."""
    val = {(r[4], r[1]): r for r in rows if r[6] is not None}
    return [
        (
            ln[0],
            ln[2],
            PE,
            0,
            ln[1],
            ln[3],
            ln[4],
            ln[5],
            ln[6],
            *val[(ln[0], ln[1])][6:8],
        )
        for ln in lines
        if (ln[0], ln[1]) in val
    ]


def _decide(rows, lines, shown="17719000000", parts=((OLD, "", 1),)):
    src = dc.BundleFactSource(
        {
            "restate_prints": rows,
            "face_lines": lines,
            "statement_prints": _stmt_prints(rows, lines),
        }
    )
    return dc.restate_decisions(
        [("total_debt", "2018", PE, 0, "B0", list(parts), D(shown))], src
    )


RENAMED = [
    _rp(OLD, "17719000000", "B0", "2019-02-20"),
    _rp(OLD, None),
    _rp(NEW, "17719000000"),
]
# the same rename with a different later print: only face evidence makes that a FAIL, else an approver reads it
MOVED = [
    _rp(OLD, "17719000000", "B0", "2019-02-20"),
    _rp(OLD, None),
    _rp(NEW, "17000000000"),
]


def test_map_holds_the_curated_retags_and_the_taxonomy_successors():
    m = teq.load_map()
    assert NEW in m[OLD] and OLD in m[NEW]  # TMO went one way in 2020 and back in 2022
    assert (
        "TreasuryStockCommonShares" in m["TreasuryStockShares"]
    )  # us-gaap 2023 deprecation
    assert (
        "CostOfGoodsAndServicesSold" in m["CostOfGoodsSold"]
    )  # dimension-qualified successor counts by element
    assert all(
        not n.endswith(("Member", "Axis", "Abstract")) for ns in m.values() for n in ns
    )
    assert "Goodwill" not in m


def test_renamed_line_with_the_same_print_settles_the_review():
    # the map successor prints the base filing's own number: the latest print agrees, with or without face lines
    assert _decide(RENAMED, []) == []
    assert _decide(RENAMED, [BASE_LINE, LATER_LINE]) == []
    # a different number on the map successor without the filings' face lines proves nothing: REVIEW stays
    (d,) = _decide(MOVED, [])
    assert d.severity == "REVIEW" and f"lacks {OLD}" in d.detail


def test_renamed_line_with_a_different_print_fails_and_serves_the_new_element():
    rows = [
        _rp(OLD, "17719000000", "B0", "2019-02-20"),
        _rp(OLD, None),
        _rp(NEW, "17000000000"),
    ]
    (d,) = _decide(rows, [BASE_LINE, LATER_LINE])
    assert (d.severity, d.later_acc, d.later, d.used) == (
        "FAIL",
        "L1",
        D("17000000000"),
        ((NEW, 1),),
    )
    assert f"{OLD}=>{NEW}" in d.detail
    # the resolver's authority rule reads the same decision: the copy cites the new element of the later filing
    src = dc.BundleFactSource(
        {"restate_prints": rows, "face_lines": [BASE_LINE, LATER_LINE]}
    )
    (copy,) = cr.authoritative_copies(
        [("total_debt", "2018", PE, 0, "B0", [(OLD, "", 1)], D("17719000000"))], src
    ).values()
    assert copy.used == ((NEW, 1),) and copy.value == D("17000000000")


def test_calc_slot_counts_when_the_label_changed():
    later = _line("L1", NEW, label="Long-term debt, net")
    assert _decide(RENAMED, [BASE_LINE, later]) == []
    assert [d.severity for d in _decide(MOVED, [BASE_LINE, later])] == ["FAIL"]
    # different position or no shared calc parent: not the same line
    for other in (
        _line("L1", NEW, label="Long-term debt, net", line=25),
        _line("L1", NEW, label="Long-term debt, net", calc=("Liabilities:1",)),
        _line("L1", NEW, stmt="IS"),
    ):
        assert [d.severity for d in _decide(MOVED, [BASE_LINE, other])] == ["REVIEW"]


def test_guards_keep_the_review():
    # the old element still prints on the later face: no rename
    assert [
        d.severity
        for d in _decide(MOVED, [BASE_LINE, LATER_LINE, _line("L1", OLD, line=30)])
    ] == ["REVIEW"]
    # the base filing already printed the new element: two lines, not a rename
    assert [
        d.severity
        for d in _decide(MOVED, [BASE_LINE, LATER_LINE, _line("B0", NEW, line=30)])
    ] == ["REVIEW"]
    # a pair the map does not hold, even on the same printed line, printing a different number
    rows = [
        _rp("Goodwill", "5000000", "B0", "2019-02-20"),
        _rp("Goodwill", None),
        _rp("GoodwillNet", "6000000"),
    ]
    lines = [_line("B0", "Goodwill"), _line("L1", "GoodwillNet")]
    assert [
        d.severity for d in _decide(rows, lines, "5000000", (("Goodwill", "", 1),))
    ] == ["REVIEW"]


def test_two_parts_never_land_on_one_renamed_line(monkeypatch):
    monkeypatch.setattr(
        teq, "successors", lambda t, eq=None: {"A1": ("N",), "A2": ("N",)}.get(t, ())
    )
    rows = [
        _rp("A1", "3000000", "B0", "2019-02-20"),
        _rp("A2", "2000000", "B0", "2019-02-20"),
        _rp("A1", None),
        _rp("A2", None),
        _rp("N", "5000000"),
    ]
    lines = [
        _line("B0", "A1", "Debt", 5),
        _line("B0", "A2", "Debt", 6),
        _line("L1", "N", "Debt", 5),
    ]
    (d,) = _decide(rows, lines, "5000000", (("A1", "", 1), ("A2", "", 1)))
    assert d.severity == "REVIEW"


CASH, CASH_R = (
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
)


def test_unmapped_retag_on_the_same_face_line_with_the_same_print_settles():
    # GILD cash 2022 (weekly re-check 2026-12-14): the FY2023 10-K prints 'Cash and cash equivalents' as
    # CashCashEquivalentsRestrictedCash... (no map pair), same balance-sheet line, same 5,412M: the latest print agrees
    rows = [
        _rp(CASH, "5412000000", "B0", "2023-02-20"),
        _rp(CASH, None),
        _rp(CASH_R, "5412000000"),
    ]
    lines = [
        _line("B0", CASH, "Cash and cash equivalents", 3, ("Assets:1",)),
        _line("L1", CASH_R, "Cash and cash equivalents", 3, ("Assets:1",)),
    ]
    assert _decide(rows, lines, "5412000000", ((CASH, "", 1),)) == []
    # the same line printing another number, without a map pair: an approver reads it (never a silent pass or FAIL)
    moved = rows[:2] + [_rp(CASH_R, "5500000000")]
    (d,) = _decide(moved, lines, "5412000000", ((CASH, "", 1),))
    assert d.severity == "REVIEW" and f"lacks {CASH}" in d.detail
    # no same-line evidence (another statement): the later filing does not print the line, nothing restates the cell
    other = lines[:1] + [_line("L1", CASH_R, "Cash and cash equivalents", 40, (), "CF")]
    assert _decide(moved, other, "5412000000", ((CASH, "", 1),)) == []


ISSUED, TREAS = "CommonStockSharesIssued", "TreasuryStockCommonShares"


def test_a_later_filing_that_does_not_print_the_line_hands_over_to_the_next():
    # BMY shares_outstanding 2025: the 2026 10-Qs print the 2025-12-31 balance sheet but no share counts; they are not
    # prints of the cell, so the next later face-column filing decides, and with none left the shown value stands
    parts = ((ISSUED, "", 1), (TREAS, "", -1))
    base = [
        _rp(ISSUED, "2923000000", "B0", "2026-02-10"),
        _rp(TREAS, "887000000", "B0", "2026-02-10"),
    ]
    q3 = [_rp(ISSUED, None, "Q3", "2026-10-30"), _rp(TREAS, None, "Q3", "2026-10-30")]
    assert _decide(base + q3, [], "2036000000", parts) == []
    # an older later filing that does print the line still decides: its different print is the authoritative copy
    q1 = [
        _rp(ISSUED, "2923000000", "Q1", "2026-04-30"),
        _rp(TREAS, "880000000", "Q1", "2026-04-30"),
    ]
    (d,) = _decide(base + q3 + q1, [], "2036000000", parts)
    assert (d.severity, d.later_acc, d.later) == ("FAIL", "Q1", D("2043000000"))
    # a later filing that prints one part with another number while the other part is absent: REVIEW
    half = [
        _rp(ISSUED, "2900000000", "Q3", "2026-10-30"),
        _rp(TREAS, None, "Q3", "2026-10-30"),
    ]
    (d,) = _decide(base + half, [], "2036000000", parts)
    assert (d.severity, d.later_acc) == ("REVIEW", "Q3")


def test_note_part_retagged_without_a_map_pair_keeps_the_face_part_checked():
    # BMY other_income_expense_net 2022: the FY2024 10-K tags interest expense InterestExpenseNonoperating (a note line, no
    # map pair); the face part still prints the same -576M, so the FY2023 10-K's print of both parts decides (equal)
    parts = (("OtherNonoperatingIncomeExpense", "", 1), ("InterestExpense", "", -1))
    rows = [
        _rp("OtherNonoperatingIncomeExpense", "-576000000", "B0", "2023-02-14"),
        _rp("InterestExpense", "1232000000", "B0", "2023-02-14"),
        _rp("OtherNonoperatingIncomeExpense", "-576000000", "K23", "2024-02-13"),
        _rp("InterestExpense", "1232000000", "K23", "2024-02-13"),
        _rp("OtherNonoperatingIncomeExpense", "-576000000", "K24", "2025-02-12"),
        _rp("InterestExpense", None, "K24", "2025-02-12"),
    ]
    assert _decide(rows, [], "-1808000000", parts) == []
    # the face part moved in the filing that lacks the note part: REVIEW, never a skip past it
    moved = rows[:4] + [
        _rp("OtherNonoperatingIncomeExpense", "-600000000", "K24", "2025-02-12"),
        _rp("InterestExpense", None, "K24", "2025-02-12"),
    ]
    (d,) = _decide(moved, [], "-1808000000", parts)
    assert (d.severity, d.later_acc) == ("REVIEW", "K24")


DDA = "DepreciationDepletionAndAmortization"
CFO = ("NetCashProvidedByUsedInOperatingActivities:1",)


def _cf(acc, tag, label, line, calc=CFO):
    return _line(acc, tag, label, line, calc, "CF")


def test_a_line_split_in_a_later_filing_settles_when_its_parts_sum_to_the_print():
    # MRK D&A FY2018: the FY2020 10-K prints 'Amortization' 3,103 + 'Depreciation' 1,416 where the FY2018 10-K printed
    # 'Depreciation and amortization' 4,519 (CF lines 4 and 5, both under operating cash flow)
    rows = [
        _rp(DDA, "4519000000", "B0", "2019-02-27"),
        _rp(DDA, None),
        _rp("AdjustmentForAmortization", "3103000000"),
        _rp("Depreciation", "1416000000"),
    ]
    lines = [
        _cf("B0", DDA, "Depreciation and amortization", 4),
        _cf("L1", "AdjustmentForAmortization", "Amortization", 4),
        _cf("L1", "Depreciation", "Depreciation", 5),
    ]
    assert _decide(rows, lines, "4519000000", ((DDA, "", 1),)) == []
    # the parts do not sum to the print: an approver reads it
    off = rows[:3] + [_rp("Depreciation", "1500000000")]
    assert [d.severity for d in _decide(off, lines, "4519000000", ((DDA, "", 1),))] == [
        "REVIEW"
    ]
    # a next line outside the calc slot, or naming nothing of the base label, is no part of the split
    for other in (
        _cf("L1", "Depreciation", "Depreciation", 5, ("Other:1",)),
        _cf("L1", "Depreciation", "Deferred income taxes", 5),
    ):
        assert [
            d.severity
            for d in _decide(rows, lines[:2] + [other], "4519000000", ((DDA, "", 1),))
        ] == ["REVIEW"]


@pytest.mark.integration
def test_face_lines_sql_feeds_the_rename_end_to_end(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        cid = conn.execute(
            "insert into core.company (cik, company_name) values ('0000000778','T') returning id"
        ).fetchone()[0]

        def tag(t):
            return conn.execute(
                "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2024',false) "
                "on conflict (tag, version) do update set tag=excluded.tag returning id",
                (t,),
            ).fetchone()[0]

        def filing(acc, period, accepted, values, lines, arcs):
            fid = conn.execute(
                "insert into fsn.filing (accession, cik, form, fsn_set, company_id, period, filed, accepted) "
                "values (%s,'0000000778','10-K','t',%s,%s,%s,%s) returning id",
                (acc, cid, period, accepted, accepted + " 10:00+00"),
            ).fetchone()[0]
            for t, ddate, value in values:
                conn.execute(
                    "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, value, dcml) "
                    "values (%s,%s,%s,%s,0,'USD',0,0,'',%s,-6)",
                    (fid, cid, tag(t), ddate, value),
                )
            for t, line, label in lines:
                conn.execute(
                    "insert into fsn.line (filing_id, report, line, stmt, tag_id, plabel) values (%s,2,%s,'BS',%s,%s)",
                    (fid, line, tag(t), label),
                )
            for i, (parent, child) in enumerate(arcs):
                conn.execute(
                    "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) values (%s,1,%s,%s,%s,1)",
                    (fid, i, tag(parent), tag(child)),
                )

        lse = "LiabilitiesAndStockholdersEquity"
        filing(
            "B18",
            PE,
            "2019-02-20",
            [("Assets", PE, 900), (OLD, PE, 17719000000)],
            [("Assets", 10, "Total assets"), (OLD, 24, "Long-term Obligations")],
            [(lse, OLD)],
        )
        filing(
            "L19",
            "2019-12-31",
            "2020-02-20",
            [("Assets", PE, 900), (NEW, PE, 17000000000)],
            [("Assets", 10, "Total assets"), (NEW, 24, "Long-term obligations, net")],
            [(lse, NEW)],
        )
        conn.commit()
        src = dc.SqlFactSource(conn)
        got = sorted(
            (r[0], r[1], r[2], r[4], r[5], sorted(r[6]))
            for r in src.face_lines(["B18", "L19"], [OLD, NEW])
        )
        assert got == [
            ("B18", OLD, "BS", 24, "Long-term Obligations", [f"{lse}:1"]),
            ("L19", NEW, "BS", 24, "Long-term obligations, net", [f"{lse}:1"]),
        ]
        (d,) = dc.restate_decisions(
            [("total_debt", "2018", PE, 0, "B18", [(OLD, "", 1)], D(17719000000))], src
        )
        assert (d.severity, d.later_acc, d.later, d.used) == (
            "FAIL",
            "L19",
            D(17000000000),
            ((NEW, 1),),
        )
