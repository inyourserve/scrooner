"""Quarter grain of the display state (launch item 2026-12-22: the app shows proven quarterly figures).

Pure tests of top100_coverage's quarter rules (pick_quarters, quarter_presence, derived_quarter_parts, quarter_badge,
apply_quarter_display) and of the writer's table rows for grain Q (cell_display_state.state_rows)."""

from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import top100_coverage as t100

QP = t100.QuarterPeriod
K = "0000000001-24-000010"  # the 10-K closing FY2024 (2024-09-28)
Q3 = "0000000001-24-000008"  # the 10-Q of 9M FY2024 (2024-06-29)


def _q(dp="net_income", end="2024-09-28", cls="PROVEN", value="14736", **kw):
    r = {
        "rank": 1,
        "ticker": "T",
        "company_id": 7,
        "data_point": dp,
        "fiscal_year": 2024,
        "fiscal_period": "Q4",
        "period_start": "2024-06-30",
        "period_end": end,
        "class": cls,
        "reason_code": "",
        "reason": "",
        "shown_value": value,
        "proof_verdict": "PROVEN" if cls == "PROVEN" else "",
        "accession": K,
        "r_page": "R4.htm",
        "tag": "NetIncomeLoss",
        "parts": "",
        "evidence": "",
        "_grain": "Q",
        "_proof_name": f"{dp}_resolved",
        "_checks": {},
        "_family": "company_tag_map",
        "_canonical_fact_id": 99,
        "_sector": "general",
        "_q_presence": {
            "presenting": (K, "own"),
            "first_10q": None,
            "before_first": False,
        },
    }
    r.update(kw)
    return r


def _derived_checks(ytd="93736", prior="79000", yq=4, pq=3, ya=K, pa=Q3):
    return {
        "derivation": {"source": "derived_inputs", "status": "n/a"},
        "period_length": {"status": "pass", "ytd_qtrs": yq, "prior_qtrs": pq},
        "components_sum": {
            "why": "derived by subtraction of two printed year-to-date lines",
            "inputs": {
                "ytd": ytd,
                "prior": prior,
                "ytd_accession": ya,
                "prior_accession": pa,
            },
        },
    }


def _fy(
    dp="net_income",
    end="2024-09-28",
    display=t100.SHOWN_VALUE,
    badge="as_printed",
    tag="NetIncomeLoss",
    **kw,
):
    r = {
        "company_id": 7,
        "data_point": dp,
        "period_end": end,
        "display": display,
        "hide_class": kw.pop("hide_class", ""),
        "_badge": badge if display == t100.SHOWN_VALUE else None,
        "tag": tag,
        "evidence": "",
        "reason": "",
        "accession": K,
    }
    r.update(kw)
    return r


# ---- periods and presence -------------------------------------------------------------------------------------------


def test_pick_quarters_keeps_one_period_per_end_by_keyed_cells():
    a = QP(2017, "Q1", date(2016, 7, 1), date(2016, 9, 30))
    b = QP(2017, "Q1", date(2016, 7, 2), date(2016, 9, 30))
    c = QP(2017, "Q2", date(2016, 10, 1), date(2016, 12, 31))
    assert t100.pick_quarters(
        [b, a, c], {(b.start, b.end): 3, (a.start, a.end): 1}
    ) == [b, c]
    assert t100.pick_quarters([b, a, c], {}) == [
        a,
        c,
    ]  # no cell keyed: the earlier start


def test_quarter_presence_own_10q_q4_10k_and_comparative():
    fl = [
        (date(2023, 12, 31), "A1", "10-Q"),
        (date(2024, 3, 31), "A2", "10-Q"),
        (date(2024, 6, 30), "A3", "10-Q"),
        (date(2024, 9, 30), "AK", "10-K"),
        (date(2025, 3, 31), "B2", "10-Q"),
    ]
    own = t100.quarter_presence(fl, date(2024, 1, 1), date(2024, 3, 30))
    assert own["presenting"][0] == "A2" and not own["before_first"]
    q4 = t100.quarter_presence(fl, date(2024, 6, 30), date(2024, 9, 28))
    assert q4["presenting"][0] == "AK"
    # 2023-03 quarter: before the first 10-Q, but the next year's 10-Q (A2) prints it as a comparative: presented
    comp = t100.quarter_presence(fl, date(2023, 1, 1), date(2023, 4, 1))
    assert (
        comp["presenting"] == ("A2", "next year's 10-Q comparative column")
        and comp["before_first"]
    )


