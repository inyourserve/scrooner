"""Derived quarters take both served inputs from ONE basis (rule derived_quarter.same_vintage@2).

Fixture: MarketAxess (MKTX, CIK 0001278021) fiscal 2016 cash flow, core.fact rows as stored (read 2026-12-25). The
FY2016 10-K (0001564590-17-001915) prints CFO 80,289K and CFF -55,836K under the ...ContinuingOperations elements; the
FY2017 10-K (0001564590-18-002713) restates FY2016 to 89,747K / -65,294K; the 2016 10-Qs print the total elements
(9M CFO 23,974K, CFF -37,379K in 0001564590-16-026433) and the Q3 2017 10-Q (0001564590-17-020294) restates the 9M
2016 column to 33,140K / -46,545K. The mapper served Q4 2016 CFO 47,149K = 80,289 - 33,140 and CFF -9,291K =
-55,836 - (-46,545): an original FY minus a restated 9M. The original FY rows are NOT authoritative (core.fact, read
2026-12-26), so they are never read (ruling 2026-12-26 (a)): with the original FY served the quarter is held; with the
restated FY served it is the FY2017 cycle's pair 89,747 - 33,140 = 56,607K.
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
# core.fact rows: (tag, period id, value, fact id, filing key); NOT_AUTH: the rows stored is_authoritative = false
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
NOT_AUTH = {48950453, 48950469, 48950060, 48949296, 48949313, 48948765}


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
            (US, tag, pid, Decimal(value), fid, acc, filed, form, por, PERIODS[pid][1], fid not in NOT_AUTH)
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


# served today (canonical_fact 2026-12-25): FY from the FY2016 10-K (non-authoritative), the YTD columns from the 2017
# 10-Qs; *_RESTATED: the FY as the decision-12 basis serves it (the FY2017 10-K/A comparative, authoritative)
SERVED_CFO = (48950446, 48950448, 48950450, 48950453)
SERVED_CFF = (48949291, 48949292, 48949294, 48949296)
SERVED_CFO_RESTATED = (48950446, 48950448, 48950450, 48950471)
SERVED_CFF_RESTATED = (48949291, 48949292, 48949294, 48949315)


def _run(cells, rows=None, stats=None):
    stats = stats or {"held": [], "blanks": []}
    copies = copies_from_rows(_db_rows() if rows is None else rows, TAG_ROWS)
    add_derived_quarters(cells, stats, INFO, PERIODS, copies)
    return {
        c["period_id"]: c for c in cells if c.get("_derived_quarter")
    }, stats


def _quarters_sum_to_fy(cells, cid, fy_pid, quarter_pids):
    by = {c["period_id"]: c["value"] for c in cells if c["canonical_concept_id"] == cid}
    return sum(by[p] for p in quarter_pids) == by[fy_pid]


def _held(stats):
    return {(h["period_id"], h["reason"]) for h in stats["held"]}


def test_mktx_q4_2016_original_fy_is_not_authoritative_so_the_quarter_is_held():
    """Served today: the FY2016 10-K's 80,289K (non-authoritative) and the restated 9M. Neither 47,149K (mixed) nor
    56,315K (the original pair, which needs the non-authoritative FY) is ever served: the quarter is held."""
    cells = _served(CFO, SERVED_CFO)
    got, stats = _run(cells)
    assert P_Q4 not in got
    assert (P_Q4, "recast_basis_unavailable") in _held(stats)
    blank = [b for b in stats["blanks"] if b["period_id"] == P_Q4]
    assert len(blank) == 1 and blank[0]["reason_code"] == "recast_basis_unavailable"
    assert "minuend has no authoritative print" in blank[0]["reason"]
    assert blank[0]["owner"] == "period_engineer" and blank[0]["grain"] == "Q"
    # the interim quarters pair the served (restated) YTD columns on the FY2017 cycle's basis
    assert got[P_Q2]["value"] == Decimal(32647000) and got[P_Q3]["value"] == Decimal(53236000)
    assert {got[p]["_vintage_basis"] for p in (P_Q2, P_Q3)} == {"next_year_comparative_pair"}


def test_mktx_q4_2016_with_the_restated_fy_served_is_the_restated_pair_and_the_year_adds_up():
    cells = _served(CFO, SERVED_CFO_RESTATED)
    got, _ = _run(cells)
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(56607000)  # 89,747 - 33,140
    assert q4["_vintage_basis"] == "next_year_comparative_pair"
    assert q4["source_fact_ids"] == [48950450, 48950471]
    assert q4["_vintage_accessions"] == (F["ka_17"][0], F["m9_17"][0])
    assert F["ka_17"][0] in q4["serve_note"] and F["m9_17"][0] in q4["serve_note"]
    assert _quarters_sum_to_fy(cells, CFO, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))


def test_mktx_financing_restated_pair():
    cells = _served(CFF, SERVED_CFF_RESTATED)
    got, _ = _run(cells)
    assert got[P_Q4]["value"] == Decimal(-18749000)  # -65,294 - (-46,545)
    assert _quarters_sum_to_fy(cells, CFF, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))


def test_the_10q_print_under_the_lagging_element_is_a_copy():
    """The 9M original is printed under the total element, whose map era (2015) ends before 2016: the 10-Q slack
    makes it a copy."""
    copies = copies_from_rows(_db_rows(), TAG_ROWS)
    accs = {c.accession for c in copies[(CFO, P_M9)]}
    assert accs == {F["m9_16"][0], F["m9_17"][0]}


def test_a_non_authoritative_row_is_never_a_copy():
    copies = copies_from_rows(_db_rows(), TAG_ROWS)
    fy = {(c.accession, c.value) for c in copies[(CFO, P_FY)]}
    assert (F["k_16"][0], Decimal(80289000)) not in fy
    assert fy == {(F["ka_17"][0], Decimal(89747000)), (F["ka_18"][0], Decimal(89747000))}


def test_latest_filing_printing_both_served_values_wins():
    """A filing printing both served values (one basis) beats any other rule; the latest such."""
    extra = [
        (CFO_CONT, P_FY, 89747000, 1, "k_18"),
        (CFO_CONT, P_M9, 33140000, 2, "k_18"),
        (CFO_CONT, P_FY, 89747000, 3, "k_17"),
        (CFO_CONT, P_M9, 33140000, 4, "k_17"),
    ]
    rows = _db_rows([f for f in FACTS if f[3] not in (48950469, 48950060)] + extra)
    got, _ = _run(_served(CFO, SERVED_CFO_RESTATED), rows)
    assert got[P_Q4]["value"] == Decimal(56607000)
    assert got[P_Q4]["_vintage_basis"] == "same_filing"
    assert got[P_Q4]["source_fact_ids"] == [1, 2]  # k_18 (2019) is later than k_17 (2018)


def test_a_print_of_another_value_never_pairs_with_the_served_input():
    """Invariant guard: the pair is on the SERVED basis. FY 100 own 10-K and 9M 70 own 10-Q are authoritative, but the
    served 9M is the restated 72 (next year's 10-Q, another element): pairing 100 - 70 would make the four quarters
    add to 102. The served FY 100 has no print on the 9M's basis: held."""
    fy_end, m9_end = PERIODS[P_FY][1], PERIODS[P_M9][1]
    fy = Copy("k16", D(2017, 2, 1), "10-K", fy_end, Decimal(100), (1,))
    m9 = Copy("q16", D(2016, 11, 1), "10-Q", m9_end, Decimal(70), (2,))
    m9r = Copy("q17", D(2017, 11, 1), "10-Q", D(2017, 9, 30), Decimal(72), (3,))
    pick = pick_pair([fy], [m9, m9r], fy_end, m9_end, (), Decimal(100), Decimal(72))
    assert pick.pair is None and pick.reason == "recast_basis_unavailable"
    assert "subtrahend" in pick.detail and pick.recast_in is None
    assert pick_pair([fy], [m9, m9r], fy_end, m9_end, (), Decimal(100), Decimal(70)).basis == "original_pair"


def test_input_without_known_copies_is_held():
    stats = {"held": [], "blanks": []}
    cells = _served(CFO, SERVED_CFO_RESTATED)
    assert add_derived_quarters(cells, stats, INFO, PERIODS, {}) == 0
    assert _held(stats) == {(p, "recast_basis_unavailable") for p in (P_Q2, P_Q3, P_Q4)}


def test_own_period_amendment_beats_the_original_filing():
    a = Copy("k", D(2017, 2, 1), "10-K", D(2016, 12, 31), Decimal(100), (1,))
    a_amend = Copy("ka", D(2017, 3, 1), "10-K/A", D(2016, 12, 31), Decimal(100), (2,))
    later = Copy("k2", D(2018, 2, 1), "10-K", D(2017, 12, 31), Decimal(120), (3,))
    b = Copy("q3", D(2016, 11, 1), "10-Q", D(2016, 9, 30), Decimal(70), (4,))
    p = pick_pair([a, a_amend, later], [b], D(2016, 12, 31), D(2016, 9, 30))
    assert (p.big.fact_ids, p.small.fact_ids, p.basis) == ((2,), (4,), "original_pair")
    assert pick_pair([later], [b], D(2016, 12, 31), D(2016, 9, 30)).pair is None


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
    cells = [
        {"canonical_concept_id": CFO, "period_id": P_FY, "value": Decimal(100), "source_fact_ids": [1, 2], "source_value_ids": []},
        {"canonical_concept_id": CFO, "period_id": P_M9, "value": Decimal(70), "source_fact_ids": [3, 4], "source_value_ids": []},
    ]
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, merged)
    q4 = next(c for c in cells if c["period_id"] == P_Q4)
    assert q4["value"] == Decimal(30) and q4["source_fact_ids"] == [1, 2, 3, 4]


