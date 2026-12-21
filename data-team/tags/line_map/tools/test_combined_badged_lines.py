"""Tests for resolve_all.apply_combined_badged_lines (rule X143, resolver .96; family REASON:line_presented_combined).
Run: python3 -m pytest this file. Mutation check: with the function returning its rows untouched, every serving test fails."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as RA

BS = '~'.join(['BS|4|28|Liabilities|0|0|totalLabel|Total liabilities|300',
               'BS|4|29|AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent|0|0|terseLabel|Accounts payable and other liabilities (included $36 and $25 at fair value)|206954000000'])
FILINGS = [dict(a='A1', lines=BS, calc='')]


def _row(**kw):
    r = dict(accession='A1', data_point='accounts_payable', status='combined', value=None, column='own', tags='',
             nodes='AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent=206954000000.0000 [R4.htm:29] | why: face prints only the combined line',
             flags='bs_family;face;only_combined;only_combined_row', why='x | reported only combined: T')
    r.update(kw)
    return r


def test_combined_ap_line_is_served_with_the_full_printed_label_badge():
    r = RA.apply_combined_badged_lines([_row()], FILINGS)[0]
    assert r['status'] == 'mapped' and r['value'] == D('206954000000')
    flags = r['flags'].split(';')
    assert 'combined:Accounts payable and other liabilities (included $36 and $25 at fair value)' in flags
    assert not {'only_combined', 'only_combined_row'} & set(flags)


def test_the_badge_is_one_the_registry_accepts():
    from scrooner_pipeline.metrics import registry
    r = RA.apply_combined_badged_lines([_row()], FILINGS)[0]
    b = next(f for f in r['flags'].split(';') if f.startswith('combined:'))
    steps = registry.load_data_points()[('accounts_payable', 'general')].badges
    assert registry.badge_matches(b, steps)


def test_cash_flow_change_keeps_its_printed_sign():
    lines = 'CF|7|10|IncreaseDecreaseInAccountsAndNotesReceivable|0|1|label|Reduction/(increase) - Notes and accounts receivable|-3118000000'
    r = _row(data_point='cf_ar_change', nodes='IncreaseDecreaseInAccountsAndNotesReceivable=-3118000000.0000 [R7.htm:10]', flags='cf_family')
    out = RA.apply_combined_badged_lines([r], [dict(a='A1', lines=lines, calc='')])[0]
    assert out['status'] == 'mapped' and out['value'] == D('-3118000000')


def test_nothing_served_when_unsafe():
    # a data point with its own rule, another column, a non-positive balance, a missing label, a line another data point already serves
    assert RA.apply_combined_badged_lines([_row(data_point='dividends_paid')], FILINGS)[0]['status'] == 'combined'
    assert RA.apply_combined_badged_lines([_row(column='comparative')], FILINGS)[0]['status'] == 'combined'
    assert RA.apply_combined_badged_lines([_row(nodes='-AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent=5 [R4.htm:29]')], FILINGS)[0]['status'] == 'combined'
    assert RA.apply_combined_badged_lines([_row(nodes='AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent=5 [R4.htm:99]')], FILINGS)[0]['status'] == 'combined'
    taken = dict(accession='A1', data_point='sga_expense', status='mapped', value=D(1), column='own',
                 nodes='AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent=206954000000 [R4.htm:29]')
    assert RA.apply_combined_badged_lines([_row(), taken], FILINGS)[0]['status'] == 'combined'


# .98 (family 'reported only combined', top-1000): a summand of another data point's printed sum does not take the line; a combined
# decision recorded without its value is located on the face.
IS = '~'.join(['IS|4|10|Revenues|0|0|label|Revenues|1000',
               'IS|4|12|GeneralAndAdministrativeExpense|0|0|label|Corporate and other expenses|106',
               'IS|4|13|OccupancyCosts|0|0|label|Occupancy|893',
               'IS|4|15|InterestAndOtherIncome|0|0|label|Interest and other income|42'])
IS_FILINGS = [dict(a='A1', lines=IS, calc='')]


def _sga(**kw):
    return _row(data_point='sga_expense', nodes='GeneralAndAdministrativeExpense=106.0000 [R4.htm:12] | why: label_beyond',
                flags='roles;label_beyond;only_combined;only_combined_row', **kw)


def test_a_part_of_another_data_points_sum_does_not_take_the_line():
    opex = dict(accession='A1', data_point='operating_expenses', status='component_sum', value=D(999), column='own',
                nodes='GeneralAndAdministrativeExpense=106 [R4.htm:12]; OccupancyCosts=893 [R4.htm:13]')
    r = RA.apply_combined_badged_lines([_sga(), opex], IS_FILINGS)[0]
    assert r['status'] == 'mapped' and r['value'] == D('106')
    assert 'combined:Corporate and other expenses' in r['flags'].split(';')


def test_a_line_served_whole_by_another_data_point_still_takes_it():
    other = dict(accession='A1', data_point='operating_expenses', status='mapped', value=D(106), column='own',
                 nodes='GeneralAndAdministrativeExpense=106 [R4.htm:12]')
    assert RA.apply_combined_badged_lines([_sga(), other], IS_FILINGS)[0]['status'] == 'combined'


def test_a_combined_node_without_its_value_is_located_on_the_face():
    r = _row(data_point='interest_income', nodes="InterestAndOtherIncome [R4.htm] | why: IS face prints only the combined line",
             flags='roles;only_combined;only_combined_row')
    out = RA.apply_combined_badged_lines([r], IS_FILINGS)[0]
    assert out['status'] == 'mapped' and out['value'] == D('42')
    assert out['nodes'] == 'InterestAndOtherIncome=42 [R4.htm:15]'
    assert 'combined:Interest and other income' in out['flags'].split(';')
    bs = _row(nodes='AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent [R4.htm:29] | why: bundled')
    assert RA.apply_combined_badged_lines([bs], FILINGS)[0]['value'] == D('206954000000')


def test_a_valueless_node_that_names_no_single_face_line_is_left():
    r = _row(data_point='interest_income', nodes='InterestAndOtherIncome [R9.htm]', flags='roles;only_combined')
    assert RA.apply_combined_badged_lines([r], IS_FILINGS)[0]['status'] == 'combined'
    r = _row(nodes='AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent [R4.htm:30]')
    assert RA.apply_combined_badged_lines([r], FILINGS)[0]['status'] == 'combined'
