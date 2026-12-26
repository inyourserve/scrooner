"""Derived quarters take both inputs from ONE basis (rule derived_quarter.same_vintage@3, option (2), 2026-12-26).

Fixture: MarketAxess (MKTX, CIK 0001278021) fiscal 2016 cash flow, core.fact rows as stored (read 2026-12-25). The
FY2016 10-K (0001564590-17-001915) prints CFO 80,289K and CFF -55,836K under the ...ContinuingOperations elements; the
FY2017 10-K (0001564590-18-002713) and its 10-K/A (0001564590-18-002919) restate FY2016 to 89,747K / -65,294K; the
2016 10-Qs print the total elements (9M CFO 23,974K, CFF -37,379K in 0001564590-16-026433) and the Q3 2017 10-Q
(0001564590-17-020294) restates the 9M 2016 column to 33,140K / -46,545K. The mapper served Q4 2016 CFO 47,149K =
80,289 - 33,140: an original FY minus a restated 9M. The original FY core.fact rows are NOT authoritative and are never
read (ruling (a)); option (2) serves the ORIGINAL pair from the FY2016 10-K's own XBRL print, 80,289 - 23,974 =
56,315K, badged original basis (FY restated in the 10-K/A).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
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


LINE_TAGS = {CFO: frozenset({CFO_T, CFO_CONT}), CFF: frozenset({CFF_T, CFF_CONT})}
K16 = dq.Filing(F["k_16"][0], "10-K", F["k_16"][2], F["k_16"][3])
# the FY2016 10-K's own XBRL prints (fsn.value, undimensioned, USD), FILING-CHECKED: R7 of 0001564590-17-001915
# prints CFO 80,289K and CFF (55,836)K; the core.fact rows of these numbers (48950453, 48949296) are not authoritative
OWN_K16 = [
    (F["k_16"][0], CFO_CONT, D(2016, 12, 31), 4, Decimal(80289000), -3, 9001, "USD"),
    (F["k_16"][0], CFF_CONT, D(2016, 12, 31), 4, Decimal(-55836000), -3, 9002, "USD"),
]


def _wanted(cid, tag):
    return {
        (cid, P_FY): {
            "filings": {K16.accession: K16},
            "tags": {tag: 1},
            "qtrs": 4,
            "ends": {D(2016, 12, 31)},
            "units": {"USD"},
        }
    }


def _copies(cells, rows=None, own=()):
    """The YtdCopies load_ytd_copies builds: authoritative core.fact copies, the own-period filing's own prints (own),
    the concept's map elements and each served input's element."""
    copies = dq.YtdCopies(copies_from_rows(_db_rows() if rows is None else rows, TAG_ROWS))
    for key, cs in own:
        copies.setdefault(key, []).extend(cs)
    copies.line_tags = LINE_TAGS
    copies.served_tags = {
        (c["canonical_concept_id"], c["period_id"]): FACT_BY_ID[c["source_fact_ids"][0]][0]
        for c in cells
        if c.get("source_fact_ids") and c["source_fact_ids"][0] in FACT_BY_ID
    }
    return copies


def _own(cid):
    tag = CFO_CONT if cid == CFO else CFF_CONT
    return list(dq.own_print_copies(OWN_K16, _wanted(cid, tag)).items())


def _run(cells, rows=None, stats=None, own=()):
    stats = stats or {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, _copies(cells, rows, own))
    return {
        c["period_id"]: c for c in cells if c.get("_derived_quarter")
    }, stats


def _derive(cells, rows=None, own=()):
    """derive_quarters alone (pure): the pair and badge BEFORE the residual-verified quarter-sum check."""
    refused: list[dict] = []
    new = dq.derive_quarters(cells, {"held": [], "blanks": []}, INFO, PERIODS, _copies(cells, rows, own), refused)
    return {c["period_id"]: c for c in new}, refused


def _quarters_sum_to_fy(cells, cid, fy_pid, quarter_pids):
    by = {c["period_id"]: c["value"] for c in cells if c["canonical_concept_id"] == cid}
    return sum(by[p] for p in quarter_pids) == by[fy_pid]


def _held(stats):
    return {(h["period_id"], h["reason"]) for h in stats["held"]}


def test_mktx_q4_2016_cfo_is_served_on_the_original_basis_with_the_badge():
    """Option (2): the original pair, FY2016 10-K 80,289K (its own XBRL print, never the non-authoritative core.fact
    48950453) minus the Q3 2016 10-Q's 9M 23,974K = 56,315K, badged original basis: FY restated in the FY2017 10-K/A
    (the earliest authoritative print of the restated 89,747K). FILING-CHECKED: 80,289 (R7, 0001564590-17-001915),
    23,974 (0001564590-16-026433)."""
    for served in (SERVED_CFO, SERVED_CFO_RESTATED):
        cells = _served(CFO, served)
        got, _refused = _derive(cells, own=_own(CFO))
        q4 = got[P_Q4]
        assert q4["value"] == Decimal(56315000)
        assert q4["_vintage_basis"] == "original_pair"
        assert q4["_original_basis"] == ("FY", F["ka_17"][0])
        assert q4["source_fact_ids"] == [48950058] and q4["source_value_ids"] == [9001]
        assert 48950453 not in q4["source_fact_ids"]
        assert q4["_vintage_accessions"] == (F["k_16"][0], F["m9_16"][0])
        assert f"original_basis: FY restated in {F['ka_17'][0]}" in q4["serve_note"]
        assert all(v != Decimal(47149000) for v in (c["value"] for c in got.values()))
        # the residual-verified quarter-sum check (founder 2026-12-26): MKTX's recast is no discontinued operation, so
        # the residual (FY 80,289 vs 89,747 served, or 9M 23,974 vs 33,140 served) equals no stated amount. Rule @5
        # (Dhairya 2026-12-26): a non-discontinued recast falls back to the single-vintage next-year pair, both inputs on
        # the recast basis: FY2017 10-K/A 89,747K - Q3 2017 10-Q 33,140K = 56,607K, badged recast_basis; never 56,315K
        # unverified, never a mix (89,747 - 23,974 or 80,289 - 33,140)
        got, stats = _run(_served(CFO, served), own=_own(CFO))
        q4 = got[P_Q4]
        assert q4["value"] == Decimal(56607000) and (P_Q4, dq.RESIDUAL_REASON) not in _held(stats)
        assert q4["_recast_basis"] == (F["ka_17"][0], F["m9_17"][0]) == q4["_vintage_accessions"]
        assert q4["_vintage_basis"] == "next_year_comparative_pair" and not q4.get("_original_basis")
        assert q4["source_fact_ids"] == [48950450, 48950471] and not q4["source_value_ids"]
        assert f"{dq.RECAST_BASIS}: the original basis (FY restated in {F['ka_17'][0]}) did not verify" in q4["serve_note"]
        assert "not zero and equals no stated discontinued amount" in q4["serve_note"]
        assert not q4.get("_residual_note") and "_fallback" not in q4
        assert {(r["period_id"], r["accessions"]) for r in stats["derived_quarters_recast_basis"]} >= {
            (P_Q4, (F["ka_17"][0], F["m9_17"][0]))
        }
        assert not stats["derived_quarters_original_basis"] and not stats["derived_quarters_residual"]
        # no next-year pair (the FY2017 10-K/A and Q3 2017 10-Q absent): hidden, reason code and "not yet verified"
        rows = _db_rows([f for f in FACTS if f[4] not in ("ka_17", "m9_17")])
        got, stats = _run(_served(CFO, served), rows=rows, own=_own(CFO))
        assert P_Q4 not in got and (P_Q4, dq.RESIDUAL_REASON) in _held(stats)
        blank = [b for b in stats["blanks"] if b["period_id"] == P_Q4][0]
        assert blank["reason_code"] == dq.RESIDUAL_REASON and "not yet verified" in blank["reason"]


def test_mktx_q4_2016_financing_original_basis():
    got, _ = _derive(_served(CFF, SERVED_CFF), own=_own(CFF))
    assert got[P_Q4]["value"] == Decimal(-18457000)  # -55,836 - (-37,379)
    assert got[P_Q4]["_original_basis"] == ("FY", F["ka_17"][0])


def test_mktx_interim_quarters_are_the_original_pairs_badged_with_the_restating_10q():
    """Q2 = 6M (-28,669K) - Q1 (-57,383K) and Q3 = 9M 23,974K - 6M, each from its own 2016 10-Q; the 2017 10-Qs
    restate the 6M and 9M columns. The 10-Qs print the total element and the served inputs the continuing element:
    both are the concept's map rows, so this is not a line mismatch."""
    got, refused = _derive(_served(CFO, SERVED_CFO_RESTATED), own=_own(CFO))
    assert got[P_Q2]["value"] == Decimal(28714000)
    assert got[P_Q2]["_original_basis"] == ("6M", F["h1_17"][0])
    assert got[P_Q3]["value"] == Decimal(52643000)
    assert got[P_Q3]["_original_basis"] == ("9M", F["m9_17"][0])
    assert not refused


