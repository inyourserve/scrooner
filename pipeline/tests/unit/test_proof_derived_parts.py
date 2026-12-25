"""Rule derived_parts (proof/derived_parts.py): a derived FY or instant cell is PROVEN from parts one filing proves,
with exact Decimal arithmetic; anything else stays UNCHECKED with the reason (census 2026-12-22: 13,302 badged derived
cells never reached PROVEN because prove_derived reaches quarters only). Also: the scoped write rewrites a stored row
that judged another value (the 96 PROVEN-but-different cells), and the export keeps a proven derived cell's parts."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from scrooner_pipeline.proof import derived_parts as dp
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.prove import DISAGREE, PROVEN, UNCHECKED, Proof, Shown
from scrooner_pipeline.proof.rules import RULES, rules_used

A = "0001628280-23-013665"
B = "0001628280-24-016229"
FY_START, FY_END = date(2022, 1, 1), date(2022, 12, 31)
M = 1_000_000


def filing(adsh, filed, values, stmts, form="10-K"):
    s = FilingStructure(adsh, "0001874315", form, filed, FY_END)
    for i, (tag, stmt) in enumerate(stmts.items()):
        s.pre.append(PreLine(2, i, stmt, tag, "us-gaap/2022", tag, False))
    for (tag, qtrs), v in values.items():
        u = (
            "shares"
            if tag in ("CommonStockSharesIssued", "TreasuryStockShares")
            else "USD"
        )
        s.num[(tag, FY_END, qtrs)].append(
            NumValue(tag, "us-gaap/2022", FY_END, qtrs, u, Decimal(v), -3)
        )
    return s


def cell(name, value, grain="FY", verdict=PROVEN, acc=A, tag=None) -> Proof:
    start = FY_START if grain == "FY" else FY_END
    sh = Shown(
        1,
        name,
        grain,
        start,
        FY_END,
        Decimal(value),
        (tag,) if tag else (),
        acc,
        (1,) if acc else (),
    )
    return Proof(
        sh,
        verdict,
        position_accession=acc if verdict == PROVEN else None,
        position_tag=tag,
    )


def derived(name, value, grain="FY") -> Proof:
    start = FY_START if grain == "FY" else FY_END
    sh = Shown(1, name, grain, start, FY_END, Decimal(value), (), None, ())
    return Proof(sh, UNCHECKED, reason_text="no FSN structure for the shown accession")


GP_FILING = {("Revenues", 4): 6012 * M, ("CostOfRevenue", 4): 3284 * M}
GP_STMTS = {"Revenues": "IS", "CostOfRevenue": "IS"}


def gp_inputs(rev_acc=A, cor_acc=A, cor_verdict=PROVEN):
    return [
        cell("revenue_sanity_resolved", 6012 * M, acc=rev_acc, tag="Revenues"),
        cell(
            "cost_of_revenue_resolved",
            3284 * M,
            verdict=cor_verdict,
            acc=cor_acc,
            tag="CostOfRevenue",
        ),
    ]


@pytest.mark.unit
def test_gross_profit_proven_from_two_proven_cells_of_one_filing():
    gp = derived("gross_profit_resolved", 2728 * M)
    n = dp.apply_derived_parts(
        gp_inputs() + [gp], {A: filing(A, date(2023, 3, 1), GP_FILING, GP_STMTS)}
    )
    assert (n, gp.verdict, gp.position_accession, gp.position_value) == (
        1,
        PROVEN,
        A,
        Decimal(2728 * M),
    )
    assert gp.reason_code is None and gp.position_is_expected_line is True
    chk = gp.checks["derived_parts"]
    assert chk["status"] == "pass" and [x["part"] for x in chk["parts"]] == [
        "revenue",
        "cost_of_revenue",
    ]
    assert (
        rules_used(gp.shown, gp.checks)["derived_parts"]
        == RULES["derived_parts"].version
    )


@pytest.mark.unit
def test_arithmetic_is_exact_no_slack():
    # one unit off: the filer's precision (-3) would allow it; the rule does not (both sides are the same printed numbers)
    gp = derived("gross_profit_resolved", 2728 * M + 1)
    assert (
        dp.apply_derived_parts(
            gp_inputs() + [gp], {A: filing(A, date(2023, 3, 1), GP_FILING, GP_STMTS)}
        )
        == 0
    )
    assert gp.verdict == UNCHECKED and gp.reason_code is None
    assert (
        gp.reason_text.startswith(dp.DIFFERS)
        and gp.checks["derived_parts"]["status"] == "differ"
    )


@pytest.mark.unit
def test_part_not_proven_leaves_the_cell_unchecked_with_the_reason():
    gp = derived("gross_profit_resolved", 2728 * M)
    proofs = gp_inputs(cor_verdict=DISAGREE) + [gp]
    assert (
        dp.apply_derived_parts(
            proofs, {A: filing(A, date(2023, 3, 1), GP_FILING, GP_STMTS)}
        )
        == 0
    )
    assert gp.verdict == UNCHECKED and gp.reason_text.startswith(dp.UNPROVEN)
    assert "cost_of_revenue is DISAGREE" in gp.reason_text


@pytest.mark.unit
def test_parts_from_two_filings_need_one_filing_printing_both():
    # revenue proven in B (a later 10-K), cost of revenue in A: proven only when B prints the same cost of revenue
    fa = filing(
        A, date(2023, 3, 1), {("CostOfRevenue", 4): 3284 * M}, {"CostOfRevenue": "IS"}
    )
    gp = derived("gross_profit_resolved", 2728 * M)
    fb_without = filing(
        B, date(2024, 3, 1), {("Revenues", 4): 6012 * M}, {"Revenues": "IS"}
    )
    assert (
        dp.apply_derived_parts(gp_inputs(rev_acc=B) + [gp], {A: fa, B: fb_without}) == 0
    )
    assert gp.verdict == UNCHECKED
    gp2 = derived("gross_profit_resolved", 2728 * M)
    fb = filing(B, date(2024, 3, 1), GP_FILING, GP_STMTS)
    assert dp.apply_derived_parts(gp_inputs(rev_acc=B) + [gp2], {A: fa, B: fb}) == 1
    assert (gp2.verdict, gp2.position_accession) == (PROVEN, B)


@pytest.mark.unit
def test_host_filing_must_print_the_same_value():
    # B prints a recast cost of revenue (3,300 vs the 3,284 proven in A): B is no host for the A value
    fa = filing(
        A, date(2023, 3, 1), {("CostOfRevenue", 4): 3284 * M}, {"CostOfRevenue": "IS"}
    )
    fb = filing(
        B,
        date(2024, 3, 1),
        {("Revenues", 4): 6012 * M, ("CostOfRevenue", 4): 3300 * M},
        GP_STMTS,
    )
    gp = derived("gross_profit_resolved", 2728 * M)
    assert dp.apply_derived_parts(gp_inputs(rev_acc=B) + [gp], {A: fa, B: fb}) == 0
    assert gp.verdict == UNCHECKED and "does not print" in gp.reason_text


@pytest.mark.unit
def test_shares_outstanding_issued_less_treasury_from_one_filing():
    so = derived("shares_outstanding_resolved", 34_715_621, grain="I")
    ta = cell("total_assets_resolved", 100 * M, grain="I", tag="Assets")
    st = filing(
        A,
        date(2023, 3, 1),
        {
            ("Assets", 0): 100 * M,
            ("CommonStockSharesIssued", 0): 45_000_000,
            ("TreasuryStockShares", 0): 10_284_379,
        },
        {"Assets": "BS"},
    )
    assert dp.apply_derived_parts([ta, so], {A: st}) == 1
    assert so.verdict == PROVEN
    assert [(x["sign"], x["part"]) for x in so.checks["derived_parts"]["parts"]] == [
        (1, "CommonStockSharesIssued"),
        (-1, "TreasuryStockShares"),
    ]


EQ_VALS = {
    ("Assets", 0): 100_000 * M,
    (
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        0,
    ): 25_000 * M,
    ("MinorityInterest", 0): 716 * M,
}
EQ_INCL = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


@pytest.mark.unit
def test_parent_equity_pair_needs_face_lines():
    ta = cell("total_assets_resolved", 100_000 * M, grain="I", tag="Assets")
    se = derived("stockholders_equity_resolved", 24_284 * M, grain="I")
    assert (
        dp.apply_derived_parts(
            [ta, se], {A: filing(A, date(2023, 3, 1), EQ_VALS, {"Assets": "BS"})}
        )
        == 0
    )
    assert se.verdict == UNCHECKED and "prints no undimensioned" in se.reason_text
    se2 = derived("stockholders_equity_resolved", 24_284 * M, grain="I")
    face = filing(
        A,
        date(2023, 3, 1),
        EQ_VALS,
        {"Assets": "BS", EQ_INCL: "BS", "MinorityInterest": "BS"},
    )
    assert dp.apply_derived_parts([ta, se2], {A: face}) == 1 and se2.verdict == PROVEN


@pytest.mark.unit
def test_money_element_in_a_note_is_no_part():
    # the NCI line is presented only in a note (stmt UN), not on a face statement: the pair is not proven
    ta = cell("total_assets_resolved", 100_000 * M, grain="I", tag="Assets")
    se = derived("stockholders_equity_resolved", 24_284 * M, grain="I")
    st = filing(
        A,
        date(2023, 3, 1),
        EQ_VALS,
        {"Assets": "BS", EQ_INCL: "BS", "MinorityInterest": "UN"},
    )
    assert dp.apply_derived_parts([ta, se], {A: st}) == 0 and se.verdict == UNCHECKED


@pytest.mark.unit
def test_total_liabilities_through_the_mappers_c2():
    ta = cell("total_assets_resolved", 22_536 * M, grain="I", tag="Assets")
    se = cell(
        "stockholders_equity_resolved", 9_812 * M, grain="I", tag="StockholdersEquity"
    )
    vals = {
        ("Assets", 0): 22_536 * M,
        ("LiabilitiesAndStockholdersEquity", 0): 22_536 * M,
        ("StockholdersEquity", 0): 9_812 * M,
    }
    tl = derived("total_liabilities_resolved", 12_724 * M, grain="I")
    st = filing(
        A,
        date(2023, 3, 1),
        vals,
        {
            "Assets": "BS",
            "LiabilitiesAndStockholdersEquity": "BS",
            "StockholdersEquity": "BS",
        },
    )
    assert dp.apply_derived_parts([ta, se, tl], {A: st}) == 1
    assert (
        tl.verdict == PROVEN and "L&SE" in tl.checks["derived_parts"]["parts"][0]["how"]
    )
    # L&SE not printed on the face: not proven
    tl2 = derived("total_liabilities_resolved", 12_724 * M, grain="I")
    st2 = filing(
        A, date(2023, 3, 1), vals, {"Assets": "BS", "StockholdersEquity": "BS"}
    )
    assert (
        dp.apply_derived_parts([ta, se, tl2], {A: st2}) == 0
        and tl2.verdict == UNCHECKED
    )


@pytest.mark.unit
def test_selection_skips_printed_cells_quarters_and_other_data_points():
    printed = cell(
        "gross_profit_resolved", 5, verdict=UNCHECKED, acc=A, tag="GrossProfit"
    )
    q = Shown(
        1,
        "gross_profit_resolved",
        "Q",
        FY_START,
        date(2022, 3, 31),
        Decimal(5),
        (),
        None,
        (),
    )
    other = derived("operating_expenses_resolved", 5)
    assert (
        not dp.selects(printed.shown)
        and not dp.selects(q)
        and not dp.selects(other.shown)
    )
    assert dp.selects(derived("gross_profit_resolved", 5).shown)
    # the rule's applies predicate selects the stored cells it can change (rule-scoped re-prove)
    assert "derived_parts" in rules_used(
        derived("total_liabilities_resolved", 1, grain="I").shown, {}
    )
    assert "derived_parts" not in rules_used(printed.shown, {})


@pytest.mark.unit
def test_derived_family_concepts_are_loaded():
    # 2,135 shown shares_outstanding cells had no proof row: their concept has no claim row, so load_shown never loaded it
    from scrooner_pipeline.proof.shown import stated_family_concepts

    seen: list = []

    class Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, _sql, params):
            seen.append(params)

        def fetchall(self):
            return [("shares_outstanding_resolved",)]

    class Conn:
        def cursor(self):
            return Cur()

    assert stated_family_concepts(Conn(), 75) == {"shares_outstanding_resolved"}
    assert dp.DERIVED_NOT_PRINTED_FAMILY in seen[0][1]


@pytest.mark.unit
def test_scoped_write_rewrites_a_row_that_judged_another_value():
    # the PROVEN cells whose proof value differs from the shown value (census 2026-12-22): VZ parent equity was PROVEN
    # for the including-NCI 60,537 on 2026-11-29; the resolver serves the derived 60,514 since 2026-12-07. The rules did
    # not move, so the rule-scoped write kept the old verdict on a value no longer shown.
    from scrooner_pipeline.proof.prove import DETECTOR_VERSION
    from scrooner_pipeline.proof.runner import scope_proofs

    fresh = cell(
        "stockholders_equity_resolved", 60_514 * M, grain="I", tag="StockholdersEquity"
    )
    same = cell("total_assets_resolved", 100 * M, grain="I", tag="Assets")

    class Conn:
        def execute(self, *_a, **_k):
            return self

        def fetchall(self):
            return [
                (
                    1,
                    "stockholders_equity_resolved",
                    "I",
                    FY_END,
                    FY_END,
                    DETECTOR_VERSION,
                    {"rules": rules_used(fresh.shown, fresh.checks)},
                    Decimal(60_537 * M),
                    A,
                    fresh.verdict,
                    fresh.reason_code,
                ),
                (
                    2,
                    "total_assets_resolved",
                    "I",
                    FY_END,
                    FY_END,
                    DETECTOR_VERSION,
                    {"rules": rules_used(same.shown, same.checks)},
                    Decimal(100 * M),
                    A,
                    same.verdict,
                    same.reason_code,
                ),
            ]

    to_write, _stamps, kept, why = scope_proofs(Conn(), 1, [fresh, same])
    assert [p.shown.data_point_name for p in to_write] == [
        "stockholders_equity_resolved"
    ]
    assert kept == 1 and why["shown_value_changed"] == 1


@pytest.mark.unit
def test_coverage_keeps_a_proven_derived_cell_on_its_derivation_path():
    # the proof row of a derived cell has no tag and no accession; the export must still state its parts and filing (a
    # derived badge without parts is opened), as it did while the proof left the cell UNCHECKED
    from scrooner_pipeline.mapper import top100_coverage as tc

    def row(dp_name, value, cls, family="", tag="", acc=A, page="R4"):
        return {
            "company_id": 1,
            "data_point": dp_name,
            "fiscal_year": 2022,
            "period_end": "2022-12-31",
            "class": cls,
            "reason_code": "",
            "shown_value": str(value),
            "_shown_acc": acc,
            "_family": family,
            "tag": tag,
            "accession": acc,
            "r_page": page,
            "parts": "",
            "evidence": "",
        }

    gp = row("gross_profit", 2728, "PROVEN", family=tc.DERIVED_FAMILY, acc="", page="")
    rows = [
        row("revenue", 6012, "PROVEN", tag="Revenues"),
        row("cost_of_revenue", 3284, "PROVEN", tag="CostOfRevenue"),
        gp,
    ]
    tc.resolve_derived(rows)
    assert gp["class"] == "DERIVED" and gp["accession"] == A
    assert gp["parts"] == f"Revenues=6012@{A}#R4;-CostOfRevenue=3284@{A}#R4"
