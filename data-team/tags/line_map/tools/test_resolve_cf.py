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


def _capex(*rows):
    return resolve_cf(filing([OP, *rows, INV, FIN]), {})['capex']


def test_x189_acquisitions_are_not_capex():
    # DVN FY2024 R5 lines 16-17
    r = _capex(('PaymentsToAcquirePropertyPlantAndEquipment', 3645000000, True, False, 'Capital expenditures'),
               ('PaymentsToPropertyAndEquipmentAcquisition', 3808000000, True, True, 'Acquisitions of property and equipment'))
    assert r['value'] == D(3645000000)
    # EQT FY2014 R5 lines 25-26
    r = _capex(('PaymentsToAcquirePropertyPlantAndEquipmentContinuingOperations', 2277472000, True, True, 'Capital expenditures from continuing operations, excluding acquisitions'),
               ('PaymentsToAcquirePropertyPlantAndEquipment', 174184000, True, False, 'Capital expenditures for acquisitions'))
    assert r['value'] == D(2277472000)
    # UDR FY2019 R8 lines 15-19
    r = _capex(('PaymentsToAcquireBuildings', 1370770000, True, False, 'Acquisition of real estate assets'),
               ('PaymentsToDevelopRealEstateAssets', 25401000, True, False, 'Development of real estate assets'),
               ('PaymentsForCapitalImprovements', 167188000, True, False, 'Capital expenditures and other major improvements - real estate assets'),
               ('PaymentsToAcquireFurnitureAndFixtures', 17159000, True, False, 'Capital expenditures - non-real estate assets'))
    assert r['value'] == D(209748000)


def test_x189_own_building_and_equipment_tags_stay_capex():
    ppe = ('PaymentsToAcquirePropertyPlantAndEquipment', 100, True, False, 'Purchases of property and equipment')
    assert _capex(ppe, ('PaymentsToAcquireBuildings', 7, True, False, 'Purchase of building'))['value'] == D(107)
    assert _capex(ppe, ('PaymentsToAcquireBuildings', 7, True, False, 'Purchase of imaging facilities and other acquisitions'))['value'] == D(100)
    assert _capex(('PaymentsToAcquireEquipmentAndOtherAcquisitionOfRealEstate', 59, True, True, 'Purchase of fixed assets'))['value'] == D(59)


def test_x189_plant_acquisition_line_is_still_capex():
    r = _capex(('PaymentsForCapitalImprovements', 2, True, False, 'Capital improvements'),
               ('x_AcqPpe', 9, True, True, 'Acquisitions of property, equipment and leasehold improvements, and other assets'))
    assert r['value'] == D(11)


def test_x190_development_and_infrastructure_lines():
    # AMH FY2024 R9 lines 34-36
    r = _capex(('PaymentsForRenovations', 34052000, True, True, 'Cash paid for renovations'),
               ('PaymentsForCapitalImprovements', 121751000, True, False, 'Recurring and other capital expenditures for single-family properties'),
               ('PaymentsForDevelopmentActivities', 845851000, True, True, 'Cash paid for development activity'))
    assert D(845851000) <= r['value'] and 'PaymentsForDevelopmentActivities' in r['tags']
    # FANG FY2020 R6 lines 26-28
    r = _capex(('PaymentsToExploreAndDevelopOilAndGasProperties', 1611000000, True, False, 'Drilling, completions and non-operated additions to oil and natural gas properties'),
               ('Paymentstoaddoilandnaturalgaspropertiesinfrastructure', 108000000, True, True, 'Infrastructure additions to oil and natural gas properties'),
               ('PaymentsToAcquireOilAndGasEquipment', 140000000, True, False, 'Additions to midstream assets'))
    assert r['value'] == D(1859000000)


def test_x190_construction_pending_sale_leaseback_is_capex():
    # Dow FY2016 R6 lines 33-35
    r = _capex(('PaymentsToAcquireProductiveAssets', 3804000000, True, False, 'Capital expenditures'),
               ('PaymentsToExploreAndDevelopOilAndGasProperties', 113000000, True, False, 'Investment in gas field developments'),
               ('ConstructionOfAssetsPendingSaleLeaseback', 63000000, True, True, 'Construction of assets pending sale / leaseback'))
    assert r['value'] == D(3980000000)


