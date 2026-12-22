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
