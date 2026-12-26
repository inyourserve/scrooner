"""X255: the authority sum of a component claim (proof/shown.py) takes each part's sign from the winning filing
(proof/filing_signs.py, the X244 reader), never from company_tag_map. Values: KIDS FY2024 (0001425450-25-000015), GBTG
FY2021 (0001820872-24-000005), BIIB FY2015 (0000875045-18-000005), MAN FY2023 (the X244 fixture)."""

from __future__ import annotations

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import structural_loader as sl
from scrooner_pipeline.proof import shown as sh
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine

from tests.unit.test_cell_proof_claims_db import FY_END, _world

D = Decimal
OI_DP = "other_income_expense_net"
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
GBTG_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"

KIDS_PARTS = (
    (1, PRETAX),
    (-1, "OperatingIncomeLoss"),
    (-1, "InterestExpenseNonoperating"),
)
KIDS_VALUES = {
    PRETAX: "-41929",
    "OperatingIncomeLoss": "-35010",
    "InterestExpenseNonoperating": "2621",
}
KIDS_CALC = {
    PRETAX: {"OperatingIncomeLoss": 1, "NonoperatingIncomeExpense": 1},
    "NonoperatingIncomeExpense": {
        "InterestExpenseNonoperating": -1,
        "OtherNonoperatingIncomeExpense": 1,
    },
}

# a narrow "other" line used as the base of "total minus interest": map sum = the served value, no filing sign for
# interest, so no sum at all (the base ruling itself is the second part of X255)
NARROW = {
    "GBTG": (
        ((1, "OtherNonoperatingIncomeExpense"), (1, "InterestExpense"), (-1, "InvestmentIncomeInterest")),
        {"OtherNonoperatingIncomeExpense": "8", "InterestExpense": "53", "InvestmentIncomeInterest": "1"},
        {GBTG_PRETAX: {"OperatingIncomeLoss": 1, "InvestmentIncomeInterest": 1, "InterestExpense": -1,
                       "GainsLossesOnExtinguishmentOfDebt": 1, "OtherNonoperatingIncomeExpense": 1}},
        "60",
    ),
    "BIIB": (
        ((1, "OtherNonoperatingIncomeExpense"), (1, "InterestExpense"), (-1, "InvestmentIncomeInterest")),
        {"OtherNonoperatingIncomeExpense": "-13.8", "InterestExpense": "95.5", "InvestmentIncomeInterest": "22.1"},
        {PRETAX: {"OperatingIncomeLoss": 1, "NonoperatingIncomeExpense": 1},
         "NonoperatingIncomeExpense": {"InvestmentIncomeInterest": 1, "InterestExpense": -1,
                                       "OtherNonoperatingIncomeExpense": 1}},
        "59.6",
    ),
}  # fmt: skip


def _st(adsh, calc, values=(), end=FY_END):
    st = FilingStructure(adsh, "1", "10-K", None, end)
    for parent, children in calc.items():
        for child, weight in children.items():
            st.calc_children[parent].append((child, weight < 0))
            st.calc_parents[child].add(parent)
    for tag, v in dict(values).items():
        st.num[(tag, end, 4)].append(
            NumValue(tag, "us-gaap/2024", end, 4, "USD", D(v), -3)
        )
    return st


def _total_of(structures, ref="ref", ref_values=(), dp=OI_DP):
    return sh.filing_total_of(
        structures.get,
        dp,
        FY_END,
        4,
        ref,
        {t: D(v) for t, v in dict(ref_values).items()},
        {},
    )


def _authority(parts, values, total_of, acc="w"):
    copies = [(acc, D(v), t) for t, v in values.items()]
    return sh.component_sum_authority(
        copies, parts, {acc: date(2025, 2, 20)}, total_of=total_of
    )


def test_the_filing_sign_wins_over_the_map_sign():
    """KIDS FY2024: the map takes interest expense OUT of pretax - OI (-9,540); the filing adds it back (-4,298)."""
    total_of = _total_of({"w": _st("w", KIDS_CALC)})
    assert sum(s * D(KIDS_VALUES[t]) for s, t in KIDS_PARTS) == D("-9540")
    assert _authority(KIDS_PARTS, KIDS_VALUES, total_of) == ("w", D("-4298"))