def test_quarter_presence_hidden_cases_carry_evidence():
    fl = [
        (date(2024, 3, 31), "A2", "10-Q"),
        (date(2024, 9, 30), "AK", "10-K"),
        (date(2025, 3, 31), "B2", "10-Q"),
    ]
    before = t100.quarter_presence(fl, date(2022, 7, 1), date(2022, 9, 30))
    assert before["presenting"] is None and before["before_first"]
    assert (
        "before the company's first 10-Q A2" in before["evidence"]
        and before["evidence_accession"] == "A2"
    )
    # inside the history, no own 10-Q (2024-06 missing), no comparative (2025-06 not filed): a gap quarter
    gap = t100.quarter_presence(fl, date(2024, 4, 1), date(2024, 6, 29))
    assert gap["presenting"] is None and not gap["before_first"]
    assert "previous A2" in gap["evidence"] and "next AK" in gap["evidence"]
    none = t100.quarter_presence(
        [(date(2024, 9, 30), "AK", "20-F")], date(2024, 4, 1), date(2024, 6, 30)
    )
    assert (
        none["presenting"] is None
        and none["before_first"]
        and "files no 10-Q" in none["evidence"]
    )


# ---- derived quarters -----------------------------------------------------------------------------------------------


def test_derived_q4_has_badge_and_parts_from_its_proof():
    r = _q(_checks=_derived_checks(), _family=t100.DERIVED_QUARTER_FAMILY)
    badge, parts, problem = t100.derived_quarter_parts(r)
    assert (badge, problem) == ("derived:fy-9m", "")
    assert parts == f"NetIncomeLoss[4q]=93736@{K}; -NetIncomeLoss[3q]=79000@{Q3}"


REST = "0000000001-25-000011"  # a later 10-K restating the FY2024 column


def test_original_basis_quarter_has_the_suffixed_badge_and_names_the_restating_filing():
    """Option (2) (Dhairya 2026-12-26): a quarter served on its original pair whose input a later filing restates is
    badged derived:<ytd>-<prior>:original_basis and its evidence says '<input> restated in <accession>'."""
    r = _q(_checks=_derived_checks(), _restated_in=("FY", REST))
    assert t100.derived_quarter_parts(r)[0] == "derived:fy-9m:original_basis"
    note = f"FY original 93,736 - restated 93,000 = 736 = discontinued 736 (Disc in {REST})"
    q4 = _q(_checks=_derived_checks(), _restated_in=("FY", REST), _residual=(True, note))
    plain = _q(_checks=_derived_checks())
    t100.apply_quarter_display([q4, plain], [])
    assert (q4["display"], q4["badge"]) == (t100.SHOWN_VALUE, "derived:fy-9m:original_basis")
    assert q4["_shown_evidence"] == f"parts: {q4['parts']}; original basis: FY restated in {REST}; residual: {note}"
    assert plain["badge"] == "derived:fy-9m" and "restated" not in plain["_shown_evidence"]
    rows = cds.state_rows([q4], [], "run", "v")
    i = {c: k for k, c in enumerate(cds.COLUMNS + cds.BADGE_COLUMNS)}
    assert rows[0][i["badge"]] == "derived:fy-9m:original_basis"
    assert rows[0][i["evidence"]].endswith(f"FY restated in {REST}; residual: {note}")
    r6 = _q(end="2024-06-29", period_start="2024-03-31", value="3",
            _checks=_derived_checks(ytd="5", prior="2", yq=3, pq=2), _restated_in=("9M", REST))
    assert t100.derived_quarter_parts(r6)[0] == "derived:9m-6m:original_basis"