def test_a_non_authoritative_row_is_never_read_homb():
    """HOMB (Home BancShares) Q3 2016 10-Q 0001193125-16-759691 tags FY2015 amortization 862K and 9M 2015 3,217K, both
    non-authoritative (FY below 9M): never read, so never a pair; the original pair is used."""
    fy_end, m9_end = PERIODS[P_FY][1], PERIODS[P_M9][1]
    bad = ("0001193125-16-759691", D(2017, 11, 4), "10-Q", D(2017, 9, 30))
    rows = [
        (US, "A", P_FY, Decimal(862000), 1, *bad, fy_end, False),
        (US, "A", P_M9, Decimal(3217000), 2, *bad, m9_end, False),
        (US, "A", P_FY, Decimal(3800000), 3, "k16", D(2017, 2, 26), "10-K", fy_end, fy_end, True),
        (US, "A", P_M9, Decimal(2900000), 4, "q16", D(2016, 11, 5), "10-Q", m9_end, m9_end, True),
    ]
    copies = copies_from_rows(rows, {(US, "A"): [(CFO, 1, *_era(2016, 2016))]})
    assert {c.accession for c in copies[(CFO, P_FY)]} == {"k16"}
    p = pick_pair(copies[(CFO, P_FY)], copies[(CFO, P_M9)], fy_end, m9_end)
    assert (p.big.fact_ids, p.small.fact_ids, p.basis) == ((3,), (4,), "original_pair")
    # an untrusted Copy handed in by any other caller is never a member either
    untrusted = Copy("k16", D(2017, 2, 26), "10-K", fy_end, Decimal(3800000), (3,), trusted=False)
    p = pick_pair([untrusted], copies[(CFO, P_M9)], fy_end, m9_end)
    assert p.pair is None and "minuend has no authoritative print" in p.detail