def test_mktx_q4_without_the_own_print_is_the_next_year_pair_when_the_restated_fy_is_served():
    cells = _served(CFO, SERVED_CFO_RESTATED)
    got, _ = _run(cells)
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(56607000)  # 89,747 - 33,140
    assert q4["_vintage_basis"] == "next_year_comparative_pair" and not q4.get("_original_basis")
    assert q4["source_fact_ids"] == [48950450, 48950471]
    assert q4["_vintage_accessions"] == (F["ka_17"][0], F["m9_17"][0])
    assert F["ka_17"][0] in q4["serve_note"] and F["m9_17"][0] in q4["serve_note"]


def test_mktx_financing_restated_pair():
    cells = _served(CFF, SERVED_CFF_RESTATED)
    got, _ = _run(cells)
    assert got[P_Q4]["value"] == Decimal(-18749000)  # -65,294 - (-46,545)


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


def test_inputs_printed_on_no_common_basis_are_held_recast_basis_unavailable():
    """The FY only in its own 10-K, the 9M only as the next year's comparative (3814 shape): no rule pairs them."""
    fy_end, m9_end = PERIODS[P_FY][1], PERIODS[P_M9][1]
    fy = Copy("k16", D(2017, 2, 1), "10-K", fy_end, Decimal(100), (1,))
    m9r = Copy("q17", D(2017, 11, 1), "10-Q", D(2017, 9, 30), Decimal(72), (3,))
    pick = pick_pair([fy], [m9r], fy_end, m9_end)
    assert pick.pair is None and pick.reason == "recast_basis_unavailable"
    assert "own period's 10-K k16" in pick.detail and "next year's 10-Q q17" in pick.detail
    # a caller pinning the served values: only prints of exactly those values count
    m9 = Copy("q16", D(2016, 11, 1), "10-Q", m9_end, Decimal(70), (2,))
    assert pick_pair([fy], [m9, m9r], fy_end, m9_end, (), Decimal(100), Decimal(72)).reason == "recast_basis_unavailable"
    assert pick_pair([fy], [m9, m9r], fy_end, m9_end, (), Decimal(100), Decimal(70)).basis == "original_pair"


