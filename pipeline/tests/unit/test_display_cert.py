"""Display certification (CERTIFICATION-METHOD-2026-11-16.md): pure checks over an injected fact source."""

from __future__ import annotations

import csv
import dataclasses
from decimal import Decimal as D
from pathlib import Path

import pytest

from scrooner_pipeline.certification import display_cert as dc

HDR = [
    "data_point",
    "fiscal_year",
    "period_end",
    "shown_value",
    "accession",
    "r_page",
    "tag",
    "parts",
    "display",
]
ACC = "0000000001-24-000001"


def write_cov(tmp_path: Path, rows: list[list[str]]) -> Path:
    p = tmp_path / "cov.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(HDR)
        w.writerows(rows)
    return p


def fact(tag, value, ddate="2023-12-31", qtrs=4, dims="", acc=ACC, reports=("R4",)):
    return dc.Fact(acc, tag, ddate, qtrs, dims, D(value), tuple(reports))


def cell(
    dp="revenue",
    value="100",
    tag="Revenues",
    parts=(),
    r="R4",
    pe="2023-12-31",
    display=dc.SHOWN,
):
    return dc.Cell(
        dp,
        "2023",
        pe,
        display,
        D(value) if value is not None else None,
        ACC,
        r,
        tag,
        tuple(parts),
    )


# ---------------------------------------------------------------- parsing
def test_parse_parts_keeps_sign_and_normalizes_dims():
    ps = dc.parse_parts(
        f"-GainLoss=-1000@{ACC}#R2;Debt[us-gaap:DebtInstrumentAxis=us-gaap:NotesMember]=5@{ACC}#3"
    )
    assert ps[0].sign == -1 and ps[0].value == D(-1000) and ps[0].r_page == "R2"
    assert (
        ps[1].sign == 1
        and ps[1].dims == "DebtInstrument=Notes"
        and ps[1].r_page == "R3"
    )


def test_norm_dims_matches_fsn_spelling():
    assert (
        dc.norm_dims("EquityComponents=AdditionalPaidInCapital;")
        == "EquityComponents=AdditionalPaidInCapital"
    )
    assert dc.norm_dims("b=y;a=x") == "a=x;b=y"


