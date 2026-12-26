"""Population audit 2026-12-21, cells still served wrong on 2026-12-25 under the current rules (X200 on). Each fixture is the
real filing's lines (FSN extract format 'stmt|report|line|tag|custom|negating|prole|label|value').
Run: python3 -m pytest data-team/tags/line_map/tools/test_audit_1225_served_wrong.py"""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_cf


def filing(st, rows, calc='', a='0000000001-25-000001', p='2025-12-31'):
    """rows: (line, tag, custom, negating, label, value); all on one report."""
    lines = '~'.join(f"{st}|7|{n}|{t}|{int(c)}|{int(neg)}||{lb}|{'' if v is None else v}" for n, t, c, neg, lb, v in sorted(rows))
    return dict(cik='1', a=a, p=p, fd='2026-02-01', lines=lines, calc=calc)


CF_TOTALS = [(27, 'NetCashProvidedByUsedInOperatingActivities', False, False, 'Net cash used in operating activities', -100),
             (40, 'NetCashProvidedByUsedInInvestingActivities', False, False, 'Net cash used in investing activities', -100),
             (50, 'NetCashProvidedByUsedInFinancingActivities', False, False, 'Net cash provided by financing activities', 100)]


# ---- X200 GTBP FY2022 10-K (0001493152-23-009812) R7 lines 4-6
def test_x200_sbc_lines_naming_recipients_are_summed():
    f = filing('CF', [(4, 'StockBasedCompensationConsultantsAndResearchAndDevelopment', True, False, 'Stock based compensation  consultants and research and development', 2522000),
                      (5, 'StockBasedCompensationOfficersEmployeesAndBoardOfDirectors', True, False, 'Stock based compensation - officers, employees and board of directors', 2092000),
                      (6, 'StockBasedCompensationVestedStockOptions', True, False, 'Stock based compensation - vested stock options', 3032000)] + CF_TOTALS)
    r = resolve_cf.resolve_cf(f, {})['sbc']
    assert r['status'] == 'component_sum' and r['value'] == D(7646000)


def test_x200_sbc_line_naming_another_item_is_not_summed():
    f = filing('CF', [(4, 'ShareBasedCompensation', False, False, 'Stock-based compensation', 10),
                      (5, 'x_SbcAndDepreciation', True, False, 'Stock based compensation and depreciation', 99)] + CF_TOTALS)
    r = resolve_cf.resolve_cf(f, {})['sbc']
    assert r['status'] == 'mapped' and r['value'] == D(10)


# ---- X201 HIW FY2025 10-K (0000921082-26-000005) R9 lines 32-35
def test_x201_capex_is_held_when_a_mixed_tenant_improvement_line_sits_beside_other_lines():
    f = filing('CF', [(32, 'PaymentsToAcquireRealEstate', False, False, 'Investments in acquired real estate and related intangible assets, net of cash acquired', 441522000),
                      (33, 'PaymentsToDevelopRealEstateAssets', False, False, 'Investments in development in-process', 3944000),
                      (34, 'PaymentsForLeasingCostsCommissionsAndTenantImprovements', False, False, 'Investments in tenant improvements and deferred leasing costs', 154960000),
                      (35, 'PaymentsForBuildingImprovements', True, False, 'Investments in building improvements', 45790000)] + CF_TOTALS)
    r = resolve_cf.resolve_cf(f, {})['capex']
    assert r['status'] == 'combined' and r['value'] is None and 'combined_leasing_costs' in r['flags']


# ---- X202 PFLT: the FY2023 10-K (0000950170-23-068908) R2 lines 16-18 filled FY2022 accounts receivable with its distribution line
def test_x202_distribution_receivable_is_never_accounts_receivable():
    import resolve_bs
    f = filing('BS', [(16, 'InterestReceivable', False, False, 'Interest receivable', 10423000),
                      (17, 'ReceivableInvestmentSale', False, False, 'Receivable for investments sold', 0),
                      (18, 'DistributionsReceivable', True, False, 'Distribution receivable', 565000),
                      (30, 'Assets', False, False, 'Total assets', 1000000000)])
    assert resolve_bs.resolve_family(f, {})['accounts_receivable']['status'] == 'not_presented'
    from scrooner_pipeline.mapper.cell_rules import non_trade_receivable
    assert not non_trade_receivable('Accounts, notes and dividends receivable, net')