def test_an_input_without_an_authoritative_print_is_held_no_authoritative_input():
    stats = {"held": [], "blanks": []}
    cells = _served(CFO, SERVED_CFO_RESTATED)
    assert add_derived_quarters(cells, stats, INFO, PERIODS, {}) == 0
    assert _held(stats) == {(p, "no_authoritative_input") for p in (P_Q2, P_Q3, P_Q4)}
    blank = [b for b in stats["blanks"] if b["period_id"] == P_Q4]
    assert len(blank) == 1 and blank[0]["reason_code"] == "no_authoritative_input"
    assert "minuend has no authoritative print" in blank[0]["reason"]
    assert blank[0]["owner"] == "period_engineer" and blank[0]["grain"] == "Q"
    # MKTX FY2016 with neither the own print nor a restated FY copy (only the non-authoritative 10-K row exists)
    rows = _db_rows([f for f in FACTS if f[4] not in ("ka_17", "ka_18", "k_18")])
    got, stats = _run(_served(CFO, SERVED_CFO), rows)
    assert P_Q4 not in got and (P_Q4, "no_authoritative_input") in _held(stats)
    assert stats["derived_quarters_refused"]["no_authoritative_input"] == 1


def test_an_own_print_is_never_a_member_of_rule_1_or_rule_3():
    """An own print (the original filing's fsn.value) pairs only in rule 2: two own prints sharing an accession are
    not 'one filing printing both', and an own print is never a next-year comparative."""
    fy_end, m9_end = D(2016, 12, 31), D(2016, 9, 30)
    k = Copy("k16", D(2017, 2, 1), "10-K", fy_end, Decimal(100), (), (1,), own_print=True)
    q_in_k = Copy("k16", D(2017, 2, 1), "10-K", fy_end, Decimal(75), (), (2,), own_print=True)
    q = Copy("q16", D(2016, 11, 1), "10-Q", m9_end, Decimal(70), (3,))
    p = pick_pair([k], [q, q_in_k], fy_end, m9_end)
    assert (p.basis, p.small.accession) == ("original_pair", "q16")
    k1 = Copy("k17", D(2018, 2, 1), "10-K", D(2017, 12, 31), Decimal(100), (), (4,), own_print=True)
    q1 = Copy("q17", D(2017, 11, 1), "10-Q", D(2017, 9, 30), Decimal(70), (5,))
    p = pick_pair([k1], [q1], fy_end, m9_end)
    assert p.pair is None and p.reason == "recast_basis_unavailable"
    # an own print is never a restatement witness either
    other = Copy("k18", D(2019, 2, 1), "10-K", D(2018, 12, 31), Decimal(101), (), (6,), own_print=True)
    p = pick_pair([k, other], [q], fy_end, m9_end)
    assert p.basis == "original_pair" and p.restated_in is None


def test_an_own_print_in_the_same_filing_as_a_full_copy_yields_to_it():
    full = Copy("k16", D(2017, 2, 1), "10-K", D(2016, 12, 31), Decimal(100), (1,))
    own = Copy("k16", D(2017, 2, 1), "10-K", D(2016, 12, 31), Decimal(100), (), (2,), own_print=True)
    assert dq.merge_served_copies({(CFO, P_FY): [own, full]}, {}) == {(CFO, P_FY): [full]}
    other = replace(own, value=Decimal(99))
    assert dq.merge_served_copies({(CFO, P_FY): [other, full]}, {}) == {(CFO, P_FY): []}


