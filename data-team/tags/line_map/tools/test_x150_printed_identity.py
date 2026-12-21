"""X150: the balance and cash identities are judged on what the filing prints. A calc network that omits or doubles a line does not
FAIL a face that foots, and a child with no consolidated value (member-only facts) makes the group incomplete (skipped), so the
structural loader no longer quarantines the whole filing. Run: python3 -m pytest data-team/tags/line_map/tools/test_x150_printed_identity.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve as R
import resolve_all as RA


def filing(lines, calc):
    return dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01',
                lines='~'.join('|'.join(str(x) for x in (st, 2 if st == 'BS' else 6, i + 1, tag, 0, 0,
                                                          'totalLabel' if lb.startswith('Total') else 'terseLabel', lb, '' if v is None else v))
                               for i, (st, tag, lb, v) in enumerate(lines)),
                calc='~'.join('|'.join(str(x) for x in a) for a in calc))


ROOT = 'CashAndCashEquivalentsPeriodIncreaseDecrease'


def cf(fx):
    # CNA FY2015 shape: the face prints the fx line, the filer's calc network omits it
    lines = [('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash from operating activities', 1387123),
             ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing activities', -372457),
             ('CF', 'NetCashProvidedByUsedInFinancingActivities', 'Net cash used in financing activities', -807219),
             ('CF', 'EffectOfExchangeRateOnCashAndCashEquivalents', 'Effect of foreign exchange rate changes', fx),
             ('CF', ROOT, 'Net change in cash', 196536)]
    calc = [(3, ROOT, 'NetCashProvidedByUsedInOperatingActivities', 1), (3, ROOT, 'NetCashProvidedByUsedInInvestingActivities', 1),
            (3, ROOT, 'NetCashProvidedByUsedInFinancingActivities', 1)]
    return R.resolve(filing(lines, calc))[1]


def test_cash_identity_on_the_printed_face_when_the_calc_omits_fx():
    assert f'calc {ROOT}: ok (printed face)' in cf(-10911)
    assert f'calc {ROOT}: FAIL' in cf(-12911)   # the printed face does not foot either: still a FAIL


def bs(temp):
    # SUI FY2021 shape: L&SE = total liabilities + temporary equity + total equity; the calc network leaves temporary equity out
    lines = [('BS', 'Assets', 'Total assets', 13494084), ('BS', 'Liabilities', 'Total liabilities', 6474597),
             ('BS', 'TemporaryEquity', 'Temporary equity', temp), ('BS', 'StockholdersEquity', 'Total stockholders equity', 6623895),
             ('BS', 'MinorityInterest', 'Total noncontrolling interests', 106710),
             ('BS', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'Total equity', 6730605),
             ('BS', 'LiabilitiesAndStockholdersEquity', 'Total liabilities, temporary equity and equity', 13494084)]
    calc = [(2, 'LiabilitiesAndStockholdersEquity', 'Liabilities', 1),
            (2, 'LiabilitiesAndStockholdersEquity', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 1)]
    return R.resolve(filing(lines, calc))[1]


def test_balance_identity_on_the_printed_face_with_temporary_equity():
    assert 'calc LiabilitiesAndStockholdersEquity: ok (printed face)' in bs(288882)
    assert 'calc LiabilitiesAndStockholdersEquity: FAIL' in bs(388882)


def test_a_member_only_child_leaves_the_group_incomplete_but_a_caption_is_a_dash():
    # PCAR: 'Total Liabilities' printed only per segment (no consolidated fact in any column) -> skipped, not a FAIL
    got = RA.finalize_calc('calc LiabilitiesAndStockholdersEquity: FAIL [no value: Liabilities]', 'x', {})
    assert got == 'calc LiabilitiesAndStockholdersEquity: skipped: child missing (Liabilities)'
    # a caption the filer never values stays a dash: the check stands
    got = RA.finalize_calc('calc LiabilitiesAndStockholdersEquity: FAIL [no value: CommitmentsAndContingencies]', 'x', {})
    assert got == 'calc LiabilitiesAndStockholdersEquity: FAIL'
