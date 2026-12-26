"""KNX securitization booked as a secured borrowing is debt; consolidated-investment-product (CIP) debt and a VIE portion disclosed only in
the line's parenthetical carry the VIE badge. Fixtures are the filers' own FY2020 balance sheets."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt

FX = json.load(open(os.path.join(HERE, 'fixture_secured_and_vie.json')))


def _own(name):
    f = FX[name]
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == 'own')


def test_knx_accounts_receivable_securitization_is_debt():
    r = _own('KNX')   # 0001492691-21-000016 (thousands): 52,583 + 213,918 + 210,000 + 298,907 + 138,243 + 0
    assert D(r['value']) == D('913651000') and '=213918000' in r['parts']


def test_the_secured_borrowing_element_without_securitization_wording_is_not_claimed():
    assert not total_debt.secured_securitization(dict(tag='TransfersAccountedForAsSecuredBorrowingsAssociatedLiabilities', lb='Secured borrowings'))


def test_ivz_debt_of_cip_carries_the_vie_badge():
    r = _own('IVZ')   # 0000914208-21-000331 (millions): Debt of CIP 6,714.1 + long-term debt 2,082.6
    assert D(r['value']) == D('8796700000') and 'perimeter:includes Debt of CIP' in r['flags']
    assert not total_debt.vie_debt('CIP accruals') and not total_debt.vie_debt('Construction in progress (CIP) financing')


def test_apa_vie_portion_in_the_parenthetical_is_badged():
    r = _own('APA')   # 0001673379-21-000007 (millions): current debt 2 (VIE nil) + long-term debt 8,770 (VIE 624)
    assert D(r['value']) == D('8772000000') and 'perimeter:includes VIE portion of LONG-TERM DEBT' in r['flags']
    assert 'Current debt' not in r['flags']
    assert not total_debt.vie_parenthetical('Current debt (nil and $10 related to Altus VIE)', 'own')
    assert total_debt.vie_parenthetical('Current debt (nil and $10 related to Altus VIE)', 'comparative')