def test_own_print_copies_refuse_another_filing_period_duration_unit_tag_and_two_values():
    w = _wanted(CFO, CFO_CONT)
    base = (K16.accession, CFO_CONT, D(2016, 12, 31), 4, Decimal(80289000), -3, 1, "USD")
    ok = dq.own_print_copies([base], w)[(CFO, P_FY)]
    assert [(c.accession, c.value, c.value_ids, c.own_print, c.tag, c.fact_ids) for c in ok] == [
        (K16.accession, Decimal(80289000), (1,), True, CFO_CONT, ())
    ]
    assert (ok[0].filed, ok[0].form, ok[0].por) == (K16.filed, "10-K", K16.por)
    for bad in (
        (F["ka_17"][0], *base[1:]),  # another accession (the restating 10-K/A): never
        (base[0], base[1], D(2017, 12, 31), *base[3:]),  # another period end
        (*base[:3], 3, *base[4:]),  # another duration
        (*base[:7], "shares"),  # another unit
        (base[0], "SomethingElse", *base[2:]),  # an element neither mapped nor served
    ):
        assert dq.own_print_copies([bad], w) == {}, bad
    # core.unit stores 'usd' (PGR, MKTX: core.fact read 2026-12-26), fsn.value.uom 'USD': the same unit
    lower = {k: v | {"units": {"usd"}} for k, v in w.items()}
    assert dq.own_print_copies([base], lower)[(CFO, P_FY)][0].value == Decimal(80289000)
    two = (*base[:4], Decimal(80000000), -3, 2, "USD")
    assert dq.own_print_copies([base, two], w) == {}  # the filing prints two values: no copy
    neg = dq.own_print_copies([base], {k: v | {"tags": {CFO_CONT: -1}} for k, v in w.items()})
    assert neg[(CFO, P_FY)][0].value == Decimal(-80289000)


def test_the_chosen_print_of_another_line_is_held_fy_ytd_line_mismatch():
    """Jefferies (1096) D&A shape: the FY is served from a custom total line (136,475K); the only FY copy the selector
    can pair is the 10-K's OtherDepreciationAndAmortization component (10,234K): another line, so the quarter would
    be negative and is held, never served."""
    fy_end, m9_end = D(2016, 11, 30), D(2016, 8, 31)
    periods = {
        P_M9: (D(2015, 12, 1), m9_end, "duration"),
        P_FY: (D(2015, 12, 1), fy_end, "duration"),
        P_Q4: (D(2016, 9, 1), fy_end, "duration"),
    }
    copies = dq.YtdCopies(
        {
            (CFO, P_FY): [Copy("k", D(2017, 1, 27), "10-K", fy_end, Decimal(10234), (1,), tag="OtherDepreciationAndAmortization")],
            (CFO, P_M9): [Copy("q", D(2016, 10, 7), "10-Q", m9_end, Decimal(7942), (2,), tag="OtherDepreciationAndAmortization")],
        }
    )
    copies.line_tags = {CFO: frozenset({"OtherDepreciationAndAmortization"})}
    copies.served_tags = {(CFO, P_FY): "DepreciationAndAmortizationTotal", (CFO, P_M9): "OtherDepreciationAndAmortization"}
    cells = [
        {"canonical_concept_id": CFO, "period_id": P_FY, "value": Decimal(136475), "source_fact_ids": [], "source_value_ids": [9023895]},
        {"canonical_concept_id": CFO, "period_id": P_M9, "value": Decimal(7942), "source_fact_ids": [2], "source_value_ids": []},
    ]
    stats = {"held": [], "blanks": []}
    assert add_derived_quarters(cells, stats, INFO, periods, copies) == 0
    assert _held(stats) == {(P_Q4, "fy_ytd_line_mismatch")}
    assert "another line than the served 136475" in stats["blanks"][-1]["reason"]
    # the same print under the served element is a restated value of the same line, not a mismatch
    copies.served_tags[(CFO, P_FY)] = "OtherDepreciationAndAmortization"
    cells2 = [dict(c) for c in cells]
    assert add_derived_quarters(cells2, {"held": [], "blanks": []}, INFO, periods, copies) == 1


