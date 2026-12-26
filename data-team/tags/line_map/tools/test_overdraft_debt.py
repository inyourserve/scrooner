"""Overdrafts (doc 02, Dhairya ruling 2026-12-26): a bank overdraft is IN total_debt with no badge, a book overdraft / outstanding checks
is OUT, an overdraft of unstated kind is held. Fixtures are the filers' own balance sheets and cash flow statements (thousands rounding as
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


def test_overdraft_of_unstated_kind_is_held():
    r = _own('unknown')
    assert r['value'] == '' and r['flags'] == 'overdraft_type_unknown'


def test_bank_overdraft_element_on_the_balance_sheet_wins_over_the_cash_flow():
    r = _own('payable_usfoods')   # 'Cash overdraft liability' under BankOverdrafts; CF adds it to accounts payable
    assert D(r['value']) == D('3614000000') and 'BankOverdrafts=157000000' in r['parts']


def test_an_untyped_overdraft_the_cash_flow_adds_to_accounts_payable_is_a_payable():
    f = FX['payable_usfoods']
    r = _own('payable_usfoods', lines=f['lines'].replace('|BankOverdrafts|0|', '|CashOverdraftLiability|1|'))
    assert D(r['value']) == D('3457000000') and 'CashOverdraftLiability' not in r['tags']


def test_bank_element_counts_when_nothing_in_the_filing_says_payable():
    r = _own('element_landstar')
    assert D(r['value']) == D('183764000') and 'BankOverdrafts=55339000' in r['parts']


def test_kinds_by_caption_then_cash_flow_then_element():
    k = lambda tag, lb, cf=False: total_debt.overdraft_kind(dict(tag=tag, lb=lb), cf)
    assert k('ShortTermBorrowings', 'Short-term borrowings and overdrafts') == 'bank'
    assert k('BankOverdrafts', 'Cash overdraft', True) == 'bank'
    assert k('Custom', 'Cash overdraft', True) == 'book'
    assert k('BankOverdrafts', 'Book overdraft') == 'book'
    assert k('Custom', 'Checks issued in excess of bank balances') == 'book'
    assert k('Custom', 'Overdrafts') == 'unknown'
    assert k('AccountsPayableCurrent', 'Accounts payable, including book overdrafts of $5') is None