def test_read_coverage_requires_display_column(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("data_point,fiscal_year\nrevenue,2023\n")
    with pytest.raises(ValueError, match="display"):
        dc.read_coverage(p)


# ---------------------------------------------------------------- gate
def test_gate_fails_open_missing_locator_and_bad_parts_sum():
    parts = dc.parse_parts(f"A=10@{ACC}#R4;-B=3@{ACC}#R4")
    cells = [
        cell(display=dc.OPEN),
        cell(r=""),
        cell(value="13", parts=parts),  # signed sum is 7
        cell(value="7", parts=parts),
    ]
    fails = [f.detail for f in dc.gate(cells)]
    assert "OPEN cell" in fails
    assert any("no accession or R page" in f for f in fails)
    assert sum("signed parts sum" in f for f in fails) == 1


def _mrk_like():
    """MRK other_income_expense_net FY2019 shape: a face line plus interest parts the proof cites on the note page R98."""
    parts = (
        dc.Part("OtherNonoperatingIncomeExpense", "", D("-129"), ACC, "R3", 1),
        dc.Part("InterestExpense", "", D("893"), ACC, "R98", 1),
        dc.Part("InvestmentIncomeInterest", "", D("274"), ACC, "R98", -1),
    )
    facts = [
        fact("OtherNonoperatingIncomeExpense", "-129", reports=("R3",)),
        # the interest tags also sit on a face page (R4) in fsn.line, so `reports` is non-empty and excludes R98
        fact("InterestExpense", "893", reports=("R4",)),
        fact("InvestmentIncomeInterest", "274", reports=("R4",)),
    ]
    return cell(
        dp="other_income_expense_net", value="490", tag="", parts=parts, r="R3"
    ), facts


def test_note_page_part_counts_as_located_when_its_undimensioned_fact_exists():
    """Stage 5 claim check (MRK FY2019/FY2021): a part citing a note page is located by the fact itself; fsn.line holds
    face statements only, so R98 is never in a fact's reports."""
    c, facts = _mrk_like()
    faces = {
        ACC: {"R2", "R3", "R4", "R7"}
    }  # R98 is not a face page of the filing: it is a note page
    rp = {ACC: {"R2", "R3", "R4", "R7", "R98"}}
    assert dc.check_cell(c, facts, faces, rp).result == "MATCH"
    # a cited page the filing does not have (R999) is a wrong locator, not a note page
    ghost = dataclasses.replace(
        c,
        parts=c.parts[:1]
        + (dataclasses.replace(c.parts[1], r_page="R999"),)
        + c.parts[2:],
    )
    assert dc.check_cell(ghost, facts, faces, rp).result == "LOCATOR"
    assert (
        dc.check_cell(c, facts, faces).result == "LOCATOR"
    )  # no page list: cannot tell
    # the source cannot tell the pages apart: unchanged, LOCATOR
    assert dc.check_cell(c, facts).result == "LOCATOR"
    assert dc.check_cell(c, facts, {}).result == "LOCATOR"
    # a cited FACE page that does not carry the tag is still a wrong locator
    wrong = dataclasses.replace(
        c,
        parts=c.parts[:1]
        + (dataclasses.replace(c.parts[1], r_page="R7"),)
        + c.parts[2:],
    )
    assert dc.check_cell(wrong, facts, faces, rp).result == "LOCATOR"
    # a note part whose fact does not exist at that period is NOT_FOUND, never located by the page alone
    assert (
        dc.check_cell(
            dataclasses.replace(c, period_end="2022-12-31"), facts, faces, rp
        ).result
        == "NOT_FOUND"
    )
    # a dimensioned fact is never located by the note-page rule
    dimmed = dataclasses.replace(
        c,
        parts=c.parts[:1]
        + (dataclasses.replace(c.parts[1], dims="A=B"),)
        + c.parts[2:],
    )
    facts2 = facts + [fact("InterestExpense", "893", dims="A=B", reports=("R4",))]
    assert dc.check_cell(dimmed, facts2, faces, rp).result == "LOCATOR"
    # the note rule never rescues a wrong value
    assert (
        dc.check_cell(dataclasses.replace(c, value="491"), facts, faces, rp).result
        == "MISMATCH"
    )


def test_face_pages_come_from_the_source_and_reach_the_run_checks():
    b = dc.BundleFactSource({"face_pages": {ACC: ["R2", "R3"], "other": ["R9"]}})
    assert b.face_pages([ACC]) == {ACC: {"R2", "R3"}}


def test_gate_fails_row_hidden_and_shown():
    cells = [cell(dp="sbc", display=dc.HIDDEN_ROW), cell(dp="sbc")]
    assert [f.severity for f in dc.gate(cells)] == ["FAIL"]


def test_gate_fails_a_hidden_cell_that_carries_a_value():
    """CRWD cash_and_equivalents FY2018 (2026-11-29): HIDDEN_YEAR pre_filing with 63,179,000; the judge passed it and
    display_cert_load refused the certificate. A hidden cell is blank, or it is shown."""
    hid = dataclasses.replace(
        cell(dp="cash_and_equivalents", display=dc.HIDDEN_YEAR),
        value=D("63179000"),
    )
    assert [f.detail for f in dc.gate([hid])] == ["hidden cell carries a value"]
    assert dc.gate([dataclasses.replace(hid, value=None)]) == []


# ---------------------------------------------------------------- shown cells
def test_check_cell_match_mismatch_locator_notfound():
    facts = [fact("Revenues", "-100")]
    assert (
        dc.check_cell(cell(), facts).result == "MATCH"
    )  # magnitude match for single-tag cells
    assert dc.check_cell(cell(value="101"), facts).result == "MISMATCH"
    assert dc.check_cell(cell(r="R9"), facts).result == "LOCATOR"
    assert dc.check_cell(cell(tag="Other"), facts).result == "NOT_FOUND"
    # a 52/53-week year end a few days off still matches; a different year does not
    assert dc.check_cell(cell(pe="2023-12-29"), facts).result == "MATCH"
    assert dc.check_cell(cell(pe="2022-12-31"), facts).result == "NOT_FOUND"


def test_check_cell_duration_and_dimensions_must_match():
    facts = [fact("Revenues", "100", qtrs=1), fact("Revenues", "100", dims="Segment=X")]
    assert dc.check_cell(cell(), facts).result == "NOT_FOUND"


def test_check_cell_signed_parts():
    parts = dc.parse_parts(f"A=10@{ACC}#R4;-B=3@{ACC}#R4")
    facts = [fact("A", "10"), fact("B", "3")]
    assert dc.check_cell(cell(value="7", parts=parts), facts).result == "MATCH"
    # a part the proof misread fails even when the shown value happens to agree
    assert (
        dc.check_cell(
            cell(value="7", parts=parts), [fact("A", "11"), fact("B", "4")]
        ).result
        == "MISMATCH"
    )


# ---------------------------------------------------------------- total debt
def debt_cell(value):
    return cell(dp="total_debt", value=value, tag="", pe="2023-12-31")


def test_debt_adds_note_finance_leases():
    facts = [
        fact("LongTermDebtNoncurrent", "100", qtrs=0),
        fact("CommercialPaper", "20", qtrs=0),
        fact("FinanceLeaseLiability", "5", qtrs=0, reports=("R40",)),
    ]
    assert dc.check_debt(debt_cell("125"), facts).result == "MATCH"
    r = dc.check_debt(debt_cell("120"), facts)  # proof missed the leases
    assert r.result == "MISMATCH" and r.perimeter == D(125)


def test_debt_does_not_double_count_leases_inside_face_tag():
    facts = [
        fact("LongTermDebtAndCapitalLeaseObligations", "100", qtrs=0),
        fact("CapitalLeaseObligations", "5", qtrs=0),
    ]
    assert dc.check_debt(debt_cell("100"), facts).result == "MATCH"


def test_debt_lease_inside_a_face_line_by_the_filings_calc_is_not_added():
    # SCHW FY2020 (approver census 'wrong' a1637b23c): 0000316709-21-000012 calc LongTermDebt = SeniorNotes
    # + FinanceLeaseLiability - discounts; the 6 lease is inside the face LongTermDebt 13,632
    facts = [
        fact("LongTermDebt", "13632", qtrs=0),
        fact("FinanceLeaseLiability", "6", qtrs=0, reports=()),
    ]
    arc = dc.dck.CalcArc(ACC, 4, "LongTermDebt", "FinanceLeaseLiability", 1)
    r = dc.check_debt(debt_cell("13632"), facts, [arc])
    assert r.result == "MATCH" and "FinanceLeaseLiability in LongTermDebt" in r.evidence
    # without the calc arc (or an arc of another filing) the note lease is added, as before
    assert dc.check_debt(debt_cell("13632"), facts).result == "MISMATCH"
    other = dc.dck.CalcArc(
        "0000000000-00-000000", 4, "LongTermDebt", "FinanceLeaseLiability", 1
    )
    assert dc.check_debt(debt_cell("13632"), facts, [other]).result == "MISMATCH"


def test_debt_prefers_components_over_longtermdebt_total():
    facts = [
        fact("LongTermDebt", "110", qtrs=0),
        fact("LongTermDebtCurrent", "10", qtrs=0),
        fact("LongTermDebtNoncurrent", "100", qtrs=0),
    ]
    assert dc.check_debt(debt_cell("110"), facts).result == "MATCH"


def test_debt_smaller_perimeter_is_review_not_pass():
    facts = [fact("LongTermDebtNoncurrent", "100", qtrs=0)]
    assert dc.check_debt(debt_cell("130"), facts).result == "REVIEW"


# ---------------------------------------------------------------- hides
def test_hidden_row_fails_when_family_fact_exists():
    cells = [cell(dp="interest_income", display=dc.HIDDEN_ROW)]
    hit = dc.check_hidden_rows(cells, [fact("InvestmentIncomeInterest", "9")])
    assert hit[0].severity == "FAIL"
    assert (
        dc.check_hidden_rows(
            cells, [fact("InvestmentIncomeInterest", "9", dims="Segment=X")]
        )[0].severity
        == "INFO"
    )
    assert dc.check_hidden_rows(cells, [])[0].severity == "INFO"


def test_hidden_row_unknown_family_needs_review():
    assert (
        dc.check_hidden_rows([cell(dp="mystery", display=dc.HIDDEN_ROW)], [])[
            0
        ].severity
        == "REVIEW"
    )


@pytest.mark.parametrize(
    "dp,tag",
    [
        ("ppe_net", "PropertyPlantAndEquipmentNet"),
        ("accounts_receivable", "AccountsReceivableNetCurrent"),
        ("accounts_payable", "AccountsPayableCurrent"),
        ("current_liabilities", "LiabilitiesCurrent"),
        ("total_debt", "NotesPayableCurrent"),
    ],
)
def test_balance_sheet_hidden_rows_have_a_face_family(dp, tag):
    """Approver 2026-12-21 (b742be713): ppe_net, accounts_receivable, accounts_payable and total_debt had no HIDE_FAMILY,
    so every SPAC's hidden row of them was REVIEW 'no tag family on file'. With the draw checker's face family (and the
    debt face lines) a never-reported row is INFO, and a reported one still FAILs."""
    cells = [cell(dp=dp, value=None, display=dc.HIDDEN_ROW)]
    assert dc.check_hidden_rows(cells, [])[0].severity == "INFO"
    hit = dc.check_hidden_rows(cells, [fact(tag, "9", qtrs=0)])
    assert hit[0].severity == "FAIL"


def test_review_finding_in_any_list_makes_the_verdict_review():
    """PFE 2026-12-06: six REVIEW restate findings sit in run.gate; the verdict printed PASS because it read REVIEW only
    from run.hides. Any REVIEW finding, in any finding list, is REVIEW; FAIL still wins."""

    def run(gate=(), hides=()):
        return dc.Run(
            "PFE", "cov.csv", "0" * 64, "s", {}, gate=list(gate), hides=list(hides)
        )

    review = dc.Finding(
        "restate", "revenue", "2022", "REVIEW", "no rebuild of the later print"
    )
    fail = dc.Finding("gate", "revenue", "2023", "FAIL", "OPEN cell")
    info = dc.Finding("restate", "revenue", "2021", "INFO", "same value")
    assert run().verdict == "PASS"
    assert run(gate=[info]).verdict == "PASS"
    assert run(gate=[review]).verdict == "REVIEW"
    assert run(hides=[review]).verdict == "REVIEW"
    assert run(gate=[review, fail]).verdict == "FAIL"
    assert run(gate=[review], hides=[fail]).verdict == "FAIL"


def test_hidden_year_fails_when_any_periodic_filing_presents_it():
    # revenue is not on the hide allowlist: only a pre-filing year may be hidden
    cells = [cell(display=dc.HIDDEN_YEAR, pe="2019-12-31")]
    assert (
        dc.check_hidden_years(cells, {ACC: ["2019-12-31", "2020-12-31"]})[0].severity
        == "FAIL"
    )
    assert dc.check_hidden_years(cells, {ACC: ["2020-12-31|4"]}) == []


def test_allowlisted_hidden_year_needs_no_printed_line_in_any_presenting_filing():
    """Dhairya ruling 2026-11-16: an allowlisted row may hide a presented year only when no
    periodic filing presenting that period prints the row's line (a dash counts as printed)."""
    shown = cell(
        dp="dividends_paid", tag="PaymentsOfDividendsCommonStock", pe="2018-12-31"
    )
    hidden = cell(
        dp="dividends_paid", display=dc.HIDDEN_YEAR, pe="2023-12-31", value=None, tag=""
    )
    cells = [shown, hidden]
    ye = {"A": ["2023-12-31|4", "2023-12-31|0"], "B": ["2018-12-31|4"]}
    ok = dc.check_hidden_years(cells, ye, {"B": {"PaymentsOfDividendsCommonStock"}})
    assert [f.severity for f in ok] == ["INFO"]
    # the 2023 10-K prints the line (value or dash): the hide is wrong
    bad = dc.check_hidden_years(cells, ye, {"A": {"PaymentsOfDividendsCommonStock"}})
    assert [f.severity for f in bad] == ["FAIL"]
    # a duration row is presented only by an annual column, not by a balance-sheet date
    assert (
        dc.check_hidden_years(
            cells, {"A": ["2023-12-31|0"]}, {"A": {"PaymentsOfDividendsCommonStock"}}
        )
        == []
    )


def test_clopper_pearson_known_values():
    assert dc.clopper_pearson_upper(0, 32) == pytest.approx(0.0894, abs=1e-4)
    assert dc.clopper_pearson_upper(0, 2995) == pytest.approx(0.0010, abs=1e-5)
    assert dc.clopper_pearson_upper(1, 32) == pytest.approx(0.1392, abs=1e-3)
    assert dc.clopper_pearson_upper(0, 0) == 1.0


def test_draw_is_deterministic_and_excludes_total_debt():
    cells = [cell(dp=f"d{i}") for i in range(300)] + [debt_cell("1")]
    a, b = dc.draw(cells, "s"), dc.draw(cells, "s")
    assert a == b and len(a) == 199 and all(c.data_point != "total_debt" for c in a)
    assert dc.draw(cells, "t") != a
    # capped by the company's shown cells: a smaller pool is drawn in full (a census)
    small = [cell(dp=f"d{i}") for i in range(50)] + [debt_cell("1")]
    assert len(dc.draw(small, "s")) == 50


class Src:
    def __init__(self, facts=(), company=(), years=None, control=True):
        self.control = control
        self.f, self.c, self.y = (
            list(facts),
            list(company),
            years if years is not None else {ACC: ["2023-12-31"]},
        )

    def facts(self, accessions, tags):
        return self.f

    def company_facts(self, cik, tags):
        return [*self.c, fact("Assets", "1", qtrs=0)] if self.control else self.c

    def periodic_year_ends(self, cik):
        return self.y

    def presented_lines(self, cik, tags):
        return {ACC: {"Assets"}}


def test_certify_pass_fail_and_wrong_cik(tmp_path):
    cov = write_cov(
        tmp_path,
        [
            [
                "revenue",
                "2023",
                "2023-12-31",
                "100",
                ACC,
                "R4.htm",
                "Revenues",
                "",
                dc.SHOWN,
            ],
            ["sbc", "2023", "2023-12-31", "", "", "", "", "", dc.HIDDEN_ROW],
        ],
    )
    ok = dc.certify("T", "1", cov, Src([fact("Revenues", "100")]))
    assert ok.verdict == "PASS" and ok.errors == 0 and len(ok.shown) == 1
    # fsn.* can miss a fact: NOT_FOUND goes to the approver (REVIEW), it is not counted as a wrong value
    nf = dc.certify("T", "1", cov, Src([fact("Revenues", "100", acc="other")]))
    assert nf.verdict == "REVIEW" and nf.errors == 0
    assert dc.certify("T", "1", cov, Src([fact("Revenues", "99")])).verdict == "FAIL"
    assert (
        dc.certify(
            "T",
            "1",
            cov,
            Src(
                [fact("Revenues", "100")], company=[fact("ShareBasedCompensation", "3")]
            ),
        ).verdict
        == "FAIL"
    )
    assert (
        dc.certify("T", "1", cov, Src([fact("Revenues", "100")], years={})).verdict
        == "FAIL"
    )
    assert "PASS" in dc.render(ok, "2026-11-16", "a")


def test_bundle_source_round_trip(tmp_path):
    cov = write_cov(
        tmp_path,
        [["revenue", "2023", "2023-12-31", "100", ACC, "R4", "Revenues", "", dc.SHOWN]],
    )
    bundle = {
        "facts": [
            [ACC, "Revenues", "2023-12-31", 4, "", "100", ["R4"]],
            [ACC, "Revenues", "2023-12-31", 4, "", None, []],
        ],
        "company_facts": [[ACC, "Assets", "2023-12-31", 0, "", "1", ["R2"]]],
        "year_ends": {ACC: ["2023-12-31"]},
    }
    assert dc.certify("T", "1", cov, dc.BundleFactSource(bundle)).verdict == "PASS"
    sql = dc.bundle_sql("1", dc.plan("T", cov))
    assert "fsn.value" in sql and ACC in sql and "statement_timeout" in sql
    with pytest.raises(ValueError):
        dc._lit("x'; drop table y; --")


def test_pooled_bound_uses_the_latest_row_of_every_company_whatever_its_verdict(
    tmp_path,
):
    reg = tmp_path / "r.csv"
    with open(reg, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(dc.REGISTRY_HEADER)
        w.writerow(["A", "d", "FAIL", "", "", 32, 1, "", ""])
        w.writerow(["A", "d", "PASS", "", "", 32, 0, "", ""])
        w.writerow(["B", "d", "PASS", "", "", 32, 0, "", ""])
        w.writerow(["C", "d", "FAIL", "", "", 32, 2, "", ""])
    n, k, ub = dc.pooled_bound(reg)
    # A's superseded FAIL row does not count; C's FAIL draw (2 errors) does (audit row 25)
    assert (n, k) == (96, 2) and ub == pytest.approx(dc.clopper_pearson_upper(2, 96))


def test_read_request(tmp_path):
    p = tmp_path / "r.md"
    p.write_text(
        "# Certification request: BA (company 207), 2026-11-15\n\n- coverage csv: `x/BA.csv`\n- sha256: `"
        + "a" * 64
        + "`\n"
    )
    r = dc.read_request(p)
    assert (r.ticker, r.company_id, r.coverage) == ("BA", 207, "x/BA.csv")


def test_positive_controls_fail_a_broken_source(tmp_path):
    """2026-11-16: a coreg filter made every query empty; hides then read as 'never reported'."""
    cov = write_cov(
        tmp_path,
        [
            [
                "revenue",
                "2023",
                "2023-12-31",
                "100",
                ACC,
                "R4",
                "Revenues",
                "",
                dc.SHOWN,
            ],
            ["sbc", "2023", "2023-12-31", "", "", "", "", "", dc.HIDDEN_ROW],
        ],
    )
    no_control = dc.certify(
        "T", "1", cov, Src([fact("Revenues", "100")], control=False)
    )
    assert no_control.verdict == "FAIL"
    empty = dc.certify("T", "1", cov, Src([]))
    assert empty.verdict == "FAIL" and any(
        "source broken" in f.detail for f in empty.gate
    )


def test_debt_counts_face_lines_only_and_debtcurrent_supersedes_components():
    # JNJ FY2015: DebtCurrent 7,000 is a note figure; the face prints ShortTermBorrowings 7,004
    jnj = [
        fact("ShortTermBorrowings", "7004", qtrs=0),
        fact("DebtCurrent", "7000", qtrs=0, reports=("R40",)),
        fact("LongTermDebtNoncurrent", "12857", qtrs=0),
    ]
    assert dc.check_debt(debt_cell("19861"), jnj).result == "MATCH"
    # GILD: face DebtCurrent is the total of the current portion printed beside it
    gild = [
        fact("DebtCurrent", "982", qtrs=0),
        fact("LongTermDebtCurrent", "982", qtrs=0),
        fact("LongTermDebtNoncurrent", "21073", qtrs=0),
    ]
    assert dc.check_debt(debt_cell("22055"), gild).result == "MATCH"


def test_hidden_row_evidence_must_be_presented_annual_and_in_window():
    cells = [cell(dp="sga_expense", display=dc.HIDDEN_ROW)]
    unpresented = fact("GeneralAndAdministrativeExpense", "5", reports=())
    quarterly = fact("GeneralAndAdministrativeExpense", "5", qtrs=1)
    out_of_window = fact("GeneralAndAdministrativeExpense", "5", ddate="2014-09-30")
    for f in (unpresented, quarterly, out_of_window):
        assert dc.check_hidden_rows(cells, [f])[0].severity == "INFO", f
    assert (
        dc.check_hidden_rows(cells, [fact("GeneralAndAdministrativeExpense", "5")])[
            0
        ].severity
        == "FAIL"
    )


def test_implausible_per_share_value_is_wrong_even_when_it_matches_the_filing():
    stx = [fact("CommonStockDividendsPerShareDeclared", "2770000")]
    c = cell(
        dp="dividends_per_share",
        value="2770000",
        tag="CommonStockDividendsPerShareDeclared",
    )
    assert dc.check_cell(c, stx).result == "MISMATCH"
    ok = cell(
        dp="dividends_per_share",
        value="2.77",
        tag="CommonStockDividendsPerShareDeclared",
    )
    assert (
        dc.check_cell(ok, [fact("CommonStockDividendsPerShareDeclared", "2.77")]).result
        == "MATCH"
    )


def test_derived_total_liabilities_uses_total_equity_including_nci():
    # GILD FY2022: 63,171 - 21,209 (incl. NCI -31) = 41,962; parent-only equity would give 41,931
    facts = [
        fact("Assets", "63171", qtrs=0),
        fact("StockholdersEquity", "21240", qtrs=0),
        fact(
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "21209",
            qtrs=0,
        ),
    ]
    c = cell(dp="total_liabilities", value="41962", tag="")
    assert dc.check_derived(c, [c], facts).result == "MATCH"
    assert (
        dc.check_derived(
            cell(dp="total_liabilities", value="41931", tag=""), [c], facts
        ).result
        == "MISMATCH"
    )


def test_derived_gross_profit_is_shown_revenue_less_cost():
    cells = [
        cell(dp="revenue", value="28754"),
        cell(dp="cost_of_revenue", value="6251"),
    ]
    gp = cell(dp="gross_profit", value="22503", tag="")
    assert dc.check_derived(gp, cells, []).result == "MATCH"
    assert (
        dc.check_derived(
            cell(dp="gross_profit", value="22500", tag=""), cells, []
        ).result
        == "MISMATCH"
    )
    assert (
        dc.check_derived(cell(dp="ebitda", value="1", tag=""), cells, []).result
        == "NOT_FOUND"
    )


def test_presented_lines_positive_control(tmp_path):
    cov = write_cov(
        tmp_path,
        [
            [
                "revenue",
                "2023",
                "2023-12-31",
                "100",
                ACC,
                "R4",
                "Revenues",
                "",
                dc.SHOWN,
            ],
            [
                "dividends_paid",
                "2022",
                "2022-12-31",
                "",
                "",
                "",
                "",
                "",
                dc.HIDDEN_YEAR,
            ],
        ],
    )

    class NoLines(Src):
        def presented_lines(self, cik, tags):
            return {}

    years = {ACC: ["2023-12-31|4", "2022-12-31|4"]}
    ok = dc.certify("T", "1", cov, Src([fact("Revenues", "100")], years=years))
    assert ok.verdict == "PASS"
    broken = dc.certify("T", "1", cov, NoLines([fact("Revenues", "100")], years=years))
    assert broken.verdict == "FAIL" and any(
        "presented-lines" in f.detail for f in broken.gate
    )


def test_hide_reason_must_be_a_doc02_hide_class():
    ok = dc.Cell(
        "sbc",
        "2023",
        "2023-12-31",
        dc.HIDDEN_ROW,
        None,
        "",
        "",
        "",
        (),
        "structural_not_presented",
    )
    combined = dc.Cell(
        "sbc",
        "2022",
        "2022-12-31",
        dc.HIDDEN_ROW,
        None,
        "",
        "",
        "",
        (),
        "line_presented_combined",
    )
    era = dc.Cell(
        "sga_expense",
        "2016",
        "2016-12-31",
        dc.HIDDEN_ROW,
        None,
        "",
        "",
        "",
        (),
        "era_unmapped",
    )
    old_export = dc.Cell(
        "sga_expense", "2016", "2016-12-31", dc.HIDDEN_ROW, None, "", "", ""
    )
    pre = dc.Cell(
        "revenue", "2014", "2014-12-31", dc.HIDDEN_YEAR, None, "", "", "", (), ""
    )
    out = dc.check_hide_reasons([ok, combined, era, old_export, pre])
    assert [(f.data_point, f.severity) for f in out] == [("sga_expense", "FAIL")]


def test_only_combined_hidden_year_passes_the_printed_line_test():
    """Doc 02 rule 2: years hidden as reported only combined are valid if the pure line is not printed."""
    shown = cell(
        dp="comprehensive_income", tag="ComprehensiveIncomeNetOfTax", pe="2021-12-31"
    )
    hid = dc.Cell(
        "comprehensive_income",
        "2017",
        "2017-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        "line_presented_combined",
    )
    ye = {"A": ["2017-12-31|4"]}
    assert [f.severity for f in dc.check_hidden_years([shown, hid], ye, {})] == ["INFO"]
    printed = dc.check_hidden_years(
        [shown, hid], ye, {"A": {"ComprehensiveIncomeNetOfTax"}}
    )
    assert [f.severity for f in printed] == ["FAIL"]
    no_reason = dc.Cell(
        "comprehensive_income", "2017", "2017-12-31", dc.HIDDEN_YEAR, None, "", "", ""
    )
    assert [f.severity for f in dc.check_hidden_years([shown, no_reason], ye, {})] == [
        "FAIL"
    ]


def test_certify_fails_a_hide_with_a_non_doc02_reason(tmp_path):
    p = tmp_path / "cov.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([*HDR, "reason_code"])
        w.writerow(
            [
                "revenue",
                "2023",
                "2023-12-31",
                "100",
                ACC,
                "R4",
                "Revenues",
                "",
                dc.SHOWN,
                "",
            ]
        )
        w.writerow(
            [
                "sbc",
                "2023",
                "2023-12-31",
                "",
                "",
                "",
                "",
                "",
                dc.HIDDEN_ROW,
                "era_unmapped",
            ]
        )
    run = dc.certify("T", "1", p, Src([fact("Revenues", "100")]))
    assert run.verdict == "FAIL" and any(f.check == "hide_reason" for f in run.hides)


def test_hide_class_column_is_authoritative_and_reason_code_is_evidence():
    """main 532fc006: the export writes hide_class, exactly one of four doc 02 classes."""

    def hid(dp, display, hc, reason="no_role"):
        return dc.Cell(
            dp, "2022", "2022-12-31", display, None, "", "", "", (), reason, hc
        )

    ok = [
        hid(
            "sbc",
            dc.HIDDEN_ROW,
            "structural_not_presented",
            "not_presented_in_any_filing",
        ),
        hid("cf_ap_change", dc.HIDDEN_ROW, "line_presented_combined", "flag_combined"),
        hid("revenue", dc.HIDDEN_YEAR, "pre_filing", "no_public_filing_for_period"),
        hid("dividends_paid", dc.HIDDEN_YEAR, "verified_absent"),
    ]
    assert dc.check_hide_reasons(ok) == []
    bad = [
        hid("sbc", dc.HIDDEN_ROW, ""),
        hid("sbc", dc.HIDDEN_ROW, "era_unmapped"),
        hid("sbc", dc.HIDDEN_ROW, "pre_filing"),
        hid("research_and_development", dc.HIDDEN_YEAR, "verified_absent"),
    ]
    assert [f.severity for f in dc.check_hide_reasons(bad)] == ["FAIL"] * 4


def test_hide_class_combined_year_uses_the_printed_line_test():
    shown = cell(
        dp="comprehensive_income", tag="ComprehensiveIncomeNetOfTax", pe="2021-12-31"
    )
    hid = dc.Cell(
        "comprehensive_income",
        "2017",
        "2017-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        "flag_x",
        "line_presented_combined",
    )
    ye = {"A": ["2017-12-31|4"]}
    assert [f.severity for f in dc.check_hidden_years([shown, hid], ye, {})] == ["INFO"]


def test_derived_shares_outstanding_and_eps_never_derived():
    """Founder approvals 2026-11-17 (doc 02, 93c8d6ba)."""
    facts = [
        fact("CommonStockSharesIssued", "3119843000", qtrs=0),
        fact("TreasuryStockCommonShares", "712000000", qtrs=0),
    ]
    so = cell(dp="shares_outstanding", value="2407843000", tag="")
    assert dc.check_derived(so, [so], facts).result == "MATCH"
    assert (
        dc.check_derived(
            cell(dp="shares_outstanding", value="3119843000", tag=""), [so], facts
        ).result
        == "MISMATCH"
    )
    assert (
        dc.check_derived(cell(dp="diluted_eps", value="5.51", tag=""), [], []).result
        == "MISMATCH"
    )


def test_gate_censuses_implausible_per_share_values_outside_the_draw():
    bad = cell(
        dp="dividends_per_share",
        value="2770000",
        tag="CommonStockDividendsPerShareDeclared",
    )
    ok = cell(dp="diluted_eps", value="5.51", tag="EarningsPerShareDiluted")
    assert [f.severity for f in dc.gate([bad, ok])] == ["FAIL"]


def _check_schema(obj, schema, path="$"):
    """Minimal validator for the subset of JSON Schema the certificate schema uses (no new dependency)."""
    t = schema.get("type")
    if t is not None:
        kinds = t if isinstance(t, list) else [t]
        py = {
            "object": dict,
            "array": list,
            "string": str,
            "integer": int,
            "null": type(None),
            "boolean": bool,
        }
        assert any(
            isinstance(obj, py[k]) and not (k == "integer" and isinstance(obj, bool))
            for k in kinds
        ), (path, obj, t)
    if "const" in schema:
        assert obj == schema["const"], (path, obj)
    if "enum" in schema:
        assert obj in schema["enum"], (path, obj)
    if "pattern" in schema and isinstance(obj, str):
        import re as _re

        assert _re.search(schema["pattern"], obj), (path, obj)
    if isinstance(obj, dict):
        for k in schema.get("required", []):
            assert k in obj, (path, k)
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert set(obj) <= set(props), (path, set(obj) - set(props))
        for k, v in obj.items():
            if k in props:
                _check_schema(v, props[k], f"{path}.{k}")
    if isinstance(obj, list) and "items" in schema:
        for i, v in enumerate(obj):
            _check_schema(v, schema["items"], f"{path}[{i}]")


def test_certificate_json_matches_schema_and_classifies_every_cell(tmp_path):
    import json

    p = tmp_path / "cov.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([*HDR, "reason_code", "hide_class"])
        w.writerow(
            [
                "revenue",
                "2023",
                "2023-12-31",
                "100",
                ACC,
                "R4",
                "Revenues",
                "",
                dc.SHOWN,
                "",
                "",
            ]
        )
        w.writerow(
            [
                "sbc",
                "2023",
                "2023-12-31",
                "",
                "",
                "",
                "",
                "",
                dc.HIDDEN_ROW,
                "x",
                "structural_not_presented",
            ]
        )
        w.writerow(
            [
                "total_debt",
                "2023",
                "2023-12-31",
                "120",
                ACC,
                "R4",
                "",
                f"LongTermDebtNoncurrent=100@{ACC}#R4;CommercialPaper=20@{ACC}#R4",
                dc.SHOWN,
                "",
                "",
            ]
        )
    facts = [
        fact("Revenues", "100"),
        fact("LongTermDebtNoncurrent", "100", qtrs=0),
        fact("CommercialPaper", "20", qtrs=0),
    ]
    run = dc.certify("T", "1", p, Src(facts))
    req = dc.Request(
        "T", 7, "x/T.csv", run.coverage_sha256, "cell_proof_v21", "res.csv", "abc123"
    )
    cert = json.loads(
        json.dumps(dc.certificate(run, req, "2026-11-21", "Ritwik (cloud)"))
    )
    _check_schema(cert, json.loads(dc.CERTIFICATE_SCHEMA_PATH.read_text()))
    assert (
        cert["verdict"] == "PASS"
        and cert["sample_hash"] == run.coverage_sha256
        and cert["company_id"] == 7
    )
    ev = {
        c["data_point"]: (c["evidence"], c["result"], c["grain"]) for c in cert["cells"]
    }
    assert ev == {
        "revenue": ("drawn", "MATCH", "FY"),
        "sbc": ("census", "MATCH", "FY"),
        "total_debt": ("census", "MATCH", "I"),
    }
    assert cert["detector_version"] == "cell_proof_v21" and cert["bound"] == {
        "n": 1,
        "errors": 0,
        "upper_95": "0.950000",
        "target_upper_95": "0.015000",
        "required_n": 199,
        "rule": "n = min(ceil(ln(0.05) / ln(1 - 0.015)), shown cells) = min(199, 1)",
        "pool": 1,
        "census": True,
        "strata": [
            {
                "statement": "income_statement",
                "badge_class": "as_printed",
                "cells": 1,
                "drawn": 1,
            }
        ],
    }


def test_certificate_marks_undrawn_shown_cells_sampled_and_failed_hides_mismatch(
    tmp_path,
):
    cells = [cell(dp=f"d{i}") for i in range(40)]
    run = dc.Run("T", "c", "0" * 64, "s", {}, cells=cells)
    run.shown = [dc.CellCheck(cells[0], "MATCH", D(100), "ok")]
    hid = dc.Cell(
        "sga_expense",
        "2016",
        "2016-12-31",
        dc.HIDDEN_ROW,
        None,
        "",
        "",
        "",
        (),
        "era_unmapped",
        None,
    )
    run.cells.append(hid)
    run.hides = [dc.Finding("hide_reason", "sga_expense", "2016", "FAIL", "bad class")]
    cert = dc.certificate(run, None, "2026-11-21", "a")
    by = {(c["data_point"], c["fiscal_year"]): c for c in cert["cells"]}
    assert by[("d0", "2023")]["evidence"] == "drawn"
    assert (
        by[("d1", "2023")]["evidence"] == "sampled"
        and by[("d1", "2023")]["result"] == "SAMPLED"
    )
    assert by[("sga_expense", "2016")]["result"] == "MISMATCH"


def test_only_after_tax_hidden_year_is_a_doc02_class_judged_by_the_printed_line_test():
    """Ruling 2026-11-21 (Dhairya): sbc disclosed only after tax is never served as sbc. The class is valid and, like
    only-combined, a presented year passes when the pure line is not printed. Mutation: drop it from LINE_NOT_PURE."""
    shown = cell(dp="sbc", tag="ShareBasedCompensation", pe="2024-12-31")
    hid = dc.Cell(
        "sbc",
        "2019",
        "2019-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        hide_class="only_after_tax_disclosed",
    )
    assert dc.check_hide_reasons([hid]) == []
    ye = {"A": ["2019-12-31|4"]}
    assert [f.severity for f in dc.check_hidden_years([shown, hid], ye, {})] == ["INFO"]
    printed = dc.check_hidden_years([shown, hid], ye, {"A": {"ShareBasedCompensation"}})
    assert [f.severity for f in printed] == ["FAIL"]


def test_verified_absent_is_a_year_class_and_json_writes_null_not_empty():
    row = dc.Cell(
        "operating_income",
        "2022",
        "2022-12-31",
        dc.HIDDEN_ROW,
        None,
        "",
        "",
        "",
        (),
        "x",
        "verified_absent",
    )
    year = dc.Cell(
        "operating_income",
        "2022",
        "2022-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        "x",
        "verified_absent",
    )
    assert [f.severity for f in dc.check_hide_reasons([row])] == ["FAIL"]
    assert dc.check_hide_reasons([year]) == []
    shown = dc.Cell(
        "revenue",
        "2023",
        "2023-12-31",
        dc.SHOWN,
        D(1),
        ACC,
        "R4",
        "Revenues",
        (),
        "",
        "",
    )
    run = dc.Run("T", "c", "0" * 64, "s", {}, cells=[shown])
    c = dc.certificate(run, None, "d", "a")["cells"][0]
    assert c["hide_class"] is None and c["reason_code"] is None


def test_cf_inventory_change_hide_has_a_tag_family():
    cells = [cell(dp="cf_inventory_change", display=dc.HIDDEN_ROW)]
    assert dc.check_hidden_rows(cells, [])[0].severity == "INFO"
    assert (
        dc.check_hidden_rows(cells, [fact("IncreaseDecreaseInInventories", "5")])[
            0
        ].severity
        == "FAIL"
    )


def test_derived_total_liabilities_excludes_temporary_equity():
    # GILD FY2015 per the FY2016 10-K R2: 9,890 + 21,073 + 1,243 + 395 = 32,601 liabilities;
    # 51,716 assets - 19,113 total equity = 32,603 includes 2 of temporary equity.
    facts = [
        fact("Assets", "51716", qtrs=0),
        fact(
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "19113",
            qtrs=0,
        ),
        fact("TemporaryEquityCarryingAmountAttributableToParent", "2", qtrs=0),
    ]
    c = cell(dp="total_liabilities", value="32601", tag="")
    assert dc.check_derived(c, [c], facts).result == "MATCH"
    assert (
        dc.check_derived(
            cell(dp="total_liabilities", value="32603", tag=""), [c], facts
        ).result
        == "MISMATCH"
    )


def test_every_derived_cell_is_checked_not_only_drawn_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(
        dc, "DRAW_SIZE", 32
    )  # a pool larger than the draw, so undrawn cells exist
    rows = [
        [f"d{i}", "2023", "2023-12-31", "100", ACC, "R4", "Revenues", "", dc.SHOWN]
        for i in range(40)
    ]
    rows += [
        ["shares_outstanding", str(y), f"{y}-12-31", "90", ACC, "R2", "", "", dc.SHOWN]
        for y in range(2015, 2025)
    ]
    cov = write_cov(tmp_path, rows)

    def facts(bad_year=None):
        out = [fact("Revenues", "100")]
        for y in range(2015, 2025):
            out.append(
                fact("CommonStockSharesIssued", "100", ddate=f"{y}-12-31", qtrs=0)
            )
            out.append(
                fact(
                    "TreasuryStockCommonShares",
                    "11" if y == bad_year else "10",
                    ddate=f"{y}-12-31",
                    qtrs=0,
                )
            )
        return out

    run = dc.certify("T", "1", cov, Src(facts()), seed="s")
    assert (
        run.derived
        and all(d.result == "MATCH" for d in run.derived)
        and run.verdict == "PASS"
    )
    undrawn = int(
        run.derived[0].cell.fiscal_year
    )  # a derived cell the draw did not pick
    assert dc.certify("T", "1", cov, Src(facts(undrawn)), seed="s").verdict == "FAIL"


def _bcell(dp, badge, value="10", tag="X", parts=(), acc=ACC):
    return dc.Cell(
        dp,
        "2023",
        "2023-12-31",
        dc.SHOWN,
        D(value),
        acc,
        "R4",
        tag,
        tuple(parts),
        "",
        "",
        badge,
    )


def test_badges_follow_the_real_registry():
    """Founder decision 2026-11-22 (doc 02): registry metrics/registry/data_points.csv."""
    ok = [
        _bcell("shares_outstanding", "derived:shares_issued-treasury_shares", tag=""),
        _bcell("inventory", "combined:inventories and supplies"),
        _bcell("revenue", "as_printed"),
    ]
    assert dc.check_badges(ok) == []
    bad = [
        _bcell(
            "diluted_eps", "derived:net_income/weighted_diluted_shares", tag=""
        ),  # never derived
        _bcell(
            "inventory", "derived:raw+wip+finished", tag=""
        ),  # not an inventory fallback step
        _bcell("revenue", ""),  # shown with no badge
        dc.Cell(
            "current_assets",
            "2023",
            "2023-12-31",
            dc.SHOWN,
            D(1),
            ACC,
            "R2",
            "AssetsCurrent",
            (),
            "",
            "",
            "as_printed",
            "bank",
        ),
    ]
    out = dc.check_badges(bad)
    assert [f.data_point for f in out] == [
        "diluted_eps",
        "inventory",
        "revenue",
        "current_assets",
    ]
    assert "never derived" in out[0].detail and "not applicable" in out[3].detail


def test_derived_badge_must_use_one_filing():
    parts = dc.parse_parts(f"A=10@{ACC}#R4;-B=3@0000000002-24-000002#R4")
    c = _bcell("ppe_net", "derived:ppe_gross-accumulated_depreciation", "7", "", parts)
    assert [f.severity for f in dc.check_badges([c])] == ["FAIL"]


def test_a_formula_locator_badged_as_printed_fails():
    """BMY gross_profit FY2015-20 (2026-11-22): served as a text-stated value whose locator is
    'R2.htm (us-gaap:Revenues - us-gaap:CostOfGoodsAndServicesSold)' with badge as_printed; the
    filing prints no gross profit line, so the badge must be derived:revenue-cost_of_revenue."""
    loc = "R2.htm (us-gaap:Revenues - us-gaap:CostOfGoodsAndServicesSold) of 0000014272-19-000047"
    c = dataclasses.replace(_bcell("gross_profit", "as_printed", tag=""), r_page=loc)
    out = dc.check_badges([c])
    assert [f.severity for f in out] == ["FAIL"] and "formula" in out[0].detail
    # a printed note line whose label holds a hyphen is not a formula
    note = "R89.htm; ma-20251231.htm Debt note (us-gaap:InterestExpenseDebt (filer mis-tag; undimensioned))"
    assert (
        dc.check_badges(
            [dataclasses.replace(_bcell("revenue", "as_printed"), r_page=note)]
        )
        == []
    )


def test_export_without_badge_column_skips_badge_checks():
    assert dc.check_badges([cell()]) == []


def test_every_combined_cell_is_value_checked_not_only_drawn_ones(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        dc, "DRAW_SIZE", 32
    )  # a pool larger than the draw, so undrawn cells exist
    years = range(2015, 2025)
    p = tmp_path / "cov.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([*HDR, "badge"])
        for dp in ("revenue", "cfo", "net_income", "income_tax_expense"):
            for y in years:
                w.writerow(
                    [
                        dp,
                        str(y),
                        f"{y}-12-31",
                        "100",
                        ACC,
                        "R4",
                        "Revenues",
                        "",
                        dc.SHOWN,
                        "as_printed",
                    ]
                )
        for y in years:
            w.writerow(
                [
                    "inventory",
                    str(y),
                    f"{y}-12-31",
                    "50",
                    ACC,
                    "R2",
                    "InventoryAndSupplies",
                    "",
                    dc.SHOWN,
                    "combined:inventories and supplies",
                ]
            )

    def facts(bad=None):
        return [fact("Revenues", "100", ddate=f"{y}-12-31") for y in years] + [
            fact(
                "InventoryAndSupplies",
                "51" if y == bad else "50",
                ddate=f"{y}-12-31",
                qtrs=0,
                reports=("R2",),
            )
            for y in years
        ]

    run = dc.certify("T", "1", p, Src(facts()), seed="s")
    assert run.derived and run.verdict == "PASS", [f.detail for f in run.gate]
    undrawn = int(run.derived[0].cell.fiscal_year)
    assert dc.certify("T", "1", p, Src(facts(undrawn)), seed="s").verdict == "FAIL"


def test_sql_compares_the_padded_cik_so_the_index_is_used():
    """WMT timed out at 15 s with ltrim(f.cik); fsn.filing.cik is always 10 zero-padded digits."""
    for sql in (dc.COMPANY_FACT_SQL, dc.YEAR_END_SQL, dc.PRESENTED_LINES_SQL):
        assert "ltrim(f.cik" not in sql and "f.cik = lpad(" in sql
    cells = [cell()]
    import tempfile
    from pathlib import Path

    p = Path(tempfile.mkdtemp()) / "c.csv"
    p.write_text(
        "data_point,fiscal_year,period_end,shown_value,accession,r_page,tag,parts,display\nrevenue,2023,2023-12-31,100,%s,R4,Revenues,,SHOWN_VALUE\n"
        % ACC
    )
    sql = dc.bundle_sql("104169", dc.plan("T", p))
    assert "ltrim(f.cik" not in sql and "'0000104169'" in sql and cells


def test_the_most_precise_fact_wins_over_a_rounded_duplicate():
    """WMT FY2023: ShortTermBorrowings 372M (dcml -6, face) and 400M (dcml -8, rounded note copy)."""
    rounded = dc.Fact(
        ACC, "ShortTermBorrowings", "2023-12-31", 0, "", D(400), ("R4",), -8
    )
    precise = dc.Fact(
        ACC, "ShortTermBorrowings", "2023-12-31", 0, "", D(372), ("R4",), -6
    )
    lt = fact("LongTermDebtNoncurrent", "1000", qtrs=0)
    for order in ([rounded, precise, lt], [precise, rounded, lt]):
        assert dc.check_debt(debt_cell("1372"), order).result == "MATCH"
    da_r = dc.Fact(
        ACC,
        "DepreciationAmortizationAndAccretionNet",
        "2023-12-31",
        4,
        "",
        D(14200),
        ("R4",),
        -8,
    )
    da_p = dc.Fact(
        ACC,
        "DepreciationAmortizationAndAccretionNet",
        "2023-12-31",
        4,
        "",
        D(14203),
        ("R4",),
        -6,
    )
    c = cell(
        dp="depreciation_and_amortization",
        value="14203",
        tag="DepreciationAmortizationAndAccretionNet",
    )
    for order in ([da_r, da_p], [da_p, da_r]):
        assert dc.check_cell(c, order).result == "MATCH"
    # a note lease component tagged twice (precise and rounded) is counted once, at full precision
    l_r = dc.Fact(
        ACC, "FinanceLeaseLiabilityCurrent", "2023-12-31", 0, "", D(500), ("R40",), -8
    )
    l_p = dc.Fact(
        ACC, "FinanceLeaseLiabilityCurrent", "2023-12-31", 0, "", D(511), ("R40",), -6
    )
    for order in ([lt, l_r, l_p], [lt, l_p, l_r]):
        assert dc.check_debt(debt_cell("1511"), order).result == "MATCH"
    assert dc._fact([ACC, "T", "2023-12-31", 0, "", "1", []]).dcml == 32767


def test_a_printed_badge_is_never_a_derived_cell():
    """MA 2026-11-22: text-stated cash_paid_for_interest FY2025 and DPS FY2020-21 (badge as_printed, no tag column) were
    censused as 'derived cell with no tag, parts or known identity'. Mutation: is_derived ignoring the badge fails."""
    stated = _bcell("cash_paid_for_interest", "as_printed", value="680000000", tag="")
    assert not dc.is_derived(stated)
    got = dc.check_cell(stated, [])
    assert got.result == "LOCATOR" and "quote" in got.evidence
    # with the statement's tag as its one part it matches the fact as filed (fsn shows the text-block fact on no page)
    tagged = _bcell(
        "dividends_per_share",
        "as_printed",
        value="1.64",
        tag="",
        parts=dc.parse_parts(
            f"CommonStockDividendsPerShareDeclared[StatementEquityComponentsAxis=CommonStockMember]=1.64@{ACC}#R94"
        ),
    )
    f = fact(
        "CommonStockDividendsPerShareDeclared",
        "1.64",
        dims="EquityComponents=CommonStock",  # fsn.dim's own spelling (MA 0001141391-23-000020, 2026-11-22)
        reports=(),
    )
    assert dc.check_cell(tagged, [f]).result == "MATCH"
    # a derived badge, or no badge at all, still is a derivation
    assert dc.is_derived(
        _bcell("shares_outstanding", "derived:shares_issued-treasury_shares", tag="")
    )
    assert dc.is_derived(cell(tag=""))


def test_other_income_identity_is_checked_from_one_filing():
    """WMT FY2015: 24,799 - 27,147 + 2,461 - 113 = 0, all in 0000104169-15-000011 R2 (registry step 3)."""

    def c(dp, v, acc=ACC, badge="as_printed"):
        return _bcell(
            dp,
            badge,
            value=v,
            tag="" if dp == "other_income_expense_net" else "X",
            acc=acc,
        )

    oie = c(
        "other_income_expense_net",
        "0",
        badge="derived:income_before_tax-operating_income+interest_expense-interest_income",
    )
    cells = [
        oie,
        c("income_before_tax", "24799"),
        c("operating_income", "27147"),
        c("interest_expense", "2461"),
        c("interest_income", "113"),
    ]
    assert dc.is_derived(oie)
    assert dc.check_derived(oie, cells, []).result == "MATCH"
    wrong = [*cells[:-1], c("interest_income", "112")]
    assert dc.check_derived(oie, wrong, []).result == "MISMATCH"
    other = [*cells[:-1], c("interest_income", "113", acc="0000000000-99-000001")]
    r = dc.check_derived(oie, other, [])
    assert r.result == "NOT_FOUND" and "one filing" in r.evidence


def test_norm_dims_drops_the_statement_prefix_like_fsn():
    """MA DPS cites StatementEquityComponentsAxis=CommonStockMember; fsn.dim stores EquityComponents=CommonStock."""
    assert (
        dc.norm_dims("us-gaap:StatementEquityComponentsAxis=us-gaap:CommonStockMember")
        == "EquityComponents=CommonStock"
    )
    assert (
        dc.norm_dims("EquityComponents=CommonStock;") == "EquityComponents=CommonStock"
    )
    assert dc.norm_dims("StatementBusinessSegmentsAxis=X") == "BusinessSegments=X"
    assert (
        dc.norm_dims("StatementOfIncomeLocationBalance=Y")
        == "StatementOfIncomeLocationBalance=Y"
    )


# Founder 2026-12-25 (doc 02, "open the 192 hides"): a search sentence hides nothing. It supersedes the search-quote half
# of the 2026-11-22 NOT DISCLOSED ruling (these tests encoded it).
GILD_SEARCH = (
    "HIDE never_reported for FY2019: no 10-K or 10-Q states a FY2019 interest-income amount. EDGAR full-text search "
    'ciks=0000882095 forms=10-K q="interest income": 6 hits = FY2015, FY2021 10-Ks; '
    'q="interest and dividend income" (10-K,10-Q) 0 hits'
)


def _va(evidence, dp="interest_income"):
    return dc.Cell(
        dp,
        "2019",
        "2019-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        "structural_not_presented",
        "verified_absent",
        evidence=evidence,
    )


def test_a_verified_absent_year_off_the_allowlist_fails_whatever_its_search_sentence_says():
    ye = {"A": ["2019-12-31|4"]}
    for ev in (
        "",
        "absent in own filing",
        "EDGAR full-text search q=interest income: 6 hits",
        GILD_SEARCH,
    ):
        hid = _va(ev)
        assert [f.severity for f in dc.check_hide_reasons([hid])] == ["FAIL"]
        assert [f.severity for f in dc.check_hidden_years([hid], ye, {})] == ["FAIL"]


def test_an_allowlisted_absent_year_is_still_judged_by_the_printed_line():
    # the structural side of the boundary: allowlist + no presenting filing prints the line stays a valid hide
    ye = {"A": ["2019-12-31|4"], "B": ["2020-12-31|4", "2019-12-31|4"]}
    hid = _va("", dp="dividends_paid")
    assert dc.check_hide_reasons([hid]) == []
    (ok,) = dc.check_hidden_years([hid], ye, {"B": {"Assets"}})
    assert ok.severity == "INFO" and "allowlisted" in ok.detail
    (bad,) = dc.check_hidden_years([hid], ye, {"B": {"PaymentsOfDividendsCommonStock"}})
    assert bad.severity == "FAIL" and "prints the line" in bad.detail


def test_read_coverage_carries_the_evidence_column(tmp_path):
    p = tmp_path / "c.csv"
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "data_point",
                "fiscal_year",
                "period_end",
                "display",
                "hide_class",
                "evidence",
            ]
        )
        w.writerow(
            [
                "interest_income",
                "2019",
                "2019-12-31",
                dc.HIDDEN_YEAR,
                "verified_absent",
                GILD_SEARCH,
            ]
        )
    (c,) = dc.read_coverage(p)
    assert c.evidence == GILD_SEARCH