def test_line_mismatch_is_pure():
    c = Copy("k", None, "10-K", None, Decimal(5), tag="A")
    lt = frozenset({"A", "B"})
    assert not dq.line_mismatch(c, Decimal(5), "Z", frozenset())  # the same value: the same number
    assert not dq.line_mismatch(c, Decimal(6), "A", frozenset())  # the same element restated
    assert not dq.line_mismatch(c, Decimal(6), "B", lt)  # two map elements of the concept (MKTX switch)
    assert dq.line_mismatch(c, Decimal(6), "Z", lt)  # the served line is not a map element
    assert dq.line_mismatch(c, Decimal(6), None, frozenset({"B"}))  # the print's element is not a map element
    assert not dq.line_mismatch(replace(c, tag=None), Decimal(6), "Z", lt)  # a served copy has no single element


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


# the FY2018 10-K's own XBRL print of the original 846.7M (fsn.value; FILING-CHECKED R7 of 0000080661-19-000008)
PGR_OWN = Copy(PGR_F["k_18"][0], D(2019, 2, 27), "10-K", D(2018, 12, 31), Decimal(846700000), (), (7400145,), own_print=True, tag=PGR_T)


def _pgr(facts, served_fy_fact, own=(), pure=False):
    rows = [
        (US, PGR_T, pid, Decimal(v), fid, *_afp(PGR_F[fk]), PGR_PERIODS[pid][1], auth)
        for pid, v, fid, fk, auth in facts
    ]
    copies = dq.YtdCopies(copies_from_rows(rows, {(US, PGR_T): [(CFF, 1, *_era(2015, 2025))]}))
    for c in own:
        copies.setdefault((CFF, P_FY), []).append(c)
    copies.line_tags = {CFF: frozenset({PGR_T})}
    by_id = {f[2]: f for f in facts}
    cells = [
        {"canonical_concept_id": CFF, "period_id": by_id[fid][0], "value": Decimal(by_id[fid][1]),
         "value_source": "sec_api", "source_fact_ids": [fid], "source_value_ids": []}
        for fid in (7300111, 7300137, 7300141, served_fy_fact)
    ]
    stats = {"held": [], "blanks": []}
    if pure:  # the pair alone, before the residual-verified quarter-sum check
        new = dq.derive_quarters(cells, stats, INFO, PGR_PERIODS, copies, [])
        return cells + new, {c["period_id"]: c for c in new}, stats
    add_derived_quarters(cells, stats, INFO, PGR_PERIODS, copies)
    return cells, {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_pgr_q4_2018_is_the_original_pair_badged_fy_restated():
    """Option (2): 846.7M (the FY2018 10-K's own print; its core.fact row is not authoritative and is never read) minus
    9M 302.5M = 544.2M, badged FY restated in the FY2020 10-K (the earliest AUTHORITATIVE print of the recast 549.8M;
    the FY2019 10-K's 549.8M row is not authoritative). Never 247.3M (549.8 - 302.5, the mixed pair)."""
    for served_fy in (7300149, 7300145):
        cells, got, _ = _pgr(PGR_FACTS, served_fy, own=[PGR_OWN], pure=True)
        q4 = got[P_Q4]
        assert q4["value"] == Decimal(544200000)
        assert q4["_original_basis"] == ("FY", PGR_F["k_20"][0])
        assert 7300145 not in q4["source_fact_ids"] and q4["source_value_ids"] == [7400145]
        quarters = sum(c["value"] for c in cells if c["period_id"] in (P_Q1, P_Q2, P_Q3, P_Q4))
        assert quarters == PGR_OWN.value  # on the original basis the four quarters add up to the original FY
    # the residual-verified quarter-sum check: served FY 846.7M (the original) leaves a zero residual, served with the
    # note; served FY 549.8M (the recast, no discontinued operation) leaves 296.9M, stated nowhere: held
    cells, got, stats = _pgr(PGR_FACTS, 7300145, own=[PGR_OWN])
    assert got[P_Q4]["value"] == Decimal(544200000) and got[P_Q4]["_residual_note"].startswith("quarters sum 846700000")
    assert "; residual: " in got[P_Q4]["serve_note"]
    cells, got, stats = _pgr(PGR_FACTS, 7300149, own=[PGR_OWN])
    assert P_Q4 not in got and (P_Q4, dq.RESIDUAL_REASON) in _held(stats)


def test_pgr_q4_2018_without_the_own_print_is_held():
    """Without the original filing's own print there is no authoritative original FY and no filing prints the 9M on
    the recast basis: held recast_basis_unavailable, never 544.2M through the non-authoritative row nor 247.3M."""
    for served_fy in (7300149, 7300145):
        _cells, got, stats = _pgr(PGR_FACTS, served_fy)
        assert P_Q4 not in got
        assert (P_Q4, "recast_basis_unavailable") in _held(stats)
        assert all(c["value"] not in (Decimal(544200000), Decimal(247300000)) for c in got.values())
        assert got[P_Q2]["value"] == Decimal(500000) and got[P_Q3]["value"] == Decimal(-52800000)


def test_pgr_2018_on_its_original_basis_the_four_quarters_add_up_to_the_fy():
    """Invariant: before the FY2019 10-K recast (846.7M then authoritative) every quarter and the FY are on the
    original basis: Q4 = 846.7 - 302.5 = 544.2M, Q1 + Q2 + Q3 + Q4 = FY, and no badge."""
    facts = [f for f in PGR_FACTS if f[3] in ("q1_18", "h1_18", "m9_18")] + [(P_FY, 846700000, 7300145, "k_18", True)]
    cells, got, _ = _pgr(facts, 7300145)
    assert got[P_Q4]["value"] == Decimal(544200000)
    assert got[P_Q4]["_vintage_basis"] == "original_pair"
    assert _quarters_sum_to_fy(cells, CFF, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))
    assert not any(c.get("_original_basis") for c in cells)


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
OXY_OWN = Copy(OXY_F["k_23"][0], D(2024, 2, 14), "10-K", D(2023, 12, 31), Decimal(6429000000), (), (7500642,), own_print=True, tag=OXY_T)