def _rule3(extra_rows=(), filings=(), drop=("m9_16",)):
    """MKTX CFO with the restated FY served and without the Q3 2016 10-Q: only rule 3 (FY2017-cycle comparatives)."""
    rows = _db_rows([f for f in FACTS if f[4] not in drop]) + list(extra_rows)
    copies = dq.YtdCopies(copies_from_rows(rows, TAG_ROWS))
    copies.filings = tuple(filings)
    cells = _served(CFO, SERVED_CFO_RESTATED)
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, copies)
    return {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_rule_3_names_both_accessions():
    got, _ = _rule3()
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(56607000)
    assert q4["_vintage_accessions"] == (F["ka_17"][0], F["m9_17"][0])


def test_rule_3_a_recast_between_the_two_filings_forces_a_hold():
    """Ruling 2026-12-25 (decision 12 guard): an amendment of that fiscal year, a recast 8-K or a restating print
    filed between the Q3 2017 10-Q (2017-10-27) and the 10-K/A (2018-02-23) means the two comparatives may not share
    a basis: held mixed_vintage_inputs."""
    amend = dq.Filing("0001564590-17-099999", "10-Q/A", D(2017, 12, 1), D(2017, 9, 30))
    got, stats = _rule3(filings=[amend])
    assert P_Q4 not in got
    assert (P_Q4, "mixed_vintage_inputs") in _held(stats)
    assert stats["derived_quarters_refused_mixed_vintage"] == 1
    k8 = (US, CFO_CONT, P_FY, Decimal(89747000), 900, "0001564590-18-000500", D(2018, 1, 15), "8-K", D(2018, 1, 15), D(2016, 12, 31))
    got, _ = _rule3(extra_rows=[k8])
    assert P_Q4 not in got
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
    assert pick_pair([a], [b], D(2016, 12, 31), D(2016, 9, 30)).pair is None


# ---- ruling 2026-12-26 (a) and (b): PGR fiscal 2018 financing, OXY fiscal 2023 pretax (core.fact as stored 2026-12-26)
PS = D(2018, 1, 1)
PGR_PERIODS = {
    P_Q1: (PS, D(2018, 3, 31), "duration"),
    P_H1: (PS, D(2018, 6, 30), "duration"),
    P_M9: (PS, D(2018, 9, 30), "duration"),
    P_FY: (PS, D(2018, 12, 31), "duration"),
    P_Q2: (D(2018, 4, 1), D(2018, 6, 30), "duration"),
    P_Q3: (D(2018, 7, 1), D(2018, 9, 30), "duration"),
    P_Q4: (D(2018, 10, 1), D(2018, 12, 31), "duration"),
}
PGR_F = {  # Progressive (CIK 80661), FILING-CHECKED on sec.gov 2026-12-26 (R6/R7 cash flow pages)
    "q1_18": ("0000080661-18-000025", "10-Q", D(2018, 5, 2), D(2018, 3, 31)),
    "h1_18": ("0000080661-18-000039", "10-Q", D(2018, 7, 31), D(2018, 6, 30)),
    "m9_18": ("0000080661-18-000050", "10-Q", D(2018, 10, 31), D(2018, 9, 30)),
    "k_18": ("0000080661-19-000008", "10-K", D(2019, 2, 27), D(2018, 12, 31)),
    "q1_19": ("0000080661-19-000023", "10-Q", D(2019, 5, 1), D(2019, 3, 31)),
    "h1_19": ("0000080661-19-000034", "10-Q", D(2019, 8, 7), D(2019, 6, 30)),
    "m9_19": ("0000080661-19-000043", "10-Q", D(2019, 11, 6), D(2019, 9, 30)),
    "k_19": ("0000080661-20-000006", "10-K", D(2020, 3, 2), D(2019, 12, 31)),
    "k_20": ("0000080661-21-000014", "10-K", D(2021, 3, 1), D(2020, 12, 31)),
}
PGR_T = "NetCashProvidedByUsedInFinancingActivities"
# (period, value, fact id, filing key, is_authoritative): the FY2018 10-K's 846.7M is not authoritative (recast to
# 549.8M in the FY2019 10-K; the authoritative copy is the FY2020 10-K's)
PGR_FACTS = [
    (P_Q1, 354800000, 7300111, "q1_18", True),
    (P_Q1, 354800000, 7300135, "q1_19", False),
    (P_H1, 355300000, 7300137, "h1_18", True),
    (P_H1, 355300000, 7300139, "h1_19", False),
    (P_M9, 302500000, 7300141, "m9_18", True),
    (P_M9, 302500000, 7300143, "m9_19", False),
    (P_FY, 846700000, 7300145, "k_18", False),
    (P_FY, 549800000, 7300147, "k_19", False),
    (P_FY, 549800000, 7300149, "k_20", True),
]


def _afp(f):
    """(accession, form, filed, por) -> the row order (accession, filed, form, por)."""
    return f[0], f[2], f[1], f[3]


def _pgr(facts, served_fy_fact):
    rows = [
        (US, PGR_T, pid, Decimal(v), fid, *_afp(PGR_F[fk]), PGR_PERIODS[pid][1], auth)
        for pid, v, fid, fk, auth in facts
    ]
    copies = copies_from_rows(rows, {(US, PGR_T): [(CFF, 1, *_era(2015, 2025))]})
    by_id = {f[2]: f for f in facts}
    cells = [
        {"canonical_concept_id": CFF, "period_id": by_id[fid][0], "value": Decimal(by_id[fid][1]),
         "value_source": "sec_api", "source_fact_ids": [fid], "source_value_ids": []}
        for fid in (7300111, 7300137, 7300141, served_fy_fact)
    ]
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PGR_PERIODS, copies)
    return cells, {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_pgr_q4_2018_the_non_authoritative_846_7_is_never_read():
    """(a) The original FY2018 846.7M is not authoritative: step 2 never reads it, step 3 has no authoritative pair,
    so Q4 2018 is held. Neither 544.2M (846.7 - 302.5, the original pair through a non-authoritative row) nor 247.3M
    (549.8 - 302.5, the mixed pair served before) is ever served, whichever FY the mapper served."""
    for served_fy in (7300149, 7300145):
        _cells, got, stats = _pgr(PGR_FACTS, served_fy)
        assert P_Q4 not in got
        assert (P_Q4, "recast_basis_unavailable") in _held(stats)
        assert all(c["value"] not in (Decimal(544200000), Decimal(247300000)) for c in got.values())


def test_pgr_recast_fy_badges_the_older_basis_quarters_with_the_recasting_accession():
    """(b) The served FY2018 549.8M is the recast (authoritative print in the FY2020 10-K only); no filing prints the
    9M 2018 on it: Q4 held recast_basis_unavailable, and Q1, the YTD inputs and the derived Q2/Q3 (as originally
    filed) carry a basis badge naming the recasting accession."""
    cells, got, stats = _pgr(PGR_FACTS, 7300149)
    assert got[P_Q2]["value"] == Decimal(500000) and got[P_Q3]["value"] == Decimal(-52800000)
    badged = {c["period_id"]: c["_basis_badge"] for c in cells if c.get("_basis_badge")}
    assert set(badged) == {P_Q1, P_H1, P_M9, P_Q2, P_Q3}
    assert all(PGR_F["k_20"][0] in t and "as originally filed" in t for t in badged.values())
    assert PGR_F["h1_18"][0] in badged[P_Q3] and PGR_F["m9_18"][0] in badged[P_Q3]
    assert len(stats["derived_quarters_basis_badges"]) == 5
    assert stats["derived_quarters_refused_recast_basis"] == 1


def test_pgr_2018_on_its_original_basis_the_four_quarters_add_up_to_the_fy():
    """Invariant (b): before the FY2019 10-K recast (846.7M then authoritative) every quarter and the FY are on the
    original basis: Q4 = 846.7 - 302.5 = 544.2M and Q1 + Q2 + Q3 + Q4 = FY."""
    facts = [f for f in PGR_FACTS if f[3] in ("q1_18", "h1_18", "m9_18")] + [(P_FY, 846700000, 7300145, "k_18", True)]
    cells, got, _ = _pgr(facts, 7300145)
    assert got[P_Q4]["value"] == Decimal(544200000)
    assert got[P_Q4]["_vintage_basis"] == "original_pair"
    assert _quarters_sum_to_fy(cells, CFF, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))
    assert not any(c.get("_basis_badge") for c in cells)