# ---------------------------------------------------------------- resolver .92 X130 included_in hides
def _inc(dp, other, display, hc="line_presented_combined"):
    from dataclasses import replace

    return replace(
        cell(
            dp=dp,
            value=None,
            tag="SellingGeneralAndAdministrativeExpense",
            display=display,
        ),
        hide_class=hc,
        evidence=f"reported only combined: SellingGeneralAndAdministrativeExpense included_in:{other}",
    )


def test_included_in_hidden_row_passes_only_while_its_line_is_shown():
    # WMT .92: 'Operating, selling, general and administrative expenses' serves operating_expenses; sga_expense is included_in it.
    # The SG&A fact is reported (it IS the shown opex line), so the reported-fact test would FAIL the row; included_in passes it.
    shown = cell(
        dp="operating_expenses",
        value="108791",
        tag="SellingGeneralAndAdministrativeExpense",
    )
    row = _inc("sga_expense", "operating_expenses", dc.HIDDEN_ROW)
    sga_fact = [fact("SellingGeneralAndAdministrativeExpense", "108791")]
    got = dc.check_hidden_rows([shown, row], sga_fact)
    assert [f.severity for f in got] == ["INFO"]
    # the target is not shown that year -> the normal reported-fact test, which FAILs
    assert dc.check_hidden_rows([row], sga_fact)[0].severity == "FAIL"
    # another hide class carrying the same text is not an included_in hide
    other = _inc(
        "sga_expense",
        "operating_expenses",
        dc.HIDDEN_ROW,
        hc="structural_not_presented",
    )
    assert dc.check_hidden_rows([shown, other], sga_fact)[0].severity == "FAIL"