# ---- X203 SSRM FY2020 10-K (0001193125-21-099112) R3 lines 11-17
def test_x203_every_non_interest_line_beside_the_labelled_other_line_counts():
    import resolve_is
    rows = [(11, 'ProfitLossFromOperatingActivities', False, False, 'Operating income (loss)', 202713000),
            (12, 'FinanceIncome', False, False, 'Interest and other finance income', 6545000),
            (13, 'FinanceCosts', False, True, 'Interest expense and other finance costs', 26787000),
            (14, 'LossOnRedemptionOfConvertibleDebt', True, True, 'Loss on redemption of convertible debt', 0),
            (15, 'NonoperatingIncomeExpenses', True, False, 'Other income (expense)', 2605000),
            (16, 'GainsLossesOnExchangeDifferencesOnTranslationRecognisedInProfitOrLoss', False, False, 'Foreign exchange loss', -3755000),
            (17, 'ProfitLossBeforeTax', False, False, 'Income before income taxes', 181321000)]
    calc = '~'.join(f"1|ProfitLossBeforeTax|{t}|{w}" for t, w in (('ProfitLossFromOperatingActivities', 1), ('FinanceIncome', 1), ('FinanceCosts', -1),
                    ('NonoperatingIncomeExpenses', 1), ('GainsLossesOnExchangeDifferencesOnTranslationRecognisedInProfitOrLoss', 1)))
    r = resolve_is.resolve(filing('IS', rows, calc), {})['other_income_expense_net']
    assert r['status'] == 'component_sum' and r['value'] == D(-1150000), r


# ---- X204 EQH FY2018 10-K (0001333986-19-000010) R4 lines 11-22 (prints FY2016 Other income 402,000 the same way)
def _eqh(total_label):
    rows = [(10, 'InvestmentManagementAndServiceFees', True, False, 'Investment management and service fees', 4268000000),
            (11, 'OtherIncome', False, False, 'Other income', 516000000),
            (12, 'Revenues', False, False, total_label, 4784000000),
            (18, 'InterestExpense', False, False, 'Interest expense', 231000000),
            (21, 'BenefitsLossesAndExpenses', False, False, 'Total benefits and other deductions', 2323000000),
            (22, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments', False, False,
             'Income (loss) from continuing operations, before income taxes', 2461000000)]
    pt = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments'
    calc = '~'.join(['29|Revenues|OtherIncome|1', '29|Revenues|InvestmentManagementAndServiceFees|1', f'29|{pt}|Revenues|1', f'29|{pt}|BenefitsLossesAndExpenses|-1'])
    import resolve_is
    return resolve_is.resolve(filing('IS', rows, calc), {})['other_income_expense_net']


def test_x204_other_income_inside_total_revenues_is_revenue():
    r = _eqh('Total revenues')
    assert r['status'] == 'not_presented' and 'inside_total_revenues' in r['flags'], r


def test_x204_a_total_that_names_other_income_keeps_the_line():
    r = _eqh('Total revenues and other income')
    assert r['status'] == 'mapped' and r['value'] == D(516000000), r


