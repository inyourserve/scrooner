"""Derived quarters take both inputs from ONE vintage (rule derived_quarter.same_vintage@1).

Fixture: MarketAxess (MKTX, CIK 0001278021) fiscal 2016 cash flow, core.fact rows as stored (read 2026-12-25). The
FY2016 10-K (0001564590-17-001915) prints CFO 80,289K and CFF -55,836K under the ...ContinuingOperations elements; the
FY2017 10-K (0001564590-18-002713) restates FY2016 to 89,747K / -65,294K; the 2016 10-Qs print the total elements
(9M CFO 23,974K, CFF -37,379K in 0001564590-16-026433) and the Q3 2017 10-Q (0001564590-17-020294) restates the 9M
2016 column to 33,140K / -46,545K. The mapper served Q4 2016 CFO 47,149K = 80,289 - 33,140 and CFF -9,291K =
-55,836 - (-46,545): an original FY minus a restated 9M. One vintage gives 56,315K / -18,457K (original pair).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper import derived_quarters as dq
from scrooner_pipeline.mapper.derived_quarters import (
    Copy,
    add_derived_quarters,
    copies_from_rows,
    pick_pair,
)

D = date
CFO, CFF = 7, 8
INFO = {
    CFO: ("cfo_resolved", "cash_flow"),
    CFF: ("cash_flow_financing_resolved", "cash_flow"),
}
P_Q1, P_H1, P_M9, P_FY, P_Q2, P_Q3, P_Q4 = 1, 2, 3, 4, 12, 13, 14
S = D(2016, 1, 1)
PERIODS = {
    P_Q1: (S, D(2016, 3, 31), "duration"),
    P_H1: (S, D(2016, 6, 30), "duration"),
    P_M9: (S, D(2016, 9, 30), "duration"),
    P_FY: (S, D(2016, 12, 31), "duration"),
    P_Q2: (D(2016, 4, 1), D(2016, 6, 30), "duration"),
    P_Q3: (D(2016, 7, 1), D(2016, 9, 30), "duration"),
    P_Q4: (D(2016, 10, 1), D(2016, 12, 31), "duration"),
}
US = "us-gaap"
CFO_T, CFO_CONT = (
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
)
CFF_T, CFF_CONT = (
    "NetCashProvidedByUsedInFinancingActivities",
    "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations",
)
# (accession, form, filed, period of report) of the MKTX filings (core.filing)
F = {
    "q1_16": ("0001564590-16-016948", "10-Q", D(2016, 4, 28), D(2016, 3, 31)),
    "h1_16": ("0001564590-16-021803", "10-Q", D(2016, 7, 29), D(2016, 6, 30)),
    "m9_16": ("0001564590-16-026433", "10-Q", D(2016, 10, 28), D(2016, 9, 30)),
    "k_16": ("0001564590-17-001915", "10-K", D(2017, 2, 21), D(2016, 12, 31)),
    "q1_17": ("0001564590-17-007588", "10-Q", D(2017, 4, 27), D(2017, 3, 31)),
    "h1_17": ("0001564590-17-014282", "10-Q", D(2017, 7, 27), D(2017, 6, 30)),
    "m9_17": ("0001564590-17-020294", "10-Q", D(2017, 10, 27), D(2017, 9, 30)),
    "k_17": ("0001564590-18-002713", "10-K", D(2018, 2, 21), D(2017, 12, 31)),
    "ka_17": ("0001564590-18-002919", "10-K/A", D(2018, 2, 23), D(2017, 12, 31)),
    "k_18": ("0001564590-19-003476", "10-K", D(2019, 2, 20), D(2018, 12, 31)),
    "ka_18": ("0001564590-19-008251", "10-K/A", D(2019, 3, 18), D(2018, 12, 31)),
}
# core.fact rows: (tag, period id, value, fact id, filing key)
FACTS = [
    (CFO_T, P_Q1, -57383000, 48950054, "q1_16"),
    (CFO_T, P_H1, -28669000, 48950056, "h1_16"),
    (CFO_T, P_M9, 23974000, 48950058, "m9_16"),
    (CFO_T, P_FY, 89747000, 48950060, "k_18"),
    (CFO_T, P_FY, 89747000, 48950062, "ka_18"),
    (CFO_CONT, P_Q1, -52743000, 48950446, "q1_17"),
    (CFO_CONT, P_H1, -20096000, 48950448, "h1_17"),
    (CFO_CONT, P_M9, 33140000, 48950450, "m9_17"),
    (CFO_CONT, P_FY, 80289000, 48950453, "k_16"),
    (CFO_CONT, P_FY, 89747000, 48950469, "k_17"),
    (CFO_CONT, P_FY, 89747000, 48950471, "ka_17"),
    (CFF_T, P_Q1, -10685000, 48948752, "q1_16"),
    (CFF_T, P_H1, -19587000, 48948761, "h1_16"),
    (CFF_T, P_M9, -37379000, 48948763, "m9_16"),
    (CFF_T, P_FY, -65294000, 48948765, "k_18"),
    (CFF_T, P_FY, -65294000, 48948767, "ka_18"),
    (CFF_CONT, P_Q1, -15325000, 48949291, "q1_17"),
    (CFF_CONT, P_H1, -28160000, 48949292, "h1_17"),
    (CFF_CONT, P_M9, -46545000, 48949294, "m9_17"),
    (CFF_CONT, P_FY, -55836000, 48949296, "k_16"),
    (CFF_CONT, P_FY, -65294000, 48949313, "k_17"),
    (CFF_CONT, P_FY, -65294000, 48949315, "ka_17"),
]
FACT_BY_ID = {f[3]: f for f in FACTS}


def _era(y0, y1):
    return D(y0, 1, 1), D(y1, 12, 31)


# analytics.company_tag_map concept rows of MKTX (eras cut at the 10-K's element switch), sign 1
TAG_ROWS = {
    (US, CFO_T): [(CFO, 1, *_era(2015, 2015)), (CFO, 1, *_era(2018, 2025))],
    (US, CFO_CONT): [(CFO, 1, *_era(2016, 2017))],
    (US, CFF_T): [(CFF, 1, *_era(2015, 2015)), (CFF, 1, *_era(2018, 2025))],
    (US, CFF_CONT): [(CFF, 1, *_era(2016, 2017))],
}


def _db_rows(facts=FACTS):
    out = []
    for tag, pid, value, fid, fk in facts:
        acc, form, filed, por = F[fk]
        out.append(
            (US, tag, pid, Decimal(value), fid, acc, filed, form, por, PERIODS[pid][1])
        )
    return out


def _served(cid, fact_ids):
    """The mapper's served YTD cells, as selected today (each input on its own)."""
    cells = []
    for fid in fact_ids:
        _tag, pid, value, _fid, _fk = FACT_BY_ID[fid]
        cells.append(
            {
                "canonical_concept_id": cid,
                "period_id": pid,
                "value": Decimal(value),
                "value_source": "sec_api",
                "source_fact_ids": [fid],
                "source_value_ids": [],
            }
        )
    return cells