def test_included_in_hidden_year_is_info_and_unevidenced_still_fails():
    from dataclasses import replace

    # COST .92: opex FY2023 is included_in the shown sga line; an earlier opex year is a component sum citing the SG&A tag, so
    # the row's own line test sees the SG&A line printed in the presenting filing (FAIL without included_in)
    shown = cell(
        dp="sga_expense", value="19779", tag="SellingGeneralAndAdministrativeExpense"
    )
    old_opex = replace(
        cell(
            dp="operating_expenses",
            value="10962",
            tag="SellingGeneralAndAdministrativeExpense",
        ),
        fiscal_year="2014",
        period_end="2014-08-31",
    )
    yr = _inc("operating_expenses", "sga_expense", dc.HIDDEN_YEAR)
    ye = {ACC: ["2023-12-31|4"]}
    lines = {ACC: {"SellingGeneralAndAdministrativeExpense"}}
    assert [
        f.severity for f in dc.check_hidden_years([shown, old_opex, yr], ye, lines)
    ] == ["INFO"]
    # the target is not shown that year: the printed-line test applies and FAILs
    assert dc.check_hidden_years([old_opex, yr], ye, lines)[0].severity == "FAIL"


# ---- restatement census (decision 12, 2026-11-29): the latest FACE-COLUMN filing rebuilds the cell
def _rp(
    tag,
    value,
    later="L1",
    accepted="2022-02-25",
    dcml=-6,
    pe="2019-12-31",
    q=0,
    acc="B0",
):
    # RESTATE_PRINTS_SQL row (face filings only): base acc, tag, ddate, qtrs, later acc, accepted, later value (None: part missing), dcml
    return (acc, tag, pe, q, later, accepted, None if value is None else D(value), dcml)