def _oxy(fy_fact, own=(), pure=False):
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
    copies = dq.YtdCopies(copies_from_rows(rows, {(US, OXY_T): [(PRETAX, 1, *_era(2015, 2025))]}))
    for c in own:
        copies.setdefault((PRETAX, P_FY), []).append(c)
    copies.line_tags = {PRETAX: frozenset({OXY_T})}
    copies.served_tags = {(PRETAX, pid): OXY_T for pid, *_r in facts}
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
    if pure:  # the pair alone, before the residual-verified quarter-sum check
        new = dq.derive_quarters(cells, stats, OXY_INFO, OXY_PERIODS, copies, [])
        return cells + new, {c["period_id"]: c for c in new}, stats
    add_derived_quarters(cells, stats, OXY_INFO, OXY_PERIODS, copies)
    return cells, {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_oxy_q4_2023_on_the_original_basis_adds_up_to_the_fy():
    """Invariant: FY2023 6,429M (10-K 0000797468-24-000034, authoritative until the FY2025 recast) minus 9M 4,870M
    (10-Q 0000797468-23-000092) = 1,559M, and 1,734 + 1,327 + 1,809 + 1,559 = 6,429."""
    cells, got, _ = _oxy((P_FY, 6429000000, 26531642, "k_23", True))
    assert got[P_Q4]["value"] == Decimal(1559000000)
    assert not got[P_Q4].get("_original_basis")
    assert _quarters_sum_to_fy(cells, PRETAX, P_FY, (P_Q1, P_Q2, P_Q3, P_Q4))


def test_oxy_q4_2023_with_the_fy2025_recast_served_is_the_original_pair_badged():
    """As stored: the served FY2023 is the FY2025 10-K's recast 4,662M. With the FY2023 10-K's own print of 6,429M the
    quarter is the original pair 1,559M, badged FY restated in 0001628280-26-009059 (never 4,662 - 4,870 = -208M);
    without it no common basis exists: held recast_basis_unavailable."""
    recast = (P_FY, 4662000000, 26531646, "k_25", True)
    cells, got, _ = _oxy(recast, own=[OXY_OWN], pure=True)
    assert got[P_Q4]["value"] == Decimal(1559000000)
    assert got[P_Q4]["_original_basis"] == ("FY", OXY_F["k_25"][0])
    assert sum(c["value"] for c in cells if c["period_id"] in (P_Q1, P_Q2, P_Q3, P_Q4)) == OXY_OWN.value
    # residual 6,429 - 4,662 = 1,767M; no stated discontinued pretax amount is read (OXY's FY2023 discontinued rows
    # are not authoritative, and pretax has no library element): held "not yet verified", never shown
    cells, got, stats = _oxy(recast, own=[OXY_OWN])
    assert P_Q4 not in got and (P_Q4, dq.RESIDUAL_REASON) in _held(stats)
    cells, got, stats = _oxy(recast)
    assert P_Q4 not in got
    assert (P_Q4, "recast_basis_unavailable") in _held(stats)
    assert all(c["value"] != Decimal(-208000000) for c in cells)


def test_own_print_units_take_the_reporting_currency_only_for_a_money_input_with_no_authoritative_copy():
    """Dhairya 2026-12-26: no USD default. The unit of an input with no authoritative copy is the company's reporting
    currency (0149/0150 detector); unknown currency or a conflicting input unit gives no unit (the quarter holds)."""
    assert dq.own_print_units("sbc", {"usd"}, None, "USD") == {"usd"}
    assert dq.own_print_units("sbc", set(), "USD") == {"USD"}
    assert dq.own_print_units("sbc", set(), None, "CAD") == {"CAD"}  # Canopy: every copy non-authoritative
    assert dq.own_print_units("sbc", set()) == set()  # reporting currency unknown: no own print
    assert dq.own_print_units("sbc", {"usd"}, None, "CAD") == set()  # the input's unit conflicts with CAD
    assert dq.own_print_units("cfo_resolved", set(), None, "USD") == {"USD"}
    assert dq.own_print_units("dividends_per_share_resolved", set(), None, "USD") == set()
    assert dq.own_print_units("", set(), None, "USD") == set()


def test_known_currency_from_the_reporting_currency_detector():
    assert dq.known_currency("CAD", {"CAD"}) == "CAD"
    assert dq.known_currency(None, {"USD", "USD/shares", "shares"}) == "USD"
    assert dq.known_currency(None, set()) is None  # no anchors: unknown
    assert dq.known_currency(None, {"USD", "EUR"}) is None  # two currencies, not corroborated: unknown


# ---- sibling element (Dhairya 2026-12-26, condition (a)-(d)); company 1031 Q3 2017 shape (DATA-INFERRED, core.fact)
CO_T = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
TOT_T = "NetCashProvidedByUsedInOperatingActivities"
F1031 = {
    "k_17": dq.Filing("0000078128-18-000003", "10-K", D(2018, 2, 28), D(2017, 12, 31)),
    "q3_17": dq.Filing("0000078128-17-000010", "10-Q", D(2017, 11, 8), D(2017, 9, 30)),
}


def _sib_wanted(siblings):
    return {
        (CFO, P_M9): {
            "filings": {F1031["q3_17"].accession: F1031["q3_17"]},
            "tags": {TOT_T: 1},
            "siblings": siblings,
            "qtrs": 3,
            "ends": {D(2017, 9, 30)},
            "units": {"usd"},
        }
    }


def test_the_library_lists_the_cash_flow_totals_continuing_operations_siblings():
    from scrooner_pipeline.mapper import concept_siblings as cs

    assert cs.siblings("cfo_resolved", TOT_T) == {CO_T}
    assert cs.siblings("cfo", CO_T) == {TOT_T}
    assert cs.siblings("cash_flow_financing_resolved", "NetCashProvidedByUsedInFinancingActivities") == {
        "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"
    }
    assert cs.siblings("cfo_resolved", "NetIncomeLoss") == frozenset()  # nothing found by search
    assert cs.siblings("capex_resolved", TOT_T) == frozenset()


def test_an_own_print_under_a_library_sibling_is_a_sibling_copy_and_a_mapped_print_wins():
    row = (F1031["q3_17"].accession, CO_T, D(2017, 9, 30), 3, Decimal(282061000), -3, 5, "USD")
    got = dq.own_print_copies([row], _sib_wanted({CO_T: 1}))[(CFO, P_M9)]
    assert [(c.value, c.sibling, c.own_print, c.tag) for c in got] == [(Decimal(282061000), True, True, CO_T)]
    assert dq.own_print_copies([row], _sib_wanted({})) == {}  # (a) not listed: never read
    dim_or_other = (F1031["k_17"].accession, *row[1:])
    assert dq.own_print_copies([dim_or_other], _sib_wanted({CO_T: 1})) == {}  # (b) another accession
    mapped = (F1031["q3_17"].accession, TOT_T, *row[2:6], 6, "USD")
    both = dq.own_print_copies([row, mapped], _sib_wanted({CO_T: 1}))[(CFO, P_M9)]
    assert [c.sibling for c in both] == [False]  # the same value under the mapped element: not a sibling copy
    differ = (F1031["q3_17"].accession, TOT_T, D(2017, 9, 30), 3, Decimal(280000000), -3, 6, "USD")
    assert dq.own_print_copies([row, differ], _sib_wanted({CO_T: 1})) == {}  # two values: no copy


def _sib_run(sib_value, served_m9=Decimal(282061000)):
    fy_end, m9_end = D(2017, 12, 31), D(2017, 9, 30)
    periods = {
        P_M9: (D(2017, 1, 1), m9_end, "duration"),
        P_FY: (D(2017, 1, 1), fy_end, "duration"),
        P_Q4: (D(2017, 10, 1), fy_end, "duration"),
    }
    k = F1031["k_17"]
    q3 = F1031["q3_17"]
    copies = dq.YtdCopies(
        {
            (CFO, P_FY): [Copy(k.accession, k.filed, k.form, k.por, Decimal(400000000), (1,), tag=TOT_T)],
            (CFO, P_M9): [
                Copy("0000078128-18-000015", D(2018, 11, 7), "10-Q", D(2018, 9, 30), Decimal(282061000), (2,), tag=TOT_T),
                Copy(q3.accession, q3.filed, q3.form, q3.por, sib_value, (), (5,), own_print=True, sibling=True, tag=CO_T),
            ],
        }
    )
    copies.line_tags = {CFO: frozenset({TOT_T})}
    copies.served_tags = {(CFO, P_FY): TOT_T, (CFO, P_M9): TOT_T}
    cells = [
        {"canonical_concept_id": CFO, "period_id": P_FY, "value": Decimal(400000000), "source_fact_ids": [1], "source_value_ids": []},
        {"canonical_concept_id": CFO, "period_id": P_M9, "value": served_m9, "source_fact_ids": [2], "source_value_ids": []},
    ]
    stats = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, periods, copies)
    return {c["period_id"]: c for c in cells if c.get("_derived_quarter")}, stats


