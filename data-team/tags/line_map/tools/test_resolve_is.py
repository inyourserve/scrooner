"""Tests for resolve_is.py (run: python3 -m pytest data-team/tags/line_map/tools/test_resolve_is.py). Synthetic filings in the FSN
extract format: lines 'stmt|report|line|tag|custom|negating|prole|label|value' joined by '~'."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_is as R


def filing(lines, calc=''):
    return dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01',
                lines='~'.join('|'.join(str(x) for x in (st, 2, i + 1, tag, 0, int(tag == 'InterestExpense'), 'totalLabel' if lb.startswith('Total') else 'terseLabel', lb, v)) for i, (st, tag, lb, v) in enumerate(lines)), calc=calc)


IS_AMZN = [('IS', 'Revenues', 'Net sales', 100), ('IS', 'OperatingIncomeLoss', 'Operating income', 20),
           ('IS', 'InvestmentIncomeInterest', 'Interest income', 51), ('IS', 'InterestExpense', 'Interest expense', 83),
           ('IS', 'OtherNonoperatingIncomeExpense', 'Other income (expense), net', -37),
           ('IS', 'NonoperatingIncomeExpense', 'Total non-operating income (expense)', -69),
           ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', 14)]


def run(lines, notes=None):
    return R.resolve(filing(lines), notes or {})


def test_other_income_excludes_separately_printed_interest_and_the_subtotal():
    o = run(IS_AMZN)['other_income_expense_net']
    assert o['status'] == 'mapped' and o['value'] == D(-37) and o['tags'] == 'OtherNonoperatingIncomeExpense'
    assert run(IS_AMZN)['interest_expense']['value'] == D(83) and run(IS_AMZN)['interest_income']['value'] == D(51)


def test_single_nonoperating_total_with_interest_is_combined():
    lines = [IS_AMZN[0], IS_AMZN[1], ('IS', 'NonoperatingIncomeExpense', 'Other income (expense), net', 291), IS_AMZN[6]]
    o = run(lines)['other_income_expense_net']
    assert o['status'] == 'combined' and o['value'] is None


def test_interest_net_line_takes_the_gross_note_fact():
    lines = [IS_AMZN[0], IS_AMZN[1], ('IS', 'InterestIncomeExpenseNet', 'Interest expense, net', -4), IS_AMZN[6]]
    r = run(lines, {('InterestExpenseDebt', 4): D(9)})
    assert r['interest_expense']['status'] == 'mapped' and r['interest_expense']['value'] == D(9) and r['interest_expense']['r_page'] == 'NOTE'
    assert r['other_income_expense_net']['status'] == 'not_presented'
    assert run(lines)['interest_expense']['status'] == 'combined'


def test_comprehensive_income_including_nci_is_a_point_reason():
    ci = [('CI', 'ProfitLoss', 'Net income', 10), ('CI', 'NetIncomeLossAttributableToNoncontrollingInterest', 'NCI', 1),
          ('CI', 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest', 'Comprehensive income', 12)]
    c = run(ci)['comprehensive_income']
    assert c['status'] == 'combined' and c['flags'] == 'ci_incl_nci' and c['value'] is None
    p = run(ci + [('CI', 'ComprehensiveIncomeNetOfTax', 'Comprehensive income attributable to parent', 11)])['comprehensive_income']
    assert p['status'] == 'mapped' and p['value'] == D(11)


def test_da_with_accretion_is_combined_and_intangible_amortization_excludes_capitalized_software():
    cf = [('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAmortizationAndAccretionNet', 'Depreciation, amortization and accretion', 7),
          ('CF', 'AmortizationOfIntangibleAssets', 'Amortization of acquisition-related intangibles', 3),
          ('CF', 'CapitalizedComputerSoftwareAmortization1', 'Amortization of capitalized software', 2),
          ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash from operating activities', 22)]
    r = run(cf)
    assert r['depreciation_and_amortization']['status'] == 'combined'
    assert r['amortization_of_intangibles']['value'] == D(3) and r['amortization_of_intangibles']['tags'] == 'AmortizationOfIntangibleAssets'


AMD24 = [('CF', 'NetIncomeLoss', 'Net income', 1641), ('CF', 'OtherDepreciationAndAmortization', 'Depreciation and amortization', 671),
         ('CF', 'AdjustmentForAmortization', 'Amortization of operating lease right-of-use assets', 2393),
         ('CF', 'OperatingLeaseRightOfUseAssetAmortizationExpense', 'Amortization of operating lease right-of-use assets', 113),
         ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 3041),
         ('IS', 'AmortizationOfAcquisitionRelatedIntangibles_Opex', 'Amortization of acquisition-related intangibles', 1448)]


def test_generic_amortization_line_equal_to_the_rounded_note_fact_is_intangible_amortization():
    # AMD FY2024 (0000002488-25-000012): FSN gives line 5 the label of line 7; the tag and the note fact ($2.4 billion) decide
    r = run(AMD24, {('AmortizationOfIntangibleAssets', 4): D(2400)})
    a, d = r['amortization_of_intangibles'], r['depreciation_and_amortization']
    assert a['status'] == 'mapped' and a['value'] == D(2393) and a['tags'] == 'AdjustmentForAmortization'
    assert d['status'] == 'component_sum' and d['value'] == D(3064)
    # without the note fact the generic line proves nothing: D&A stays the face line, amortization is not the lease line
    r0 = run(AMD24)
    assert r0['depreciation_and_amortization']['value'] == D(671) and r0['amortization_of_intangibles']['value'] != D(2393)


def test_note_equality_respects_the_note_rounding():
    assert R.note_close(D(1780), D(1800)) and R.note_close(D(2393), D(2400))
    assert not R.note_close(D(1700), D(1800)) and not R.note_close(D(2399), D(2390)) and not R.note_close(D(5), D(100))


def test_accretion_tag_printed_as_plain_depreciation_and_amortization_is_the_da_line():
    # AAPL FY2014-17, JPM, WMT, RTX: the element is DepreciationAmortizationAndAccretionNet, the printed label names only D&A
    cf = [('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAmortizationAndAccretionNet', 'Depreciation and amortization', 7),
          ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash from operating activities', 22)]
    d = run(cf)['depreciation_and_amortization']
    assert d['status'] == 'mapped' and d['value'] == D(7)
    # SPGI FY2014: the same element printed 'Depreciation' beside an amortization line is depreciation, not the total
    sp = [cf[0], ('CF', 'DepreciationAmortizationAndAccretionNet', 'Depreciation', 86), ('CF', 'AmortizationOfIntangibleAssets', 'Amortization of intangibles', 98), cf[2]]
    d = run(sp)['depreciation_and_amortization']
    assert d['status'] == 'component_sum' and d['value'] == D(184)


def test_accretion_tag_is_combined_when_the_filing_reports_accretion():
    # ruling 2026-11-14 (DUK): label plus evidence; an ARO accretion fact of the same filing makes the line combined
    cf = [('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAmortizationAndAccretionNet', 'Depreciation and amortization', 7),
          ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash from operating activities', 22)]
    assert run(cf, {('AssetRetirementObligationAccretionExpense', 4): D(1)})['depreciation_and_amortization']['status'] == 'combined'
    assert run(cf)['depreciation_and_amortization']['status'] == 'mapped'
    # equity accretion (preferred, redeemable NCI) is not accretion inside D&A
    assert run(cf, {('PreferredStockAccretionOfRedemptionDiscount', 4): D(4)})['depreciation_and_amortization']['status'] == 'mapped'


def test_comprehensive_income_including_nci_is_the_parent_when_the_filing_has_no_nci():
    # ruling 2026-11-14: no NCI element (V, UNP, JNJ) -> the NCI-inclusive figure is the parent's (mapped); NCI present -> combined
    lines = [('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments', 'Income before taxes', 8),
             ('BS', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'Total equity', 30)]
    notes = {('ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest', 4): D(56)}
    c = run(lines, notes)['comprehensive_income']
    assert c['status'] == 'mapped' and c['value'] == D(56)
    c2 = run(lines + [('IS', 'NetIncomeLossAttributableToNoncontrollingInterest', 'NCI', 2)], notes)['comprehensive_income']
    assert c2['status'] == 'combined'


def test_affiliate_interest_beside_a_net_line_is_a_part_not_the_data_point():
    # CEG FY2022: 'Interest expense, net' (250) and 'Interest expense to affiliates' (1): the gross figure is the note fact, never the affiliate part
    lines = [('IS', 'Revenues', 'Total operating revenues', 900), ('IS', 'OperatingIncomeLoss', 'Operating income', 100),
             ('IS', 'InterestExpense', 'Interest expense, net', 250), ('IS', 'RelatedPartyTransactionInterestExpense', 'Interest expense to affiliates', 1),
             ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', -151)]
    r = run(lines, {('InterestExpense', 4): D(250)})['interest_expense']
    assert r['value'] == D(250) and r['r_page'] == 'NOTE'
    assert run(lines)['interest_expense']['status'] == 'combined'          # no gross fact: the net line is a point reason


def test_opex_is_not_presented_when_only_other_income_sits_between_gross_profit_and_oi():
    # LMT: Net sales - Cost of sales = Gross profit; 'Other income (expense), net' (+) -> Operating profit. No expense line: not presented, never -487
    import resolve as RS
    lines = [('IS', 'Revenues', 'Total net sales', 47248), ('IS', 'CostOfGoodsAndServicesSold', 'Total cost of sales', 42186),
             ('IS', 'GrossProfit', 'Gross profit', 5062), ('IS', 'OtherOperatingIncomeExpenseNet', 'Other income (expense), net', 487),
             ('IS', 'OperatingIncomeLoss', 'Operating profit', 5549)]
    calc = '~'.join(['1|GrossProfit|Revenues|1', '1|GrossProfit|CostOfGoodsAndServicesSold|-1', '2|OperatingIncomeLoss|GrossProfit|1', '2|OperatingIncomeLoss|OtherOperatingIncomeExpenseNet|1'])
    out, _ = RS.resolve(filing(lines, calc))
    assert out['operating_expenses']['status'] == 'not_presented' and 'no expense line' in out['operating_expenses']['path']


PT = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes'
def calc(*kids): return '~'.join(f'1|{PT}|{t}|{w}' for t, w in kids)


def test_band_line_takes_its_calc_weight_toward_pretax_not_the_fact_sign():
    # AVGO FY2018: 'Impairment on investment' 106 (weight -1) beside 'Other income, net' 144 -> 38, not 250
    lines = [('IS', 'Revenues', 'Net revenue', 1000), ('IS', 'OperatingIncomeLoss', 'Operating income', 500),
             ('IS', 'InterestExpense', 'Interest expense', 100), ('IS', 'CostmethodInvestmentsOtherThanTemporaryImpairment', 'Impairment on investment', 106),
             ('IS', 'OtherNonoperatingIncomeExpense', 'Other income, net', 144), ('IS', PT, 'Income before income taxes', 438)]
    f = filing(lines, calc(('OperatingIncomeLoss', 1), ('InterestExpense', -1), ('CostmethodInvestmentsOtherThanTemporaryImpairment', -1), ('OtherNonoperatingIncomeExpense', 1)))
    o = R.resolve(f, {})['other_income_expense_net']
    assert o['status'] == 'component_sum' and o['value'] == D(38) and 'identity_break' not in o['flags']
    # a pension expense element printed alone (PM): positive expense with weight -1 is other expense
    lines = [lines[0], lines[1], ('IS', 'NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent', 'Pension and other employee benefit costs', 41),
             ('IS', PT, 'Income before income taxes', 459)]
    f = filing(lines, calc(('OperatingIncomeLoss', 1), ('NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent', -1)))
    assert R.resolve(f, {})['other_income_expense_net']['value'] == D(-41)


def test_printed_total_with_a_plain_label_role_is_a_subtotal_of_the_band():
    # RTX 2020: 'Total non-operating expense, net' (terseLabel, no calc) beside its parts
    lines = [('IS', 'Revenues', 'Net sales', 1000), ('IS', 'OperatingIncomeLoss', 'Operating profit (loss)', -1889),
             ('IS', 'NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent', 'Non-service pension benefit', -902),
             ('IS', 'InterestExpense', 'Interest expense, net', 1366), ('IS', 'NonoperatingIncomeExpense', 'Total non-operating expense, net', 464),
             ('IS', PT, 'Income (loss) before income taxes', -2353)]
    f = filing(lines, calc(('OperatingIncomeLoss', 1), ('NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent', -1), ('InterestExpense', -1)))
    f['lines'] = f['lines'].replace('|totalLabel|Total non-operating', '|terseLabel|Total non-operating')
    o = R.resolve(f, {})['other_income_expense_net']
    assert o['status'] == 'mapped' and o['value'] == D(902) and 'identity_break' not in o['flags']


def test_capitalized_interest_is_neither_other_income_nor_gross_interest():
    # SCCO: 'Capitalized interest' (InterestCostsCapitalized) between OI and pretax
    lines = [('IS', 'Revenues', 'Net sales', 1000), ('IS', 'OperatingIncomeLoss', 'Operating income', 500),
             ('IS', 'InterestExpense', 'Interest expense', 300), ('IS', 'InterestCostsCapitalized', 'Capitalized interest', -127),
             ('IS', 'OtherNonoperatingIncomeExpense', 'Other income (expense)', -41), ('IS', PT, 'Income before income taxes', 286)]
    r = R.resolve(filing(lines), {})
    assert r['other_income_expense_net']['value'] == D(-41) and r['other_income_expense_net']['status'] == 'mapped'
    assert r['interest_expense']['value'] == D(300)
    # 'Interest expense, net of capitalized interest' stays interest expense (MCD, VLO)
    assert R.kind(dict(tag='InterestExpense', lb='Interest expense, net of capitalized interest of $5')) != 'IEcap'


def test_finance_lease_interest_is_gross_interest_and_operating_losses_is_not_operating_income():
    lines = [('IS', 'Revenues', 'Total revenues', 1000), ('IS', 'OperatingIncomeLoss', 'Operating income', 500),
             ('IS', 'InterestExpenseDebt', 'Debt', 200), ('IS', 'FinanceLeaseAndFinancingObligationInterestExpense', 'Finance lease and financing obligations', 30),
             ('IS', 'NonoperatingIncomeExpense', 'Other (gains) and losses', 21), ('IS', PT, 'Income before income taxes', 249)]
    r = R.resolve(filing(lines), {})
    assert r['interest_expense']['value'] == D(230) and r['other_income_expense_net']['value'] == D(21)
    assert not R.OI_LB.search('Operating losses') and R.OI_LB.search('Operating loss')


def test_identity_break_is_flagged_not_dropped():
    # T 2019: equity income tagged -6 where the printed total needs +6
    lines = [('IS', 'Revenues', 'Total operating revenues', 1000), ('IS', 'OperatingIncomeLoss', 'Operating income', 27955),
             ('IS', 'InterestExpense', 'Interest expense', 8422), ('IS', 'IncomeLossFromEquityMethodInvestments', 'Equity in net income (loss) of affiliates', -6),
             ('IS', 'OtherNonoperatingIncomeExpense', 'Other income (expense) - net', -1071), ('IS', PT, 'Income before income taxes', 18468)]
    f = filing(lines, calc(('OperatingIncomeLoss', 1), ('InterestExpense', -1), ('IncomeLossFromEquityMethodInvestments', 1), ('OtherNonoperatingIncomeExpense', 1)))
    o = R.resolve(f, {})['other_income_expense_net']
    assert o['value'] == D(-1077) and 'identity_break' in o['flags']


def test_labelled_other_income_line_beside_a_mixed_interest_line_is_the_data_point():
    # Ritwik draw 2026-11-16, MO FY2015: 'Interest and other debt expense, net' is mixed, 'Other income, net' 5 is printed beside it
    mo = [('IS', 'Revenues', 'Net revenues', 25434), ('IS', 'OperatingIncomeLoss', 'Operating income', 8361),
          ('IS', 'InterestIncomeExpenseNet', 'Interest and other debt expense, net', -817),
          ('IS', 'IncomeLossFromEquityMethodInvestments', 'Earnings from equity investment in SABMiller', 757),
          ('IS', 'OtherNonoperatingIncomeExpense', 'Other income, net', 5),
          ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Earnings before income taxes', 8306)]
    o = run(mo)['other_income_expense_net']
    assert o['status'] == 'mapped' and o['value'] == D(5) and o['tags'] == 'OtherNonoperatingIncomeExpense' and 'labelled_other_line' in o['flags']
    no_label = [l for l in mo if l[1] != 'OtherNonoperatingIncomeExpense']
    no_label[-1] = no_label[-1][:3] + (8301,)
    assert run(no_label)['other_income_expense_net']['status'] == 'combined'     # MO FY2016: no labelled line, still combined


def test_interest_income_combined_cites_the_income_line_not_the_expense_line():
    # AMGN FY2016: 'Interest expense, net' 1,260 and 'Interest and other income, net' 629: interest income sits in the income line
    amgn = [('IS', 'Revenues', 'Total revenues', 22991), ('IS', 'OperatingIncomeLoss', 'Operating income', 9794),
            ('IS', 'InterestExpenseDebt', 'Interest expense, net', 1260), ('IS', 'NonoperatingIncomeExpense', 'Interest and other income, net', 629),
            ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', 9163)]
    o = R.resolve(filing(amgn), {('InterestExpenseDebt', 4): D(1260)})
    assert o['interest_income']['status'] == 'combined' and o['interest_income']['tags'] == 'NonoperatingIncomeExpense'
    assert o['interest_expense']['status'] == 'mapped' and o['interest_expense']['value'] == D(1260)



def test_gross_profit_is_never_the_top_line():
    # FTNT FY2017 (Wave 2C, WRONG served value 1.11B): OI's one +1 child is GrossProfit (= product GP + services GP); revenue is 'Total revenue'
    import resolve
    is_ = [('SalesRevenueGoodsNet', 'Product', 577171), ('SalesRevenueServicesNet', 'Service', 917759), ('SalesRevenueNet', 'Total revenue', 1494930),
           ('CostOfGoodsSold', 'Product', 243824), ('CostOfServices', 'Service', 141460), ('CostOfGoodsAndServicesSold', 'Total cost of revenue', 385284),
           ('ProductGrossProfit', 'Product', 333347), ('ServicesGrossProfit', 'Service', 776299), ('GrossProfit', 'Total gross profit', 1109646),
           ('OperatingExpenses', 'Total operating expenses', 900000), ('OperatingIncomeLoss', 'Operating income', 209646)]
    calc = '~'.join(f'2|{p}|{c}|{w}' for p, c, w in [('SalesRevenueNet', 'SalesRevenueGoodsNet', 1), ('SalesRevenueNet', 'SalesRevenueServicesNet', 1),
            ('GrossProfit', 'ProductGrossProfit', 1), ('GrossProfit', 'ServicesGrossProfit', 1), ('OperatingIncomeLoss', 'GrossProfit', 1), ('OperatingIncomeLoss', 'OperatingExpenses', -1)])
    rev = resolve.resolve(filing([('IS', t, lb, v) for t, lb, v in is_], calc))[0]['revenue']
    assert D(rev['value']) == 1494930 and 'GrossProfit' not in rev['path']


def test_a_cost_line_inside_the_printed_total_is_not_added_twice():
    # LMT FY2021 (wave 3A, WRONG served 58,019M): calc GP = sales - 'Total cost of sales' - severance, but printed GP 9,061 = 67,044 - 57,983
    import resolve
    lines = [('IS', 'Revenues', 'Total net sales', 67044), ('IS', 'CostOfGoodsAndServicesSold', 'Total cost of sales', 57983),
             ('IS', 'SeveranceAndRestructuringCosts', 'Severance and restructuring charges', 36), ('IS', 'GrossProfit', 'Gross profit', 9061)]
    calc = '~'.join(f'2|GrossProfit|{c}|{w}' for c, w in [('Revenues', 1), ('CostOfGoodsAndServicesSold', -1), ('SeveranceAndRestructuringCosts', -1)])
    cor = resolve.resolve(filing(lines, calc))[0]['cost_of_revenue']
    assert D(cor['value']) == 57983 and cor['status'] == 'mapped'
    lines[3] = ('IS', 'GrossProfit', 'Gross profit', 9025)   # a calc that ties keeps both lines
    assert D(resolve.resolve(filing(lines, calc))[0]['cost_of_revenue']['value']) == 58019


def test_x147_net_interest_line_labelled_income_expense_is_never_gross_interest_income():
    """Approver FAIL ETS FY2025 (b742be713): 'Interest income (expense)' InterestIncomeExpenseNonoperatingNet 191,475 was served as
    interest_income as printed while interest_expense was combined in the same line. A net element whose label names income and
    expense serves both only as combined (or a gross note fact); a gross 'Interest income' line still maps."""
    lines = [IS_AMZN[0], IS_AMZN[1], ('IS', 'InterestIncomeExpenseNonoperatingNet', 'Interest income (expense)', 191475),
             ('IS', 'OtherNonoperatingIncomeExpense', 'Other income', 5), IS_AMZN[6]]
    r = run(lines)
    assert r['interest_income']['status'] == 'combined' and r['interest_income']['value'] is None
    assert r['interest_expense']['status'] == 'combined'
    assert run(lines, {('InvestmentIncomeInterest', 4): D(200000)})['interest_income']['r_page'] == 'NOTE'
    assert run(IS_AMZN)['interest_income']['status'] == 'mapped'


def test_band_sign_follows_pretax_when_no_calc_reaches_the_line_population_audit_2026_12_21():
    # SMR 2023: 'Change in fair value of warrant liabilities' filed -23,627 is a gain: -275,565 + 61,031 + 23,627 + 10,792 = -180,115
    smr = [('IS', 'OperatingIncomeLoss', 'Loss from operations', -275565),
           ('IS', 'DepartmentOfEnergyCostShare', 'Sponsored cost share', 61031),
           ('IS', 'FairValueAdjustmentOfWarrants', 'Change in fair value of warrant liabilities', -23627),
           ('IS', 'InterestIncomeExpenseNonoperatingNet', 'Investment income', 10792),
           ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Loss before income taxes', -180115)]
    o = run(smr)['other_income_expense_net']
    # ruling 2026-12-25: 'Investment income' (its label does not say interest) is inside the band: 61,031 + 23,627 + 10,792
    assert o['status'] == 'component_sum' and o['value'] == D(95450), o
    # a band that already foots keeps the filed signs
    smr[2] = smr[2][:3] + (23627,); smr[4] = smr[4][:3] + (-180115 - 0,)
    smr[4] = smr[4][:3] + (-275565 + 61031 + 23627 + 10792,)
    assert run(smr)['other_income_expense_net']['value'] == D(95450)


def test_operating_result_labelled_loss_from_continuing_operations_opens_the_band():
    # IONI 2015: '(Loss) from continuing operations' (IncomeLossFromContinuingOperations) is the operating line above the band
    ioni = [('IS', 'OperatingExpenses', 'Total Operating Expenses', 849827),
            ('IS', 'IncomeLossFromContinuingOperations', '(Loss) from continuing operations', -354138),
            ('IS', 'InterestExpense', 'Interest expense', -12197),
            ('IS', 'GainLossFromAdjustmentsToPriorPeriodExtraordinaryItems', 'Loss on prior year write-off', 3996),
            ('IS', 'OtherIncome', 'Other income', 22411),
            ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments', 'Net (loss) before income taxes', -339928)]
    o = run(ioni)['other_income_expense_net']
    assert o['value'] == D(26407), o


def test_interest_and_other_income_element_labelled_interest_income_is_not_mixed_population_audit_2026_12_21():
    # AZTA FY2019 (10-K 0001558370-21-016314 R4): 'Interest income' under InterestAndOtherIncome is plain interest income; the band
    # is 'Loss on extinguishment of debt' -14,339 + 'Other expenses, net' -1,386 = -15,725, not the labelled other line alone
    azta = [('IS', 'Revenues', 'Total revenue', 334179), ('IS', 'OperatingIncomeLoss', 'Operating loss', -47431),
            ('IS', 'InterestAndOtherIncome', 'Interest income', 1449), ('IS', 'InterestExpense', 'Interest expense', 22250),
            ('IS', 'GainsLossesOnExtinguishmentOfDebt', 'Loss on extinguishment of debt', -14339),
            ('IS', 'OtherNonoperatingIncomeExpense', 'Other expenses, net', -1386),
            ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Loss before income taxes', -83957)]
    o = run(azta)['other_income_expense_net']
    assert o['value'] == D(-15725), o
    assert R.kind(dict(tag='InterestAndOtherIncome', lb='Interest and other income')) == 'mixed'


def test_single_band_line_holding_interest_income_is_badged_combined_population_audit_2026_12_21():
    # WHR FY2021 R3: 'Interest and sundry (income) expense' is the only band line besides interest expense; SHAK FY2017 R4 'Other
    # income, net' 128,123 holds interest income 77 (InvestmentIncomeInterest, printed on no face line of its own)
    whr = [('IS', 'Revenues', 'Net sales', 21985), ('IS', 'OperatingIncomeLoss', 'Operating profit', 2348),
           ('IS', 'NonoperatingIncomeExpense', 'Interest and sundry (income) expense', 159), ('IS', 'InterestExpense', 'Interest expense', 175),
           ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Earnings before income taxes', 2332)]
    o = run(whr)['other_income_expense_net']
    assert o['value'] == D(159) and 'combined:includes interest income' in o['flags'].split(';'), o
    shak = [('IS', 'Revenues', 'TOTAL REVENUE', 358), ('IS', 'OperatingIncomeLoss', 'OPERATING INCOME', 33813),
            ('IS', 'NonoperatingIncomeExpense', 'Other income, net', 128123), ('IS', 'InterestExpense', 'Interest expense', 1643),
            ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'INCOME BEFORE INCOME TAXES', 160293)]
    o = run(shak, {('InvestmentIncomeInterest', 4): D(77)})['other_income_expense_net']
    assert o['value'] == D(128123) and 'combined:includes interest income' in o['flags'].split(';'), o
    # no interest anywhere: the line stays as printed
    o = run(shak)['other_income_expense_net']
    assert o['value'] == D(128123) and 'combined:includes interest income' not in o['flags'].split(';'), o


def test_investment_related_income_is_inside_the_other_income_band_ruling_2026_12_25():
    # AP FY2016 R4 (0001193125-17-085559): 'Investment-related income' 481 (InvestmentIncomeInterestAndDividend) is not interest
    # (its label does not say interest): band = 481 + 'Other - net' -1,074 = -593; interest income is not served from that line
    ap = [('IS', 'Revenues', 'Net sales', 332), ('IS', 'OperatingIncomeLoss', '(Loss) income from operations', -54530),
          ('IS', 'InvestmentIncomeInterestAndDividend', 'Investment-related income', 481), ('IS', 'InterestExpense', 'Interest expense', 2397),
          ('IS', 'OtherNonoperatingIncomeExpense', 'Other - net', -1074),
          ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', '(Loss) income before income taxes', -57520)]
    out = run(ap)
    assert out['other_income_expense_net']['value'] == D(-593), out['other_income_expense_net']
    assert out['interest_income']['status'] == 'combined', out['interest_income']
    # a line that says interest stays interest (AMZN shape)
    assert run(IS_AMZN)['interest_income']['value'] == D(51)


def test_new_band_cells_carry_derived_or_combined_badges_never_as_printed_ritwik_2026_12_24():
    # Ritwik condition on work/audit-other-income: MA FY2025 R3 band = 'Investment income' 325 + 'Gains (losses) on equity
    # investments, net' -88 + 'Other income (expense), net' 166 = 403, a sum of printed lines -> derived:sum(...) with its parts;
    # WHR's one line holding interest -> combined:interest income; a single plain other line stays as_printed
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.metrics import registry as reg

    def badge(o):
        return reg.badge_for('other_income_expense_net', 'general', dict(decision=o['status'], flags=o.get('flags') or '', nodes=o['nodes']))
    ma = [('IS', 'Revenues', 'Net revenue', 32791), ('IS', 'OperatingIncomeLoss', 'Operating income', 18897),
          ('IS', 'InvestmentIncomeNet', 'Investment income', 325),
          ('IS', 'EquitySecuritiesFVNIAndWithoutReadilyDeterminableFairValueGainLoss', 'Gains (losses) on equity investments, net', -88),
          ('IS', 'InterestExpenseNonoperating', 'Interest expense', 722),
          ('IS', 'OtherNonoperatingIncomeExpense', 'Other income (expense), net', 166),
          ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Income before income taxes', 18578)]
    o = run(ma)['other_income_expense_net']
    assert o['value'] == D(403) and len(o['nodes'].split('; ')) == 3, o
    assert badge(o) == 'derived:sum(printed nonoperating lines)', o
    whr = [('IS', 'Revenues', 'Net sales', 21985), ('IS', 'OperatingIncomeLoss', 'Operating profit', 2348),
           ('IS', 'NonoperatingIncomeExpense', 'Interest and sundry (income) expense', 159), ('IS', 'InterestExpense', 'Interest expense', 175),
           ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Earnings before income taxes', 2332)]
    assert badge(run(whr)['other_income_expense_net']) == 'combined:includes interest income'
    assert badge(run(IS_AMZN)['other_income_expense_net']) == 'as_printed'


def test_x172_da_total_element_labelled_with_accretion_is_the_combined_cf_line_not_the_is_line():
    # DUK FY2024: CF 'Depreciation, amortization and accretion (including amortization of nuclear fuel)' on DepreciationDepletionAndAmortization
    # (6,419) is a combined line (X172). X214 (Dhairya ruling 2026-12-25): it is never served as D&A; the pure IS 'Depreciation and
    # amortization' (5,793) is the value. Mutation: without X214 the cell is the combined CF line.
    ls = [('IS', 'Revenues', 'Operating revenues', 100), ('IS', 'CostDepreciationAmortizationAndDepletion', 'Depreciation and amortization', 58),
          ('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationDepletionAndAmortization', 'Depreciation, amortization and accretion (including amortization of nuclear fuel)', 64),
          ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 22)]
    d = run(ls)['depreciation_and_amortization']
    assert d['status'] == 'mapped' and D(d['value']) == D(58) and 'da_split_from_combined' in d['flags']


def test_x214_da_line_with_accretion_or_impairments_and_no_pure_line_stays_combined_with_the_reason():
    # PNC FY2024 'Depreciation, amortization and accretion'; BIIB FY2018 'Depreciation, amortization and impairments': no pure D&A line on the
    # IS face and no note fact, so the cell stays combined (served later with its badge, founder standard 2026-11-22)
    for lb, what in (('Depreciation, amortization and accretion', 'accretion'), ('Depreciation, amortization and impairments', 'impairments')):
        ls = [('IS', 'Revenues', 'Revenue', 100), ('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAndAmortization', lb, 64),
              ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 22)]
        d = run(ls)['depreciation_and_amortization']
        assert d['status'] == 'combined' and d['value'] is None and f'combined line: D&A includes {what}' in d['why'], (lb, d)


def test_x214_note_fact_replaces_only_a_line_whose_label_names_accretion():
    # PNC FY2023: CF 'Depreciation, amortization and accretion' 217 -> the D&A note fact 1,149. VLY FY2024: CF 'Depreciation and amortization'
    # 43,789 on an accretion element (evidence-based combined) keeps the precise CF value class; the rounded note 43,700 never replaces it.
    # Mutation: without the label condition VLY takes the note fact
    pnc = [('IS', 'Revenues', 'Revenue', 100), ('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAndAmortization', 'Depreciation, amortization and accretion', 217),
           ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 22)]
    d = run(pnc, {('DepreciationDepletionAndAmortization', 4): D(1149)})['depreciation_and_amortization']
    assert d['status'] == 'mapped' and D(d['value']) == D(1149) and 'da_split_from_combined' in d['flags']
    vly = [('IS', 'Revenues', 'Revenue', 100), ('CF', 'NetIncomeLoss', 'Net income', 10), ('CF', 'DepreciationAmortizationAndAccretionNet', 'Depreciation and amortization', 43789),
           ('CF', 'AccretionExpense', 'Accretion of asset retirement obligations', 5),
           ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 22)]
    d = run(vly, {('DepreciationDepletionAndAmortization', 4): D(43700)})['depreciation_and_amortization']
    assert not (d['status'] == 'mapped' and D(d['value']) == D(43700)), d
