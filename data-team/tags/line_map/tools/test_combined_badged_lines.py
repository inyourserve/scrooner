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