def test_a_sibling_print_equal_to_the_served_value_pairs_and_is_badged():
    got, stats = _sib_run(Decimal(282061000))
    q4 = got[P_Q4]
    assert q4["value"] == Decimal(117939000) and q4["_vintage_basis"] == "original_pair"
    assert q4["_sibling_element"] == ("9M", CO_T, F1031["q3_17"].accession)
    assert f"sibling_element: 9M printed as {CO_T} in {F1031['q3_17'].accession}" in q4["serve_note"]
    assert stats["derived_quarters_sibling_element"][0]["element"] == CO_T


def test_a_sibling_print_of_another_value_is_never_paired():
    got, stats = _sib_run(Decimal(282000000))  # (c) not exactly the served value
    assert P_Q4 not in got and (P_Q4, "recast_basis_unavailable") in _held(stats)


def test_the_one_switch_turns_the_original_basis_path_off(monkeypatch):
    """ORIGINAL_BASIS_SERVES (derived_quarters): off, MKTX Q4 2016 is held (never served on either basis); on, served
    badged. Both states."""
    monkeypatch.setattr(dq, "ORIGINAL_BASIS_SERVES", False)
    got, stats = _run(_served(CFO, SERVED_CFO), own=_own(CFO))
    assert P_Q4 not in got and (P_Q4, "recast_basis_unavailable") in _held(stats)
    blank = [b for b in stats["blanks"] if b["period_id"] == P_Q4][0]
    assert "original basis not served" in blank["reason"]
    assert not stats["derived_quarters_original_basis"]
    assert all(not c.get("_original_basis") for c in got.values())
    monkeypatch.setattr(dq, "ORIGINAL_BASIS_SERVES", True)
    got, _ = _derive(_served(CFO, SERVED_CFO), own=_own(CFO))
    assert got[P_Q4]["value"] == Decimal(56315000) and got[P_Q4]["_original_basis"]


