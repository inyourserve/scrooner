"""Tests for resolve_cf.py. Run: python3 -m pytest data-team/tags/line_map/tools/test_resolve_cf.py (or python3 this file)."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from resolve_cf import resolve_cf

def filing(rows, calc=''):
    # row: (tag, value, negating, custom, label); all on report 8, numbered in order
    lines = '~'.join(f"CF|8|{i + 1}|{t}|{int(c)}|{int(n)}||{lb}|{'' if v is None else v}" for i, (t, v, n, c, lb) in enumerate(rows))
    return dict(cik='1', a='0000000001-25-000001', p='2024-12-31', fd='2025-02-01', lines=lines, calc=calc)

OP = ('NetCashProvidedByUsedInOperatingActivities', 100, False, False, 'Net cash from operating activities')
INV = ('NetCashProvidedByUsedInInvestingActivities', -50, False, False, 'Net cash used in investing activities')
FIN = ('NetCashProvidedByUsedInFinancingActivities', -20, False, False, 'Net cash used in financing activities')

def test_sign_is_the_raw_fact_not_the_printed_sign():
    # printed in parentheses (negating) and stored positive: the stored value stays positive; an AR increase is stored positive
    f = filing([('IncreaseDecreaseInAccountsReceivable', 7, True, False, 'Accounts receivable'), OP,
                ('PaymentsToAcquirePropertyPlantAndEquipment', 30, True, False, 'Capital expenditures'), INV, FIN])
    r = resolve_cf(f, {})
    assert r['cf_ar_change']['value'] == D(7) and r['capex']['value'] == D(30)

def test_aggregate_on_face_detail_in_note():
    # VLO / KO / CVX shape: the face prints only the net working-capital change; the receivable detail is an undimensioned note fact
    f = filing([('IncreaseDecreaseInOperatingCapital', 9, True, False, 'Changes in working capital'), OP, INV, FIN])
    r = resolve_cf(f, {('IncreaseDecreaseInAccountsReceivable', 4): D(-3)})
    assert r['cf_ar_change']['status'] == 'mapped' and r['cf_ar_change']['value'] == D(-3) and 'NOTE' in r['cf_ar_change']['nodes']
    assert r['cf_inventory_change']['status'] == 'not_presented'

def test_combined_payable_is_a_reason():
    f = filing([('IncreaseDecreaseInAccountsPayableAndAccruedLiabilities', 5, False, False, 'Accounts payable and accrued liabilities'), OP, INV, FIN])
    assert resolve_cf(f, {})['cf_ap_change']['status'] == 'combined'

def test_capex_sums_the_investing_section_and_ignores_vie_extension_and_other_sections():
    f = filing([('DepreciationDepletionAndAmortization', 1, False, False, 'D&A'), ('PaymentsToAcquirePropertyPlantAndEquipment', 30, True, False, 'Capital expenditures'), OP,
                ('PaymentsForCapitalImprovements', 5, True, False, 'Deferred turnaround costs'),
                ('xx_VieCapex', 2, True, True, 'Capital expenditures of certain variable interest entities'),
                ('PaymentsToAcquireOilAndGasPropertyAndEquipment', 9, True, False, 'Acquisition of undivided interest'), INV,
                ('PaymentsToAcquirePropertyPlantAndEquipment', 99, True, False, 'Capital expenditures financing-like'), FIN])
    r = resolve_cf(f, {})['capex']
    # the first PP&E line sits above the OPERATING total (operating section), the last above FINANCING: neither counts; the VIE capex line is a
    # face investing line naming capital expenditures, so it is summed (X185, ruling 2026-12-25)
    assert r['value'] == D(7) and r['tags'] == 'PaymentsForCapitalImprovements+xx_VieCapex'
    # inside the standard line by the calc tree: not added again (X187)
    calc = '8|PaymentsForCapitalImprovements|xx_VieCapex|1'
    f2 = dict(f, calc=calc)
    assert resolve_cf(f2, {})['capex']['value'] == D(5)

def test_buyback_excludes_excise_tax_and_dividend_excludes_nci():
    f = filing([OP, INV, ('PaymentsForRepurchaseOfCommonStock', 40, True, False, 'Purchases of common stock'),
                ('PaymentsForRepurchaseOfCommonStockExciseTax', 1, True, False, 'Excise tax'),
                ('PaymentsOfDividendsCommonStock', 12, True, False, 'Common stock dividends'),
                ('PaymentsOfDividendsMinorityInterest', 3, True, False, 'Distributions to noncontrolling interests'), FIN])
    r = resolve_cf(f, {})
    assert r['share_buybacks']['value'] == D(40) and r['dividends_paid']['value'] == D(12)

def test_note_common_dividend_beats_custom_face_line():
    f = filing([OP, INV, ('xx_Distributions', 20, True, True, 'Cash distributions to stockholders'), FIN])
    r = resolve_cf(f, {('PaymentsOfDividendsCommonStock', 4): D(18)})
    assert r['dividends_paid']['value'] == D(18)



def _with_is(rows, is_rows):
    f = filing(rows)
    f['lines'] += '~' + '~'.join(f"IS|2|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, v, lb) in enumerate(is_rows))
    return f


def test_generic_dividend_line_holding_preferred_is_combined():
    # BAC: one financing line 'Cash dividends paid' (PaymentsOfOrdinaryDividends) while the IS reports preferred dividends
    pref = [('PreferredStockDividendsIncomeStatementImpact', 1421, 'Preferred stock dividends')]
    rows = [OP, INV, ('PaymentsOfOrdinaryDividends', 7727, True, False, 'Cash dividends paid'), FIN]
    r = resolve_cf(_with_is(rows, pref), {})
    assert r['dividends_paid']['status'] == 'combined' and r['dividends_paid']['value'] is None
    # the same line without preferred dividends in the filing is the common line
    assert resolve_cf(filing(rows), {})['dividends_paid']['status'] == 'mapped'
    # a label naming common stays mapped; a label naming only preferred means no common dividend line (TMUS)
    rc = [OP, INV, ('PaymentsOfDividends', 500, True, False, 'Dividends paid on common stock'), FIN]
    assert resolve_cf(_with_is(rc, pref), {})['dividends_paid']['status'] == 'mapped'
    rp = [OP, INV, ('PaymentsOfDividends', 95, True, False, 'Dividends on preferred stock'), FIN]
    assert resolve_cf(_with_is(rp, pref), {})['dividends_paid']['status'] == 'not_presented'


def test_share_based_payments_line_that_is_not_the_expense_takes_the_note_fact():
    # MA FY2014 (0001141391-15-000011): CF 'Share-based payments' (15) while the note's SBC expense is 111
    rows = [('ShareBasedCompensation', -15, False, False, 'Share-based payments'), OP, INV, FIN]
    r = resolve_cf(filing(rows), {('AllocatedShareBasedCompensationExpense', 4): D(111)})
    assert r['sbc']['value'] == D(111) and 'NOTE' in r['sbc']['nodes']
    rows2 = [('ShareBasedCompensation', 100, False, False, 'Share-based compensation'), OP, INV, FIN]
    assert resolve_cf(filing(rows2), {('AllocatedShareBasedCompensationExpense', 4): D(111)})['sbc']['value'] == D(100)


# CLF 10-K 0000764065-19-000025 R6 lines 16-20 (FY2018 own column), with its calc arcs
CLF_INV = [('PropertyPlantandEquipmentCashAdditions', -208600000, False, True, 'Purchase of property, plant and equipment'),
           ('PaymentsToAcquirePropertyPlantAndEquipment', 87500000, True, False, 'Deposits for property, plant and equipment'),
           ('PaymentsForProceedsFromOtherInvestingActivities', -23000000, True, False, 'Other investing activities'),
           ('NetCashProvidedByUsedInInvestingActivities', -273100000, False, False, 'Net cash used by investing activities')]
_I = 'NetCashProvidedByUsedInInvestingActivities'
CLF_CALC = '~'.join(f'6|{_I}|{c}|{w}' for c, w in (('PaymentsForProceedsFromOtherInvestingActivities', -1), ('PaymentsToAcquirePropertyPlantAndEquipment', -1), ('PropertyPlantandEquipmentCashAdditions', 1)))


def test_x185_clf_custom_purchase_line_joins_the_standard_deposit_line():
    r = resolve_cf(filing([OP] + CLF_INV + [FIN], CLF_CALC), {})['capex']
    assert r['status'] == 'component_sum' and r['value'] == D(296100000)
    assert '-PropertyPlantandEquipmentCashAdditions=-208600000' in r['nodes']
    assert 'OtherInvesting' not in r['tags']


def test_x186_custom_sign_without_calc_follows_the_printed_sign():
    r = resolve_cf(filing([OP] + CLF_INV + [FIN]), {})['capex']
    assert r['value'] == D(296100000)


def test_x185_negative_control_business_acquisition_stays_out():
    rows = [OP, CLF_INV[1], ('PaymentsToAcquireBusinessesNetOfCashAcquired', 900, True, False, 'Acquisition of Stelco, net of cash acquired'),
            ('x_Acq', -5, False, True, 'Acquisition of property and casualty insurance businesses'),
            ('x_Intang', -6, False, True, 'Purchase of intangible assets'), ('x_Co', -11, False, True, 'Acquisition of companies, property and equipment'), ('x_Stock', -7, False, True, 'Purchase of capital stock of FHLB'),
            ('PaymentsToAcquireBusinessesGross', 8, True, False, 'Acquisition of equipment company'), INV, FIN]
    r = resolve_cf(filing(rows), {})['capex']
    assert r['value'] == D(87500000) and r['status'] == 'mapped'


def test_x185_releases_and_customer_advances_are_not_purchases():
    rows = [OP, CLF_INV[1], ('IncreaseDecreaseInRestrictedCash', -9, False, False, 'Use of restricted cash for the acquisition of property, plant and equipment'),
            ('x_Adv', -3, False, True, 'Customer advances related to capital expenditures'), ('x_Lease', 4, True, True, 'Leasehold and property acquisitions'),
            ('x_Ins', 2, True, True, 'Proceeds from insurance for capital expenditures'), INV, FIN]
    assert resolve_cf(filing(rows), {})['capex']['value'] == D(87500000)


def test_x186_non_payments_standard_element_is_oriented():
    rows = [OP, CLF_INV[1], ('PropertyPlantAndEquipmentAdditions', -40, False, False, 'Additions to property, plant and equipment'), INV, FIN]
    assert resolve_cf(filing(rows), {})['capex']['value'] == D(87500040)


# AR 10-K 0001558370-19-000629 R7 lines 30-37 (FY2018 own column)
AR_INV = [('PaymentsToAcquiredProvedProperty', None, True, True, 'Additions to proved properties'),
          ('PaymentsToAcquireOilAndGasProperty', 172387000, True, False, 'Additions to unproved properties'),
          ('PaymentsToExploreAndDevelopOilAndGasProperties', 1488573000, True, False, 'Drilling and completion costs'),
          ('PaymentsForWaterHandlingAndTreatmentSystems', 97699000, True, True, 'Additions to water handling and treatment systems'),
          ('PaymentsToAcquireOilAndGasEquipment', 444413000, True, False, 'Additions to gathering systems and facilities'),
          ('PaymentsToAcquireOtherPropertyPlantAndEquipment', 7514000, True, False, 'Additions to other property and equipment'),
          ('PaymentsToAcquireEquityMethodInvestments', 136475000, True, False, 'Investments in unconsolidated affiliates'),
          ('IncreaseDecreaseInOtherOperatingAssets', 3663000, True, False, 'Change in other assets')]


def test_x188_ar_drilling_water_gathering_and_other_equipment_without_unproved_property():
    r = resolve_cf(filing([OP] + AR_INV + [INV, FIN]), {})['capex']
    assert r['status'] == 'component_sum' and r['value'] == D(1488573000 + 97699000 + 444413000 + 7514000)
    assert 'OilAndGasProperty=172387000' not in r['nodes']


def test_x188_development_element_counts_and_property_acquisition_does_not():
    dev = ('PaymentsToExploreAndDevelopOilAndGasProperties', 50, True, False, 'Additions to oil and gas properties')
    acq = ('PaymentsToAcquireOilAndGasEquipment', 9, True, False, 'Acquisitions of oil and gas properties')
    r = resolve_cf(filing([OP, dev, acq, INV, FIN]), {})['capex']
    assert r['status'] == 'mapped' and r['value'] == D(50)


def test_x187_total_and_parts_are_counted_once():
    total = ('x_CapexTotal', -30, False, True, 'Total capital expenditures')
    parts = [('PaymentsToAcquirePropertyPlantAndEquipment', 20, True, False, 'Capital expenditures, plant'),
             ('x_Fleet', -10, False, True, 'Purchases of equipment for lease')]
    calc = f'6|{_I}|x_CapexTotal|1~6|x_CapexTotal|PaymentsToAcquirePropertyPlantAndEquipment|-1~6|x_CapexTotal|x_Fleet|1'
    r = resolve_cf(filing([OP] + parts + [total, INV, FIN], calc), {})['capex']
    assert r['value'] == D(30) and r['tags'] == 'x_CapexTotal'
    # no calc tree: a printed total equal to the lines it would join is not added again
    rows = [OP, ('PaymentsToAcquirePropertyPlantAndEquipment', 30, True, False, 'Purchases of property and equipment'), total, INV, FIN]
    assert resolve_cf(filing(rows), {})['capex']['value'] == D(30)


if __name__ == '__main__':
    n = 0
    for k, v in list(globals().items()):
        if k.startswith('test_'): v(); n += 1
    print(n, 'tests passed')
