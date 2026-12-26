"""Sales of future revenue are IN total_debt, badged with the line (doc 02, Dhairya ruling 2026-12-26; ASC 470-10; replaces the X208
hold). Fixture: the IONS FY2025 balance sheet, 0000874015-26-000115 R3 (FILING-CHECKED, thousands): convertible notes 431,948 +
567,830 + 751,495, royalty-sale liability 551,353, long-term obligations 28,118 = 2,330,744."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt
from scrooner_pipeline.metrics import registry as reg

FX = json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))['IONS']
LABEL = 'Liability related to sale of future royalties, net'


def _col(**change):
    f = dict(FX, **change)
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['period_end'] == '2025-12-31')


def test_ions_royalty_sale_liability_is_debt_and_badged():
    r = _col()   # served 431,948; held by X208 on main
    assert D(r['value']) == D('2330744000') and r['status'] == 'component_sum'
    assert 'LiabilityRelatedToSaleOfFutureRoyaltiesNetNoncurrent=551353000' in r['parts'] and 'LongTermLoansFromBank=28118000' in r['parts']
    row = dict(decision=r['status'], flags=r['flags'], nodes=r['parts'])
    assert reg.badge_for('total_debt', 'general', row) == 'perimeter:includes ' + LABEL


def test_the_same_line_booked_as_deferred_revenue_is_not_debt():
    r = _col(lines=FX['lines'].replace(LABEL, 'Deferred revenue related to sale of future royalties'))
    assert D(r['value']) == D('1779391000') and 'perimeter' not in r['flags']


def test_royalty_lines_that_are_not_a_sale_of_future_revenue():
    for lb in ('Royalties payable', 'Accrued royalties', 'Royalty receivable from sale of future royalties', 'Financial royalty assets, net',
               'Current portion of deferred revenue from sale of future royalties', 'Royalty advances, net', 'Royalty obligations'):
        assert not total_debt.royalty_sale_debt(lb, ''), lb
    for lb in ('Liability related to the sale of future revenue, net', 'Revenue interest financing liability', 'Royalty financing obligations'):
        assert total_debt.royalty_sale_debt(lb, ''), lb


def _own(name):
    f = json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))[name]
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == 'own')


def test_alny_2023_royalty_liability_beside_convertible_debt():
    r = _own('ALNY')   # 0001178670-24-000008 R3 (FILING-CHECKED): 54,991 + 1,322,248 + convertible 1,020,776 thousand
    assert D(r['value']) == D('2398015000') and r['flags'].startswith('perimeter:includes Liability related to the sale of future royalties')


def test_supn_2016_non_recourse_royalty_liability():
    r = _own('SUPN')   # 0001047469-17-001684 R2 (FILING-CHECKED): 3,101 + 27,289 + convertible notes 4,165 thousand
    assert D(r['value']) == D('34555000') and 'NonRecourseDebtSaleOfFutureRoyalties' in r['tags']


def test_ions_bank_loan_line_is_taken_from_the_taxonomy_calc_tree_not_the_list():
    # 'Long-term obligations' names no debt word and the filer's calc parent is Liabilities; the element is not in DEBT
    assert not total_debt.DEBT.match('LongTermLoansFromBank') and 'LongTermLoansFromBank' in total_debt.TAXONOMY_DEBT
    assert f"LongTermLoansFromBank=28118000.0000 [BS R3:34 {total_debt.BY_TAXONOMY} ('Long-term obligations')]" in _col()['parts']


def test_the_taxonomy_path_keeps_the_borrowing_exclusions():
    line = dict(custom=False, tag='LongTermLoansFromBank', lb='Long-term obligations')
    assert total_debt.rollup_borrowing(line)
    for change in (dict(custom=True), dict(lb='Accrued interest and other'), dict(tag='OperatingLeaseLiabilityNoncurrent'),
                   dict(tag='SecuritiesSoldUnderAgreementsToRepurchase'), dict(tag='OtherLiabilitiesNoncurrent'), dict(tag='BankOverdrafts', lb='Book overdraft')):
        assert not total_debt.rollup_borrowing(dict(line, **change)), change