def test_a_sibling_prior_line_is_stated_and_badged_and_the_switch_holds_original_basis(monkeypatch):
    from scrooner_pipeline.mapper import derived_quarters as dq

    checks = _derived_checks()
    checks["components_sum"]["inputs"]["prior_tag"] = "NetIncomeLossAvailableToCommonStockholdersBasic"
    r = _q(_checks=checks)
    badge, parts, problem = t100.derived_quarter_parts(r)
    assert (badge, problem) == ("derived:fy-9m:sibling_element", "")
    assert parts.endswith(f"-NetIncomeLossAvailableToCommonStockholdersBasic[3q]=79000@{Q3}")
    q4 = _q(_checks=checks, _restated_in=("FY", REST), _residual=(True, "FY original 93,736 - restated 93,736 = 0"))
    t100.apply_quarter_display([q4], [])
    assert q4["badge"] == "derived:fy-9m:original_basis:sibling_element"
    assert q4["_shown_evidence"].endswith(f"9M printed as NetIncomeLossAvailableToCommonStockholdersBasic in {Q3}")
    # THE switch (derived_quarters.ORIGINAL_BASIS_SERVES) off: an original-basis quarter is not shown; a plain one is
    monkeypatch.setattr(dq, "ORIGINAL_BASIS_SERVES", False)
    off = _q(_checks=_derived_checks(), _restated_in=("FY", REST))
    assert t100.derived_quarter_parts(off)[2] == t100.Q_ORIGINAL_BASIS_OFF
    plain = _q(_checks=_derived_checks())
    t100.apply_quarter_display([off, plain], [])
    assert off["display"] == t100.OPEN and off["reason_code"] == t100.Q_ORIGINAL_BASIS_OFF
    assert plain["badge"] == "derived:fy-9m"


def test_an_original_basis_quarter_with_an_unverified_residual_is_open_not_yet_verified():
    """Founder ruling 2026-12-26 (option 2): the residual of an original-basis quarter is checked, never skipped. An
    unverified residual (or one never computed) is OPEN 'not yet verified' with reason original_basis_residual_unverified."""
    bad = _q(_checks=_derived_checks(), _restated_in=("FY", REST),
             _residual=(False, "FY original 93,736 minus FY restated 93,000 leaves 736"))
    never = _q(_checks=_derived_checks(), _restated_in=("FY", REST))
    t100.apply_quarter_display([bad, never], [])
    for r in (bad, never):
        assert r["display"] == t100.OPEN and r["reason_code"] == t100.Q_RESIDUAL_UNVERIFIED and not r["badge"]
    assert "leaves 736" in bad["reason"] and "not computed" in never["reason"]


def test_residual_of_verifies_against_the_stated_discontinued_amount():
    """MRK FY2019 CFO (FILING-CHECKED, 0000310158-22-000003 R9): original 13,440 (0000310158-20-000005) - restated
    continuing 8,884 = 4,556, the stated discontinued operating cash flow. Capex has no library element: unverified."""
    acc = "0000310158-22-000003"
    start, end = date(2019, 1, 1), date(2019, 12, 31)
    d = ("FY", acc, Decimal("13440000000"), Decimal("8884000000"), start, end)
    stated = {(7, "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", start, end): [(Decimal("4556000000"), acc)]}
    ok, note = t100.residual_of(_q(dp="cfo"), d, stated)
    assert ok and note.endswith(f"= discontinued 4556000000 (CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations in {acc})")
    assert not t100.residual_of(_q(dp="cfo"), d, {})[0]  # no stated amount
    off = {k: [(Decimal("4555000000"), acc)] for k in stated}  # a stated amount that is not the residual
    assert not t100.residual_of(_q(dp="cfo"), d, off)[0]
    cap = ("FY", acc, Decimal("3473000000"), Decimal("3369000000"), start, end)
    assert not t100.residual_of(_q(dp="capex"), cap, stated)[0]  # capex: no stated element in the library
    same = ("FY", acc, Decimal("2011000000"), Decimal("2011000000"), start, end)
    assert t100.residual_of(_q(dp="capex"), same, {})[0]  # a zero residual needs no stated amount


