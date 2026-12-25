"""Rule filer_calc_omits_face_line (Dhairya ruling 2026-12-25): a filer's L&SE calc group that leaves out the printed
redeemable / noncontrolling lines is checked against the face-complete sum. Face and figures: AES FY2017 10-K
0000874761-18-000014, balance sheet lines 41-62 (USD millions).
Mutation: each guard of face_gap_tie, apply_face_gaps or mark_face_gaps removed makes a test fail (the SQL filters of
apply_face_gaps in the DB test)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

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


def _refused(face, value=100, row=None, **lines):
    """A 1,000 total whose calc group sums to 900: only a 100 line between liabilities and equity may close it."""
    row = row or _row(total=1000, calc=900)
    return face_gap_tie(row, face, _values({t: value for t in lines}))


def _sheet(*lines, total=LSE):
    """(line, tag) or (line, tag, label, custom) rows of report 2, plus the L&SE total at line 90."""
    out = []
    for n, tag, *rest in lines:
        out.append((2, n, tag, rest[0] if rest else tag, bool(rest and rest[1])))
    return [*out, (2, 90, total, total, False)]


CL, NCL, SE_ = (
    (10, "LiabilitiesCurrent"),
    (30, "LiabilitiesNoncurrent"),
    (60, "StockholdersEquity"),
)
NCI = "MinorityInterest"


def test_a_line_inside_the_liabilities_section_never_completes_the_tie():
    for tag, label, custom in (
        (
            "ObligationToNoncontrollingInterestHolders",
            "Obligation to noncontrolling interest holders",
            True,
        ),
        (
            "MandatorilyRedeemablePreferredStockNoncurrent",
            "Redeemable preferred stock",
            False,
        ),
    ):
        face = _sheet(CL, (20, tag, label, custom), NCL, SE_)
        assert _refused(face, **{tag: 1}) is None
        # the same line after the liabilities section is a mezzanine line
        face = _sheet(CL, NCL, (40, tag, label, custom), SE_)
        assert _refused(face, **{tag: 1}) is not None


def test_the_liabilities_section_ends_at_the_total_or_the_last_liability_child():
    line = (25, "RedeemableNoncontrollingInterestEquityCarryingAmount")
    # the Liabilities total ends the section even when the calc group does not list it
    face = _sheet(CL, line, (28, "Liabilities"), SE_)
    assert _refused(face, **{line[1]: 1}) is None
    # a later liability child ends it too (no printed total)
    debt = CheckRow(
        "BS",
        GROUP,
        False,
        1000 * M,
        900 * M,
        2 * M,
        (*CHILDREN, "LongTermDebtNoncurrent"),
    )
    face = _sheet(CL, line, (30, "LongTermDebtNoncurrent"), SE_)
    assert _refused(face, row=debt, **{line[1]: 1}) is None
    # neither a total nor a liability child printed: nothing says where liabilities end
    face = _sheet(line, SE_, (70, NCI))
    assert _refused(face, **{line[1]: 1}) is None
    # an equity child does not end the section: the NCI printed after it still counts
    face = _sheet(CL, NCL, SE_, (70, NCI))
    assert _refused(face, **{NCI: 1}) is not None


def test_each_row_guard():
    face = _sheet(CL, NCL, (40, NCI), SE_)
    assert _refused(face, **{NCI: 1}) is not None
    ok = _row(total=1000, calc=900)
    ok.ok = True
    assert _refused(face, row=ok, **{NCI: 1}) is None
    assert _refused(face, row=_row(total=1000, calc=900, stmt="IS"), **{NCI: 1}) is None
    for check_id in ("calc:Liabilities:7", "cross_bs_something"):
        assert (
            _refused(
                face, row=_row(total=1000, calc=900, check_id=check_id), **{NCI: 1}
            )
            is None
        )
    for attr in ("lhs", "rhs", "tol"):
        row = _row(total=1000, calc=900)
        setattr(row, attr, None)
        assert _refused(face, row=row, **{NCI: 1}) is None


def test_each_line_guard():
    base = (CL, NCL)
    # no printed L&SE total
    assert _refused(_sheet(*base, (40, NCI), total="SomethingElse"), **{NCI: 1}) is None
    # a line printed after the total, or in another report
    assert _refused([*_sheet(*base), (2, 95, NCI, NCI, False)], **{NCI: 1}) is None
    assert _refused([*_sheet(*base), (3, 40, NCI, NCI, False)], **{NCI: 1}) is None
    # equity and totals never count, whatever their name says
    for tag in (
        "StockholdersEquityAttributableToNoncontrollingInterest",
        "PartnersCapitalAttributableToNoncontrollingInterest",
        "LiabilitiesRedeemableNoncontrollingInterest",
        "RedeemableNoncontrollingInterestIncludingPortionOther",
    ):
        assert _refused(_sheet(*base, (40, tag)), **{tag: 1}) is None
    # an unrelated line is not a mezzanine line, even with a custom label elsewhere
    assert (
        _refused(_sheet(*base, (40, "OtherThing", "Other thing", True)), OtherThing=1)
        is None
    )
    # a custom tag counts on its label; a standard tag never does
    label = "Redeemable shares"
    assert _refused(_sheet(*base, (40, "SharesX", label, True)), SharesX=1) is not None
    assert _refused(_sheet(*base, (40, "SharesX", label, False)), SharesX=1) is None
    # a line without a value in this column is skipped
    face = _sheet(*base, (40, NCI), (50, "TemporaryEquityCarryingAmount"))
    assert _refused(face, **{NCI: 1})["omitted_face_lines"] == {NCI: str(100 * M)}


def test_the_omitted_lines_must_exceed_the_rounding_and_tie_within_it():
    face = _sheet(CL, NCL, (40, NCI), SE_)
    # 3 against a tolerance of 2: inside twice the tolerance, rounding could explain it
    assert face_gap_tie(_row(total=903, calc=900), face, _values({NCI: 3})) is None
    assert face_gap_tie(_row(total=905, calc=900), face, _values({NCI: 5})) is not None
    # off by more than the tolerance
    assert face_gap_tie(_row(total=1003, calc=900), face, _values({NCI: 100})) is None
    assert (
        face_gap_tie(_row(total=1002, calc=900), face, _values({NCI: 100})) is not None
    )


def test_a_line_inside_a_calc_child_or_a_descendant_is_not_added():
    face = _sheet(CL, NCL, (40, NCI), SE_)
    child = CheckRow("BS", GROUP, False, 1000 * M, 900 * M, 2 * M, (*CHILDREN, NCI))
    assert _refused(face, row=child, **{NCI: 1}) is None
    assert (
        face_gap_tie(_row(total=1000, calc=900), face, _values({NCI: 100}), {NCI})
        is None
    )


def test_the_reason_is_recorded_only_where_the_cell_belongs_to_the_column():
    checks = ids.load_filing_checks(_Cur(), 1696)
    unrelated = _proof("cash_and_equivalents_resolved", 1, "I", D16, "Cash")
    stated = _proof(
        "current_liabilities_resolved", 5277, "I", D16, "LiabilitiesCurrent"
    )
    stated.reason_text = "earlier note"
    open_ = _proof("current_liabilities_resolved", 5277, "I", D16, "LiabilitiesCurrent")
    open_.verdict = DISAGREE
    ids.mark_face_gaps([unrelated, stated, open_], checks)
    assert "filer_calc_omits_face_line" not in unrelated.checks
    assert stated.reason_text == "earlier note" and open_.reason_text in (None, "")
    assert "filer_calc_omits_face_line" in stated.checks


def test_no_failed_total_row_means_no_further_query():
    cur = _Cur()
    cur.results = [
        [
            (ACC, D16, 0, "BS", GROUP, True, 1 * M, 1 * M, 2 * M, []),
            (ACC, D16, 0, "BS", "calc:Liabilities:1", False, 9 * M, 1 * M, 2 * M, []),
        ]
    ]
    assert ids.load_filing_checks(cur, 1)[(ACC, D16, 0)][
        0
    ].ok  # a second fetchall would raise


_DDL = """
drop schema if exists fsn cascade;
create schema fsn;
create table fsn.filing (id bigint primary key, accession text, company_id bigint);
create table fsn.tag (id bigint primary key, tag text, version text);
create table fsn.line (filing_id bigint, report int, line int, stmt text, tag_id bigint, plabel text, inpth boolean);
create table fsn.value (filing_id bigint, tag_id bigint, ddate date, qtrs int, dim_id bigint, uom text, coreg text,
    value numeric, iprx int);
