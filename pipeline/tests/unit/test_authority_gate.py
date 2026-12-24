"""mapper/cell_rules.authority_gate: the one check every resolver cell passes before analytics.canonical_fact is written.

Rule 1 (hard rule): core.fact.is_authoritative = false is a hard filter. Rule 3 (decision 12): a coarser-rounded later
comparative is not a restatement; the own-period print is served at full precision, citing the authoritative fact."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.mapper import cell_rules as cr

KEY = (1, 10, 16, 100)
END = date(2022, 1, 31)


def _f(i, value, auth, acc, filed, form="10-K", derived=False, key=KEY):
    return cr.FactCopy(i, key, D(value), auth, derived, acc, form, filed, "NetIncomeLoss", END, 4)


def _cell(value, ids, vs="sec_api"):
    return {
        "canonical_concept_id": 7,
        "period_id": 100,
        "value": D(value),
        "value_source": vs,
        "source_fact_ids": ids,
        "source_value_ids": [],
    }


# OKTA net income FY2022 (live 2026-12-22): own 10-K -848,411,000 (not authoritative), FY2023 and FY2024 10-Ks -848,000,000
OWN = _f(16, "-848411000", False, "A22", date(2022, 3, 7))
MID = _f(18, "-848000000", False, "A23", date(2023, 3, 3))
AUTH = _f(20, "-848000000", True, "A24", date(2024, 3, 1))
PROXY = _f(22, "-848000000", False, "P26", date(2026, 5, 7), form="DEF 14A")
SIB = {KEY: [OWN, MID, AUTH, PROXY]}
FSN = {
    ("A22", "NetIncomeLoss", END, 4): [(D("-848411000"), -3, 9001)],
    ("A24", "NetIncomeLoss", END, 4): [(D("-848000000"), -6, 9003)],
}


def _gate(cells, sib=SIB, fsn=FSN):
    copies = {x.id: x for v in sib.values() for x in v}
    return cr.gate_cells(cells, copies, sib, fsn)


def test_okta_tag_era_cell_serves_the_own_period_print_at_full_precision():
    r = _gate([_cell("-848000000", [20])])
    (c,) = r.cells
    assert c["value"] == D("-848411000")
    assert c["source_fact_ids"] == [20]  # still the authoritative fact
    assert c["source_value_ids"] == [9001]  # the own 10-K's print carries the digits
    assert r.held == [] and len(r.refined) == 1


def test_okta_direct_cell_citing_the_non_authoritative_own_fact_is_recited():
    (c,) = _gate([_cell("-848411000", [16])]).cells
    assert (c["value"], c["source_fact_ids"], c["source_value_ids"]) == (D("-848411000"), [20], [9001])


def test_a_signed_cell_keeps_its_sign():
    (c,) = _gate([_cell("848000000", [20])]).cells
    assert c["value"] == D("848411000")


def test_a_real_restatement_is_not_refined_and_its_old_copy_never_cites_core_fact():
    own = _f(16, "-850411000", False, "A22", date(2022, 3, 7))
    sib = {KEY: [own, AUTH]}
    fsn = {("A22", "NetIncomeLoss", END, 4): [(D("-850411000"), -3, 9001)]}
    r = _gate([_cell("-848000000", [20])], sib, fsn)
    assert r.cells[0]["value"] == D("-848000000") and r.refined == []
    # the pinned filing's face number is served from its own XBRL print, the non-authoritative core.fact is never cited
    (c,) = _gate([_cell("-850411000", [16])], sib, fsn).cells
    assert (c["value"], c["source_fact_ids"], c["source_value_ids"], c["value_source"]) == (
        D("-850411000"), [], [9001], "fsn_xbrl")
    # without that print: HELD
    r = _gate([_cell("-850411000", [16])], sib, {})
    assert r.cells == [] and r.held[0]["reason"] == cr.HOLD_NOT_AUTHORITATIVE_VALUE


def test_no_authoritative_copy_and_a_real_conflict():
    # WY cash FY2015 (fact 7550819): every copy is_authoritative = false (1,012M then 1,011M)
    a = _f(1, "1012000000", False, "W16", date(2016, 2, 17))
    b = _f(2, "1011000000", False, "W17", date(2017, 2, 24))
    assert cr.rounding_only_print([a, b]) is None
    fsn = {("W17", "NetIncomeLoss", END, 4): [(D("1011000000"), -6, 7)]}
    (c,) = _gate([_cell("1011000000", [2])], {KEY: [a, b]}, fsn).cells
    assert (c["source_fact_ids"], c["source_value_ids"]) == ([], [7])
    r = _gate([_cell("1011000000", [2])], {KEY: [a, b]}, {})
    assert r.cells == [] and r.held[0]["reason"] == cr.HOLD_NO_AUTHORITATIVE


def test_a_sum_never_cites_a_non_authoritative_part():
    k2 = (1, 11, 16, 100)
    p1 = _f(30, "100", True, "A24", date(2024, 3, 1))
    p2 = _f(31, "50", False, "A22", date(2022, 3, 7), key=k2)
    fsn = {("A22", "NetIncomeLoss", END, 4): [(D("50"), 0, 55)]}
    (c,) = _gate([_cell("150", [30, 31])], {KEY: [p1], k2: [p2]}, fsn).cells
    assert (c["source_fact_ids"], c["source_value_ids"], c["value"]) == ([30], [55], D("150"))


def test_no_authoritative_copy_but_only_rounding_serves_the_filing_print():
    # OKTA accounts payable FY2022: 20,203,000 in its own 10-K, 20,000,000 in a later one; Stage 2e marked both false
    own = _f(40, "20203000", False, "A22", date(2022, 3, 7))
    later = _f(41, "20000000", False, "A24", date(2024, 3, 1))
    fsn = {("A22", "NetIncomeLoss", END, 4): [(D("20203000"), -3, 9100)]}
    for cited, shown in ((40, "20203000"), (41, "20000000")):
        (c,) = _gate([_cell(shown, [cited])], {KEY: [own, later]}, fsn).cells
        assert c["value"] == D("20203000")
        assert (c["source_fact_ids"], c["source_value_ids"], c["value_source"]) == ([], [9100], "fsn_xbrl")
    r = _gate([_cell("20203000", [40])], {KEY: [own, later]}, {})  # nothing to cite: held
    assert r.cells == [] and r.held[0]["reason"] == cr.HOLD_NO_AUTHORITATIVE


def test_same_number_non_authoritative_part_is_recited_in_a_sum():
    k2 = (1, 11, 16, 100)
    p1 = _f(30, "100", True, "A24", date(2024, 3, 1))
    p2old = _f(31, "50", False, "A22", date(2022, 3, 7), key=k2)
    p2 = _f(32, "50", True, "A24", date(2024, 3, 1), key=k2)
    r = _gate([_cell("150", [30, 31])], {KEY: [p1], k2: [p2old, p2]}, {})
    assert r.cells[0]["source_fact_ids"] == [30, 32] and r.recited == 1


def test_no_fsn_print_of_the_finer_copy_keeps_the_authoritative_value():
    r = _gate([_cell("-848000000", [20])], fsn={})
    assert r.cells[0]["value"] == D("-848000000") and r.refined == []


def test_the_authoritative_copys_own_precision_rules():
    # the later print is exact (decimals -3) and merely round: 848,000,000 is not 848,411,000 rounded
    fsn = {**FSN, ("A24", "NetIncomeLoss", END, 4): [(D("-848000000"), -3, 9003)]}
    r = _gate([_cell("-848000000", [20])], fsn=fsn)
    assert r.cells[0]["value"] == D("-848000000") and r.refined == []


def test_two_finer_numbers_are_never_picked():
    other = _f(17, "-848390000", False, "A22A", date(2022, 6, 1), form="10-K/A")
    fsn = {**FSN, ("A22A", "NetIncomeLoss", END, 4): [(D("-848390000"), -3, 9002)]}
    assert _gate([_cell("-848000000", [20])], {KEY: [OWN, other, AUTH]}, fsn).refined == []


def test_inferred_decimals_and_coarser_print():
    assert cr.inferred_decimals(D("-848000000")) == -6
    assert cr.inferred_decimals(D("1.25")) == 2
    assert cr.is_coarser_print(D("-848000000"), D("-848411000"))
    assert not cr.is_coarser_print(D("-848411000"), D("-848000000"))
    assert not cr.is_coarser_print(D("1000000"), D("1400000"))  # one significant digit proves nothing
    assert not cr.is_coarser_print(D("241000000"), D("241600000"))


def test_a_later_print_at_its_own_precision_is_a_restatement_not_rounding():
    # BMY taxes paid FY2019 (certified): 1,503M in the FY2019 10-K, 1,500M at decimals -6 in the FY2020 10-K (a restatement),
    # 1.5B at decimals -8 in the FY2021 10-K (authoritative). The authoritative copy rounds 1,503M, but the FY2020 print says no
    own = _f(1, "1503000000", False, "B20", date(2020, 2, 1))
    mid = _f(2, "1500000000", False, "B21", date(2021, 2, 1))
    auth = _f(3, "1500000000", True, "B22", date(2022, 2, 1))
    fsn = {
        ("B20", "NetIncomeLoss", END, 4): [(D("1503000000"), -6, 1)],
        ("B21", "NetIncomeLoss", END, 4): [(D("1500000000"), -6, 2)],
        ("B22", "NetIncomeLoss", END, 4): [(D("1500000000"), -8, 3)],
    }
    r = _gate([_cell("1500000000", [3])], {KEY: [own, mid, auth]}, fsn)
    assert r.cells[0]["value"] == D("1500000000") and r.refined == []
    # without the FY2020 print it is rounding, and the own-period print is served
    r = _gate([_cell("1500000000", [3])], {KEY: [own, auth]}, fsn)
    assert r.cells[0]["value"] == D("1503000000")