def test_restated_input_finds_the_earliest_later_print_of_another_value():
    r = _q(_checks=_derived_checks())  # FY 93,736 in K, 9M 79,000 in Q3
    filed = {K: date(2024, 11, 1), Q3: date(2024, 8, 1)}
    fy_end, m9_end, start = date(2024, 9, 28), date(2024, 6, 29), date(2023, 10, 1)
    later = (start, Decimal("93000"), REST, date(2025, 11, 1))
    latest = (start, Decimal("92000"), "0000000001-26-000011", date(2026, 11, 1))
    key = (7, "NetIncomeLoss", fy_end)
    assert t100.restated_input(r, {key: [latest, later]}, filed) == ("FY", REST)
    # the same value, an earlier filing, another duration: not a restatement
    same = (start, Decimal("93736"), REST, date(2025, 11, 1))
    early = (start, Decimal("93000"), "0000000001-24-000001", date(2024, 10, 1))
    q4_only = (date(2024, 6, 30), Decimal("93000"), REST, date(2025, 11, 1))
    assert t100.restated_input(r, {key: [same, early, q4_only]}, filed) is None
    # the subtrahend restated: 9M
    m9 = (start, Decimal("78000"), "0000000001-25-000005", date(2025, 8, 1))
    assert t100.restated_input(r, {(7, "NetIncomeLoss", m9_end): [m9]}, filed) == ("9M", "0000000001-25-000005")
    # an input filing date unknown, or two elements: no claim
    assert t100.restated_input(r, {key: [later]}, {}) is None
    assert t100.restated_input(_q(tag="A,B", _checks=_derived_checks()), {key: [later]}, filed) is None


def test_derived_quarter_parts_refuse_mismatch_and_missing_inputs():
    assert (
        t100.derived_quarter_parts(_q(_checks=_derived_checks(prior="79001")))[2]
        == t100.Q_PARTS_MISMATCH
    )
    assert (
        t100.derived_quarter_parts(_q(_checks=_derived_checks(pa="")))[2]
        == t100.Q_PARTS_MISSING
    )
    assert (
        t100.derived_quarter_parts(_q(_checks=_derived_checks(yq=4, pq=2)))[2]
        == t100.Q_PARTS_MISSING
    )
    assert (
        t100.derived_quarter_parts(_q(_checks={"derivation": {}}))[2]
        == t100.Q_PARTS_MISSING
    )
    q3 = t100.derived_quarter_parts(
        _q(value="5", _checks=_derived_checks(ytd="15", prior="10", yq=3, pq=2))
    )
    assert q3[0] == "derived:9m-6m"


def test_apply_shows_derived_q4_and_keeps_eps_open():
    q4 = _q(_checks=_derived_checks())
    eps = _q(
        dp="basic_eps",
        value="1",
        tag="EarningsPerShareBasic",
        _checks=_derived_checks(ytd="6", prior="5"),
    )
    dps = _q(
        dp="dividends_per_share",
        value="1",
        tag="X",
        _checks=_derived_checks(ytd="4", prior="3"),
    )
    t100.apply_quarter_display([q4, eps, dps], [])
    assert (q4["display"], q4["badge"]) == (t100.SHOWN_VALUE, "derived:fy-9m")
    assert q4["_shown_evidence"] == f"parts: {q4['parts']}" and Q3 in q4["parts"]
    assert eps["display"] == t100.OPEN and eps["reason_code"] == t100.Q_NEVER_DERIVED
    assert dps["display"] == t100.SHOWN_VALUE  # DPS by subtraction: founder 2026-11-04


# ---- printed quarters: badge -----------------------------------------------------------------------------------------


def test_printed_quarter_inherits_the_fy_badge_of_the_same_line():
    q = _q(
        dp="cf_ar_change", tag="IncreaseDecreaseInAccountsReceivable", end="2024-03-30"
    )
    fy = [
        _fy(
            dp="cf_ar_change",
            end="2023-09-30",
            badge="combined:Accounts receivable, net and other",
            tag="IncreaseDecreaseInAccountsReceivable",
        ),
        _fy(dp="cf_ar_change", end="2024-09-28", badge="as_printed", tag="OtherTag"),
    ]
    t100.apply_quarter_display([q], fy)
    assert (q["display"], q["badge"]) == (
        t100.SHOWN_VALUE,
        "combined:Accounts receivable, net and other",
    )