def _restate(rows, shown, parts):
    src = dc.BundleFactSource({"restate_prints": rows})
    cells = [("g", "2019", "2019-12-31", 0, "B0", parts, D(shown))]
    return dc.restate_findings(cells, src)


ONE = [("Goodwill", "", 1)]


def test_restate_single_tag_cell_fails_only_on_a_face_filing_that_differs():
    # no face filing at all (MRK FY2019: the FY2021 10-K prints 18,069 only in a note): nothing to compare, no finding
    assert _restate([], "19425000000", ONE) == []
    (f,) = _restate([_rp("Goodwill", "18069000000")], "19425000000", ONE)
    assert (f.check, f.severity) == ("restate", "FAIL")
    assert f.detail.startswith("shown_is_not_the_authoritative_copy")
    assert _restate([_rp("Goodwill", "19425000000")], "19425000000", ONE) == []
    # the LATEST face filing decides, whichever order the rows arrive in
    older_diff = _rp("Goodwill", "4000000000", "L1", "2021-01-01")
    newer_same = _rp("Goodwill", "5000000000", "L2", "2022-01-01")
    assert _restate([older_diff, newer_same], "5000000000", ONE) == []
    assert _restate([newer_same, older_diff], "5000000000", ONE) == []
    assert (
        len(
            _restate(
                [
                    _rp("Goodwill", "5000000000", "L1", "2021-01-01"),
                    _rp("Goodwill", "4000000000", "L2", "2022-01-01"),
                ],
                "5000000000",
                ONE,
            )
        )
        == 1
    )
    # magnitude for a single tag (display sign conventions differ by row)
    assert _restate([_rp("Goodwill", "-5000000000")], "5000000000", ONE) == []
    # rounding at the coarser precision is no restatement; a change beyond it is
    assert _restate([_rp("Goodwill", "1700000000", dcml=-8)], "1693000000", ONE) == []
    assert (
        len(_restate([_rp("Goodwill", "1800000000", dcml=-8)], "1693000000", ONE)) == 1
    )
    # a dimensioned key is not this check's
    assert _restate([_rp("Goodwill", "1")], "2", [("Goodwill", "A=B", 1)]) == []