OS = D(2023, 1, 1)
OXY_PERIODS = {
    P_Q1: (OS, D(2023, 3, 31), "duration"),
    P_H1: (OS, D(2023, 6, 30), "duration"),
    P_M9: (OS, D(2023, 9, 30), "duration"),
    P_FY: (OS, D(2023, 12, 31), "duration"),
    P_Q2: (D(2023, 4, 1), D(2023, 6, 30), "duration"),
    P_Q3: (D(2023, 7, 1), D(2023, 9, 30), "duration"),
    P_Q4: (D(2023, 10, 1), D(2023, 12, 31), "duration"),
}
OXY_F = {  # Occidental (CIK 797468); 9M and FY FILING-CHECKED on sec.gov 2026-12-26 (R4, R5)
    "q1_23": ("0000797468-23-000032", "10-Q", D(2023, 5, 9), D(2023, 3, 31)),
    "h1_23": ("0000797468-23-000075", "10-Q", D(2023, 8, 2), D(2023, 6, 30)),
    "m9_23": ("0000797468-23-000092", "10-Q", D(2023, 11, 7), D(2023, 9, 30)),
    "k_23": ("0000797468-24-000034", "10-K", D(2024, 2, 14), D(2023, 12, 31)),
    "k_25": ("0001628280-26-009059", "10-K", D(2026, 2, 18), D(2025, 12, 31)),
}
OXY_T = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
PRETAX = 9
OXY_INFO = {**INFO, PRETAX: ("income_before_tax_resolved", "income_statement")}


