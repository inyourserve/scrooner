"""X149 (resolve.py): the filer's own calc identity is checked on the face's own tree. A child with no printed value is a dash
(0) for the tie; a nested cash-change subtotal leaves the cash identity only when it is expanded into its children. A FAIL
quarantines the whole filing in the structural loader (every cell of that year becomes era_unmapped), so a false FAIL costs a
year of cells. Run: python3 -m pytest data-team/tags/line_map/tools/test_x149_calc_identity.py"""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve as R


def filing(lines, calc):
    return dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01',
                lines='~'.join('|'.join(str(x) for x in (st, 2 if st == 'BS' else 4 if st == 'IS' else 6, i + 1, tag, 0, 0,
                                                          'totalLabel' if lb.startswith('Total') else 'terseLabel', lb, '' if v is None else v))
                               for i, (st, tag, lb, v) in enumerate(lines)),
                calc='~'.join('|'.join(str(x) for x in a) for a in calc))


def checks(f):
    return R.resolve(f)[1]


# EVRG FY2023 shape: L&SE = current + noncurrent liabilities + equity incl. NCI + CommitmentsAndContingencies (caption, no value).
# A second calc network ties L&SE to parent equity only and does not foot.
BS = [('BS', 'Assets', 'Total assets', 30976), ('BS', 'LiabilitiesCurrent', 'Total current liabilities', 3512),
      ('BS', 'LiabilitiesNoncurrent', 'Total noncurrent liabilities', 17779), ('BS', 'CommitmentsAndContingencies', 'Commitments and contingencies', None),
      ('BS', 'StockholdersEquity', 'Total shareholders equity', 9663), ('BS', 'MinorityInterest', 'Noncontrolling interests', 22),
      ('BS', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'Total equity', 9685),
      ('BS', 'LiabilitiesAndStockholdersEquity', 'Total liabilities and equity', 30976)]
BS_CALC = [(2, 'LiabilitiesAndStockholdersEquity', 'LiabilitiesCurrent', 1), (2, 'LiabilitiesAndStockholdersEquity', 'LiabilitiesNoncurrent', 1),
           (2, 'LiabilitiesAndStockholdersEquity', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 1),
           (2, 'LiabilitiesAndStockholdersEquity', 'CommitmentsAndContingencies', 1),
           (4, 'LiabilitiesAndStockholdersEquity', 'LiabilitiesCurrent', 1), (4, 'LiabilitiesAndStockholdersEquity', 'LiabilitiesNoncurrent', 1),
           (4, 'LiabilitiesAndStockholdersEquity', 'StockholdersEquity', 1)]


def test_face_tree_with_a_dash_child_wins_and_foots():
    out, chk = R.resolve(filing(BS, BS_CALC))
    assert any(c.startswith('calc LiabilitiesAndStockholdersEquity: ok') for c in chk), chk
    # total liabilities is derived from the face's own tree: L&SE - equity incl. NCI (never - parent equity)
    assert out['total_liabilities']['value'] == D(30976 - 9685)


def test_a_fully_valued_tie_still_beats_a_dash_tie():
    # CZR FY2017 shape: NetIncomeLoss ties both as pretax - tax (all valued) and as a flat list with one dash child
    lines = [('IS', 'Revenues', 'Revenues', 1000), ('IS', 'OperatingIncomeLoss', 'Operating income', 95),
             ('IS', 'InterestExpense', 'Interest expense', 100), ('IS', 'GainsLossesOnExtinguishmentOfDebt', 'Loss on debt', -38),
             ('IS', 'GainOnValuationOfUnconsolidatedAffiliate', 'Gain on valuation', None),
             ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Income before income taxes', -43),
             ('IS', 'IncomeTaxExpenseBenefit', 'Provision for income taxes', -117), ('IS', 'NetIncomeLoss', 'Net income', 74)]
    calc = [(17, 'NetIncomeLoss', 'OperatingIncomeLoss', 1), (17, 'NetIncomeLoss', 'InterestExpense', -1),
            (17, 'NetIncomeLoss', 'GainsLossesOnExtinguishmentOfDebt', 1), (17, 'NetIncomeLoss', 'IncomeTaxExpenseBenefit', -1),
            (17, 'NetIncomeLoss', 'GainOnValuationOfUnconsolidatedAffiliate', 1),
            (12, 'NetIncomeLoss', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 1),
            (12, 'NetIncomeLoss', 'IncomeTaxExpenseBenefit', -1)]
    out, _ = R.resolve(filing(lines, calc))
    assert out['income_before_tax']['value'] == D(-43)