def test_printed_quarter_without_fy_badge_takes_its_evidence_step():
    q = _q(end="2024-03-30")
    t100.apply_quarter_display(
        [q], [_fy(badge="restated")]
    )  # a restated FY step is the year's, never the quarter's
    assert (q["display"], q["badge"]) == (t100.SHOWN_VALUE, "as_printed")
    nopage = _q(end="2024-03-30", r_page="")
    t100.apply_quarter_display([nopage], [])
    assert (
        nopage["display"] == t100.OPEN
        and nopage["reason_code"] == t100.NO_REGISTRY_STEP
    )


# ---- not shown: open and hidden --------------------------------------------------------------------------------------


def test_unproven_quarter_is_open_and_unpresented_quarter_is_hidden_with_evidence():
    open_ = _q(cls="UNCHECKED")
    before = _q(
        cls="BLANK",
        value="",
        end="2014-12-27",
        _q_presence={
            "presenting": None,
            "first_10q": (date(2015, 3, 31), "A1"),
            "before_first": True,
            "evidence": "quarter ... ends before the company's first 10-Q A1",
            "evidence_accession": "A1",
        },
    )
    gap = _q(
        cls="REASON",
        value="",
        end="2019-06-29",
        _q_presence={
            "presenting": None,
            "first_10q": (date(2015, 3, 31), "A1"),
            "before_first": False,
            "evidence": "no 10-Q or 10-K ...",
            "evidence_accession": "B9",
        },
    )
    valued = _q(cls="UNCHECKED", end="2019-09-28", _q_presence=dict(gap["_q_presence"]))
    t100.apply_quarter_display([open_, before, gap, valued], [])
    assert open_["display"] == t100.OPEN
    assert (before["display"], before["hide_class"], before["reason_code"]) == (
        t100.HIDDEN_YEAR,
        t100.HC_PRE_FILING,
        t100.Q_BEFORE_FIRST_10Q,
    )
    assert before["evidence"] and before["accession"] == "A1"
    assert (gap["display"], gap["reason_code"], gap["accession"]) == (
        t100.HIDDEN_YEAR,
        t100.Q_NO_FILING,
        "B9",
    )
    assert valued["display"] == t100.OPEN  # a served value is never hidden


def test_fy_hidden_row_is_inherited_only_by_a_row_without_values():
    fy = [
        _fy(
            dp="interest_income",
            display=t100.HIDDEN_ROW,
            hide_class=t100.HC_STRUCTURAL,
            evidence="never reported on the face",
        ),
        _fy(
            dp="interest_income",
            end="2015-09-26",
            display=t100.HIDDEN_YEAR,
            hide_class=t100.HC_PRE_FILING,
        ),
        _fy(dp="sga_expense", display=t100.HIDDEN_ROW, hide_class=t100.HC_STRUCTURAL),
        _fy(dp="rnd", display=t100.HIDDEN_ROW, hide_class=t100.HC_PRE_FILING),
    ]
    ii = [
        _q(dp="interest_income", cls="REASON", value="", end=e)
        for e in ("2024-03-30", "2024-06-29")
    ]
    sga = [
        _q(dp="sga_expense", cls="REASON", value="", end="2024-03-30"),
        _q(dp="sga_expense", cls="UNCHECKED", end="2024-06-29"),
    ]
    rnd = [_q(dp="rnd", cls="BLANK", value="", end="2024-03-30")]
    t100.apply_quarter_display(ii + sga + rnd, fy)
    assert all(
        c["display"] == t100.HIDDEN_ROW and c["hide_class"] == t100.HC_STRUCTURAL
        for c in ii
    )
    assert (
        ii[0]["reason_code"] == t100.Q_ROW_FROM_FY
        and "never reported on the face" in ii[0]["evidence"]
    )
    assert [c["display"] for c in sga] == [
        t100.OPEN,
        t100.OPEN,
    ]  # a quarter holds a value: no row hide
    assert (
        rnd[0]["display"] == t100.OPEN
    )  # pre_filing is a period fact, never inherited


