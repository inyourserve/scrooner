"""Derived parts completeness (draw_check@7): present + summing parts are not enough (BKTI, FDBC, IIIV, population audit
2026-12-21); the parts must be the full set of the filing's face lines of the role. Synthetic filings, no database."""

from __future__ import annotations

from decimal import Decimal as D

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import population_audit as pa

ACC, PE = "0000000001-25-000001", "2024-12-31"


def _filing(lines: list[tuple], stmt: str) -> dck.Filing:
    """lines: (tag, label, value) in printed order on report 2 of statement `stmt`; None value = abstract."""
    q = 0 if stmt == "BS" else 4
    fl = [
        dck.FilingLine(ACC, t, 2, stmt, lab, i + 1)
        for i, (t, lab, v) in enumerate(lines)
    ]
    facts = [
        dck.FilingFact(ACC, t, PE, q, "", D(v), 32767, "USD")
        for t, _lab, v in lines
        if v is not None
    ]
    return dck.Filing(facts, fl)


def _cell(dp: str, badge: str, parts: list[tuple[str, int]], shown: int) -> dc.Cell:
    return dc.Cell(
        data_point=dp,
        fiscal_year="2024",
        period_end=PE,
        display=dc.SHOWN,
        value=D(shown),
        accession=ACC,
        r_page="R2",
        tag=parts[0][0],
        parts=tuple(dc.Part(t, "", D(v), ACC, "R2") for t, v in parts),
        badge=badge,
    )


BS = [
    ("Assets", "Total assets", 1000),
    ("AccountsPayableCurrent", "Accounts payable", 100),
    ("LongTermDebtCurrent", "Current portion of debt", 50),
    ("LongTermDebtNoncurrent", "Long-term debt", 300),
    ("Liabilities", "Total liabilities", 450),
    ("StockholdersEquity", "Total equity", 550),
    ("LiabilitiesAndStockholdersEquity", "Total liabilities and equity", 1000),
]
DEBT = "derived:sum(printed debt lines)+finance_leases"
DEBT_PARTS = [("LongTermDebtCurrent", 50), ("LongTermDebtNoncurrent", 300)]


def _debt(lines, parts=DEBT_PARTS, shown=350):
    return dck.check_cell(_cell("total_debt", DEBT, parts, shown), _filing(lines, "BS"))


def test_debt_complete_parts_are_decided() -> None:
    a = _debt(BS)
    assert a.outcome == dck.AUTO_MATCH and "complete" in a.detail


def test_debt_unlisted_debt_line_is_a_read_not_a_match() -> (
    None
):  # FDBC: FHLB advances printed, not a part
    lines = BS[:4] + [("AdvancesFederalHomeLoanBank", "FHLB advances", 15)] + BS[4:]
    a = _debt(lines)
    assert a.outcome == dck.NEEDS_READ and "AdvancesFederalHomeLoanBank" in a.detail


def test_debt_part_printed_as_lease_without_lease_tag_is_a_read() -> None:  # BKTI
    lines = [
        (t, "Long-term lease liability" if t == "LongTermDebtNoncurrent" else lab, v)
        for t, lab, v in BS
    ]
    assert _debt(lines).outcome == dck.NEEDS_READ


def test_debt_finance_lease_facts_must_be_in_parts() -> None:
    cur, non = "FinanceLeaseLiabilityCurrent", "FinanceLeaseLiabilityNoncurrent"
    lines = (
        BS[:4]
        + [
            (cur, "Finance lease liability, current", 10),
            (non, "Finance lease liability", 20),
        ]
        + BS[4:]
    )
    assert _debt(lines).outcome == dck.NEEDS_READ  # lease facts the parts omit
    ok = _debt(lines, DEBT_PARTS + [(cur, 10), (non, 20)], 380)
    assert ok.outcome == dck.AUTO_MATCH
    # only one side counted: the other may sit in another line (draw_check@8)
    assert _debt(lines, DEBT_PARTS + [(non, 20)], 370).outcome == dck.NEEDS_READ


