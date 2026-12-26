"""Option (2) (Dhairya 2026-12-26): a quarter served on its ORIGINAL pair is proven on that same pair.

Progressive (PGR, CIK 80661) Q4 2018 financing cash flow, FILING-CHECKED on sec.gov 2026-12-26: the FY2018 10-K
(0000080661-19-000008) prints 846.7M, the Q3 2018 10-Q (0000080661-18-000050) prints 9M 302.5M, the FY2020 10-K
(0000080661-21-000014) prints FY2018 recast to 549.8M. The mapper serves Q4 = 846.7 - 302.5 = 544.2M from the original
10-K's own XBRL print and the 10-Q's authoritative fact, badged derived:fy-9m:original_basis.

The proof re-derives the quarter from the filing the cell comes from (proof/shown.derived_and_source: the source
ending at the quarter's end, here the 10-K's own print) and the prior quarter's filing: both originals, so the checks
record the original accessions; a cell citing the restating 10-K would be judged against 549.8 - 302.5 and disagree.
"""

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import prove as pv
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.shown import derived_and_source

TAG = "NetCashProvidedByUsedInFinancingActivities"
K18, M9_18, K20 = "0000080661-19-000008", "0000080661-18-000050", "0000080661-21-000014"
FY_END, M9_END = date(2018, 12, 31), date(2018, 9, 30)


def _structure(adsh, form, filed, period, values):
    s = FilingStructure(adsh, "0000080661", form, filed, period)
    s.pre.append(PreLine(7, 30, "CF", TAG, "us-gaap/2018", "Net cash provided by (used in) financing activities", False))
    for ddate, qtrs, v in values:
        s.num[(TAG, ddate, qtrs)].append(NumValue(TAG, "us-gaap/2018", ddate, qtrs, "USD", Decimal(v), -5))
    return s


def _k18():
    return _structure(K18, "10-K", date(2019, 2, 27), FY_END, [(FY_END, 4, "846700000")])


def _m9_18():
    return _structure(M9_18, "10-Q", date(2018, 10, 31), M9_END, [(M9_END, 3, "302500000")])


def _k20():
    return _structure(K20, "10-K", date(2021, 3, 1), date(2020, 12, 31), [(FY_END, 4, "549800000")])


def _q4(accession, value="544200000"):
    return pv.Shown(
        80661,
        "cash_flow_financing_resolved",
        "Q",
        date(2018, 10, 1),
        FY_END,
        Decimal(value),
        (TAG,),
        accession,
        (7300141,),
        True,
        6,
    )


def test_the_original_pair_quarter_cites_the_original_10k():
    """Sources of the served Q4: the 10-Q's 9M fact (7300141) and the 10-K's own fsn print (value id): the cell comes
    from the 10-K (the source ending at the quarter's end), never from the restating FY2020 10-K."""
    srcs = [
        (TAG, M9_18, date(2018, 10, 31), False, Decimal(302500000)),
        (TAG, K18, date(2019, 2, 27), False, Decimal(846700000)),
    ]
    facts = {7300141: (TAG, M9_18, date(2018, 10, 31), False, Decimal(302500000))}
    derived, accession, _moved = derived_and_source(
        "Q", Decimal(544200000), FY_END, srcs, [7300141], facts, {7300141: (date(2018, 1, 1), M9_END)}, True
    )
    assert derived and accession == K18


def test_prove_derived_proves_the_original_pair_on_the_original_filings():
    p = pv.prove_derived(_q4(K18), _k18(), _m9_18(), "2019q1")
    assert p.verdict == pv.PROVEN
    assert p.position_value == Decimal(544200000)
    inputs = p.checks["components_sum"]["inputs"]
    assert inputs == {"ytd": "846700000", "ytd_accession": K18, "prior": "302500000", "prior_accession": M9_18}
    assert (p.checks["period_length"]["ytd_qtrs"], p.checks["period_length"]["prior_qtrs"]) == (4, 3)


def test_prove_derived_judges_a_restated_minuend_against_the_original_9m_as_disagree():
    """The mixed pair (recast FY 549.8M minus the original 9M = 247.3M) is never what the original-basis cell shows:
    proving 544.2M against the restating 10-K disagrees, and 247.3M against the original 10-K disagrees."""
    p = pv.prove_derived(_q4(K20), _k20(), _m9_18(), "2021q1")
    assert p.verdict == pv.DISAGREE and p.position_value == Decimal(247300000)
    p = pv.prove_derived(_q4(K18, "247300000"), _k18(), _m9_18(), "2019q1")
    assert p.verdict == pv.DISAGREE and p.reason_code == "derived_quarter_differs_from_inputs"


# MKTX FY2016 (FILING-CHECKED): the 10-K 0001564590-17-001915 R7 prints CFO 80,289K under ...ContinuingOperations, the Q3
# 2016 10-Q 0001564590-16-026433 prints the 9M 23,974K under the total element (a tag-library sibling)
CO_T = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
TOT_T = "NetCashProvidedByUsedInOperatingActivities"


def _mktx(prior_tag):
    k = FilingStructure("0001564590-17-001915", "0001278021", "10-K", date(2017, 2, 21), date(2016, 12, 31))
    k.pre.append(PreLine(7, 20, "CF", CO_T, "us-gaap/2016", "Net cash provided by operating activities", False))
    k.num[(CO_T, date(2016, 12, 31), 4)].append(
        NumValue(CO_T, "us-gaap/2016", date(2016, 12, 31), 4, "USD", Decimal(80289000), -3)
    )
    q = FilingStructure("0001564590-16-026433", "0001278021", "10-Q", date(2016, 10, 28), date(2016, 9, 30))
    q.pre.append(PreLine(7, 20, "CF", prior_tag, "us-gaap/2016", "Net cash provided by operating activities", False))
    q.num[(prior_tag, date(2016, 9, 30), 3)].append(
        NumValue(prior_tag, "us-gaap/2016", date(2016, 9, 30), 3, "USD", Decimal(23974000), -3)
    )
    shown = pv.Shown(4554, "cfo_resolved", "Q", date(2016, 10, 1), date(2016, 12, 31), Decimal(56315000), (CO_T,),
                     k.adsh, (48950058,), True, 6)  # fmt: skip
    return pv.prove_derived(shown, k, q, "2017q1")


def test_prove_derived_reads_the_prior_line_under_a_library_sibling():
    p = _mktx(TOT_T)
    assert p.verdict == pv.PROVEN and p.position_value == Decimal(56315000)
    assert p.checks["components_sum"]["inputs"]["prior_tag"] == TOT_T


def test_prove_derived_never_reads_an_element_the_library_does_not_list():
    p = _mktx("NetCashProvidedByUsedInOperatingActivitiesOther")
    assert p.verdict == pv.UNCHECKED and "components_sum" not in p.checks
