"""A derived badge carries its parts (approver FAIL LLY 2026-11-29, data-team/strategy/approvals/LLY-final-draw-2026-11-29.md).

LLY shares_outstanding FY2015-24 were shown badged derived:issued-treasury-employee_benefit_trust with no parts, so the
certifier could not rebuild them. top100_coverage.record_derived_parts states the parts from the filing's own facts (the
elements the read's locator names, or the total_liabilities identity); attach_badges opens any derived-badged cell that
still has neither parts nor a printed tag. Mutations: drop record_derived_parts' sum check, or the derived: guard in
attach_badges, and these tests fail."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.certification.display_cert import Fact
from scrooner_pipeline.mapper import top100_coverage as t100

ACC = "0000059478-17-000098"
LOC = (
    "R6.htm; R64.htm (us-gaap:SharesIssued [EquityComponents=CommonStock] - us-gaap:SharesIssued "
    "[EquityComponents=TreasuryStock] - us-gaap:CommonStockSharesHeldInEmployeeTrustShares) of "
    + ACC
    + ", read FY2016 10-K"
)
LLY_FACTS = [
    Fact(
        ACC,
        "SharesIssued",
        "2016-12-31",
        0,
        "EquityComponents=CommonStock",
        Decimal("1101586000"),
        ("R6",),
    ),
    Fact(
        ACC,
        "SharesIssued",
        "2016-12-31",
        0,
        "EquityComponents=TreasuryStock",
        Decimal("711000"),
        ("R6",),
    ),
    # the trust shares sit in a note fact no statement line carries: its page is the one locator page left
    Fact(
        ACC,
        "CommonStockSharesHeldInEmployeeTrustShares",
        "2016-12-31",
        0,
        "",
        Decimal("50000000"),
        (),
    ),
]
STEP = "filing_read;text_stated;derived:issued-treasury-employee_benefit_trust"


def _row(
    dp: str,
    value: str,
    r_page: str,
    accession: str = ACC,
    end: str = "2016-12-31",
    **kw,
):
    r = {
        "company_id": 666,
        "ticker": "LLY",
        "data_point": dp,
        "fiscal_year": end[:4],
        "period_end": end,
        "display": t100.SHOWN_VALUE,
        "hide_class": "",
        "accession": accession,
        "r_page": r_page,
        "tag": "",
        "parts": "",
        "shown_value": value,
        "evidence": "",
        "reason": "",
        "_sector": "general",
    }
    r.update(kw)
    return r


def test_formula_locator_terms():
    acc, pages, ts = t100.formula_terms(LOC)
    assert acc == ACC and pages == ["R6", "R64"]
    assert ts == [
        (1, "SharesIssued", "EquityComponents=CommonStock"),
        (-1, "SharesIssued", "EquityComponents=TreasuryStock"),
        (-1, "CommonStockSharesHeldInEmployeeTrustShares", ""),
    ]
    # MRK gross_profit FY2017: a trailing note inside the parentheses
    mrk = "R2.htm (derived: us-gaap:Revenues - us-gaap:CostOfGoodsAndServicesSold (one filing)) of 0000310158-20-000005, read"
    assert t100.formula_terms(mrk)[2] == [
        (1, "Revenues", ""),
        (-1, "CostOfGoodsAndServicesSold", ""),
    ]
    # one element, or a locator carrying values, is no formula this step states
    assert t100.formula_terms("R2.htm (us-gaap:Revenues) of " + ACC) is None
    assert t100.formula_terms("R2.htm (us-gaap:A=1 + us-gaap:B=2) of " + ACC) is None


def test_lly_trust_shares_get_their_parts_and_stay_shown():
    r = _row("shares_outstanding", "1050875000", LOC)
    t100.record_derived_parts([r], LLY_FACTS)
    assert r["parts"] == (
        f"SharesIssued[EquityComponents=CommonStock]=1101586000@{ACC}#R6;"
        f"-SharesIssued[EquityComponents=TreasuryStock]=711000@{ACC}#R6;"
        f"-CommonStockSharesHeldInEmployeeTrustShares=50000000@{ACC}#R64"
    )
    steps = {
        ("LLY", "shares_outstanding"): [
            (date(2016, 12, 31), {"decision": "mapped", "flags": STEP, "nodes": ""})
        ]
    }
    t100.attach_badges([r], steps)
    assert (r["display"], r["badge"]) == (
        t100.SHOWN_VALUE,
        "derived:issued-treasury-employee_benefit_trust",
    )


def test_parts_that_do_not_add_up_are_not_recorded_and_the_cell_opens():
    r = _row(
        "shares_outstanding", "1050875001", LOC
    )  # one share off the filing's own facts
    t100.record_derived_parts([r], LLY_FACTS)
    assert r["parts"] == ""
    missing = _row("shares_outstanding", "1050875000", LOC)
    t100.record_derived_parts(
        [missing], LLY_FACTS[:2]
    )  # no trust-shares fact in the filing
    assert missing["parts"] == ""
    steps = {
        ("LLY", "shares_outstanding"): [
            (date(2016, 12, 31), {"decision": "mapped", "flags": STEP, "nodes": ""})
        ]
    }
    t100.attach_badges([r, missing], steps)
    for x in (r, missing):
        assert (x["display"], x["reason_code"], x["badge"]) == (
            t100.OPEN,
            t100.NO_REGISTRY_STEP,
            "",
        )
        assert (
            "derived:issued-treasury-employee_benefit_trust badge without parts"
            in x["reason"]
        )


def test_derived_badge_with_a_printed_tag_is_matched_to_that_fact():
    # BA total_liabilities FY2019-23: badged derived, but the cell is one printed fact (tag Liabilities); not opened
    r = _row("total_liabilities", "141925000000", "R5.htm", tag="Liabilities")
    steps = {
        ("LLY", "total_liabilities"): [
            (
                date(2016, 12, 31),
                {"decision": "derived_not_printed", "flags": "", "nodes": ""},
            )
        ]
    }
    t100.attach_badges([r], steps)
    assert r["display"] == t100.SHOWN_VALUE and r["badge"].startswith("derived:")


def test_total_liabilities_identity_picks_the_face_fact_among_duplicates():
    # BA FY2019 (0000012927-20-000045): total equity tagged twice at 2019-12-31 (-8,462 and the face -8,300)
    acc = "0000012927-20-000045"
    facts = [
        Fact(
            acc,
            "LiabilitiesAndStockholdersEquity",
            "2019-12-31",
            0,
            "",
            Decimal("133625000000"),
            ("R5",),
        ),
        Fact(
            acc,
            "LiabilitiesAndStockholdersEquity",
            "2020-03-31",
            0,
            "",
            Decimal("143075000000"),
            ("R5",),
        ),
        Fact(
            acc,
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "2019-12-31",
            0,
            "",
            Decimal("-8462000000"),
            ("R5", "R7"),
        ),
        Fact(
            acc,
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
            "2019-12-31",
            0,
            "",
            Decimal("-8300000000"),
            ("R5", "R7"),
        ),
    ]
    r = _row(
        "total_liabilities", "141925000000", "R5.htm", accession=acc, end="2019-12-31"
    )
    accs, tags = t100.derived_parts_needs([r])
    assert accs == {acc} and "LiabilitiesAndStockholdersEquity" in tags
    t100.record_derived_parts([r], facts)
    assert r["parts"] == (
        f"LiabilitiesAndStockholdersEquity=133625000000@{acc}#R5;"
        f"-StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest=-8300000000@{acc}#R5"
    )
