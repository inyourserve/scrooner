"""X151 (resolver .100): operating_expenses is never a gain/loss line only, never the cost-of-revenue line(s), never holds them.
Run: python3 -m pytest this file. Mutation check: with apply_opex_structure_guard returning rows untouched, every guard test fails."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as RA


def _opex(nodes, status='component_sum'):
    return dict(accession='A1', data_point='operating_expenses', status=status, value=D(1), column='own', period_end='2019-12-31',
                nodes=nodes + ' | why: x', flags='core;derived:sum(printed operating lines)', why='x')


def _cor(nodes):
    return dict(accession='A1', data_point='cost_of_revenue', status='component_sum', value=D(1), column='own', period_end='2019-12-31',
                nodes=nodes + ' | why: y', flags='core', why='y')


PEG_COR = ('CostOfGoodsAndServicesSold=3372000000 [R2.htm:9]; UtilitiesOperatingExpenseMaintenanceAndOperations=3111000000 [R2.htm:10]; '
           'CostOfGoodsAndServicesSoldDepreciationAndAmortization=1248000000 [R2.htm:11]')


def test_opex_left_as_a_single_gain_line_is_not_served():   # PEG FY2019 shape
    r = RA.apply_opex_structure_guard([_opex('-GainLossOnDispositionOfAssets1=-402000000 [R2.htm:11]', 'mapped'), _cor(PEG_COR)])[0]
    assert r['status'] == 'combined' and r['value'] is None and 'opex_structure' in r['flags'].split(';')
    assert not any(f.startswith('derived:') for f in r['flags'].split(';'))


def test_opex_served_as_the_cost_of_revenue_lines_is_not_served():
    r = RA.apply_opex_structure_guard([_opex(PEG_COR), _cor(PEG_COR)])[0]
    assert r['status'] == 'combined' and 'same printed line' in r['why']


def test_opex_holding_a_cost_of_revenue_line_is_not_served():
    r = RA.apply_opex_structure_guard([_opex('CostOfGoodsAndServicesSold=3372000000 [R2.htm:9]; SellingGeneralAndAdministrativeExpense=5 [R2.htm:12]'),
                                        _cor('CostOfGoodsAndServicesSold=3372000000 [R2.htm:9]')])[0]
    assert r['status'] == 'combined' and 'holds the cost-of-revenue' in r['why']


def test_real_operating_lines_and_a_subtracted_cost_of_revenue_stay():
    ok = [_opex('SellingGeneralAndAdministrativeExpense=5 [R2.htm:12]; ResearchAndDevelopmentExpense=3 [R2.htm:13]; -GainLossOnSaleOfAssets=1 [R2.htm:14]'),
          _cor('CostOfGoodsAndServicesSold=3372000000 [R2.htm:9]')]
    assert RA.apply_opex_structure_guard(ok)[0]['status'] == 'component_sum'
    tc = [_opex('CostsAndExpenses=10 [R2.htm:15]; -cost_of_revenue=4'), _cor('CostOfRevenue=4 [R2.htm:9]')]
    assert RA.apply_opex_structure_guard(tc)[0]['status'] == 'component_sum'
    other_col = [_opex('CostOfGoodsAndServicesSold=3 [R2.htm:9]'), dict(_cor('CostOfGoodsAndServicesSold=3 [R2.htm:9]'), column='comparative')]
    assert RA.apply_opex_structure_guard(other_col)[0]['status'] == 'component_sum'


# .101 shapes (identity-wrong-parts list 2026-12-22, class B)
NOC_IS = '~'.join(['IS|3|5|Revenues|0|0|totalLabel|Total sales|36602',
                   'IS|3|7|CostOfGoodsAndServicesSold|0|0|label|Cost of sales|29128',
                   'IS|3|9|GeneralAndAdministrativeExpense|0|0|label|General and administrative expenses|3873',
                   'IS|3|12|OperatingExpenses|0|0|totalLabel|Total operating costs and expenses|33001',
                   'IS|3|13|OperatingIncomeLoss|0|0|totalLabel|Operating income|3601'])
NOC_CALC = '6|OperatingExpenses|CostOfGoodsAndServicesSold|1~6|OperatingExpenses|GeneralAndAdministrativeExpense|1'


def _cor_at(nodes):
    return _cor(nodes)


def test_opex_as_a_total_that_holds_cost_of_revenue_is_not_served():   # NOC FY2022 shape
    rows = [_opex('OperatingExpenses=33001 [R3.htm:12]', 'mapped'), _cor('CostOfGoodsAndServicesSold=29128 [R3.htm:7]')]
    r = RA.apply_opex_structure_guard(rows, [dict(a='A1', lines=NOC_IS, calc=NOC_CALC)])[0]
    assert r['status'] == 'combined' and 'holds the cost-of-revenue' in r['why']
    # no calc tree: a 'Total ...' line printed below the cost line is the same total
    r = RA.apply_opex_structure_guard([_opex('OperatingExpenses=33001 [R3.htm:12]', 'mapped'), _cor('CostOfGoodsAndServicesSold=29128 [R3.htm:7]')],
                                      [dict(a='A1', lines=NOC_IS, calc='')])[0]
    assert r['status'] == 'combined'


def test_an_opex_total_that_excludes_cost_of_revenue_stays():
    calc = '6|OperatingExpenses|GeneralAndAdministrativeExpense|1'
    lines = NOC_IS.replace('Total operating costs and expenses', 'Total operating expenses')
    rows = [_opex('OperatingExpenses=3873 [R3.htm:12]', 'mapped'), _cor('CostOfGoodsAndServicesSold=29128 [R3.htm:7]')]
    assert RA.apply_opex_structure_guard(rows, [dict(a='A1', lines=lines, calc=calc)])[0]['status'] == 'mapped'


def test_opex_holding_the_interest_expense_line_is_not_served():   # EPRT FY2018 shape
    ie = dict(accession='A1', data_point='interest_expense', status='mapped', value=D(30192000), column='own', period_end='2018-12-31',
              nodes='InterestExpense=30192000 [R4.htm:12] | why: z', flags='core')
    rows = [_opex('DepreciationAndAmortization=31352000 [R4.htm:10]; InterestExpense=30192000 [R4.htm:12]'), ie]
    r = RA.apply_opex_structure_guard(rows)[0]
    assert r['status'] == 'combined' and 'nonoperating' in r['why']


def test_cost_of_revenue_of_depreciation_only_is_not_served():   # EXC / NE shape
    rows = [_cor('CostOfGoodsAndServicesSoldDepreciationAndAmortization=4252000000 [R2.htm:29]')]
    r = RA.apply_opex_structure_guard(rows)[0]
    assert r['status'] == 'combined' and 'cor_structure' in r['flags'].split(';')
    ok = [_cor('CostOfGoodsAndServicesSold=5 [R2.htm:9]; CostOfGoodsAndServicesSoldDepreciationAndAmortization=2 [R2.htm:10]')]
    assert RA.apply_opex_structure_guard(ok)[0]['status'] == 'component_sum'


def test_cost_of_revenue_excluding_depreciation_stays():   # LNG / KR / HWM shape: the cost itself, named 'Excluding D&A'
    rows = [_cor('CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization=5079000000 [R4.htm:12]')]
    assert RA.apply_opex_structure_guard(rows)[0]['status'] == 'component_sum'


def test_an_operating_named_line_served_as_nonoperating_does_not_open_opex():   # UPS FY2014 shape
    oth = dict(accession='A1', data_point='other_income_expense_net', status='mapped', value=D(1), column='own', period_end='2019-12-31',
               nodes='OtherCostAndExpenseOperating=1 [R4.htm:12] | why: z', flags='core')
    rows = [_opex('LaborAndRelatedExpense=5 [R4.htm:8]; OtherCostAndExpenseOperating=1 [R4.htm:12]'), oth]
    assert RA.apply_opex_structure_guard(rows)[0]['status'] == 'component_sum'


def test_x143_never_re_serves_a_row_x151_opened():   # EXC shape: a D&A-only cost of revenue must stay OPEN
    lines = 'IS|2|29|CostOfGoodsAndServicesSoldDepreciationAndAmortization|0|0|label|Depreciation and amortization|4252000000'
    r = _cor('CostOfGoodsAndServicesSoldDepreciationAndAmortization=4252000000 [R2.htm:29]')
    r = RA.apply_opex_structure_guard([r])[0]
    assert r['status'] == 'combined'
    out = RA.apply_combined_badged_lines([r], [dict(a='A1', lines=lines, calc='')])[0]
    assert out['status'] == 'combined' and out['value'] is None
