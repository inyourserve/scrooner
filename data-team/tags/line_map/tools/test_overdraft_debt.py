"""Overdrafts (doc 02, Dhairya ruling 2026-12-26): a bank overdraft is IN total_debt with no badge, a book overdraft / outstanding checks
is OUT, an overdraft of unstated kind is held. The BankOverdrafts
element alone proves neither. Fixtures are the filers' own balance sheets and cash flow statements (thousands rounding as
filed): CIK 20212, Humana 49071, 1414382, US Foods 1665918, Landstar 853816."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt

FX = json.load(open(os.path.join(HERE, 'fixture_overdraft_debt.json')))


def _own(name, **change):
    f = dict(FX[name], **change)
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == 'own')


def test_bank_overdraft_is_debt_without_a_badge():
    r = _own('bank_HON_like')
    assert D(r['value']) == D('770899000') and 'BankOverdrafts=544000' in r['parts'] and 'perimeter' not in r['flags']


def test_book_overdraft_is_out_even_under_a_debt_element():
    r = _own('book_humana')   # 'Book overdraft' tagged OtherShortTermBorrowings, 334,000 thousand
    assert D(r['value']) == D('3825000000') and 'OtherShortTermBorrowings' not in r['tags']


def test_overdraft_of_unstated_kind_is_held_even_under_the_bank_element():
    f = FX['bank_HON_like']
    r = _own('bank_HON_like', lines=f['lines'].replace('|Bank overdraft|', '|Overdrafts|'))
    assert r['value'] == '' and r['flags'] == 'overdraft_type_unknown'


def test_usfoods_fy2018_cash_overdraft_under_the_bank_element_is_a_book_overdraft():
    r = _own('payable_usfoods')   # 'Cash overdraft liability' tagged BankOverdrafts, 157,000 thousand; Note 12 total debt 3,457,000
    assert D(r['value']) == D('3457000000') and 'BankOverdrafts' not in r['tags']


def test_usfoods_fy2016_bank_checks_outstanding_is_out():
    r = _own('usfoods_fy2016')
    assert D(r['value']) == D('3781713000')   # current portion 75,962 + long-term debt 3,705,751 thousand and 'BankChecksOutstanding' not in r['tags']


def test_a_cash_overdraft_is_out():
    r = _own('element_landstar')   # 'Cash overdraft' 55,339 thousand tagged BankOverdrafts
    assert D(r['value']) == D('128425000') and 'BankOverdrafts' not in r['tags']


def test_kinds_by_named_borrowing_then_book_words_then_cash_flow():
    k = lambda tag, lb, cf=False: total_debt.overdraft_kind(dict(tag=tag, lb=lb), cf)
    assert k('ShortTermBorrowings', 'Short-term borrowings and overdrafts') == 'bank'
    assert k('ShortTermBorrowings', 'Revolving credit facility and overdrafts', True) == 'unknown'   # cannot be split: held
    assert k('ShortTermBorrowings', 'Revolving credit facility and overdrafts') == 'bank'
    assert k('Custom', 'Checks in excess of deposits') == 'book'
    assert k('Custom', 'Overdraft line of credit') == 'bank'
    assert k('BankOverdrafts', 'Bank overdraft') == 'bank'
    assert k('BankOverdrafts', 'Bank overdraft', True) == 'book'
    assert k('BankOverdrafts', 'Cash overdraft') == 'book'
    assert k('BankOverdrafts', 'Book overdraft') == 'book'
    assert k('Custom', 'Checks issued in excess of bank balances') == 'book'
    assert k('BankOverdrafts', 'Overdrafts') == 'unknown'
    assert k('BankOverdrafts', 'Overdrafts', True) == 'book'
    assert k('AccountsPayableCurrent', 'Accounts payable, including book overdrafts of $5') is None
