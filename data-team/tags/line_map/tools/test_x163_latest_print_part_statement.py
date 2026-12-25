"""X163 (D21, resolver .105): a latest-print component sum never takes a part from another face statement than the own filing's.
Real cells: ALV FY2017 operating expenses (GoodwillImpairmentLoss on the later 10-K's CF only, R6:7; red cell 'part(s) not on the IS',
run 51650608105), PNR FY2015 (AssetImpairmentCharges R6:14), AWI FY2016, NRG FY2023/24, ZWS FY2017.
Mutation-checked: with _same_face_stmt returning True these fail."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all


def _rows(own_nodes, later_nodes, own_val, later_val):
    base = dict(cik='1', ticker='ALV', data_point='operating_expenses', status='component_sum', column='own', flags='')
    return [dict(base, period_end='2017-12-31', accession='A17', value=own_val, tags='x', nodes=own_nodes),
            dict(base, period_end='2018-12-31', accession='A18', value='1', tags='x', nodes='SellingGeneralAndAdministrativeExpense=1 [R2.htm:4]'),
            dict(base, period_end='2019-12-31', accession='A19', value=later_val, tags='x', nodes=later_nodes)]


OWN = 'SellingGeneralAndAdministrativeExpense=100 [R2.htm:4]; GoodwillImpairmentLoss=20 [R2.htm:5]'
LATER = 'SellingGeneralAndAdministrativeExpense=90 [R2.htm:4]'
COMP = {'A19': 'SellingGeneralAndAdministrativeExpense|4|90|2017-12-31~GoodwillImpairmentLoss|4|20|2017-12-31'}


def _face(later_gw_stmt):
    sga = 'IS|2|4|SellingGeneralAndAdministrativeExpense|0|0|terseLabel|x|1'
    return [dict(a='A17', lines=sga + '~IS|2|5|GoodwillImpairmentLoss|0|0|terseLabel|x|1'),
            dict(a='A19', lines=sga + f'~{later_gw_stmt}|6|7|GoodwillImpairmentLoss|0|0|terseLabel|x|1')]


def test_part_printed_only_on_the_cash_flow_of_the_later_filing_is_not_re_read_into_the_income_statement_sum():
    r = resolve_all.apply_latest_print(_rows(OWN, LATER, '120', '90'), COMP, _face('CF'))[0]
    assert r['value'] == '120' and 'latest_print' not in (r.get('flags') or '')   # the own print stays; no mixed-statement sum


def test_part_printed_on_the_same_statement_of_the_later_filing_is_still_re_read():
    r = resolve_all.apply_latest_print(_rows(OWN, LATER, '120', '90'), COMP, _face('IS'))[0]
    assert r['value'] == D(110) and 'latest_print' in r['flags']