# served today (canonical_fact 2026-12-25): FY from the FY2016 10-K, the YTD columns from the 2017 10-Qs
SERVED_CFO = (48950446, 48950448, 48950450, 48950453)
SERVED_CFF = (48949291, 48949292, 48949294, 48949296)


def _run(cells, rows=None, stats=None):
    stats = stats or {"held": [], "blanks": []}
    copies = copies_from_rows(_db_rows() if rows is None else rows, TAG_ROWS)
    add_derived_quarters(cells, stats, INFO, PERIODS, copies)
    return {
        c["period_id"]: c for c in cells if c.get("_derived_quarter")
    }, stats


def test_mktx_q4_2016_cfo_is_one_vintage_not_original_fy_minus_restated_9m():
    got, _ = _run(_served(CFO, SERVED_CFO))
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(56315000)  # 80,289 - 23,974, both original
    assert q4["value"] != Decimal(80289000 - 33140000)  # the served 47,149K
    assert q4["source_fact_ids"] == [48950058, 48950453]
    assert q4["_vintage_basis"] == "original_pair"
    assert "0001564590-17-001915" in q4["serve_note"]
    assert "0001564590-16-026433" in q4["serve_note"]


def test_mktx_q4_2016_financing_is_one_vintage():
    got, _ = _run(_served(CFF, SERVED_CFF))
    assert got[P_Q4]["value"] == Decimal(-18457000)  # -55,836 - (-37,379)
    assert got[P_Q4]["source_fact_ids"] == [48948763, 48949296]


def test_mktx_interim_quarters_use_the_original_10q_pair():
    got, _ = _run(_served(CFO, SERVED_CFO))
    assert got[P_Q3]["value"] == Decimal(52643000)  # 23,974 - (-28,669)
    assert got[P_Q2]["value"] == Decimal(28714000)  # -28,669 - (-57,383)
    assert got[P_Q3]["source_fact_ids"] == [48950056, 48950058]