create table fsn.calc_arc (filing_id bigint, parent_tag_id bigint, child_tag_id bigint);
create table fsn.filing_check (filing_id bigint, stmt text, ddate date, qtrs int, check_id text, ok boolean,
    lhs numeric, rhs numeric, tol numeric, detail jsonb);
"""


@pytest.mark.integration
@pytest.mark.parametrize(
    "stmt,inpth,qtrs,dim,uom,coreg,version,tied",
    [
        ("BS", False, 0, 0, "USD", "", "us-gaap/2017", True),
        (
            "IS",
            False,
            0,
            0,
            "USD",
            "",
            "us-gaap/2017",
            False,
        ),  # not a balance sheet line
        ("BS", True, 0, 0, "USD", "", "us-gaap/2017", False),  # parenthetical
        ("BS", False, 4, 0, "USD", "", "us-gaap/2017", False),  # a duration value
        ("BS", False, 0, 7, "USD", "", "us-gaap/2017", False),  # a member value
        ("BS", False, 0, 0, "EUR", "", "us-gaap/2017", False),
        ("BS", False, 0, 0, "USD", "Sub", "us-gaap/2017", False),  # a co-registrant
        (
            "BS",
            False,
            0,
            0,
            "USD",
            "",
            "0000000000-18-000001",
            True,
        ),  # custom tag: counts on its label
    ],
)
def test_the_database_reads_only_the_face_column(
    isolated_database_url, stmt, inpth, qtrs, dim, uom, coreg, version, tied
):
    import psycopg

    custom = not version.startswith("us-gaap/")
    mezz = "SharesX" if custom else NCI
    with psycopg.connect(isolated_database_url) as c:
        c.execute(_DDL)
        c.execute("insert into fsn.filing values (1, %s, 5)", (ACC,))
        tags = ["LiabilitiesCurrent", "StockholdersEquity", mezz, LSE]
        for i, tag in enumerate(tags, 1):
            v = version if tag == mezz else "us-gaap/2017"
            c.execute("insert into fsn.tag values (%s,%s,%s)", (i, tag, v))
        for i, tag in enumerate(tags, 1):
            line = (stmt, inpth) if tag == mezz else ("BS", False)
            label = "Redeemable shares" if tag == mezz else tag
            c.execute(
                "insert into fsn.line values (1,2,%s,%s,%s,%s,%s)",
                (i * 10 if tag != mezz else 25, line[0], i, label, line[1]),
            )
        c.execute(
            "insert into fsn.value values (1,3,%s,%s,%s,%s,%s,100,0)",
            (D16, qtrs, dim, uom, coreg),
        )
        c.execute(
            "insert into fsn.filing_check values (1,'BS',%s,0,%s,false,1000,900,2,"
            """'{"children": [["LiabilitiesCurrent",1],["StockholdersEquity",1]]}')""",
            (D16, GROUP),
        )
        rows = ids.load_filing_checks(c, 5)[(ACC, D16, 0)]
        assert rows[0].ok is tied
        if not tied:
            return
        # the same line two calc levels below a child is already inside the sum: the walk must find it
        c.execute("insert into fsn.tag values (9, 'Subtotal', 'us-gaap/2017')")
        c.execute("insert into fsn.calc_arc values (1, 2, 9), (1, 9, 3)")
        assert ids.load_filing_checks(c, 5)[(ACC, D16, 0)][0].ok is False
