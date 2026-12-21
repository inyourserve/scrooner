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


def _decide(rows, lines, shown="17719000000", parts=((OLD, "", 1),)):
    src = dc.BundleFactSource({"restate_prints": rows, "face_lines": lines})
    return dc.restate_decisions(
        [("total_debt", "2018", PE, 0, "B0", list(parts), D(shown))], src
    )


RENAMED = [
    _rp(OLD, "17719000000", "B0", "2019-02-20"),
    _rp(OLD, None),
    _rp(NEW, "17719000000"),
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
    # without the filings' face lines the map alone proves nothing: REVIEW stays
    (d,) = _decide(RENAMED, [])
    assert d.severity == "REVIEW" and f"lacks {OLD}" in d.detail
    assert _decide(RENAMED, [BASE_LINE, LATER_LINE]) == []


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
    # different position or no shared calc parent: not the same line
    for other in (
        _line("L1", NEW, label="Long-term debt, net", line=25),
        _line("L1", NEW, label="Long-term debt, net", calc=("Liabilities:1",)),
        _line("L1", NEW, stmt="IS"),
    ):
        assert [d.severity for d in _decide(RENAMED, [BASE_LINE, other])] == ["REVIEW"]


def test_guards_keep_the_review():
    # the old element still prints on the later face: no rename
    assert [
        d.severity
        for d in _decide(RENAMED, [BASE_LINE, LATER_LINE, _line("L1", OLD, line=30)])
    ] == ["REVIEW"]
    # the base filing already printed the new element: two lines, not a rename
    assert [
        d.severity
        for d in _decide(RENAMED, [BASE_LINE, LATER_LINE, _line("B0", NEW, line=30)])
    ] == ["REVIEW"]
    # a pair the map does not hold, even on the same printed line
    rows = [
        _rp("Goodwill", "5", "B0", "2019-02-20"),
        _rp("Goodwill", None),
        _rp("GoodwillNet", "5"),
    ]
    lines = [_line("B0", "Goodwill"), _line("L1", "GoodwillNet")]
    assert [d.severity for d in _decide(rows, lines, "5", (("Goodwill", "", 1),))] == [
        "REVIEW"
    ]


def test_two_parts_never_land_on_one_renamed_line(monkeypatch):
    monkeypatch.setattr(
        teq, "successors", lambda t, eq=None: {"A1": ("N",), "A2": ("N",)}.get(t, ())
    )
    rows = [
        _rp("A1", "3", "B0", "2019-02-20"),
        _rp("A2", "2", "B0", "2019-02-20"),
        _rp("A1", None),
        _rp("A2", None),
        _rp("N", "5"),
    ]
    lines = [
        _line("B0", "A1", "Debt", 5),
        _line("B0", "A2", "Debt", 6),
        _line("L1", "N", "Debt", 5),
    ]
    (d,) = _decide(rows, lines, "5", (("A1", "", 1), ("A2", "", 1)))
    assert d.severity == "REVIEW"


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