def test_the_10q_print_under_the_lagging_element_is_a_copy():
    """The 9M original is printed under the total element, whose map era (2015) ends before 2016: the 10-Q slack
    makes it a copy. Without it no original pair exists and the quarter would be held."""
    copies = copies_from_rows(_db_rows(), TAG_ROWS)
    accs = {c.accession for c in copies[(CFO, P_M9)]}
    assert accs == {F["m9_16"][0], F["m9_17"][0]}


def test_latest_filing_printing_both_inputs_wins():
    """A filing printing both the FY and the 9M column (one basis) beats the original pair; the latest such."""
    extra = [
        (CFO_CONT, P_FY, 89000000, 1, "ka_17"),
        (CFO_CONT, P_M9, 33000000, 2, "ka_17"),
        (CFO_CONT, P_FY, 88000000, 3, "k_17"),
        (CFO_CONT, P_M9, 32000000, 4, "k_17"),
    ]
    rows = _db_rows([f for f in FACTS if f[3] not in (48950469, 48950471)] + extra)
    got, _ = _run(_served(CFO, SERVED_CFO), rows)
    assert got[P_Q4]["value"] == Decimal(56000000)  # 89,000 - 33,000 from the 10-K/A
    assert got[P_Q4]["_vintage_basis"] == "same_filing"
    assert got[P_Q4]["source_fact_ids"] == [1, 2]


def test_without_the_original_9m_the_next_year_comparative_pair_is_used():
    """The Q3 2016 10-Q missing: FY2016 and 9M 2016 both as restated in the FY2017 cycle (10-K/A 0001564590-18-002919
    and Q3 2017 10-Q 0001564590-17-020294): 89,747 - 33,140 = 56,607K, never the original FY minus the restated 9M."""
    rows = _db_rows([f for f in FACTS if f[4] != "m9_16"])
    got, _ = _run(_served(CFO, SERVED_CFO), rows)
    assert got[P_Q4]["value"] == Decimal(56607000)
    assert got[P_Q4]["_vintage_basis"] == "next_year_comparative_pair"
    assert got[P_Q4]["source_fact_ids"] == [48950450, 48950471]


def test_no_same_vintage_pair_is_held_with_a_reason_never_served():
    # neither the Q3 2016 nor the Q3 2017 10-Q: the 9M has no copy in a vintage the FY has
    rows = _db_rows([f for f in FACTS if f[4] not in ("m9_16", "m9_17")])
    rows.append(_db_rows([(CFO_CONT, P_M9, 33140000, 99, "h1_17")])[0])  # 9M printed only off-vintage
    stats = {
        "held": [],
        "blanks": [{"canonical_concept_id": CFO, "period_id": P_Q4, "reason_code": "x"}],
    }
    got, stats = _run(_served(CFO, SERVED_CFO), rows, stats)
    assert P_Q4 not in got
    assert {(h["period_id"], h["reason"]) for h in stats["held"]} == {(P_Q4, "mixed_vintage_inputs")}
    blank = [b for b in stats["blanks"] if b["period_id"] == P_Q4]
    assert len(blank) == 1 and blank[0]["reason_code"] == "mixed_vintage_inputs"
    assert blank[0]["owner"] == "period_engineer" and blank[0]["grain"] == "Q"
    assert stats["derived_quarters_refused_mixed_vintage"] == 1


def test_input_without_known_copies_is_held():
    stats = {"held": [], "blanks": []}
    cells = _served(CFO, SERVED_CFO)
    assert add_derived_quarters(cells, stats, INFO, PERIODS, {}) == 0
    assert {h["period_id"] for h in stats["held"]} == {P_Q2, P_Q3, P_Q4}


def test_own_period_amendment_beats_the_original_filing():
    a = Copy("k", D(2017, 2, 1), "10-K", D(2016, 12, 31), Decimal(100), (1,))
    a_amend = Copy("ka", D(2017, 3, 1), "10-K/A", D(2016, 12, 31), Decimal(101), (2,))
    later = Copy("k2", D(2018, 2, 1), "10-K", D(2017, 12, 31), Decimal(120), (3,))
    b = Copy("q3", D(2016, 11, 1), "10-Q", D(2016, 9, 30), Decimal(70), (4,))
    ca, cb, basis = pick_pair([a, a_amend, later], [b], D(2016, 12, 31), D(2016, 9, 30))
    assert (ca.fact_ids, cb.fact_ids, basis) == ((2,), (4,), "original_pair")
    assert pick_pair([later], [b], D(2016, 12, 31), D(2016, 9, 30)) is None


