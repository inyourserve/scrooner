"""X180-X184, X195-X197 (resolver, population audit 2026-12-25): eight wrong served values, fixed by the filing's structure.
Fixtures are the printed face lines of the filings (values as filed). Mutation check: with each rule disabled its test fails."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as RA
import resolve_bs
import resolve_is

CR = resolve_is._cr()


def _line(ln, tag, lb, v='', st='IS', neg=0, rep=4): return f'{st}|{rep}|{ln}|{tag}|0|{neg}|label|{lb}|{v}'


def _f(lines, a='A1'): return dict(a=a, lines='~'.join(lines), calc='')


def _row(dp, status, value, nodes, flags='core', accession='A1', **kw):
    return dict(cik='1', accession=accession, column='own', period_end=kw.get('period_end', '2016-12-31'), data_point=dp, status=status,
                value=None if value is None else D(value), nodes=nodes, flags=flags, why='w', tags='')


# X180 MCK 2026-03-31 (0000927653-26-000069 R5): 943M redeemable NCI printed between liabilities and the deficit
MCK = [('LiabilitiesCurrent', 'Total current liabilities', D(67017)), ('LongTermDebtAndCapitalLeaseObligations', 'Long-term debt', D(5259)),
       ('DeferredIncomeTaxLiabilitiesNet', 'Long-term deferred tax liabilities', D(1330)), ('OperatingLeaseLiabilityNoncurrent', 'Long-term operating lease liabilities', D(1801)),
       ('LitigationReserveNoncurrent', 'Long-term litigation liabilities', D(5091)), ('OtherLiabilitiesNoncurrent', 'Other non-current liabilities', D(2659)),
       ('CommitmentsAndContingencies', 'Commitments and contingent liabilities (Note 17)', None),
       ('RedeemableNoncontrollingInterestEquityCommonCarryingAmount', 'Redeemable noncontrolling interests', D(943)),
       ('StockholdersEquityAbstract', 'McKesson Corporation stockholders deficit', None),
       ('StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'Total deficit', D(-1777)),
       ('LiabilitiesAndStockholdersEquity', 'Total liabilities, redeemable noncontrolling interests, and deficit', D(82323))]


def test_x180_every_line_between_liabilities_and_equity_is_temporary_equity():
    band = CR.mezzanine_band(MCK)
    assert band == [('RedeemableNoncontrollingInterestEquityCommonCarryingAmount', D(943))]
    assert D(82323) - D(-1777) - sum(v for _, v in band) == D(83157)


def test_x180_a_caption_inside_the_liabilities_gives_no_band():
    lines = [('CommitmentsAndContingencies', 'Commitments', None), ('DeferredRevenueNoncurrent', 'Deferred revenue', D(10)),
             ('StockholdersEquityAbstract', 'Stockholders equity', None)]
    assert CR.mezzanine_band(lines) is None


def test_x180_the_derivation_subtracts_the_face_band():
    from scrooner_pipeline.mapper import derived_cells as dc
    pid, acc = 1, 'A1'
    by = {(d, pid): {'_accession': acc, 'value': D(v)} for d, v in (('total_assets', 82323), ('stockholders_equity', -1777))}
    ops = {(t, pid): {acc: D(v)} for t, v in (('Assets', 82323), ('LiabilitiesAndStockholdersEquity', 82323),
                                              ('StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', -1777))}
    value, note = dc._total_liabilities(pid, by, ops, lambda *_: True, {acc: [(t, v) for t, _, v in MCK[7:8]]})
    assert value == D(83157) and 'RedeemableNoncontrollingInterestEquityCommonCarryingAmount' in note


def test_x180_share_count_lines_after_the_commitments_caption_are_not_amounts():   # AMGN shape
    lines = [('CommitmentsAndContingencies', 'Commitments', None), ('CommonStockSharesAuthorized', 'Common stock, shares authorized', D(2750000000)),
             ('CommonStocksIncludingAdditionalPaidInCapital', 'Common stock and APIC', D(31802)), ('LiabilitiesAndStockholdersEquity', 'Total', D(62948))]
    assert CR.mezzanine_band(lines) == []


# X181 OPEN FY2021 (0001801169-24-000016 R5)
def test_x181_two_signs_follow_the_printed_identity():
    lines = [CR.BandLine(t, k, D(v), None) for t, k, v in (('FairValueAdjustmentOfWarrants', 'other', -12), ('GainsLossesOnExtinguishmentOfDebt', 'other', 0),
                                                          ('InterestExpense', 'IE', 143), ('OtherNonoperatingIncomeExpense', 'other', 38))]
    status, value, used, note = CR.other_income_band(D(-568), D(-661), lines, D('0.5'))
    assert value == D(50) and status == 'component_sum' and 'FairValueAdjustmentOfWarrants' in note


def test_x181_two_solutions_change_nothing():
    lines = [CR.BandLine(t, 'other', D(5), None) for t in ('A', 'B', 'C')]
    assert CR.band_signs(D(0), D(-5), lines, D('0.5')) == ([D(1), D(1), D(1)], '')


# X182 DQWS FY2021 (0001493152-22-008249 R4)
DQWS = [_line(3, 'GrossProfit', 'GROSS PROFIT', 499124), _line(4, 'OtherNonoperatingIncome', 'OTHER INCOME', 8390),
        _line(5, 'SellingGeneralAndAdministrativeExpense', 'SELLING, GENERAL AND ADMINISTRATIVE EXPENSES', 308686),
        _line(6, 'OperatingIncomeLoss', 'OPERATING EXPENSES', -1464)]


def test_x182_an_expense_line_tagged_operating_income_holds_both_cells():
    rows = [_row('operating_income', 'mapped', -1464, 'OperatingIncomeLoss=-1464 [R4.htm:6]'),
            _row('operating_expenses', 'component_sum', 500588, 'GrossProfit=499124 [R4.htm:3]; -OperatingIncomeLoss=-1464 [R4.htm:6]')]
    out = RA.apply_mistagged_operating_line(rows, [_f(DQWS)])
    assert [(r['status'], r['value']) for r in out] == [('no_role', None)] * 2
    assert all('face_identity_hold' in r['flags'] and 'names expenses' in r['why'] for r in out)


def test_x182_a_mislabelled_true_operating_result_is_served():   # MOH FY2021 R3
    lines = [_line(8, 'Revenues', 'Total revenue', 27771), _line(16, 'CostsAndExpenses', 'Total operating expenses', 26751),
             _line(17, 'OperatingIncomeLoss', 'Total operating expenses', 1020)]
    rows = [_row('operating_income', 'mapped', 1020, 'OperatingIncomeLoss=1020 [R3.htm:17]')]
    assert RA.apply_mistagged_operating_line(rows, [_f(lines)])[0]['value'] == D(1020)


def test_x182_an_operating_income_label_is_untouched():
    for lb in ('LOSS FROM OPERATIONS', 'Operating (expense) income', 'Operating profit after costs'):
        assert not CR.expense_labelled(lb)


# X183 RPRX 2022-12-31 (0001802768-23-000007 R4)
def _cpv(*xs): return '~'.join(f'4|{i}|CommonStockSharesOutstanding|shares|ClassOfStock={m};|{v}' for i, (m, v) in enumerate(xs, 1))


def test_x183_a_nominal_redeemable_class_is_left_out_and_class_b_stays():
    f = dict(cik='0001802768', cpv=_cpv(('CommonClassA', 443166000), ('CommonClassB', 164058000), ('ClassRRedeemableStock', 50000)))
    r = resolve_bs.shares(f, {}, {})
    assert r['value'] == D(607224000) and 'ClassRRedeemableStock' not in r['nodes']


def test_x183_a_redeemable_common_class_stays():
    assert resolve_bs.nominal_classes({'ClassOfStock=CommonClassASubjectToRedemption': D(100), 'ClassOfStock=CommonClassB': D(10 ** 7)}) == set()


# X184 NUVR FY2019 (0001513162-21-000039 R2, FY2019 column)
NUVR = [_line(21, 'OperatingIncomeLoss', 'OPERATING INCOME', 1000000), _line(23, 'InterestDuringConstruction', 'Interest During Construction', 173591),
        _line(24, 'OtherDividendIncome', 'CoBank Patronage Dividends', 403786), _line(25, 'InvestmentIncomeInterestAndDividend', 'Interest/Dividend Income', 174396),
        _line(26, 'InterestExpense', 'Interest Expense', 2000000, neg=1), _line(27, 'GainLossOnInvestments', 'Gain (Loss) on Investments', -104044),
        _line(28, 'OtherInvestmentIncome', 'Other Investment Income', 322750),
        _line(30, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'INCOME BEFORE INCOME TAXES', -29521)]


def test_x184_interest_during_construction_is_an_interest_line():
    L, arcs = resolve_is.parse(_f(NUVR))
    out = resolve_is.resolve_band(L, arcs, {})
    assert out['other_income_expense_net']['value'] == D(622492)


def test_x184_afudc_debt_is_interest_and_equity_is_not():
    k = lambda lb: resolve_is.kind(dict(tag='Custom', lb=lb))
    assert k('Allowance for borrowed funds used during construction') == 'IEcap' and k('AFUDC - debt') == 'IEcap'
    assert k('Allowance for equity funds used during construction') == 'other'
    assert k('Interest expense, net of capitalized interest') != 'IEcap'


# X195 ARLP FY2016 (0001558370-19-000892 R4)
ARLP = [_line(9, 'Revenues', 'Revenues', 1931453), _line(10, 'OperatingCostsAndExpensesAbstract', 'EXPENSES:'),
        _line(11, 'CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization', 'Operating expenses (excluding depreciation, depletion and amortization)', 1122678),
        _line(12, 'CostOfGoodsAndServicesSold', 'Transportation expenses'), _line(13, 'OutsideCoalPurchases', 'Outside coal purchases', 1514),
        _line(14, 'GeneralAndAdministrativeExpense', 'General and administrative', 72000)]


def test_x195_cost_of_revenue_takes_the_whole_band_including_member_only_lines():
    rows = [_row('cost_of_revenue', 'mapped', 1122678, 'CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization=1122678 [R4.htm:11]')]
    mf = {'A1': 'CostOfGoodsAndServicesSold|4|30111|ProductOrService=ShippingAndHandling;'}
    r = RA.apply_cor_band(rows, [_f(ARLP)], mf)[0]
    assert r['value'] == D(1154303) and D(1931453) - r['value'] == D(777150)
    assert 'CostOfGoodsAndServicesSold[ProductOrService=ShippingAndHandling]=30111 [R4.htm:12]' in r['nodes']
    assert 'GeneralAndAdministrative' not in r['nodes']


def test_x195_a_printed_gross_profit_is_left_to_x162():
    rows = [_row('cost_of_revenue', 'mapped', 1122678, 'CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization=1122678 [R4.htm:11]')]
    lines = ARLP + [_line(15, 'GrossProfit', 'Gross profit', 5)]
    assert RA.apply_cor_band(rows, [_f(lines)], {})[0]['value'] == D(1122678)


def _cor(lines, anchor_ln, tag, value, calc=''):
    rows = [_row('cost_of_revenue', 'mapped', value, f'{tag}={value} [R4.htm:{anchor_ln}]')]
    return RA.apply_cor_band(rows, [dict(_f(lines), calc=calc)], {})[0]


# X195 verifier FAIL 2026-12-25: HON FY2015 (0000930413-16-005457 R2) and CLH FY2017 (0000822818-18-000006 R4) print the total
HON = [_line(3, 'SalesRevenueNet', 'Net Sales', 38581), _line(4, 'CostsAndExpensesAbstract', 'Costs, expenses and other'),
       _line(5, 'CostOfGoodsSold', 'Cost of products sold', 21775), _line(6, 'CostOfServices', 'Cost of services sold', 4972),
       _line(7, 'CostOfGoodsAndServicesSold', 'Cost of products and services sold', 26747),
       _line(8, 'SellingGeneralAndAdministrativeExpense', 'Selling, general and administrative expenses', 5006)]
CLH = [_line(4, 'Revenues', 'Total revenues', 2944978), _line(5, 'CostOfRevenueAbstract', 'Cost of revenues: (exclusive of items shown separately below)'),
       _line(6, 'CostOfServices', 'Service revenues', 1641798), _line(7, 'CostOfGoodsSold', 'Product revenues', 420875),
       _line(8, 'CostOfRevenue', 'Total cost of revenues', 2062673),
       _line(9, 'SellingGeneralAndAdministrativeExpense', 'Selling, general and administrative expenses', 456648)]


def test_x195_a_printed_total_of_the_band_is_not_added_to_its_lines():
    for tag, value in (('CostOfGoodsAndServicesSold', 26747), ('CostOfGoodsSold', 21775)):
        r = _cor(HON, 7 if value == 26747 else 5, tag, value)
        assert r['value'] == D(26747) and r['tags'] in ('', 'CostOfGoodsAndServicesSold') and r['status'] == 'mapped'
    calc = '1|CostOfRevenue|CostOfServices|1~1|CostOfRevenue|CostOfGoodsSold|1'
    r = _cor(CLH, 8, 'CostOfRevenue', 2062673, calc)
    assert r['value'] == D(2062673) and r['status'] == 'mapped' and 'cor_band' not in r['flags']


def test_x195_a_total_of_only_some_band_lines_is_left_out_of_the_sum():
    lines = HON[:5] + [_line(8, 'FreightCosts', 'Freight', 100)]
    r = _cor(lines, 7, 'CostOfGoodsAndServicesSold', 26747)
    assert r['value'] == D(26847) and 'CostOfGoodsAndServicesSold=' not in r['nodes']


# OXY FY2019 (0000797468-20-000004 R4) and CHRD FY2025 (0001486159-26-000005 R5): no 'cost of' section, no gross profit
OXY = [_line(2, 'Revenues', 'Net sales', 20393), _line(6, 'CostsAndOtherDeductionsAbstract', 'COSTS AND OTHER DEDUCTIONS'),
       _line(7, 'ResultsOfOperationsExpenseFromOilAndGasProducingActivities', 'Oil and gas operating expense', 3246),
       _line(8, 'ResultsOfOperationsTransportationCosts', 'Transportation expense', 621),
       _line(9, 'CostOfGoodsAndServicesSold', 'Chemical and midstream cost of sales', 2791),
       _line(10, 'PurchasedCommodities', 'Purchased commodities', 1679),
       _line(11, 'ResultsOfOperationsGeneralAndAdministrativeRelatedToOilAndGasProducingActivities', 'Selling, general and administrative', 882)]
CHRD = [_line(8, 'RevenueFromContractWithCustomerExcludingAssessedTax', 'Total revenues', 4877126), _line(9, 'CostsAndExpensesAbstract', 'Operating expenses'),
        _line(10, 'OperatingLeaseExpense', 'Lease operating expenses', 982610),
        _line(11, 'ResultsOfOperationsTransportationCosts', 'Gathering, processing and transportation expenses', 290917),
        _line(12, 'CostOfGoodsAndServicesSold', 'Purchased oil and gas expenses', 975128), _line(13, 'ProductionTaxExpense', 'Production taxes', 291880)]


def test_x195_a_partial_band_is_held_not_summed():
    for lines, ln, v in ((OXY, 9, 2791), (CHRD, 12, 975128)):
        r = _cor(lines, ln, 'CostOfGoodsAndServicesSold', v)
        assert r['status'] == 'no_role' and r['value'] is None and RA.COR_PARTIAL in r['flags']


def test_x195_lines_excluding_da_are_flagged():
    rows = [_row('cost_of_revenue', 'mapped', 5340, 'CostOfGoodsSold=5340 [R4.htm:9]')]
    dis = [_line(7, 'Revenues', 'Total revenues', 55632), _line(8, 'CostOfServices', 'Cost of services (exclusive of depreciation and amortization)', 24653),
           _line(9, 'CostOfGoodsSold', 'Cost of products (exclusive of depreciation and amortization)', 5340)]
    r = RA.apply_cor_band(rows, [_f(dis)], {})[0]
    assert r['value'] == D(29993) and RA.COR_EXCL_DA in r['flags']


# X197 CIEN 10-Q Q1 and Q2 FY2024 (0000936395-24-000008 and -000025 R6 lines 4 and 6, year to date)
def _cien(dep, amort):
    return [_line(2, 'NetIncomeLoss', 'Net income', 49547000, st='CF', rep=6),
            _line(4, 'Depreciation', 'Depreciation of equipment, building, furniture and fixtures, and amortization of leasehold improvements', dep, st='CF', rep=6),
            _line(6, 'AmortizationOfIntangibleAssetsExcludingAmortizationIncludedInPropertyPlantAndEquipment', 'Amortization of intangible assets', amort, st='CF', rep=6),
            _line(20, 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 266076000, st='CF', rep=6)]


def test_x197_leasehold_depreciation_is_summed_with_intangible_amortization():
    ytd = [resolve_is.resolve_da(resolve_is.parse(_f(_cien(*v)))[0], {})['value'] for v in ((22808000, 10016000), (46016000, 20726000))]
    assert ytd == [D(32824000), D(66742000)] and ytd[1] - ytd[0] == D(33918000)


def test_x197_lease_cost_lines_stay_out():
    assert resolve_is.NOT_DA.search('Amortization of operating lease right-of-use assets') and resolve_is.NOT_DA.search('Amortization of acquired leases')


# X196 PBHC FY2024 (0000950170-25-047820)
def _pbhc(v):
    return [_row('net_income', 'mapped', 3383000, ''), _row('shares_outstanding', 'mapped', 4745366, ''),
            _row('weighted_basic_shares', 'component_sum', v, 'x')]


PBHC_EPS = {'A1': 'EarningsPerShareBasic|4|0.54|ClassOfStock=VotingCommonStock;~EarningsPerShareBasic|4|0.54|ClassOfStock=SeriesANonvoting;'}


def test_x196_a_count_1000x_off_is_held_not_rescaled():
    r = RA.apply_share_scale_guard(_pbhc(6094), PBHC_EPS)[2]
    assert r['status'] == 'no_role' and r['value'] is None and 'scale_suspect' in r['flags']
    r = RA.apply_share_scale_guard(_pbhc(6094), {})[2]   # no EPS: shares outstanding alone
    assert r['status'] == 'no_role'


def test_x196_a_count_in_units_is_served():
    assert RA.apply_share_scale_guard(_pbhc(6094000), PBHC_EPS)[2]['value'] == D(6094000)
