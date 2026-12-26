"""The residual-verified quarter-sum check of original-basis quarters (founder ruling 2026-12-26, option (2)).

An original-basis quarter is served with a residual note only when the residual (its original input minus the served
figure of that period, and the sum of its fiscal year's quarters minus the served FY) is zero or a discontinued amount
the filing states; otherwise it is held "not yet verified" (reason original_basis_residual_unverified). Badged quarters
are never skipped.

Fixture: Merck (MRK, CIK 0000310158) 2019-2020, prints from .runs/2026-12-26-ma-mrk-reprove-dryrun-v2.md (sec.gov R
pages read 2026-12-26; accessions below all begin 0000310158). The June 2021 Organon spin-off recast 2019 and 2020 to
continuing operations in the FY2021 10-K (-22-000003); the 2019 and 2020 10-Qs and the FY2019/FY2020 10-Ks print the
undivided (whole company) figures.
  CFO FY2019: original 13,440 (-20-000005); restated continuing 8,884 + discontinued 4,556 (-22-000003 R9). 9M 8,646.
  CFI FY2019: original (2,629); continuing (2,529) + discontinued (100). 9M (1,866).
  CFF FY2019: (8,861) on both bases (discontinued 0). 9M (6,850).
  Capex 2019: Q1 595, 6M 1,377, 9M 2,336, FY 3,473 original; FY 3,369 continuing (no discontinued capex line).
  Revenue 2019: 9M 34,972, FY 46,840 original; FY 39,121 continuing (no discontinued revenue line read).
  Capex 2020: Q1 986 (-20-000009); 6M 1,654 (-20-000026) / 1,553 continuing (-21-000028); 9M 3,170 (-20-000030) /
  2,998 (-21-000032); FY 4,684 (-21-000004) / 4,429 (-22-000003).
  Revenue 2020 (core.fact, DATA-INFERRED): 9M 35,479 (-20-000030) / 30,570 continuing (-21-000032, authoritative);
  FY 47,994 (-21-000004) / 41,518 continuing (-22-000003; authoritative copy 0001628280-23-005061).

Rule derived_quarter.same_vintage@5 (Dhairya 2026-12-26): when the residual does not verify, the quarter falls back to
the single-vintage pair of the next year's filings (FY from the next 10-K, YTD from the next year's same-quarter 10-Q,
both on the recast basis, decision 12's guard), badged recast_basis; it is hidden only when no such pair exists.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from scrooner_pipeline.mapper import derived_quarters as dq
from scrooner_pipeline.mapper.derived_quarters import Copy, Stated, add_derived_quarters

D = date
M = Decimal(1_000_000)
CFO, CFI, CFF, CAPEX, REV = 1, 2, 3, 4, 5
INFO = {
    CFO: ("cfo_resolved", "cash_flow"),
    CFI: ("cash_flow_investing_resolved", "cash_flow"),
    CFF: ("cash_flow_financing_resolved", "cash_flow"),
    CAPEX: ("capex_resolved", "cash_flow"),
    REV: ("revenue_sanity_resolved", "income_statement"),
}
A = {  # (filed, form, period of report)
    "q1_19": (D(2019, 5, 7), "10-Q", D(2019, 3, 31)),
    "h1_19": (D(2019, 8, 6), "10-Q", D(2019, 6, 30)),
    "m9_19": (D(2019, 11, 5), "10-Q", D(2019, 9, 30)),
    "k_19": (D(2020, 2, 26), "10-K", D(2019, 12, 31)),
    "q1_20": (D(2020, 5, 5), "10-Q", D(2020, 3, 31)),
    "h1_20": (D(2020, 8, 4), "10-Q", D(2020, 6, 30)),
    "m9_20": (D(2020, 11, 3), "10-Q", D(2020, 9, 30)),
    "k_20": (D(2021, 2, 25), "10-K", D(2020, 12, 31)),
    "h1_21": (D(2021, 8, 4), "10-Q", D(2021, 6, 30)),
    "m9_21": (D(2021, 11, 5), "10-Q", D(2021, 9, 30)),
    "k_21": (D(2022, 2, 25), "10-K", D(2021, 12, 31)),
}
ACC = {
    "q1_19": "0000310158-19-000019",
    "h1_19": "0000310158-19-000037",
    "m9_19": "0000310158-19-000042",
    "k_19": "0000310158-20-000005",
    "q1_20": "0000310158-20-000009",
    "h1_20": "0000310158-20-000026",
    "m9_20": "0000310158-20-000030",
    "k_20": "0000310158-21-000004",
    "h1_21": "0000310158-21-000028",
    "m9_21": "0000310158-21-000032",
    "k_21": "0000310158-22-000003",
}


def _periods(y: int, base: int) -> dict[str, int]:
    return {k: base + i for i, k in enumerate(("Q1", "H1", "M9", "FY", "Q2", "Q3", "Q4"))}


P19, P20 = _periods(2019, 100), _periods(2020, 200)
PERIODS: dict[int, tuple[date, date, str]] = {}
for y, p in ((2019, P19), (2020, P20)):
    s = D(y, 1, 1)
    PERIODS.update(
        {
            p["Q1"]: (s, D(y, 3, 31), "duration"),
            p["H1"]: (s, D(y, 6, 30), "duration"),
            p["M9"]: (s, D(y, 9, 30), "duration"),
            p["FY"]: (s, D(y, 12, 31), "duration"),
            p["Q2"]: (D(y, 4, 1), D(y, 6, 30), "duration"),
            p["Q3"]: (D(y, 7, 1), D(y, 9, 30), "duration"),
            p["Q4"]: (D(y, 10, 1), D(y, 12, 31), "duration"),
        }
    )


def _copy(key: str, value: int, n: int) -> Copy:
    filed, form, por = A[key]
    return Copy(ACC[key], filed, form, por, Decimal(value) * M, (n,))


# concept -> {period id: ([(filing key, value in $M)] every authoritative print, the served value in $M)}
PRINTS = {
    CFO: {P19["M9"]: ([("m9_19", 8646)], 8646), P19["FY"]: ([("k_19", 13440), ("k_21", 8884)], 8884)},
    CFI: {P19["M9"]: ([("m9_19", -1866)], -1866), P19["FY"]: ([("k_19", -2629), ("k_21", -2529)], -2529)},
    CFF: {P19["M9"]: ([("m9_19", -6850)], -6850), P19["FY"]: ([("k_19", -8861), ("k_21", -8861)], -8861)},
    CAPEX: {
        P19["Q1"]: ([("q1_19", 595)], 595),
        P19["H1"]: ([("h1_19", 1377)], 1377),
        P19["M9"]: ([("m9_19", 2336)], 2336),
        P19["FY"]: ([("k_19", 3473), ("k_21", 3369)], 3369),
        P20["Q1"]: ([("q1_20", 986)], 986),
        P20["H1"]: ([("h1_20", 1654), ("h1_21", 1553)], 1553),
        P20["M9"]: ([("m9_20", 3170), ("m9_21", 2998)], 2998),
        P20["FY"]: ([("k_20", 4684), ("k_21", 4429)], 4429),
    },
    REV: {
        P19["M9"]: ([("m9_19", 34972)], 34972),
        P19["FY"]: ([("k_19", 46840), ("k_21", 39121)], 39121),
        P20["M9"]: ([("m9_20", 35479), ("m9_21", 30570)], 30570),
        P20["FY"]: ([("k_20", 47994), ("k_21", 41518)], 41518),
    },
}
# the stated discontinued amounts (authoritative core.fact of the tag-library elements, -22-000003 R9)
STATED = {
    (CFO, P19["FY"]): [Stated(Decimal(4556) * M, "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", ACC["k_21"])],
    (CFI, P19["FY"]): [Stated(Decimal(-100) * M, "CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations", ACC["k_21"])],
    (CFF, P19["FY"]): [Stated(Decimal(0), "CashProvidedByUsedInFinancingActivitiesDiscontinuedOperations", ACC["k_21"])],
}


def _run(concepts, stated=STATED, extra_cells=()):
    copies = dq.YtdCopies()
    cells: list[dict] = []
    n = 0
    for cid in concepts:
        for pid, (prints, served) in PRINTS[cid].items():
            cs = []
            for key, v in prints:
                n += 1
                cs.append(_copy(key, v, n))
            copies[(cid, pid)] = cs
            cells.append(
                {
                    "canonical_concept_id": cid,
                    "period_id": pid,
                    "value": Decimal(served) * M,
                    "value_source": "sec_api",
                    "source_fact_ids": [n],
                    "source_value_ids": [],
                }
            )
    cells.extend(extra_cells)
    copies.stated = dict(stated or {})
    stats: dict = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, PERIODS, copies)
    got = {(c["canonical_concept_id"], c["period_id"]): c for c in cells if c.get("_derived_quarter")}
    held = {(h["canonical_concept_id"], h["period_id"]): h["reason"] for h in stats["held"]}
    return got, held, stats, cells


def test_mrk_cash_flow_q4_2019_on_the_original_basis_is_served_with_the_residual_note():
    """CFO Q4 2019 = 13,440 - 8,646 = 4,794 (original pair, FY restated in -22-000003); the residual 13,440 - 8,884 =
    4,556 is the stated discontinued operating cash flow: served, the note names it. CFI likewise ((763), residual
    (100)). CFF is printed alike on both bases: (2,011), no badge, no note."""
    got, held, stats, _ = _run((CFO, CFI, CFF))
    q4 = got[(CFO, P19["Q4"])]
    assert q4["value"] == Decimal(4794) * M and q4["_original_basis"] == ("FY", ACC["k_21"])
    assert q4["_residual_note"] == (
        f"FY original {13440 * M} - served {8884 * M} = {4556 * M} = discontinued {4556 * M}"
        f" (CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations in {ACC['k_21']})"
    )
    assert f"; {dq.RESIDUAL_NOTE}: FY original" in q4["serve_note"]
    cfi = got[(CFI, P19["Q4"])]
    assert cfi["value"] == Decimal(-763) * M and cfi["_residual_note"].endswith(
        f"= discontinued {-100 * M} (CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations in {ACC['k_21']})"
    )
    cff = got[(CFF, P19["Q4"])]
    assert cff["value"] == Decimal(-2011) * M and not cff.get("_original_basis") and not cff.get("_residual_note")
    assert not held
    assert {(r["canonical_concept_id"], r["period_id"]) for r in stats["derived_quarters_residual"]} == {
        (CFO, P19["Q4"]),
        (CFI, P19["Q4"]),
    }


def test_mrk_cfo_q4_2019_without_the_stated_amount_or_with_another_amount_is_held_not_yet_verified():
    for stated in ({}, {(CFO, P19["FY"]): [Stated(Decimal(4555) * M, "X", ACC["k_21"])]}):
        got, held, stats, _ = _run((CFO,), stated=stated)
        assert (CFO, P19["Q4"]) not in got and held[(CFO, P19["Q4"])] == dq.RESIDUAL_REASON
        blank = [b for b in stats["blanks"] if b["period_id"] == P19["Q4"]][0]
        assert blank["defect_class"] == "guard_hidden" and blank["owner"] == dq.HOLD_OWNER
        assert blank["reason"].startswith("held by the tag-map mapper: not yet verified")
        assert "leaves 4556000000" in blank["reason"]


def test_mrk_capex_and_revenue_q4_2019_on_the_original_basis_are_held_no_stated_discontinued_line():
    """Capex 3,473 - 3,369 = 104 and revenue 46,840 - 39,121 = 7,719: neither data point has a stated discontinued line
    in the tag library, so the badged Q4 (capex 1,137, revenue 11,868) is held, never shown without a verified note.
    The capex quarters still tile the year: 595 + 782 + 959 + 1,137 = 3,473 against the served 3,369."""
    got, held, _, _ = _run((CAPEX, REV))
    assert held[(CAPEX, P19["Q4"])] == dq.RESIDUAL_REASON and (CAPEX, P19["Q4"]) not in got
    assert held[(REV, P19["Q4"])] == dq.RESIDUAL_REASON and (REV, P19["Q4"]) not in got
    # Q2 and Q3 2019 rest on prints no filing restates: served, no badge, no note
    assert got[(CAPEX, P19["Q2"])]["value"] == Decimal(782) * M and not got[(CAPEX, P19["Q2"])].get("_original_basis")
    assert got[(CAPEX, P19["Q3"])]["value"] == Decimal(959) * M


def test_mrk_capex_2020_mixed_bases_are_never_summed_into_a_shown_year():
    """2020 capex: Q2 668, Q3 1,516 and Q4 1,514 on the original basis (sum with Q1 986 = 4,684, the original FY) beside a
    served continuing FY 4,429: every badged quarter is checked (residuals 101 / 172 / 255, none stated) and never
    shown. Q3 and Q4 fall back to the next year's continuing pairs (9M 2,998 - 6M 1,553 = 1,445; FY 4,429 - 9M 2,998 =
    1,431), badged recast_basis; Q2 has no continuing Q1 2020 print in the fixture: hidden."""
    got, held, stats, _ = _run((CAPEX,))
    assert held[(CAPEX, P20["Q2"])] == dq.RESIDUAL_REASON and (CAPEX, P20["Q2"]) not in got
    for q, v, accs in (("Q3", 1445, ("m9_21", "h1_21")), ("Q4", 1431, ("k_21", "m9_21"))):
        c = got[(CAPEX, P20[q])]
        assert c["value"] == Decimal(v) * M and c["_recast_basis"] == tuple(ACC[k] for k in accs)
        assert (CAPEX, P20[q]) not in held and not c.get("_original_basis")
    assert all(got[(CAPEX, P20[q])]["value"] not in (Decimal(1516) * M, Decimal(1514) * M) for q in ("Q3", "Q4"))


def test_mrk_revenue_q4_2020_falls_back_to_the_recast_basis_pair():
    """Revenue Q4 2020 on the original basis = 47,994 - 35,479 = 12,515, the FY restated in the FY2021 10-K
    (-22-000003, the Organon spin-off). Residual 47,994 - 41,518 = 6,476: revenue has no stated discontinued line, so it
    does not verify. Rule @5: the next year's pair, both on the continuing basis: FY2021 10-K 41,518 - Q3 2021 10-Q
    30,570 = 10,948, badged recast_basis; never 12,515 and never the mix 41,518 - 35,479 = 6,039."""
    got, held, stats, _ = _run((REV,))
    q4 = got[(REV, P20["Q4"])]
    assert q4["value"] == Decimal(10948) * M and (REV, P20["Q4"]) not in held
    assert q4["_recast_basis"] == (ACC["k_21"], ACC["m9_21"]) == q4["_vintage_accessions"]
    assert q4["_vintage_basis"] == "next_year_comparative_pair"
    assert not q4.get("_original_basis") and not q4.get("_residual_note") and "_fallback" not in q4
    assert q4["serve_note"].startswith(
        f"{dq.LABEL}: FY {41518 * M} ({ACC['k_21']}) - M9 {30570 * M} ({ACC['m9_21']})"
    )
    assert f"{dq.RECAST_BASIS}: the original basis (FY restated in {ACC['k_21']}) did not verify" in q4["serve_note"]
    assert "leaves 6476000000" in q4["serve_note"]
    assert {(r["canonical_concept_id"], r["period_id"]) for r in stats["derived_quarters_recast_basis"]} == {
        (REV, P20["Q4"])
    }
    # 2019 has no next-year recast pair (the FY2020 10-K and Q3 2020 10-Q print the whole company): still hidden
    assert held[(REV, P19["Q4"])] == dq.RESIDUAL_REASON and (REV, P19["Q4"]) not in got


def test_mrk_revenue_q4_2020_is_hidden_when_decision_12_guards_the_pair_or_no_pair_exists():
    """No single-vintage pair, no quarter: without the Q3 2021 10-Q's comparative, or with an amendment of the FY2021
    10-K filed between the two inputs (decision 12's recast_between), Q4 2020 is hidden, reason code shown."""
    saved = PRINTS[REV][P20["M9"]], PRINTS[REV][P20["FY"]]
    try:
        PRINTS[REV][P20["M9"]] = ([("m9_20", 35479)], 30570)
        got, held, _, _ = _run((REV,))
        assert (REV, P20["Q4"]) not in got and held[(REV, P20["Q4"])] == dq.RESIDUAL_REASON
        # the fallback is only for a residual that fails: served on the original basis (residual 0), the original pair
        # 47,994 - 35,479 = 12,515 stays, badged original_basis, though a recast pair exists
        PRINTS[REV][P20["M9"]] = (saved[0][0], 35479)
        PRINTS[REV][P20["FY"]] = (saved[1][0], 47994)
        got, held, stats, _ = _run((REV,))
        q4 = got[(REV, P20["Q4"])]
        assert q4["value"] == Decimal(12515) * M and q4["_original_basis"] == ("FY", ACC["k_21"])
        assert not q4.get("_recast_basis") and not stats["derived_quarters_recast_basis"]
    finally:
        PRINTS[REV][P20["M9"]], PRINTS[REV][P20["FY"]] = saved
    fb = dq.pick_recast_pair(
        [_copy("k_20", 47994, 1), _copy("k_21", 41518, 2)],
        [_copy("m9_20", 35479, 3), _copy("m9_21", 30570, 4)],
        D(2020, 12, 31),
        D(2020, 9, 30),
    )
    assert fb.pair is not None and (fb.big.accession, fb.small.accession) == (ACC["k_21"], ACC["m9_21"])
    amend = dq.Filing("0000310158-21-000099", "10-K/A", D(2021, 12, 1), D(2020, 12, 31))
    fb = dq.pick_recast_pair(
        [_copy("k_20", 47994, 1), _copy("k_21", 41518, 2)],
        [_copy("m9_20", 35479, 3), _copy("m9_21", 30570, 4)],
        D(2020, 12, 31),
        D(2020, 9, 30),
        [amend],
    )
    assert fb.pair is None and fb.reason == dq.HOLD_REASON


def test_the_quarter_sum_catches_a_tile_the_per_input_check_passes():
    """Q4 on the original basis passes its own input check (FY residual 4,556 = the stated amount), but Q1-Q3 are served
    on another basis (synthetic 2,000 / 2,500 / 3,000): the four quarters sum to 12,294 against the served FY 8,884, a
    residual of 3,410 that is not the stated 4,556: held. With the original-basis quarters (1,336 / 1,748 / 5,562) the
    tile sums to 13,440 and the residual is the stated 4,556: served, the note carries the quarter sum."""
    extra = [
        {"canonical_concept_id": CFO, "period_id": P19[q], "value": Decimal(v) * M, "value_source": "sec_api",
         "source_fact_ids": [900 + i], "source_value_ids": []}
        for i, (q, v) in enumerate((("Q1", 2000), ("Q2", 2500), ("Q3", 3000)))
    ]  # fmt: skip
    got, held, _, _ = _run((CFO,), extra_cells=extra)
    assert held[(CFO, P19["Q4"])] == dq.RESIDUAL_REASON and (CFO, P19["Q4"]) not in got
    # on the original basis the same three quarters (1,336 + 1,748 + 5,562 = 8,646) tile to 13,440: residual 4,556 stated
    orig = [dict(e, value=Decimal(v) * M) for e, v in zip(extra, (1336, 1748, 5562))]
    got, held, _, _ = _run((CFO,), extra_cells=orig)
    assert got[(CFO, P19["Q4"])]["_residual_note"].endswith(
        f"quarters sum {13440 * M}, FY {8884 * M}, residual {4556 * M} = discontinued {4556 * M}"
        f" (CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations in {ACC['k_21']})"
    )


def test_mrk_fcf_q4_2019_is_never_computed_from_a_held_original_basis_capex():
    """fcf = cfo - capex (registry). Q4 2019 cfo is served (verified residual), capex is held: fcf has no capex input and
    is null (incomplete), never 4,794 - 1,137 = 3,657 on an unverified basis."""
    from scrooner_pipeline.metrics import engine
    from scrooner_pipeline.metrics.registry import get_registry

    got, held, _, _ = _run((CFO, CAPEX))
    values = {
        name: (got[(cid, P19["Q4"])]["value"] if (cid, P19["Q4"]) in got else None)
        for name, cid in (("cfo", CFO), ("capex", CAPEX))
    }
    assert values["cfo"] == Decimal(4794) * M and values["capex"] is None
    res = engine.evaluate(get_registry()["fcf"], engine.DictEnv(values=values))
    assert res.value is None and res.reason


def test_residual_verdict_and_tile_are_pure():
    ok, res, s = dq.residual_verdict(Decimal(13440) * M, Decimal(8884) * M, STATED[(CFO, P19["FY"])])
    assert ok and res == Decimal(4556) * M and s is STATED[(CFO, P19["FY"])][0]
    assert dq.residual_verdict(Decimal(100), Decimal(100))[0:2] == (True, Decimal(0))
    assert not dq.residual_verdict(Decimal(13440) * M, Decimal(8884) * M, [])[0]
    # one unit off the stated amount is not a match (rounding is never waved through)
    assert not dq.residual_verdict(Decimal(13440) * M, Decimal(8884) * M, [Stated(Decimal(4555) * M, "X", "a")])[0]
    fy = (D(2019, 1, 1), D(2019, 12, 31))
    qs = [PERIODS[P19[q]][:2] for q in ("Q1", "Q2", "Q3", "Q4")]
    assert dq.quarter_tile(fy, qs) == sorted(qs, key=lambda w: w[1])
    assert dq.quarter_tile(fy, qs[:3]) is None
    gap = [*qs[:3], (D(2019, 11, 1), D(2019, 12, 31))]
    assert dq.quarter_tile(fy, gap) is None
    assert dq.quarter_tile(fy, [(a - timedelta(days=0), b) for a, b in qs]) is not None


def test_stated_from_rows_applies_the_library_sign_and_the_inputs_unit():
    """STATED_SQL rows (period_id, tag, value, accession, unit) -> Stated in the data point's served sign; a row in a
    unit other than the input's own authoritative copies, of another period or of an unlisted element is not read."""
    wanted = {(CFO, 10): ({"Disc": 1, "DiscNeg": -1}, frozenset({"usd"}))}
    rows = [
        (10, "Disc", Decimal(5), "a", "USD"),
        (10, "DiscNeg", Decimal(7), "b", "usd"),
        (10, "Disc", Decimal(9), "c", "EUR"),
        (11, "Disc", Decimal(3), "d", "USD"),
        (10, "Other", Decimal(4), "e", "USD"),
    ]
    assert dq.stated_from_rows(rows, wanted) == {
        (CFO, 10): [Stated(Decimal(5), "Disc", "a"), Stated(Decimal(-7), "DiscNeg", "b")]
    }


def test_the_library_lists_the_cash_flow_totals_discontinued_elements_only():
    from scrooner_pipeline.mapper import concept_discontinued as cd

    assert cd.elements("cfo_resolved") == {"CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations": 1}
    assert cd.elements("cash_flow_investing") == {"CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations": 1}
    assert cd.elements("cash_flow_financing_resolved") == {
        "CashProvidedByUsedInFinancingActivitiesDiscontinuedOperations": 1
    }
    assert cd.elements("capex_resolved") == {} and cd.elements("revenue_sanity_resolved") == {}


# Gogo (GOGO, CIK 0001537054) FY2018 cash flow: the FY2020 10-K 0001564590-21-012575 (R6, FILING-CHECKED on sec.gov
# 2026-12-26) recasts 2018 after the commercial-aviation sale: continuing CFO 1,892K, CFI 162,820K, CFF 29,654K and
# discontinued CFO (84,203)K, CFI (121,014)K, CFF (2,340)K. The original FY2018 10-K (0001193125-19-046812) and Q3 2018
# 10-Q (0001193125-18-319287) print the undivided totals (core.fact, DATA-INFERRED; FY = continuing + discontinued).
G_ACC = {"m9": "0001193125-18-319287", "k18": "0001193125-19-046812", "k20": "0001564590-21-012575"}
G_FILED = {"m9": D(2018, 11, 6), "k18": D(2019, 2, 21), "k20": D(2021, 3, 16)}
G_POR = {"m9": D(2018, 9, 30), "k18": D(2018, 12, 31), "k20": D(2020, 12, 31)}
G = {  # concept: (9M original, FY original, FY continuing (served), stated discontinued), $K
    CFO: (-91896, -82311, 1892, -84203),
    CFI: (-195, 41806, 162820, -121014),
    CFF: (-1545, 27314, 29654, -2340),
}
G_P = {"M9": 301, "FY": 302, "Q4": 303}
G_PERIODS = {
    301: (D(2018, 1, 1), D(2018, 9, 30), "duration"),
    302: (D(2018, 1, 1), D(2018, 12, 31), "duration"),
    303: (D(2018, 10, 1), D(2018, 12, 31), "duration"),
}
G_EL = {
    CFO: "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations",
    CFI: "CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations",
    CFF: "CashProvidedByUsedInFinancingActivitiesDiscontinuedOperations",
}


def _gogo(with_stated=True):
    K = Decimal(1000)
    m9, fy = G_P["M9"], G_P["FY"]
    copies = dq.YtdCopies()
    cells = []
    for n, (cid, (v9, vfy, vcont, _d)) in enumerate(G.items()):
        copies[(cid, m9)] = [Copy(G_ACC["m9"], G_FILED["m9"], "10-Q", G_POR["m9"], Decimal(v9) * K, (10 * n + 1,))]
        copies[(cid, fy)] = [
            Copy(G_ACC["k18"], G_FILED["k18"], "10-K", G_POR["k18"], Decimal(vfy) * K, (10 * n + 2,)),
            Copy(G_ACC["k20"], G_FILED["k20"], "10-K", G_POR["k20"], Decimal(vcont) * K, (10 * n + 3,)),
        ]
        for pid, v, f in ((m9, v9, 10 * n + 1), (fy, vcont, 10 * n + 3)):
            cells.append({"canonical_concept_id": cid, "period_id": pid, "value": Decimal(v) * K,
                          "value_source": "sec_api", "source_fact_ids": [f], "source_value_ids": []})  # fmt: skip
    copies.stated = (
        {(cid, fy): [Stated(Decimal(d) * K, G_EL[cid], G_ACC["k20"])] for cid, (*_r, d) in G.items()}
        if with_stated
        else {}
    )
    stats: dict = {"held": [], "blanks": []}
    add_derived_quarters(cells, stats, INFO, G_PERIODS, copies)
    got = {c["canonical_concept_id"]: c for c in cells if c.get("_derived_quarter")}
    return got, {h["canonical_concept_id"]: h["reason"] for h in stats["held"]}


def test_gogo_q4_2018_cash_flow_on_the_original_basis_is_served_with_the_stated_discontinued_residual():
    """Q4 2018 = original FY - original 9M: CFO 9,585K, CFI 42,001K, CFF 28,859K, each badged FY restated in the FY2020
    10-K; the residual (original FY - served continuing FY) equals the stated discontinued amount of R6."""
    got, held = _gogo()
    assert not held
    for cid, q4 in ((CFO, 9585), (CFI, 42001), (CFF, 28859)):
        c = got[cid]
        assert c["value"] == Decimal(q4) * 1000 and c["_original_basis"] == ("FY", G_ACC["k20"])
        d = G[cid][3] * 1000
        assert c["_residual_note"].endswith(f"= discontinued {d} ({G_EL[cid]} in {G_ACC['k20']})")
    got, held = _gogo(with_stated=False)  # without the stated amounts: none is shown
    assert not got and set(held.values()) == {dq.RESIDUAL_REASON}