def _oxy(fy_fact):
    """The served pretax cells of 2023: the YTD columns, the printed Q2/Q3 3-month columns, and the FY."""
    facts = [
        (P_Q1, 1734000000, 26531606, "q1_23", True),
        (P_H1, 3061000000, 26531610, "h1_23", True),
        (P_M9, 4870000000, 26531617, "m9_23", True),
        fy_fact,
    ]
    rows = [
        (US, OXY_T, pid, Decimal(v), fid, *_afp(OXY_F[fk]), OXY_PERIODS[pid][1], auth)
        for pid, v, fid, fk, auth in facts
    ]
    copies = copies_from_rows(rows, {(US, OXY_T): [(PRETAX, 1, *_era(2015, 2025))]})
    cells = [
        {"canonical_concept_id": PRETAX, "period_id": pid, "value": Decimal(v), "value_source": "sec_api",
         "source_fact_ids": [fid], "source_value_ids": []}
        for pid, v, fid, _fk, _a in facts
    ] + [
        {"canonical_concept_id": PRETAX, "period_id": P_Q2, "value": Decimal(1327000000), "value_source": "sec_api",
         "source_fact_ids": [26531613], "source_value_ids": []},
        {"canonical_concept_id": PRETAX, "period_id": P_Q3, "value": Decimal(1809000000), "value_source": "sec_api",
         "source_fact_ids": [26531638], "source_value_ids": []},
    ]
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, OXY_INFO, OXY_PERIODS, copies)
    return cells, {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_oxy_q4_2023_on_the_original_basis_adds_up_to_the_fy():
    """Invariant (b): FY2023 6,429M (10-K 0000797468-24-000034, authoritative until the FY2025 recast) minus 9M 4,870M
    (10-Q 0000797468-23-000092) = 1,559M, and 1,734 + 1,327 + 1,809 + 1,559 = 6,429."""
    cells, got, _ = _oxy((P_FY, 6429000000, 26531642, "k_23", True))
    assert got[P_Q4]["value"] == Decimal(1559000000)
    assert _quarters_sum_to_fy(cells, PRETAX, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))


def test_oxy_q4_2023_with_the_fy2025_recast_served_is_held_never_minus_208m():
    """As stored: the served FY2023 is the FY2025 10-K's recast 4,662M; no filing prints the 9M 2023 on that basis.
    Q4 is held recast_basis_unavailable (never 4,662 - 4,870 = -208M) and the older-basis cells are badged."""
    cells, got, stats = _oxy((P_FY, 4662000000, 26531646, "k_25", True))
    assert P_Q4 not in got
    assert (P_Q4, "recast_basis_unavailable") in _held(stats)
    badged = {c["period_id"] for c in cells if OXY_F["k_25"][0] in (c.get("_basis_badge") or "")}
    assert badged == {P_Q1, P_H1, P_M9, P_Q2, P_Q3}