def test_debt_lease_part_not_on_the_face_is_a_read() -> (
    None
):  # VIAV 2017: sale-leaseback financing obligation
    non = "CapitalLeaseObligationsNoncurrent"
    lines = BS[:4] + [(non, "Other non-current liabilities", 28)] + BS[4:]
    assert _debt(lines, DEBT_PARTS + [(non, 28)], 378).outcome == dck.NEEDS_READ


CF = [
    ("NetIncomeLoss", "Net income", 10),
    ("Depreciation", "Depreciation", 40),
    ("AmortizationOfIntangibleAssets", "Amortization of intangible assets", 15),
    ("AmortizationOfFinancingCosts", "Amortization of debt issuance costs", 3),
    ("NetCashProvidedByUsedInOperatingActivities", "Net cash from operations", 80),
    (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "Purchases of property and equipment",
        30,
    ),
    ("PaymentsForSoftware", "Capitalized software", 12),
    ("PaymentsToAcquireOtherProductiveAssets", "Acquisition of other intangibles", 7),
    ("NetCashProvidedByUsedInInvestingActivities", "Net cash used in investing", -49),
]
DA = "derived:depreciation+amortization"
CAPEX = "derived:sum(printed capex lines)"


def test_da_excludes_financing_cost_amortization_but_not_a_missing_line() -> None:
    parts = [("Depreciation", 40), ("AmortizationOfIntangibleAssets", 15)]
    assert (
        dck.check_cell(
            _cell("depreciation_and_amortization", DA, parts, 55), _filing(CF, "CF")
        ).outcome
        == dck.AUTO_MATCH
    )
    short = [("Depreciation", 40)]
    a = dck.check_cell(
        _cell("depreciation_and_amortization", DA, short, 40), _filing(CF, "CF")
    )
    assert a.outcome == dck.NEEDS_READ and "AmortizationOfIntangibleAssets" in a.detail


def test_capex_intangible_part_and_missing_line() -> None:  # IIIV
    ok = [
        ("PaymentsToAcquirePropertyPlantAndEquipment", 30),
        ("PaymentsForSoftware", 12),
    ]
    assert (
        dck.check_cell(_cell("capex", CAPEX, ok, 42), _filing(CF, "CF")).outcome
        == dck.AUTO_MATCH
    )
    wrong = ok + [("PaymentsToAcquireOtherProductiveAssets", 7)]
    assert (
        dck.check_cell(_cell("capex", CAPEX, wrong, 49), _filing(CF, "CF")).outcome
        == dck.NEEDS_READ
    )
    assert (
        dck.check_cell(_cell("capex", CAPEX, ok[:1], 30), _filing(CF, "CF")).outcome
        == dck.NEEDS_READ
    )


IS = [
    ("Revenues", "Revenue", 1000),
    ("CostOfRevenue", "Cost of revenue", 400),
    ("GrossProfit", "Gross profit", 600),
    ("SellingAndMarketingExpense", "Sales and marketing", 150),
    ("GeneralAndAdministrativeExpense", "General and administrative", 100),
    ("ResearchAndDevelopmentExpense", "Research and development", 200),
    ("OperatingIncomeLoss", "Operating income", 150),
]


def test_sga_and_opex_band() -> None:
    sga = [
        ("SellingAndMarketingExpense", 150),
        ("GeneralAndAdministrativeExpense", 100),
    ]
    f = _filing(IS, "IS")
    assert (
        dck.check_cell(
            _cell(
                "sga_expense",
                "derived:selling_and_marketing+general_and_administrative",
                sga,
                250,
            ),
            f,
        ).outcome
        == dck.AUTO_MATCH
    )
    # a printed selling line the parts omit
    a = dck.check_cell(
        _cell(
            "sga_expense",
            "derived:selling_and_marketing+general_and_administrative",
            sga[:1],
            150,
        ),
        f,
    )
    assert a.outcome == dck.NEEDS_READ
    allp = sga + [("ResearchAndDevelopmentExpense", 200)]
    op = "derived:sum(printed operating lines)"
    assert (
        dck.check_cell(_cell("operating_expenses", op, allp, 450), f).outcome
        == dck.AUTO_MATCH
    )
    assert (
        dck.check_cell(_cell("operating_expenses", op, sga, 250), f).outcome
        == dck.NEEDS_READ
    )