def test_copies_sign_ambiguity_and_forms():
    tag_rows = {
        (US, "A"): [(CFO, -1, *_era(2016, 2016))],
        (US, "B"): [(CFO, 1, *_era(2016, 2016))],
    }
    end = PERIODS[P_FY][1]
    rows = [
        (US, "A", P_FY, Decimal(5), 1, "x1", D(2017, 2, 1), "10-K", end, end),  # sign -1
        (US, "A", P_FY, Decimal(5), 2, "x2", D(2017, 3, 1), "10-K", end, end),
        (US, "B", P_FY, Decimal(6), 3, "x2", D(2017, 3, 1), "10-K", end, end),  # x2: -5 and 6
        (US, "A", P_FY, Decimal(5), 4, "x3", D(2017, 4, 1), "8-K", end, end),  # not periodic
    ]
    got = copies_from_rows(rows, tag_rows)[(CFO, P_FY)]
    assert [(c.accession, c.value) for c in got if c.periodic] == [("x1", Decimal(-5))]
    assert [c.accession for c in got if not c.periodic] == ["x3"]  # an 8-K: a recast witness only


def test_tag_rows_drop_double_signed_tags_and_scaled_concepts():
    from scrooner_pipeline.mapper.company_tag_map import MapRow

    def row(tag, cid, sign, y, scale=Decimal(1), decision="concept"):
        return MapRow(US, tag, "CF", decision, cid, None, sign, D(y, 1, 1), D(y, 12, 31), scale=scale)

    got = dq.tag_rows_from_map(
        [
            row("A", CFO, 1, 2016),
            row("C", CFO, 1, 2016),
            row("C", CFO, -1, 2017),  # both signs: dropped
            row("S", CFF, 1, 2016),
            row("S2", CFF, 1, 2017, scale=Decimal(1000)),  # scaled override: the whole concept dropped
            row("E", CFO, 1, 2016, decision="excluded"),
        ]
    )
    assert got == {(US, "A"): [(CFO, 1, D(2016, 1, 1), D(2016, 12, 31))]}


def test_tenq_slack_matches_the_mapper():
    from scrooner_pipeline.mapper import company_tag_map as ctm

    assert dq.TENQ_ERA_SLACK == ctm.TENQ_ERA_SLACK


def test_the_served_inputs_own_tag_is_read_in_any_era():
    """A served input read from a tag no map row covers for that period (resolver claim): every filing's print of THAT
    tag for that period is a copy, signed as served."""
    end = PERIODS[P_FY][1]
    rows = [
        (US, "Claimed", P_FY, Decimal(7), 1, "own", D(2017, 2, 1), "10-K", end, end),
        (US, "Claimed", P_FY, Decimal(8), 2, "next", D(2018, 2, 1), "10-K", D(2017, 12, 31), end),
        (US, "Claimed", P_M9, Decimal(3), 3, "own9", D(2016, 11, 1), "10-Q", D(2016, 9, 30), D(2016, 9, 30)),
    ]
    got = copies_from_rows(rows, {}, {(CFO, P_FY): {(US, "Claimed"): -1}})
    assert sorted((c.accession, c.value) for c in got[(CFO, P_FY)]) == [
        ("next", Decimal(-8)),
        ("own", Decimal(-7)),
    ]
    assert (CFO, P_M9) not in got  # the tag served the FY only


def test_a_served_sum_counts_as_its_own_filings_copy_and_a_disagreement_drops_the_filing():
    fy = Copy("k16", D(2017, 2, 1), "10-K", D(2016, 12, 31), Decimal(100), (1, 2))
    m9 = Copy("q16", D(2016, 11, 1), "10-Q", D(2016, 9, 30), Decimal(70), (3, 4))
    other = Copy("q16", D(2016, 11, 1), "10-Q", D(2016, 9, 30), Decimal(71), (5,))
    merged = dq.merge_served_copies(
        {(CFO, P_M9): [other]}, {(CFO, P_FY): fy, (CFO, P_M9): m9}
    )
    assert merged[(CFO, P_FY)] == [fy]
    assert merged[(CFO, P_M9)] == []  # q16 prints 70 and 71 for the 9M: no copy
    merged = dq.merge_served_copies({}, {(CFO, P_FY): fy, (CFO, P_M9): m9})
    cells = _served(CFO, (48950450, 48950453))  # any two YTD cells of the concept
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, merged)
    q4 = next(c for c in cells if c["period_id"] == P_Q4)
    assert q4["value"] == Decimal(30) and q4["source_fact_ids"] == [1, 2, 3, 4]