# ---- X205 SITE FY2019 10-K (0001650729-20-000004) R4 lines 6-8
def test_x205_a_combined_expense_line_is_served_negative(monkeypatch):
    import resolve_all
    a = '0001650729-20-000004'
    f = filing('IS', [(6, 'OperatingIncomeLoss', False, False, 'Operating income', 124900000),
                      (7, 'InterestExpense', False, True, 'Interest and other non-operating expenses', 33400000),
                      (8, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', False, False, 'Income before taxes', 91500000)], a=a)
    row = dict(accession=a, column='own', data_point='other_income_expense_net', status='combined', value='', flags='only_combined',
               nodes='InterestExpense=33400000 [R7.htm:7]', why="'Interest and other non-operating expenses' holds interest")
    monkeypatch.setattr(resolve_all, '_combined_line_label', lambda r: 'Interest and other non-operating expenses')
    r = resolve_all.apply_combined_band_and_dividends([row], [f])[0]
    assert r['status'] == 'mapped' and r['value'] == D(-33400000) and r['nodes'].startswith('-InterestExpense=33400000'), r


# ---- X206 MAN FY2023 as re-presented by the FY2025 10-K (0001193125-26-064113): expense line, weight -1, negative interest expense
def test_x206_split_of_an_expense_line_takes_its_pretax_weight_and_interest_magnitude():
    import resolve_all
    a = '0001193125-26-064113'
    pt = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest'
    calc = '~'.join([f'10|{pt}|OperatingIncomeLoss|1', f'10|{pt}|InterestAndOtherNonOperatingExpenses|-1',
                     '11|InterestAndOtherNonOperatingExpenses|InterestExpense|1', '11|InterestAndOtherNonOperatingExpenses|InterestIncome|-1'])
    f = filing('IS', [(7, 'OperatingIncomeLoss', False, False, 'Operating profit', 255800000),
                      (8, 'InterestAndOtherNonOperatingExpenses', True, False, 'Interest and other expenses, net', 49900000),
                      (9, pt, False, False, 'Earnings before income taxes', 205900000)], calc=calc, a=a)
    row = dict(accession=a, column='own', data_point='other_income_expense_net', status='combined', value='', flags='',
               nodes='InterestAndOtherNonOperatingExpenses=49900000 [R2.htm:8]', why='', cik='1', period_end='2023-12-31', ticker='MAN')
    notes = {a: 'InterestExpense|4|-79700000~InterestIncome|4|34200000'}
    r = resolve_all.apply_other_income_split([row], [f], notes)[0]
    assert r['value'] == D(-4400000), r
    parts = sum((D(-1) if n.startswith('-') else D(1)) * D(n.split('=')[1].split()[0]) for n in r['nodes'].split('; '))
    assert parts == D(-4400000)


# ---- X207 HOS FY2025 10-K (0000866829-26-000008) R7 lines 4-5, DepreciationDepletionAndAmortization 187,382
def _hos(total):
    import resolve_is
    f = filing('CF', [(4, 'DepreciationAndAmortizationExcludingAmortizationOfDeferredRecertificationAndDryDockCosts', True, False,
                       'Depreciation and amortization, excluding amortization of deferred certification and dry dock costs', 134538000),
                      (5, 'AmortizationOfDeferredRecertificationAndDryDockCosts', True, False, 'Amortization of deferred certification and dry dock costs', 52844000)] + CF_TOTALS)
    return resolve_is.resolve(f, {('DepreciationDepletionAndAmortization', 4): D(total)} if total else {})['depreciation_and_amortization']


def test_x207_excluded_amortization_is_added_when_the_total_fact_proves_it():
    r = _hos(187382000)
    assert r['status'] == 'component_sum' and r['value'] == D(187382000), r


def test_x207_nothing_is_added_without_the_total_fact():
    assert _hos(None)['value'] == D(134538000)


# ---- X208 SUPN FY2016 10-K (0001047469-17-001684) R2: convertible notes beside a royalty-sale liability
def test_x208_debt_beside_a_royalty_sale_liability_includes_it():   # ruled debt 2026-12-26 (was held)
    import total_debt
    f = filing('BS', [(1, 'Assets', False, False, 'Total assets', 309568000),
                      (21, 'NonRecourseDebtSaleOfFutureRoyaltiesCurrent', True, False, 'Non-recourse liability related to sale of future royalties, current portion', 3101000),
                      (25, 'ConvertibleLongTermNotesPayable', False, False, 'Convertible notes, net', 4165000),
                      (26, 'NonRecourseDebtSaleOfFutureRoyaltiesNoncurrent', True, False, 'Non-recourse liability related to sale of future royalties, long term', 27289000),
                      (36, 'LiabilitiesAndStockholdersEquity', False, False, 'Total liabilities and stockholders equity', 309568000)], p='2016-12-31')
    f['notes'] = ''   # extracted: no royalty member facts (a royalty column without the notes extract is held)
    own = next(r for r in total_debt.run([f], [], {}) if r['column'] == 'own')
    assert own['status'] == 'component_sum' and D(own['value']) == D(3101000 + 4165000 + 27289000), own
    assert own['flags'].startswith('perimeter:includes Non-recourse liability related to sale of future royalties'), own


# ---- X209 CIM FY2017 10-K (0001628280-18-001906) R4 lines 2-4
def test_x209_net_interest_income_of_a_non_bank_is_not_served_as_revenue():
    import resolve
    f = filing('IS', [(2, 'InvestmentIncomeInterest', False, False, 'Interest income', 1138758000),
                      (3, 'InterestExpense', False, False, 'Interest expense', 532748000),
                      (4, 'InterestIncomeExpenseNet', False, False, 'Net interest income', 606010000),
                      (24, 'LaborAndRelatedExpense', False, False, 'Compensation and benefits', 30212000),
                      (29, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', False, False, 'Income (loss) before income taxes', 524776000),
                      (31, 'NetIncomeLoss', False, False, 'Net income (loss)', 524668000)],
               calc='~'.join(f"9|IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest|{t}|{w}" for t, w in (('InterestIncomeExpenseNet', 1), ('LaborAndRelatedExpense', -1))))
    out, _ = resolve.resolve(f)
    assert out['revenue']['status'] == 'combined' and out['revenue']['value'] is None, out['revenue']


# ---- X211 MAN: the FY2025 10-K (0001193125-26-064113) tags InterestExpense for FY2023 negative, the FY2023 10-K positive
def test_x211_latest_print_keeps_an_interest_part_a_magnitude_when_the_later_filing_flips_its_tag_sign():
    import resolve_all
    a, b = '0000871763-24-000001', '0001193125-26-064113'
    def row(acc, pe, val, nodes):
        return dict(cik='1', ticker='MAN', data_point='other_income_expense_net', period_end=pe, grain='FY', status='component_sum',
                    value=D(val), nodes=nodes, accession=acc, column='own', flags='interest_split', tags='', why='', calc_check='')
    rows = [row(a, '2023-12-31', -4400000, '-InterestAndOtherNonOperatingExpenses=49900000 [R2.htm:8]; InterestExpense=79700000 [NOTE]; -InterestIncome=34200000 [NOTE]'),
            row(b, '2025-12-31', 10900000, '-InterestAndOtherNonOperatingExpenses=56700000 [R2.htm:8]; -InterestExpense=-95400000 [NOTE]; -InterestIncome=27800000 [NOTE]')]
    comp = {b: '~'.join(f'{t}|4|{v}|2023-12-31' for t, v in (('InterestAndOtherNonOperatingExpenses', 49900000), ('InterestExpense', -79700000), ('InterestIncome', 34200000)))}
    face = [dict(cik='1', a=x, lines='IS|2|8|InterestAndOtherNonOperatingExpenses|0|1||Interest and other expenses, net|1') for x in (a, b)]
    r = resolve_all.apply_latest_print(rows, comp, face)[0]
    assert D(r['value']) == D(-4400000), r


# ---- X212 SUPN: the FY2016 10-K restates 2015-12-31 with the royalty-sale liability the FY2015 10-K did not print
def test_x212_own_year_is_held_when_the_next_10k_restates_it_with_a_royalty_sale_liability():
    import total_debt
    def row(column, period, filing_period, status, value, parts):
        return dict(cik='1', accession='a' + filing_period, filing_period=filing_period, column=column, period_end=period, status=status,
                    tags='ConvertibleLongTermNotesPayable', parts=parts, r_pages='R2', value=value, flags='', fl_loc='')
    rows = [row('own', '2015-12-31', '2015-12-31', 'mapped', '7189000', 'p'),
            row('comparative', '2015-12-31', '2016-12-31', 'component_sum', '37613000', total_debt.SALE_WHY),
            row('own', '2014-12-31', '2014-12-31', 'mapped', '26947000', 'p')]
    out = total_debt.hold_later_royalty_years(rows)
    assert out[0]['status'] == 'combined' and out[0]['value'] == '' and out[2]['value'] == '26947000'