def test_role_without_a_rule_keeps_the_presence_and_sum_check() -> None:
    f = _filing(IS, "IS")
    c = _cell(
        "other_income_expense_net",
        "derived:sum(printed nonoperating lines)",
        [("SellingAndMarketingExpense", 150), ("GeneralAndAdministrativeExpense", 100)],
        250,
    )
    # draw_check@9: no printed operating and pretax income, so the nonoperating band cannot be read
    r = dck.check_cell(c, f)
    assert r.outcome == dck.NEEDS_READ and "band cannot be read" in r.detail


def test_fact_parts_need_the_cited_accession_period_and_a_pure_sum() -> None:
    facts = [
        ["DebtCurrent", "", "50", ACC, PE],
        ["LongTermDebtNoncurrent", "", "300", ACC, PE],
    ]
    assert len(pa.fact_parts(facts, D(350), "R2", ACC, PE)) == 2
    assert pa.fact_parts(facts, D(351), "R2", ACC, PE) == ()
    assert pa.fact_parts(facts, D(350), "R2", "other-acc", PE) == ()
    late = [facts[0], ["LongTermDebtNoncurrent", "", "300", ACC, "2025-12-31"]]
    assert pa.fact_parts(late, D(350), "R2", ACC, PE) == ()


def test_to_cell_takes_fact_parts_only_for_a_judged_role_without_a_minus() -> None:
    base = [
        1,
        "total_debt",
        PE,
        "I",
        "350",
        ACC,
        "R2.htm",
        DEBT,
        "DebtCurrent",
        [],
        "",  # the display state's evidence
        [
            ["DebtCurrent", "", "50", ACC, PE],
            ["LongTermDebtNoncurrent", "", "300", ACC, PE],
        ],
    ]
    assert len(pa.to_cell(base).parts) == 2
    other = list(base)
    other[1], other[7] = (
        "other_income_expense_net",
        "derived:sum(printed nonoperating lines)",
    )
    assert (
        pa.to_cell(other).parts == ()
    )  # presence and sum alone must never decide this role
    minus = list(base)
    minus[1], minus[7] = "gross_profit", "derived:revenue-cost_of_revenue"
    assert pa.to_cell(minus).parts == ()


def test_debt_finance_lease_fact_in_a_note_must_be_in_parts() -> None:
    f = _filing(BS, "BS")
    notes = [
        dck.FilingFact(ACC, t, PE, 0, "", D(v), 32767, "USD")
        for t, v in (
            ("FinanceLeaseLiabilityCurrent", 10),
            ("FinanceLeaseLiabilityNoncurrent", 20),
        )
    ]
    f2 = dck.Filing([*f.facts, *notes], f.lines)
    c = _cell("total_debt", DEBT, DEBT_PARTS, 350)
    a = dck.check_cell(c, f2)
    assert a.outcome == dck.NEEDS_READ and "finance lease" in a.detail


def test_debt_finance_lease_and_finance_obligations_tags_are_lease_parts() -> (
    None
):  # RES: 375 + 819 = 1,194
    cur, non = (
        "FinanceLeaseAndFinanceObligationsLiabilityCurrent",
        "FinanceLeaseAndFinanceObligationsLiabilityNoncurrent",
    )
    lines = (
        BS[:4]
        + [
            (cur, "Finance lease obligations, current", 20),
            (non, "Finance lease obligations", 30),
        ]
        + BS[4:]
    )
    ok = _debt(lines, DEBT_PARTS + [(cur, 20), (non, 30)], 400)
    assert ok.outcome == dck.AUTO_MATCH
    assert _debt(lines, DEBT_PARTS + [(cur, 20)], 370).outcome == dck.NEEDS_READ