def _two_calendars(a_values, b_values):
    """Company 5869 shape (plan run 2026-12-26): Oct-Dec 2020 is both 9M - 6M of an April year and FY - 9M of a calendar
    year. a_values / b_values: (minuend, subtrahend) of each calendar, None for no copies."""
    Q, A6, A9, B9, BFY = 40, 41, 42, 43, 44
    periods = {
        Q: (D(2020, 10, 1), D(2020, 12, 31), "duration"),
        A6: (D(2020, 4, 1), D(2020, 9, 30), "duration"),
        A9: (D(2020, 4, 1), D(2020, 12, 31), "duration"),
        B9: (D(2020, 1, 1), D(2020, 9, 30), "duration"),
        BFY: (D(2020, 1, 1), D(2020, 12, 31), "duration"),
    }
    copies = dq.YtdCopies()
    cells = []
    for (big, small), vals, acc in (((A9, A6), a_values, "a"), ((BFY, B9), b_values, "b")):
        for pid, v, por in ((big, vals[0], D(2020, 12, 31)), (small, vals[1], D(2020, 9, 30))):
            cells.append({"canonical_concept_id": CFO, "period_id": pid, "value": Decimal(v), "source_fact_ids": [pid], "source_value_ids": []})
            if vals[2]:
                form = "10-K" if pid == BFY else "10-Q"
                copies[(CFO, pid)] = [Copy(f"{acc}{pid}", por + timedelta(days=40), form, por, Decimal(v), (pid,))]
    stats = {"held": [], "blanks": [{"canonical_concept_id": CFO, "period_id": Q}]}
    add_derived_quarters(cells, stats, INFO, periods, copies)
    return [c for c in cells if c["period_id"] == Q], stats, Q


def test_a_quarter_two_calendars_target_has_one_answer():

    got, stats, Q = _two_calendars((90, 60, False), (100, 70, True))  # the April year has no copies: refused
    assert [c["value"] for c in got] == [Decimal(30)] and stats["held"] == []
    assert [b for b in stats["blanks"] if b.get("period_id") == Q] == []  # no defect blank beside the served cell
    got, stats, Q = _two_calendars((90, 60, True), (100, 70, True))  # both 30: one cell
    assert [c["value"] for c in got] == [Decimal(30)]
    got, stats, Q = _two_calendars((90, 59, True), (100, 70, True))  # 31 vs 30: refused, no cell
    assert got == [] and [h["reason"] for h in stats["held"]] == ["recast_basis_unavailable"]