def test_restate_multi_part_cell_is_rebuilt_as_a_signed_sum_at_its_own_value():
    """BMY opex FY2020: 1,095M moved from R&D to Acquired IPRD; the total is 39,930 in both 10-Ks (approver run 46300659748)."""
    parts = [("SGA", "", 1), ("RD", "", 1), ("IPRD", "", 1), ("Amort", "", 1)]
    moved = [
        _rp("SGA", "7661000000"),
        _rp("RD", "10048000000"),
        _rp("IPRD", "12533000000"),
        _rp("Amort", "9688000000"),
    ]
    assert _restate(moved, "39930000000", parts) == []
    changed = [
        _rp("SGA", "7661000000"),
        _rp("RD", "10048000000"),
        _rp("IPRD", "12533000000"),
        _rp("Amort", "9700000000"),
    ]
    assert len(_restate(changed, "39930000000", parts)) == 1
    # signs: gross profit = revenue - cost
    gp = [("Rev", "", 1), ("Cost", "", -1)]
    assert (
        _restate(
            [_rp("Rev", "10000000000"), _rp("Cost", "4000000000")], "6000000000", gp
        )
        == []
    )
    assert (
        len(
            _restate(
                [_rp("Rev", "10000000000"), _rp("Cost", "4000000000")],
                "14000000000",
                gp,
            )
        )
        == 1
    )
    # a face filing lacking a part (and no identity for the data point) cannot rebuild the cell: REVIEW, never INFO
    (i,) = _restate(
        [
            _rp("SGA", "7661000000"),
            _rp("RD", "10048000000"),
            _rp("IPRD", None),
            _rp("Amort", "9688000000"),
        ],
        "39930000000",
        parts,
    )
    assert i.severity == "REVIEW"