# ---- writer rows ---------------------------------------------------------------------------------------------------


def test_state_rows_write_grain_q_with_badge_and_derived_parts():
    q4 = _q(_checks=_derived_checks())
    hid = _q(
        cls="BLANK",
        value="",
        end="2014-12-27",
        _q_presence={
            "presenting": None,
            "first_10q": (date(2015, 3, 31), "A1"),
            "before_first": True,
            "evidence": "ends before the company's first 10-Q A1",
            "evidence_accession": "A1",
        },
    )
    t100.apply_quarter_display([q4, hid], [])
    fy = _fy()
    fy.update(
        {
            "ticker": "T",
            "shown_value": "93736",
            "_canonical_fact_id": 5,
            "r_page": "R4.htm",
        }
    )
    rows = cds.state_rows([q4, hid, fy], [], "run", "v")
    i = {c: k for k, c in enumerate(cds.COLUMNS + cds.BADGE_COLUMNS)}
    by = {(t[i["period_end"]], t[i["grain"]]): t for t in rows}
    t = by[("2024-09-28", "Q")]
    assert (t[i["display"]], t[i["badge"]], t[i["canonical_fact_id"]]) == (
        "SHOWN_VALUE",
        "derived:fy-9m",
        99,
    )
    assert t[i["evidence"]].startswith("parts: NetIncomeLoss[4q]=93736@")
    h = by[("2014-12-27", "Q")]
    assert (h[i["display"]], h[i["hide_class"]], h[i["evidence_accession"]]) == (
        "HIDDEN_YEAR",
        "pre_filing",
        "A1",
    )
    f = by[
        ("2024-09-28", "FY")
    ]  # the FY cell of the same end keeps its own key and no evidence text
    assert f[i["evidence"]] is None and f[i["badge"]] == "as_printed"


# ---- quarter-end balance-sheet instants (grain I at a quarter end) ------------------------------------------------


def _qi(dp="total_assets", end="2024-03-30", cls="PROVEN", value="350000", **kw):
    r = _q(
        dp=dp,
        end=end,
        cls=cls,
        value=value,
        tag="Assets",
        period_start=end,
        fiscal_period="Q2",
        _grain="I",
        _quarter_instant=True,
        _proof_name=dp,
    )
    r.update(kw)
    return r


def test_instant_presence_is_the_own_balance_sheet_only():
    fl = [(date(2024, 3, 31), "A2", "10-Q"), (date(2025, 3, 31), "B2", "10-Q")]
    own = t100.quarter_presence(fl, date(2024, 3, 30), date(2024, 3, 30), instant=True)
    assert own["presenting"][0] == "A2"
    # a balance sheet's comparative column is the prior year end, never the prior-year quarter end
    gone = t100.quarter_presence(
        fl[1:], date(2024, 3, 30), date(2024, 3, 30), instant=True
    )
    assert gone["presenting"] is None and "balance sheet" in gone["evidence"]
    dur = t100.quarter_presence(fl[1:], date(2024, 1, 1), date(2024, 3, 30))
    assert dur["presenting"][0] == "B2"


def test_printed_quarter_instant_is_shown_with_the_fy_instant_badge():
    q = _qi()
    t100.apply_quarter_display(
        [q], [_fy(dp="total_assets", end="2023-09-30", tag="Assets")]
    )
    assert (q["display"], q["badge"]) == (t100.SHOWN_VALUE, "as_printed")