def test_a_sign_flipped_between_filings_is_no_restatement():
    """MAN FY2023: the later 10-K prints interest expense -79.7 where the original printed 79.7; each filing's own arcs."""
    fix = json.loads(
        (
            Path(__file__).parents[1] / "fixtures/sign_vintage/man_other_income.json"
        ).read_text()
    )
    parts = tuple((s, t) for t, s in fix["component_signs"].items())
    original, later = "0000950170-24-016399", "0001193125-26-064113"
    values = {
        acc: {t: by[acc] for t, by in fix["facts"]["2023"].items()}
        for acc in (original, later)
    }
    totals = {}
    for acc in (original, later):
        st = _st(acc, fix["calc"][acc])
        total_of = _total_of({acc: st}, ref=original, ref_values=values[original])
        totals[acc] = _authority(parts, values[acc], total_of, acc)[1]
    assert totals[original] == D("-4400000")
    # the later 10-K gives interest no sign; same magnitudes, so it restates nothing (the map sum read -163.8M)
    assert totals[later] is None
    assert sum(s * D(values[later][t]) for s, t in parts) == D("-163800000")


@pytest.mark.parametrize("who", sorted(NARROW))
def test_a_narrow_base_gets_no_sum_at_all(who):
    """GBTG / BIIB: interest has no claimed total holding it, so the filing signs nothing for it. Neither the map sum
    (the wrong served value) nor a re-signed sum is offered."""
    parts, values, calc, served = NARROW[who]
    assert sum(s * D(values[t]) for s, t in parts) == D(served)
    total_of = _total_of({"w": _st("w", calc)}, ref="w", ref_values=values)
    assert _authority(parts, values, total_of) == ("w", None)


def test_a_moved_part_the_filing_cannot_sign_disagrees():
    parts, values, calc, served = NARROW["GBTG"]
    ref = dict(values, InterestExpense="50")
    total_of = _total_of({"w": _st("w", calc)}, ref_values=ref)
    win = _authority(parts, values, total_of)
    assert win == ("w", sh.UNSIGNED)
    disagreeing, unsigned, auth = sh.judge_sum(win, D(served), 0, {}, "ref")
    assert disagreeing == [] and [a for a, _v in unsigned] == ["w"] and auth == {"w"}


def test_a_filing_the_store_does_not_hold_never_falls_back_to_the_map_sign():
    total_of = _total_of({}, ref_values=KIDS_VALUES)
    assert _authority(KIDS_PARTS, KIDS_VALUES, total_of) == ("w", None)
    moved = dict(KIDS_VALUES, InterestExpenseNonoperating="9")
    assert _authority(KIDS_PARTS, moved, total_of) == ("w", sh.UNSIGNED)


def test_a_printed_total_of_exactly_the_parts_wins():
    """Neither part is signed by an anchor tree of its own; the filing prints their total."""
    calc = {"CostsAndExpenses": {"CostOfRevenue": 1, "OperatingExpenses": 1}}
    st = _st("w", calc, {"CostsAndExpenses": "101"})
    parts = ((1, "CostOfRevenue"), (-1, "OperatingExpenses"))
    values = {"CostOfRevenue": "60", "OperatingExpenses": "40"}
    total_of = _total_of({"w": st}, dp="operating_expenses")
    assert _authority(parts, values, total_of) == ("w", D("101"))


def test_judge_sum_compares_the_signed_total_with_the_shown_value():
    assert sh.judge_sum(("w", D("-4298")), D("-9540"), 0, {}, "w") == (
        [("w", "-4298")],
        [],
        {"w"},
    )
    assert sh.judge_sum(("w", D("-4298")), D("-4298"), 0, {}, "w") == ([], [], {"w"})
    assert sh.judge_sum(None, D(1), 0, {}, "w") == ([], [], set())