@pytest.mark.parametrize(
    "later_prints,severities",
    [
        # no extinguishment line: the later filing says nothing about that part; only the record of the drop remains
        (("NonoperatingIncomeExpense",), ["INFO"]),
        # printed: the later column supersedes
        (("GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"), ["FAIL"]),
        ((), ["FAIL"]),  # no stored lines for the later filing: unknown, unchanged
    ],
)
def test_x256_an_unprinted_duplicate_of_a_printed_part_is_not_added(later_prints, severities):
    """WMT FY2019 other income (FILING-CHECKED 2026-12-26): 8,368 on both income statements; the FY2021 10-K also tags
    GainsLossesOnExtinguishmentOfDebt -8,368 with no line, and the sum of the two served -16,736."""
    gl, non = "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"
    rows = [
        _rp(gl, "-8368000000"),
        _rp(non, "-8368000000"),
        _rp(gl, "0", "B0"),
        _rp(non, "-8368000000", "B0"),
    ]
    line = lambda acc, tag: (acc, tag, "IS", 2, 14, "x", [])
    src = dc.BundleFactSource(
        {
            "restate_prints": rows,
            "face_lines": [line("B0", gl), line("B0", non)] + [line("L1", t) for t in later_prints],
        }
    )
    cell = ("other_income_expense_net", "2019", "2019-12-31", 0, "B0", [(gl, "", 1), (non, "", 1)], D("-8368000000"))
    assert [f.severity for f in dc.restate_findings([cell], src)] == severities


def test_x256_a_dropped_part_is_named_in_the_certificate_and_judges_nothing(tmp_path):
    """The INFO record of a drop reaches the report and the cell's certificate detail; a gate finding of any severity marks
    its cell MISMATCH, so it is kept out of the gate."""
    gl, non = "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense"
    line = lambda acc, tag: (acc, tag, "IS", 2, 14, "x", [])
    big, at = "-8368000000", {"acc": ACC, "pe": "2023-12-31", "q": 4}
    restate = dc.BundleFactSource(
        {
            "restate_prints": [
                _rp(gl, big, **at),
                _rp(non, big, **at),
                _rp(gl, "0", ACC, **at),
                _rp(non, big, ACC, **at),
            ],
            "face_lines": [line(ACC, gl), line(ACC, non), line("L1", non)],
        }
    )

    class Restating(Src):
        def restate_prints(self, keys):
            return restate.restate_prints(keys)

        def face_lines(self, accessions, tags):
            return restate.face_lines(accessions, tags)

    parts = f"{gl}=0@{ACC}#R4;{non}={big}@{ACC}#R4"
    cov = write_cov(
        tmp_path,
        [
            [
                "other_income_expense_net",
                "2023",
                "2023-12-31",
                big,
                ACC,
                "R4",
                "",
                parts,
                dc.SHOWN,
            ]
        ],
    )
    facts = [fact(gl, "0"), fact(non, big)]
    run = dc.certify("T", "1", cov, Restating(facts))
    plain = dc.certify("T", "1", cov, Src(facts))
    note = f"X256 dropped {gl} -8,368,000,000 (duplicates printed {non}) in L1"
    assert [f.detail for f in run.notes] == [note]
    assert not [f for f in run.gate if f.check == "restate"]
    assert run.verdict == plain.verdict
    (c,) = dc.certificate(run, None, "d", "a")["cells"]
    (was,) = dc.certificate(plain, None, "d", "a")["cells"]
    assert c["result"] == was["result"] != "MISMATCH" and note in c["detail"]
    assert note in dc.render(run, "2026-12-26", "a")


def test_x256_a_cell_that_does_not_settle_names_the_dropped_part_on_its_finding():
    gl, non, other = "GainsLossesOnExtinguishmentOfDebt", "NonoperatingIncomeExpense", "Other"
    line = lambda acc, tag: (acc, tag, "IS", 2, 14, "x", [])
    src = dc.BundleFactSource(
        {
            "restate_prints": [
                _rp(gl, "-8368000000"),
                _rp(non, "-8368000000"),
                _rp(other, "200000000"),
                _rp(gl, "0", "B0"),
                _rp(non, "-8368000000", "B0"),
                _rp(other, "100000000", "B0"),
            ],
            "face_lines": [line("L1", non), line("L1", other)],
        }
    )
    parts = [(gl, "", 1), (non, "", 1), (other, "", 1)]
    cell = ("other_income_expense_net", "2019", "2019-12-31", 0, "B0", parts, D("-8268000000"))
    (f,) = dc.restate_findings([cell], src)
    assert f.severity == "REVIEW"
    assert f.detail.endswith(f"; X256 dropped {gl} -8,368,000,000 (duplicates printed {non}) in L1")


def _opex(rows, shown, parts):
    src = dc.BundleFactSource({"restate_prints": rows})
    return dc.restate_findings(
        [("operating_expenses", "2016", "2019-12-31", 0, "B0", parts, D(shown))], src
    )