def test_quarter_instant_is_never_derived():
    fam = _qi(_family="company_tag_map:derived_not_printed")
    chk = _qi(_checks=_derived_checks(ytd="350001", prior="1"))
    summed = _qi(
        dp="total_debt",
        tag="LongTermDebt,ShortTermBorrowings",
        parts="LongTermDebt=300@0000000001-24-000008#R2; ShortTermBorrowings=50@0000000001-24-000008#R2",
        value="350",
        accession="0000000001-24-000008",
    )
    t100.apply_quarter_display([fam, chk, summed], [])
    for r in (fam, chk, summed):
        assert r["display"] == t100.OPEN and r["reason_code"] == t100.Q_INSTANT_DERIVED
    # the same sum on a duration quarter is badged derived:sum(...) and shown
    capex = _q(
        dp="capex",
        end="2024-03-30",
        tag="A,B",
        parts="A=3@0000000001-24-000008#R2; B=2@0000000001-24-000008#R2",
        value="5",
        accession="0000000001-24-000008",
    )
    t100.apply_quarter_display([capex], [])
    assert capex["display"] == t100.SHOWN_VALUE and capex["badge"].startswith(
        "derived:"
    )


def test_unpresented_quarter_instant_is_hidden_and_keys_are_flagged():
    h = _qi(
        cls="BLANK",
        value="",
        _q_presence={
            "presenting": None,
            "first_10q": (date(2015, 3, 31), "A1"),
            "before_first": False,
            "evidence": "no 10-Q or 10-K ... balance sheet",
            "evidence_accession": "A9",
        },
    )
    t100.apply_quarter_display([h], [])
    assert (h["display"], h["hide_class"], h["accession"]) == (
        t100.HIDDEN_YEAR,
        t100.HC_PRE_FILING,
        "A9",
    )
    rows = cds.state_rows([h], [], "r", "v")
    assert rows[0][3] == "I"
    assert cds.quarter_instant_keys([h, _q()]) == frozenset(
        {(7, "total_assets", "2024-03-30", "I")}
    )


def test_quarter_instant_never_takes_a_year_end_key():
    q2 = QP(2024, "Q2", date(2024, 1, 1), date(2024, 3, 30))
    q4 = QP(2024, "Q4", date(2024, 6, 30), date(2024, 9, 28))
    assert t100.quarter_instant_cell(q2, {"2024-09-28"})
    assert not t100.quarter_instant_cell(q4, set())
    assert not t100.quarter_instant_cell(
        q2, {"2024-03-30"}
    )  # an FY instant already holds that date


NK = "0000000001-25-000010"  # the NEXT year's 10-K (period of report 2025-09-27), printing FY2024 as a comparative
NQ3 = "0000000001-25-000008"  # the next year's 10-Q of 9M FY2025 (2025-06-28), printing 9M FY2024


def test_a_recast_basis_quarter_is_badged_and_names_both_next_year_filings():
    """Rule derived_quarter.same_vintage@5 (Dhairya 2026-12-26): a quarter whose two inputs both come from the next
    year's filings (period of report a year after each input's end) is the recast-basis pair, badged
    derived:<ytd>-<prior>:recast_basis; its evidence names both filings. No original-basis residual is asked of it.
    Inputs from the year's own filings, or only one input from the next year, are not recast basis."""
    por = {NK: date(2025, 9, 27), NQ3: date(2025, 6, 28), K: date(2024, 9, 28), Q3: date(2024, 6, 29)}
    r = _q(_checks=_derived_checks(ya=NK, pa=NQ3))
    assert t100.recast_basis_of(r, por) == (NK, NQ3)
    assert t100.recast_basis_of(_q(_checks=_derived_checks()), por) is None
    assert t100.recast_basis_of(_q(_checks=_derived_checks(ya=NK)), por) is None
    assert t100.recast_basis_of(_q(_checks=_derived_checks(ya=NK, pa=NQ3)), {NK: date(2025, 9, 27)}) is None
    q4 = _q(_checks=_derived_checks(ya=NK, pa=NQ3), _recast_basis=(NK, NQ3))
    t100.apply_quarter_display([q4], [])
    assert (q4["display"], q4["badge"]) == (t100.SHOWN_VALUE, "derived:fy-9m:recast_basis")
    assert q4["_shown_evidence"] == (
        f"parts: {q4['parts']}; recast basis: both inputs from the next year's filings ({NK}, {NQ3})"
    )
    rows = cds.state_rows([q4], [], "run", "v")
    i = {c: k for k, c in enumerate(cds.COLUMNS + cds.BADGE_COLUMNS)}
    assert rows[0][i["badge"]] == "derived:fy-9m:recast_basis"