CF_ROOT = 'CashAndCashEquivalentsPeriodIncreaseDecrease'
CF_CONT = 'CashAndCashEquivalentsFromContinuingOperationsPeriodIncreaseDecrease'
CF_DISC = 'CashAndCashEquivalentsFromDiscontinuedOperationsPeriodIncreaseDecrease'


def test_leaf_discontinued_cash_change_stays_in_the_cash_identity():
    # R FY2017 shape: root = continuing change (expanded into CFO + CFI + CFF) + discontinued change (a leaf)
    lines = [('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash from operating activities', 2181303),
             ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing activities', -600997),
             ('CF', 'NetCashProvidedByUsedInFinancingActivities', 'Net cash used in financing activities', -1502046),
             ('CF', CF_CONT, 'Increase in cash from continuing operations', 78260),
             ('CF', CF_DISC, 'Decrease in cash from discontinued operations', -550), ('CF', CF_ROOT, 'Increase in cash', 77710)]
    calc = [(14, CF_ROOT, CF_CONT, 1), (14, CF_ROOT, CF_DISC, 1),
            (15, CF_CONT, 'NetCashProvidedByUsedInOperatingActivities', 1), (15, CF_CONT, 'NetCashProvidedByUsedInInvestingActivities', 1),
            (15, CF_CONT, 'NetCashProvidedByUsedInFinancingActivities', 1)]
    assert f'calc {CF_ROOT}: ok' in checks(filing(lines, calc))
    # a real break still fails
    bad = [l if l[1] != CF_DISC else (l[0], l[1], l[2], -5550) for l in lines]
    assert f'calc {CF_ROOT}: FAIL' in checks(filing(bad, calc))


def test_section_totals_under_a_continuing_operations_subtotal_are_still_found():
    # EXPE FY2014 shape: root = fx + discontinued (dash) + NetCashProvidedByUsedInContinuingOperations; the section totals carry the
    # ContinuingOperations elements and sit under that subtotal, not under the root
    lines = [('CF', 'NetCashProvidedByUsedInOperatingActivitiesContinuingOperations', 'Net cash provided by operating activities', 1366959),
             ('CF', 'NetCashProvidedByUsedInInvestingActivitiesContinuingOperations', 'Net cash used in investing activities', -924257),
             ('CF', 'NetCashProvidedByUsedInFinancingActivitiesContinuingOperations', 'Net cash provided by financing activities', 48149),
             ('CF', 'NetCashProvidedByUsedInContinuingOperations', 'Net cash from continuing operations', 490851),
             ('CF', 'NetCashProvidedByUsedInDiscontinuedOperations', 'Net cash from discontinued operations', None),
             ('CF', 'EffectOfExchangeRateOnCashAndCashEquivalents', 'Effect of exchange rate changes', -109184),
             ('CF', CF_ROOT, 'Net increase in cash', 381667)]
    calc = [(4, CF_ROOT, 'EffectOfExchangeRateOnCashAndCashEquivalents', 1), (4, CF_ROOT, 'NetCashProvidedByUsedInDiscontinuedOperations', 1),
            (4, CF_ROOT, 'NetCashProvidedByUsedInContinuingOperations', 1)]
    out, chk = R.resolve(filing(lines, calc))
    assert any(c.startswith(f'calc {CF_ROOT}: ok') for c in chk), chk
    assert out['cfo']['value'] == D(1366959) and out['cash_flow_financing']['value'] == D(48149)
