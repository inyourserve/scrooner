"""Tests for the population-audit 2026-12-21 income-statement / cash-flow rule classes (resolver .103): X153 D&A add-backs (extends X143),
X154 REIT improvement lines in capex, X155 intangible purchases are not capex, X156 SBC printed on several lines, X157 gross interest-expense
family, X158 bank revenue = net interest income + noninterest income. Fixtures are the audited cells (filing reads 2026-12-22, cells csv).
Run: python3 -m pytest data-team/tags/line_map/tools/test_x153_audit_1221_is_cf.py
Mutation check: reverting each rule's code turns its test red (recorded in data-team/tags/line_map/CHANGELOG.md .103)."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve, resolve_cf, resolve_is
import resolve_all as RA


def cf_filing(rows):
    lines = '~'.join(f"CF|8|{i + 1}|{t}|{int(c)}|0||{lb}|{'' if v is None else v}" for i, (t, v, c, lb) in enumerate(rows))
    return dict(cik='1', a='0000000001-25-000001', p='2024-12-31', fd='2025-02-01', lines=lines, calc='')


OP = ('NetCashProvidedByUsedInOperatingActivities', 100, False, 'Net cash provided by operating activities')
INV = ('NetCashProvidedByUsedInInvestingActivities', -50, False, 'Net cash used in investing activities')
FIN = ('NetCashProvidedByUsedInFinancingActivities', -20, False, 'Net cash used in financing activities')


# ---- X154 HIW FY2025 (0000921082-26-000005): capex printed as development in-process 3,944 + tenant improvements 154,960 + building improvements 45,790
def test_x154_reit_improvement_lines_join_capex():
    f = cf_filing([OP, ('PaymentsToDevelopRealEstateAssets', 3944, False, 'Development in-process'),
                   ('hiw_TenantImprovements', 154960, True, 'Tenant improvements'), ('hiw_BuildingImprovements', 45790, True, 'Building improvements'), INV, FIN])
    r = resolve_cf.resolve_cf(f, {})['capex']
    assert r['status'] == 'component_sum' and r['value'] == D(3944 + 154960 + 45790)


# ---- X155 IIIV FY2017 (0001728688-18-000027): PP&E 2,217 + software 1,092 = 3,309; 'Acquisition of other intangibles' 1,177 (PaymentsToAcquireOtherProductiveAssets) is not capex
def test_x155_intangible_purchase_is_not_capex():
    f = cf_filing([OP, ('PaymentsToAcquirePropertyPlantAndEquipment', 2217, False, 'Purchases of property and equipment'),
                   ('PaymentsToDevelopSoftware', 1092, False, 'Capitalized software development costs'),
                   ('PaymentsToAcquireOtherProductiveAssets', 1177, False, 'Acquisition of other intangibles'), INV, FIN])
    r = resolve_cf.resolve_cf(f, {})['capex']
    assert r['value'] == D(3309)
    # a combined property-and-intangibles line stays capex (NVDA shape)
    g = cf_filing([OP, ('PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets', 500, False, 'Purchases related to property and equipment and intangible assets'), INV, FIN])
    assert resolve_cf.resolve_cf(g, {})['capex']['value'] == D(500)


# ---- X156 GTBP FY2023 (0001493152-24-011332): vested options 3,032 + consultants 2,522 + officers and employees 2,092 = 7,646
def test_x156_sbc_printed_on_several_lines_is_summed():
    f = cf_filing([('ShareBasedCompensation', 3032, False, 'Vested stock options'),
                   ('gtbp_StockBasedCompensationConsultants', 2522, True, 'Stock based compensation - consultants'),
                   ('gtbp_StockBasedCompensationOfficers', 2092, True, 'Stock based compensation - officers and employees'),
                   ('xx_TaxBenefit', 40, True, 'Tax benefit from stock based compensation'), OP, INV, FIN])
    r = resolve_cf.resolve_cf(f, {})['sbc']
    assert r['status'] == 'component_sum' and r['value'] == D(7646) and 'sbc_multi_line' in r['flags']
    one = cf_filing([('ShareBasedCompensation', 5, False, 'Stock-based compensation'), OP, INV, FIN])
    assert resolve_cf.resolve_cf(one, {})['sbc']['status'] == 'mapped'


# ---- X157 AGCO FY2025 (0000880266-26-000010): the face prints 'Interest expense, net' 66.4M; the gross family fact is InterestExpenseOperating
def test_x157_gross_interest_expense_family_beats_the_net_line():
    lines = [('IS', 'Revenues', 'Net sales', 1000), ('IS', 'OperatingIncomeLoss', 'Income from operations', 200),
             ('IS', 'InterestIncomeExpenseNonoperatingNet', 'Interest expense, net', -66.4),
             ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', 133)]
    f = dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01',
             lines='~'.join('|'.join(str(x) for x in (st, 2, i + 1, tag, 0, 0, 'terseLabel', lb, v)) for i, (st, tag, lb, v) in enumerate(lines)), calc='')
    r = resolve_is.resolve(f, {('InterestExpenseOperating', 4): D(123)})['interest_expense']
    assert r['status'] == 'mapped' and r['value'] == D(123) and r['tags'] == 'InterestExpenseOperating'
    assert resolve_is.resolve(f, {})['interest_expense']['status'] == 'combined'


# ---- X158 WAFD FY2023 (0000936528-23-000207): net interest income 690,234 + total other income 52,201 = 742,435
def test_x158_bank_revenue_is_net_interest_income_plus_noninterest_income():
    lines = [('IS', 'InterestIncomeExpenseNet', 'Net interest income', 690234), ('IS', 'ProvisionForLoanAndLeaseLosses', 'Provision for credit losses', 10000),
             ('IS', 'NoninterestIncome', 'Total other income', 52201), ('IS', 'NoninterestExpense', 'Total other expense', 400000),
             ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', 332435)]
    f = dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01',
             lines='~'.join('|'.join(str(x) for x in (st, 4, i + 1, tag, 0, 0, 'totalLabel' if lb.startswith('Total') else 'terseLabel', lb, v)) for i, (st, tag, lb, v) in enumerate(lines)), calc='')
    rev = resolve.resolve(f)[0]['revenue']
    assert rev['status'] == 'component_sum' and rev['value'] == D(742435)
    # no noninterest total printed: the net line stays
    g = dict(f, lines='~'.join('|'.join(str(x) for x in (st, 4, i + 1, tag, 0, 0, 'terseLabel', lb, v)) for i, (st, tag, lb, v) in enumerate([lines[0], lines[1], lines[4]])))
    assert resolve.resolve(g)[0]['revenue']['value'] == D(690234)


# ---- X153 EPD FY2022 (0001061219-23-000006): 'Depreciation and accretion' beside 'Amortization of intangible assets' and 'Other amortization'
EPD_CF = '~'.join(['CF|6|4|DepreciationAndAccretion|0|0|label|Depreciation and accretion|1797',
                   'CF|6|5|AmortizationOfIntangibleAssets|0|0|label|Amortization of intangible assets|177',
                   'CF|6|6|epd_OtherAmortization|1|0|label|Other amortization|232',
                   'CF|6|7|AmortizationOfDebtIssuanceCosts|0|0|label|Amortization of debt issuance costs|9',
                   'CF|6|20|NetCashProvidedByUsedInOperatingActivities|0|0|totalLabel|Net cash flows provided by operating activities|5000'])


def _epd_row():
    return dict(accession='A1', data_point='depreciation_and_amortization', status='combined', value=None, column='own', tags='',
                nodes='DepreciationAndAccretion=1797.0000 [R6.htm:4] | why: face prints only the combined line', flags='roles;da_incl_accretion', why='x')


def test_x153_da_adds_the_printed_amortization_addbacks():
    r = RA.apply_combined_badged_lines([_epd_row()], [dict(a='A1', lines=EPD_CF, calc='')])[0]
    assert r['status'] == 'component_sum' and r['value'] == D(1797 + 177 + 232)   # debt-issuance amortization is not D&A
    assert any(x.startswith('combined:Depreciation and accretion plus') for x in r['flags'].split(';'))


def test_x153_a_line_that_names_amortization_takes_no_addbacks():
    cf = EPD_CF.replace('Depreciation and accretion', 'Depreciation, amortization and accretion')
    r = RA.apply_combined_badged_lines([_epd_row()], [dict(a='A1', lines=cf, calc='')])[0]
    assert r['value'] == D(1797) and r['status'] == 'mapped'


def test_x200_plain_label_combined_da_badge_names_accretion():
    # X200 (option c): a D&A line combined on evidence (accretion element, plain label) is served with a badge that names what it includes.
    # Mutation: without the X200 badge clause the badge is 'combined:Depreciation and amortization'
    cf = EPD_CF.replace('DepreciationAndAccretion|0|0|label|Depreciation and accretion', 'DepreciationAmortizationAndAccretionNet|0|0|label|Depreciation and amortization')
    row = dict(_epd_row(), nodes='DepreciationAmortizationAndAccretionNet=1797.0000 [R6.htm:4] | why: face prints only the combined line')
    r = RA.apply_combined_badged_lines([row], [dict(a='A1', lines=cf, calc='')])[0]
    assert r['status'] in ('mapped', 'component_sum') and any('includes accretion' in x for x in r['flags'].split(';')), r['flags']


# ---- fix 2026-12-25 (Dhairya population diff): TWLO FY2020 'Purchases of long-lived and intangible assets' (PP&E element) 59.1M stays capex
def test_x155_long_lived_and_intangible_label_stays_capex():
    f = cf_filing([OP, ('PaymentsToAcquirePropertyPlantAndEquipment', 25800, False, 'Purchases of long-lived and intangible assets'),
                   ('PaymentsToDevelopSoftware', 33328, False, 'Capitalized software development costs'), INV, FIN])
    assert resolve_cf.resolve_cf(f, {})['capex']['value'] == D(25800 + 33328)


# ---- ANF FY2020 (0001018840-21-000023): the same ShareBasedCompensation 18,682 repeats below the operating total (R7 line 47): one amount, not 37,364
def test_x156_repeated_sbc_fact_below_operating_total_is_not_summed():
    sb = ('ShareBasedCompensation', 18682, False, 'Share-based compensation')
    dup = ('ShareBasedCompensation', 18682, False, 'Share-based Payment Arrangement, Noncash Expense')
    r = resolve_cf.resolve_cf(cf_filing([sb, dup, OP, INV, FIN]), {})['sbc']   # identical tag+value dedupe
    assert r['value'] == D(18682) and r['status'] == 'mapped'
    cont = ('NetCashProvidedByUsedInOperatingActivitiesContinuingOperations', 100, False, 'Net cash from operations')
    other = ('ShareBasedCompensation', 777, False, 'Share-based Payment Arrangement, Noncash Expense')
    r = resolve_cf.resolve_cf(cf_filing([sb, cont, other, OP, INV, FIN]), {})['sbc']   # a line below the operating total is not in the add-back
    assert r['value'] == D(18682)


# ---- ESTC FY2022 (0001707753-22-000025): the face line 'Stock-based compensation expense, net of amounts capitalized' beats the note fact 2.5M
def test_x156_face_sbc_line_with_capitalized_label_beats_note_fact():
    f = cf_filing([('ShareBasedPaymentArrangementExpenseNetOfCashAcquisitionSBC', 140612, True, 'Stock-based compensation expense, net of amounts capitalized'), OP, INV, FIN])
    r = resolve_cf.resolve_cf(f, {('ShareBasedCompensation', 4): D(2500)})['sbc']
    assert r['value'] == D(140612) and '[NOTE]' not in r['nodes']