LATER = "0000000031-27-000001"


@pytest.mark.integration
def test_load_shown_signs_the_authority_sum_from_the_fsn_filing(isolated_database_url):
    """The map subtracts G&A; the restating 10-K's calc arcs add it: the authority reads 9,900, not 1,900."""
    case = dict(
        name="sga_expense",
        stmt="IS",
        rows=[
            ("component", "IS", "SellingAndMarketingExpense", 1),
            ("component", "IS", "GeneralAndAdministrativeExpense", -1),
        ],
        facts=[
            ("SellingAndMarketingExpense", "6000000000"),
            ("GeneralAndAdministrativeExpense", "4000000000"),
        ],
        kind="duration",
    )
    with psycopg.connect(isolated_database_url) as conn:
        cid = _world(conn, "0000000961", case, "2000000000")
        pid = conn.execute(
            "select id from core.period where company_id=%s and end_date=%s and start_date=%s",
            (cid, FY_END, date(2024, 1, 1)),
        ).fetchone()[0]
        lf = conn.execute(
            "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report, is_amendment) "
            "values (%s,%s,'10-K','2027-02-20','2026-12-31',false) returning id",
            (cid, LATER),
        ).fetchone()[0]
        for tag, value in (
            ("SellingAndMarketingExpense", "5900000000"),
            ("GeneralAndAdministrativeExpense", "4000000000"),
        ):
            conn.execute(
                "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, "
                "is_authoritative, raw_object_id) select %s, c.id, u.id, %s, %s, %s, false, "
                "(select max(id) from raw.sec_companyfacts) from core.concept c, core.unit u "
                "where c.tag=%s and u.unit_name='usd'",
                (cid, pid, lf, value, tag),
            )
        for prio, tag in enumerate(
            ("SellingAndMarketingExpense", "GeneralAndAdministrativeExpense"), 1
        ):
            conn.execute(
                "insert into analytics.concept_mapping (canonical_concept_id, concept_id, priority, confidence) "
                "select cc.id, c.id, %s, 'approved' from analytics.canonical_concept cc, core.concept c "
                "where cc.name='sga_expense' and c.tag=%s",
                (prio, tag),
            )
        fid = conn.execute(
            "insert into fsn.filing (accession, company_id, cik, form, fsn_set) "
            "values (%s,%s,'0000000961','10-K','s') returning id",
            (LATER, cid),
        ).fetchone()[0]
        tag_id = {}
        for tag in (
            "OperatingExpenses",
            "SellingAndMarketingExpense",
            "GeneralAndAdministrativeExpense",
        ):
            tag_id[tag] = conn.execute(
                "insert into fsn.tag (tag, version) values (%s,'us-gaap/2026') returning id",
                (tag,),
            ).fetchone()[0]
        for arc, child in enumerate(
            ("SellingAndMarketingExpense", "GeneralAndAdministrativeExpense")
        ):
            conn.execute(
                "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
                "values (%s,1,%s,%s,%s,1)",
                (fid, arc, tag_id["OperatingExpenses"], tag_id[child]),
            )
        # a filing row with neither lines nor values is not held
        conn.execute(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) "
            "values (%s,%s,%s,%s,4,'USD',0,5900000000)",
            (fid, cid, tag_id["SellingAndMarketingExpense"], FY_END),
        )
        conn.commit()
        cells = [
            c
            for c in sh.load_shown(conn, cid, floor=date(2015, 1, 1))
            if c.data_point_name == "sga_expense"
        ]
    assert len(cells) == 1
    assert cells[0].copies_disagree == ((LATER, "9900000000.0000"),) or cells[
        0
    ].copies_disagree == ((LATER, "9900000000"),), cells[0].copies_disagree


# ---- the SERVED sum (mapper/company_tag_map.build_cells)

FY = {10: (date(2024, 1, 1), FY_END, "duration")}


