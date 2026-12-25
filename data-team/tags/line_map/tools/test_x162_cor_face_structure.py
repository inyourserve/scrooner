"""X162 (resolver .104): cost of revenue = every line printed between revenue and gross profit on the IS face.
Fixtures are the face shapes of the identity-wrong-parts list 2026-12-22 (gross_profit class): URBN (store impairment printed in cost of
sales), ALGM (related-party cost line), TTEK-like calc parent. Mutation check: with apply_cor_face_structure returning rows untouched
the three positive tests fail."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as RA


def _line(ln, tag, lb, v): return f'IS|2|{ln}|{tag}|0|0|label|{lb}|{v}'


def _rows(cor_nodes, cor_val, rev=1234567):
    base = dict(accession='A1', column='own', period_end='2019-01-31', flags='core', why='w')
    return [dict(base, data_point='revenue', status='mapped', value=D(rev), nodes=f'Revenues={rev} [R2.htm:3] | why: r'),
            dict(base, data_point='cost_of_revenue', status='component_sum', value=D(cor_val), nodes=cor_nodes + ' | why: c', tags='x')]


def _f(lines, calc=''): return [dict(a='A1', lines='~'.join(lines), calc=calc)]


URBN = [_line(3, 'Revenues', 'Net sales', 1234567), _line(4, 'CostOfGoodsAndServicesSold', 'Cost of sales, including buying, distribution and occupancy costs', 654321),
        _line(5, 'StoreImpairment', 'Store impairment', 11111), _line(6, 'GrossProfit', 'Gross profit', 569135)]


def test_a_cost_line_printed_above_gross_profit_joins_cost_of_revenue():   # URBN shape
    r = RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=654321 [R2.htm:4]', 654321), _f(URBN))[1]
    assert r['value'] == D(665432) and r['status'] == 'component_sum' and 'cor_face_structure' in r['flags'].split(';')
    assert 'StoreImpairment=11111 [R2.htm:5]' in r['nodes']


def test_related_party_cost_line_joins():   # ALGM shape
    lines = [_line(3, 'Revenues', 'Net sales', 1234567), _line(4, 'CostOfGoodsAndServicesSold', 'Cost of sales', 543211),
             _line(5, 'CostsAndExpensesRelatedParty', 'Cost of sales - related party', 79111), _line(6, 'GrossProfit', 'Gross profit', 612245)]
    assert RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=543211 [R2.htm:4]', 543211), _f(lines))[1]['value'] == D(622322)


def test_calc_parent_counts_once_never_with_its_children():   # TTEK shape: Total cost of revenue printed with its parts
    lines = [_line(3, 'Revenues', 'Revenue', 1234567), _line(4, 'CostOfGoodsAndServicesSold', 'Direct costs', 500001),
             _line(5, 'OtherCostOfOperatingRevenue', 'Other costs', 154320), _line(6, 'CostOfRevenue', 'Total cost of revenue', 654321),
             _line(7, 'GrossProfit', 'Gross profit', 580246)]
    calc = '6|CostOfRevenue|CostOfGoodsAndServicesSold|1~6|CostOfRevenue|OtherCostOfOperatingRevenue|1'
    r = RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=500001 [R2.htm:4]', 500001), _f(lines, calc))[1]
    assert r['value'] == D(654321) and 'CostOfRevenue' not in r['tags'].split('+')
    r = RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=500001 [R2.htm:4]', 500001), _f(lines, ''))[1]   # no calc: the 'Total' line equals the lines above it
    assert r['value'] == D(654321) and 'CostOfRevenue' not in r['tags'].split('+')


def test_a_cell_that_already_ties_is_untouched():
    rows = _rows('CostOfGoodsAndServicesSold=654321 [R2.htm:4]; StoreImpairment=11111 [R2.htm:5]', 665432)
    r = RA.apply_cor_face_structure(rows, _f(URBN))[1]
    assert r['nodes'].startswith('CostOfGoodsAndServicesSold=654321') and 'cor_face_structure' not in r['flags']


def test_lines_that_do_not_tie_to_revenue_less_gross_profit_change_nothing():
    lines = URBN[:2] + [_line(5, 'StoreImpairment', 'Store impairment', 7001), URBN[3]]
    assert RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=654321 [R2.htm:4]', 654321), _f(lines))[1]['value'] == D(654321)


def test_depreciation_only_lines_are_never_served_x151():
    lines = [_line(3, 'Revenues', 'Revenue', 1234567), _line(4, 'CostOfGoodsAndServicesSoldDepreciationAndAmortization', 'Depreciation and amortization', 654321),
             _line(5, 'GrossProfit', 'Gross profit', 580246)]
    assert RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=5 [R2.htm:4]', 5), _f(lines))[1]['value'] == D(5)


def test_a_line_whose_label_misfits_the_role_is_never_added_x145():
    lines = URBN[:2] + [_line(5, 'StoreImpairment', 'Provision for credit losses', 11), URBN[3]]
    assert RA.apply_cor_face_structure(_rows('CostOfGoodsAndServicesSold=654321 [R2.htm:4]', 654321), _f(lines))[1]['value'] == D(654321)