def test_a_missing_part_rebuilds_the_total_by_the_data_points_identity():
    """MO opex FY2016: shown 2,829; the FY2018 10-K (pension reclassification) gives gross profit 11,572 - operating income 8,761 = 2,811."""
    mo = [
        ("AssetImpairmentandBusinessExitCosts", "", 1),
        ("MarketingAdministrationandResearchCosts", "", 1),
        ("OtherOperatingExpensesIncomeTaxSharingAgreement", "", 1),
    ]
    mo_rows = [
        _rp("AssetImpairmentandBusinessExitCosts", "149000000"),
        _rp("MarketingAdministrationandResearchCosts", "2662000000"),
        _rp("OtherOperatingExpensesIncomeTaxSharingAgreement", None),
        _rp("GrossProfit", "11572000000"),
        _rp("OperatingIncomeLoss", "8761000000"),
        # the base filing (FY2016 10-K): the same identity reproduces the shown 2,829 (self-calibration)
        _rp("GrossProfit", "11581000000", "B0"),
        _rp("OperatingIncomeLoss", "8752000000", "B0"),
    ]
    (f,) = _opex(mo_rows, "2829000000", mo)
    assert (
        f.severity == "FAIL" and "2811000000" in f.detail and "GrossProfit" in f.detail
    )
    # a shown value the base filing's own identity does not reproduce is not judged by the later identity: REVIEW
    assert _opex(mo_rows, "2811000000", mo)[0].severity == "REVIEW"
    # BMY opex FY2021: the MyoKardia IPRD line was retagged AcquiredIPRD; no gross profit or operating income is printed,
    # the total is CostsAndExpenses - cost of sales + other non-operating income = 38,287 - 9,940 + 720 = 29,067 in both 10-Ks
    bmy = [
        ("SGA", "", 1),
        ("RD", "", 1),
        ("Amort", "", 1),
        ("MyoKardiaAssetAcquisitionIPRDCharge", "", 1),
    ]
    bmy_rows = [
        _rp("SGA", "7690000000"),
        _rp("RD", "10195000000"),
        _rp("Amort", "10023000000"),
        _rp("MyoKardiaAssetAcquisitionIPRDCharge", None),
        _rp("CostsAndExpenses", "38287000000"),
        _rp("CostOfGoodsAndServicesSold", "9940000000"),
        _rp("OtherNonoperatingIncomeExpense", "720000000"),
        _rp("CostsAndExpenses", "38287000000", "B0"),
        _rp("CostOfGoodsAndServicesSold", "9940000000", "B0"),
        _rp("OtherNonoperatingIncomeExpense", "720000000", "B0"),
    ]
    assert _opex(bmy_rows, "29067000000", bmy) == []
    assert (
        _opex(bmy_rows, "29068000000", bmy)[0].severity == "REVIEW"
    )  # not reproduced on the base filing
    # no identity tag printed: REVIEW
    (r,) = _opex(
        [
            _rp("SGA", "7690000000"),
            _rp("RD", None),
            _rp("Amort", "1"),
            _rp("MyoKardiaAssetAcquisitionIPRDCharge", None),
        ],
        "29067000000",
        bmy,
    )
    assert r.severity == "REVIEW"
    # another data point has no identity yet: REVIEW
    src = dc.BundleFactSource({"restate_prints": [_rp("A", "1000000"), _rp("B", None)]})
    (g,) = dc.restate_findings(
        [
            (
                "goodwill",
                "2019",
                "2019-12-31",
                0,
                "B0",
                [("A", "", 1), ("B", "", 1)],
                D("5000000"),
            )
        ],
        src,
    )
    assert g.severity == "REVIEW"


def test_gild_opex_rebuilds_from_revenue_cost_of_sales_and_operating_income():
    """GILD opex FY2020 16,046: the FY2022 10-K retagged R&D lines; revenue 24,689 - cost of sales 4,572 - operating income 4,071 = 16,046."""
    parts = [("SGA", "", 1), ("RDX", "", 1), ("IPR", "", 1)]
    rows = [
        _rp("SGA", "5151000000"),
        _rp("RDX", "4927000000"),
        _rp("IPR", None),
        _rp("RevenueFromContractWithCustomerExcludingAssessedTax", "24689000000"),
        _rp("CostOfGoodsAndServicesSold", "4572000000"),
        _rp("OperatingIncomeLoss", "4071000000"),
        _rp("RevenueFromContractWithCustomerExcludingAssessedTax", "24689000000", "B0"),
        _rp("CostOfGoodsAndServicesSold", "4572000000", "B0"),
        _rp("OperatingIncomeLoss", "4071000000", "B0"),
    ]
    assert _opex(rows, "16046000000", parts) == []
    assert (
        _opex(rows, "16047000000", parts)[0].severity == "REVIEW"
    )  # not calibrated on the base filing


def test_an_identity_is_used_only_if_it_reproduces_the_shown_value_on_the_base_filing():
    """Self-calibration: a filer whose total also includes interest or other items fails the identity on its OWN base filing, so the
    later filing's identity is not trusted: REVIEW, even where it would have said PASS or FAIL."""
    parts = [("A", "", 1), ("B", "", 1)]
    later = [
        _rp("A", "1000000000"),
        _rp("B", None),
        _rp("GrossProfit", "9000000000"),
        _rp("OperatingIncomeLoss", "6000000000"),
    ]
    good_base = [
        _rp("GrossProfit", "9100000000", "B0"),
        _rp("OperatingIncomeLoss", "6100000000", "B0"),
    ]  # 3,000 = shown
    assert _opex(later + good_base, "3000000000", parts) == []
    # the base filing's gross profit - operating income is 3,400: the identity also carries other items there
    bad_base = [
        _rp("GrossProfit", "9500000000", "B0"),
        _rp("OperatingIncomeLoss", "6100000000", "B0"),
    ]
    (f,) = _opex(later + bad_base, "3000000000", parts)
    assert f.severity == "REVIEW" and "does not reproduce" in f.detail
    # the later identity would have FAILED a wrong shown value; uncalibrated, it is still only REVIEW
    assert _opex(later + bad_base, "2900000000", parts)[0].severity == "REVIEW"
    # the base filing lacks the identity tags altogether: REVIEW
    (g,) = _opex(later, "3000000000", parts)
    assert g.severity == "REVIEW" and "absent" in g.detail


def _restate_dp(dp, rows, shown, parts):
    src = dc.BundleFactSource({"restate_prints": rows})
    return dc.restate_findings(
        [(dp, "2019", "2019-12-31", 0, "B0", parts, D(shown))], src
    )


def test_equity_and_balance_sheet_identities_settle_a_part_the_later_filing_lacks():
    """Approver REVIEW list 2026-12-21 (b742be713): PFE share_buybacks FY2023/24 (the later 10-K lacks
    PaymentsForRepurchaseOfCommonStock), SVAQ cash (lacks Cash). The data point's identity rebuilds the total from the later
    filing once the same alternative reproduces the shown value on the base filing; a single element compares magnitudes."""
    pay = [("PaymentsForRepurchaseOfCommonStock", "", 1)]
    later = [
        _rp("PaymentsForRepurchaseOfCommonStock", None),
        _rp("StockRepurchasedDuringPeriodValue", "2000000000"),
    ]
    base = [_rp("StockRepurchasedDuringPeriodValue", "2000000000", "B0")]
    assert _restate_dp("share_buybacks", later + base, "-2000000000", pay) == []
    (f,) = _restate_dp("share_buybacks", later + base, "-1900000000", pay)
    assert (
        f.severity == "REVIEW"
    )  # the base filing's 2,000 does not reproduce the shown 1,900
    restated = [later[0], _rp("StockRepurchasedDuringPeriodValue", "2100000000")]
    (g,) = _restate_dp("share_buybacks", restated + base, "-2000000000", pay)
    assert g.severity == "FAIL" and "StockRepurchasedDuringPeriodValue" in g.detail
    cash = [("Cash", "", 1)]
    rows = [
        _rp("Cash", None),
        _rp("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "1414047"),
        _rp(
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
            "1414047",
            "B0",
        ),
    ]
    assert _restate_dp("cash_and_equivalents", rows, "1414047", cash) == []


def test_an_uncalibrated_identity_falls_through_to_the_next_alternative():
    """A total derived on the base filing (no printed Liabilities line there): the first alternative (Liabilities, printed only
    by the later filing) cannot calibrate, so the next one that reproduces the shown value on the base filing decides."""
    tl = [
        ("LiabilitiesAndStockholdersEquity", "", 1),
        ("StockholdersEquity", "", -1),
        ("TemporaryEquityCarryingAmountAttributableToParent", "", -1),
    ]
    rows = [
        _rp("LiabilitiesAndStockholdersEquity", "231000000"),
        _rp("StockholdersEquity", "-8000000"),
        _rp("TemporaryEquityCarryingAmountAttributableToParent", None),
        _rp("Liabilities", "9000000"),
        _rp("LiabilitiesCurrent", "4000000"),
        _rp("LiabilitiesNoncurrent", "5000000"),
        _rp("LiabilitiesCurrent", "4000000", "B0"),
        _rp("LiabilitiesNoncurrent", "5000000", "B0"),
    ]
    assert _restate_dp("total_liabilities", rows, "9000000", tl) == []
    (f,) = _restate_dp("total_liabilities", rows[:4], "9000000", tl)
    assert f.severity == "REVIEW" and "does not reproduce" in f.detail


def test_a_derived_cells_parts_are_not_the_rows_printed_line():
    """Rule own_line_only (2026-12-22): gross profit shown as revenue - cost (FANG, EXE) does not make every filing
    that prints Revenues print gross profit; only the row's own line (GrossProfit) fails a hidden year."""
    parts = (
        dc.Part("Revenues", "", D("10"), "A", "R4", 1),
        dc.Part("CostOfRevenue", "", D("6"), "A", "R4", -1),
    )
    shown = dc.Cell(
        "gross_profit", "2021", "2021-12-31", dc.SHOWN, D("4"), "A", "R4", "", parts
    )
    hid = dc.Cell(
        "gross_profit",
        "2017",
        "2017-12-31",
        dc.HIDDEN_YEAR,
        None,
        "",
        "",
        "",
        (),
        "line_presented_combined",
    )
    assert dc.row_tags([shown, hid], "gross_profit") == {"GrossProfit"}
    ye = {"B": ["2017-12-31|4"]}
    ok = dc.check_hidden_years([shown, hid], ye, {"B": {"Revenues", "CostOfRevenue"}})
    assert "FAIL" not in [f.severity for f in ok]
    bad = dc.check_hidden_years([shown, hid], ye, {"B": {"GrossProfit"}})
    assert [f.severity for f in bad] == ["FAIL"]
    assert dc.own_line_tags(["X", "X"]) == {"X"} and dc.own_line_tags([], ["Y"]) == {
        "Y"
    }