def test_x191_insurer_real_estate_and_equipment_line_is_held():
    # AFG FY2020 R8 line 23
    r = _capex(('PurchasesOfRealEstatePropertyAndEquipment', 60000000, True, True, 'Purchases of real estate, property and equipment'))
    assert r['status'] == 'combined' and r['value'] is None and r['flags'] == 'combined_investment_re'


def test_x192_tenant_improvements_are_capex_and_leasing_commissions_are_not():
    # BXP 10-K FY2015 R8 lines 31-38
    rows = [('TenantLeasingCosts', -90396000, False, True, 'Tenant leasing costs'),
            ('ConstructionAndDevelopmentCosts', -374664000, False, True, 'Construction in progress'),
            ('PaymentsForCapitalImprovements', 112755000, True, False, 'Building and other capital improvements'),
            ('PaymentsForTenantImprovements', 144572000, True, False, 'Tenant improvements')]
    assert _capex(*rows)['value'] == D(631991000)
    # the label form on a filer element beside the standard line; a commissions line stays out
    ppe = ('PaymentsForCapitalImprovements', 100, True, False, 'Capital improvements')
    assert _capex(ppe, ('x_Ti', 7, True, True, 'Leasing costs capitalized as improvements'))['value'] == D(107)
    # X201: beside other lines the mixed line still holds the cell (the others alone are an incomplete total)
    assert _capex(ppe, ('x_Lc', 7, True, True, 'Leasing commissions and tenant improvements'))['status'] == 'combined'
    assert _capex(ppe, ('PaymentsForLeaseCommissions', 7, True, False, 'Leasing commissions'))['value'] == D(100)
    # the element alone is enough, whatever the label says
    assert _capex(ppe, ('PaymentsForTenantImprovements', 7, True, False, 'Tenant allowances'))['value'] == D(107)


def test_x192_a_line_mixing_improvements_and_lease_costs_alone_is_held():
    # CIK 921825 FY2025 R9 line 31
    r = _capex(('PaymentsForLeasingCostsCommissionsAndTenantImprovements', 283841000, True, False, 'Additions to Investment in Real Estate and Non-Acquisition Tenant Improvements and Lease Costs'))
    assert r['status'] == 'combined' and r['value'] is None and r['flags'] == 'combined_leasing_costs'
    # the element alone names commissions
    r = _capex(('PaymentsForLeasingCostsCommissionsAndTenantImprovements', 5, True, False, 'Tenant improvements'))
    assert r['status'] == 'combined'


def test_x192_leasing_costs_printed_with_capital_expenditures_are_held():
    # CIK 765880: the mixed line beside other capex lines holds the whole cell
    r = _capex(('PaymentsForCapitalImprovements', 100, True, False, 'Development of real estate'),
               ('PaymentsForLeasingCostsCommissionsAndTenantImprovements', 50, True, False, 'Leasing costs, tenant improvements, and recurring capital expenditures'))
    assert r['status'] == 'combined' and r['value'] is None and r['flags'] == 'combined_leasing_costs'


def test_previously_leased_assets_purchase_is_capex():
    # Dow Inc 10-K FY2021 (0001751788-22-000011) lines 28-30
    r = _capex(('PaymentsToAcquireMachineryAndEquipment', 1501000000, True, False, 'Capital expenditures'),
               ('PaymentsToExploreAndDevelopOilAndGasProperties', 92000000, True, False, 'Investment in gas field developments'),
               ('PaymentsToAcquireEquipmentOnLease', 694000000, True, False, 'Purchases of previously leased assets'))
    assert r['value'] == D(2287000000)


def test_building_purchase_is_capex():
    # Gap FY2020: purchases of property and equipment 702M + purchase of building 343M
    r = _capex(('PaymentsToAcquirePropertyPlantAndEquipment', 702000000, True, False, 'Purchases of property and equipment'),
               ('PaymentsToAcquireBuildings', 343000000, True, False, 'Purchase of building'))
    assert r['value'] == D(1045000000)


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