def _served(parts, values, structures, calc_of=None, concept=OI_DP):
    rows = [
        ctm.MapRow("us-gaap", t, "IS", "component", None, 1, s, date(2015, 1, 1), None)
        for s, t in parts
    ]
    facts = {
        ("us-gaap", t): {
            10: ctm.Fact(D(values[t]), i, FY_END, False, 1, "w", date(2025, 2, 20))
        }
        for i, (_s, t) in enumerate(parts)
    }
    arcs = {
        acc: {(p, c) for p, cs in st.calc_children.items() for c, _n in cs}
        for acc, st in (calc_of or structures).items()
    }
    return ctm.build_cells(
        rows,
        facts,
        {1: (concept, "income_statement")},
        arcs,
        periods=FY,
        sum_of=ctm.filing_sum_of(structures.get),
    )


def _face(st, tags):
    for i, tag in enumerate(tags):
        st.pre.append(PreLine(2, i, "IS", tag, "us-gaap/2024", tag, False))
    return st


# synthetic (no real filing): two expense lines under one total; the map row for the second carries the wrong sign
COST_PARTS = (
    (1, "SellingAndMarketingExpense"),
    (-1, "GeneralAndAdministrativeExpense"),
)
COST_VALUES = {
    "SellingAndMarketingExpense": "600",
    "GeneralAndAdministrativeExpense": "400",
}
COST_CALC = {"CostOfRevenue": dict.fromkeys(COST_VALUES, 1)}


def test_a_served_sum_takes_the_filing_sign_not_the_map_sign():
    st = _face(_st("w", COST_CALC), COST_VALUES)
    cells, stats = _served(
        COST_PARTS, COST_VALUES, {"w": st}, concept="cost_of_revenue"
    )
    assert [c["value"] for c in cells] == [D("1000")], stats["held"]


@pytest.mark.parametrize("who", sorted(NARROW))
def test_a_sum_the_filing_cannot_sign_stays_served_and_unproven(who):
    """GBTG / BIIB through build_cells: no sign for interest, no printed total of the parts: served as mapped, counted
    unsigned (the proof leaves it UNCHECKED)."""
    parts, values, calc, served = NARROW[who]
    cells, stats = _served(parts, values, {"w": _face(_st("w", calc), values)})
    assert [c["value"] for c in cells] == [D(served)] and stats["unsigned_sums"] == 1


def test_a_filing_not_in_the_store_leaves_the_sum_served_and_unproven():
    cells, stats = _served(
        COST_PARTS,
        COST_VALUES,
        {},
        calc_of={"w": _st("w", COST_CALC)},
        concept="cost_of_revenue",
    )
    assert [c["value"] for c in cells] == [D("200")] and stats["unsigned_sums"] == 1


@pytest.mark.parametrize("printed,held", [("1000", True), ("200", False)])
def test_an_unsigned_sum_is_held_only_when_it_misses_a_printed_total(printed, held):
    """synthetic: a filer-specific total (no known direction) of exactly the two parts."""
    calc = {"SegmentCostTotal": dict.fromkeys(COST_VALUES, 1)}
    st = _face(_st("w", calc, {"SegmentCostTotal": printed}), COST_VALUES)
    cells, stats = _served(
        COST_PARTS, COST_VALUES, {"w": st}, concept="cost_of_revenue"
    )
    assert [h["reason"] for h in stats["held"]] == ([ctm.UNTIED] if held else [])
    assert len(cells) == (0 if held else 1)


# synthetic MSFT type: operating expenses proven by the face tie (gross profit - opex = operating income), no calc arcs
OPEX_LINES = {
    "GrossProfit": "1000",
    "ResearchAndDevelopmentExpense": "100",
    "SellingAndMarketingExpense": "200",
    "GeneralAndAdministrativeExpense": "50",
    "OperatingIncomeLoss": "650",
}