def test_a_non_authoritative_same_filing_pair_is_not_rule_1():
    """HOMB (Home BancShares) Q3 2016 10-Q 0001193125-16-759691 tags FY2015 amortization 862K and 9M 2015 3,217K, both
    non-authoritative (FY below 9M): rule 1 must not pair them; the original pair is used."""
    fy_end, m9_end = PERIODS[P_FY][1], PERIODS[P_M9][1]
    # the HOMB shape moved onto this file's fiscal 2016: a next-year 10-Q tagging the prior year's FY and 9M
    bad = ("0001193125-16-759691", D(2017, 11, 4), "10-Q", D(2017, 9, 30))
    rows = [
        (US, "A", P_FY, Decimal(862000), 1, *bad, fy_end, False),
        (US, "A", P_M9, Decimal(3217000), 2, *bad, m9_end, False),
        (US, "A", P_FY, Decimal(3800000), 3, "k16", D(2017, 2, 26), "10-K", fy_end, fy_end, True),
        (US, "A", P_M9, Decimal(2900000), 4, "q16", D(2016, 11, 5), "10-Q", m9_end, m9_end, True),
    ]
    copies = copies_from_rows(rows, {(US, "A"): [(CFO, 1, *_era(2016, 2016))]})
    got = pick_pair(copies[(CFO, P_FY)], copies[(CFO, P_M9)], fy_end, m9_end)
    assert got is not None
    a, b, basis = got
    assert (a.fact_ids, b.fact_ids, basis) == ((3,), (4,), "original_pair")


def _rule3(extra_rows=(), filings=()):
    """MKTX CFO without the Q3 2016 10-Q: only rule 3 (FY2017-cycle comparatives) can pair FY and 9M 2016."""
    rows = _db_rows([f for f in FACTS if f[4] != "m9_16"]) + list(extra_rows)
    copies = dq.YtdCopies(copies_from_rows(rows, TAG_ROWS))
    copies.filings = tuple(filings)
    cells = _served(CFO, SERVED_CFO)
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, copies)
    return {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_rule_3_names_both_accessions():
    got, _ = _rule3()
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(56607000)
    assert q4["_vintage_accessions"] == (F["ka_17"][0], F["m9_17"][0])
    assert F["ka_17"][0] in q4["serve_note"] and F["m9_17"][0] in q4["serve_note"]


def test_rule_3_a_recast_between_the_two_filings_forces_a_hold():
    """Ruling 2026-12-25 (decision 12 guard): an amendment of that fiscal year, a recast 8-K or a restating print
    filed between the Q3 2017 10-Q (2017-10-27) and the 10-K/A (2018-02-23) means the two comparatives may not share
    a basis: rule 4, a held blank with the reason."""
    amend = dq.Filing("0001564590-17-099999", "10-Q/A", D(2017, 12, 1), D(2017, 9, 30))
    got, stats = _rule3(filings=[amend])
    assert P_Q4 not in got
    assert (P_Q4, "mixed_vintage_inputs") in {(h["period_id"], h["reason"]) for h in stats["held"]}
    # a recast 8-K printing the FY between the two filings
    k8 = (US, CFO_CONT, P_FY, Decimal(89747000), 900, "0001564590-18-000500", D(2018, 1, 15), "8-K", D(2018, 1, 15), D(2016, 12, 31))
    got, _ = _rule3(extra_rows=[k8])
    assert P_Q4 not in got
    # a filing between them printing the FY with another value (a restatement)
    # (a 10-K/A of FY2016 filed 2017-12-05; with no filings list the copy itself is the witness)
    rq = (US, CFO_CONT, P_FY, Decimal(90000000), 901, "0001564590-17-088888", D(2017, 12, 5), "10-K/A", D(2016, 12, 31), D(2016, 12, 31))
    got, _ = _rule3(extra_rows=[rq])
    assert P_Q4 not in got


def test_rule_3_ignores_filings_outside_the_window_and_unrelated_amendments():
    early = dq.Filing("a1", "10-Q/A", D(2017, 9, 1), D(2017, 6, 30))  # before the 10-Q
    unrelated = dq.Filing("a2", "10-Q/A", D(2018, 1, 10), D(2014, 9, 30))  # another fiscal year
    plain = dq.Filing("a3", "8-K", D(2018, 1, 10), D(2018, 1, 10))  # an 8-K with no print of the inputs
    got, _ = _rule3(filings=[early, unrelated, plain])
    assert got[P_Q4]["value"] == Decimal(56607000)


def test_an_8k_is_never_a_pair_member():
    k8 = ("0000000000-17-000001", D(2017, 1, 30), "8-K", D(2017, 1, 30))
    a = Copy(k8[0], k8[1], k8[2], k8[3], Decimal(100), (1,), periodic=False)
    b = Copy(k8[0], k8[1], k8[2], k8[3], Decimal(70), (2,), periodic=False)
    assert pick_pair([a], [b], D(2016, 12, 31), D(2016, 9, 30)) is None