@pytest.mark.parametrize("operating_income,served", [("650", True), ("600", False)])
def test_a_face_tie_opex_with_no_calc_arcs_stays_served_and_unproven(
    operating_income, served
):
    lines = dict(OPEX_LINES, OperatingIncomeLoss=operating_income)
    concepts = {
        1: ("operating_expenses", "income_statement"),
        2: ("gross_profit", "income_statement"),
        3: ("operating_income", "income_statement"),
    }
    own = {"GrossProfit": 2, "OperatingIncomeLoss": 3}
    rows = [
        ctm.MapRow("us-gaap", t, "IS", "concept" if t in own else "component", own.get(t),
                   None if t in own else 1, 1, date(2015, 1, 1), None)
        for t in lines
    ]  # fmt: skip
    facts = {
        ("us-gaap", t): {
            10: ctm.Fact(D(v), i, FY_END, False, 1, "w", date(2025, 2, 20))
        }
        for i, (t, v) in enumerate(lines.items())
    }
    st = _face(_st("w", {}), lines)
    cells, stats = ctm.build_cells(
        rows, facts, concepts, {}, periods=FY, sum_of=ctm.filing_sum_of({"w": st}.get)
    )
    opex = [c["value"] for c in cells if c["canonical_concept_id"] == 1]
    assert opex == ([D("350")] if served else []), stats["held"]
    assert stats["unsigned_sums"] == 1


KIDS_BAND = [
    (11, "OperatingIncomeLoss", "0", "totalLabel", "Operating loss", "-35010000.0000"),
    (13, "InterestExpenseNonoperating", "0", "terseLabel", "Interest expense (income), net", "2621000.0000"),
    (14, "GainsLossesOnExtinguishmentOfDebt", "1", "negatedLabel", "Loss on early extinguishment of debt", "-3230000.0000"),
    (16, "OtherNonoperatingIncomeExpense", "1", "negatedLabel", "Other expense (income)", "-1068000.0000"),
    (18, PRETAX, "0", "totalLabel", "Net loss before income taxes", "-41929000.0000"),
]  # fmt: skip


def test_kids_fy2024_the_current_resolver_adds_the_interest_expense_back():
    """KIDS FY2024 R5: pretax -41,929 - operating loss -35,010 + interest expense 2,621 = -4,298 (the served claim, built
    before X169, read -9,540)."""
    tools = Path(__file__).parents[3] / "data-team/tags/line_map/tools"
    sys.path.insert(0, str(tools))
    import resolve_all

    filing = {
        "cik": "0001425450",
        "a": "0001425450-25-000015",
        "p": "2024-12-31",
        "fd": "2025-03-05",
        "fcik": "0001425450",
        "cpv": "",
        "calc": "",
        "lines": "~".join(f"IS|5|{n}|{t}|0|{neg}|{role}|{lb}|{v}" for n, t, neg, role, lb, v in KIDS_BAND),
    }  # fmt: skip
    base = dict(
        cik="0001425450", accession=filing["a"], column="own", source="own", flags=""
    )
    rows = [
        dict(base, data_point="other_income_expense_net", status="not_presented", value=None, nodes="", why=""),
        dict(base, data_point="operating_income", status="mapped", value="-35010000",
             nodes="OperatingIncomeLoss=-35010000 [R5.htm:11]"),
        dict(base, data_point="income_before_tax", status="mapped", value="-41929000",
             nodes=f"{PRETAX}=-41929000 [R5.htm:18]"),
    ]  # fmt: skip
    out = resolve_all.apply_other_income_band(rows, [filing])
    got = next(r for r in out if r["data_point"] == "other_income_expense_net")
    assert D(str(got["value"])) == D("-4298000")


def test_the_stale_kids_claim_is_not_served():
    def claim(sign):
        return sl.Claim(
            "KIDS", "0001425450", "other_income_expense_net", "component_sum",
            ((1, None, PRETAX), (-1, None, "OperatingIncomeLoss"), (sign, None, "InterestExpenseNonoperating")),
            ("", "", ""), ((5, 18), (5, 11), (5, 13)), "0001425450-25-000015", FY_END,
            node_values=("-41929000.0000", "-35010000.0000", "2621000.0000"),
            flags="roles;band;band_identity",
        )  # fmt: skip

    assert "before X169" in (sl.quarantined(claim(-1), "IS") or "")
    assert sl.quarantined(claim(1), "IS") is None
