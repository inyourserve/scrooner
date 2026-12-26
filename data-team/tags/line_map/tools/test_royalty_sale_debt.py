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


def test_mnkd_2023_is_held_while_the_credit_facility_lines_are_unclaimed():
    r = _own('MNKD')   # 0000950170-24-021423 R3 (FILING-CHECKED): 518,637 thousand; without the three lines 476,789
    assert r['status'] == 'combined' and r['value'] == ''
    left = r['flags'].split('debt_incomplete_beside_royalty_sale: ')[1]
    assert all(x in left for x in ('Midcap credit facility - current', 'Midcap credit facility - long term'))
    assert "Mann Group convertible note" not in left   # claimed as a custom convertible notes line
    assert 'Accrued interest' not in left


def test_cytk_2019_is_served_with_its_custom_convertible_notes_line():
    r = _own('CYTK')   # 0001564590-20-008694 R2 (FILING-CHECKED): 45,052 + 84,205 + 143,276 = 272,533 thousand
    assert D(r['value']) == D('272533000'), (r['value'], r['flags'], r['parts'])


def test_rare_2020_serves_with_its_finance_lease_and_is_held_without_it():
    r = _own('RARE')   # 0001564590-21-005610 R2 + R65 (FILING-CHECKED): royalty 335,665 + finance leases 1,161 thousand
    assert D(r['value']) == D('336826000')
    f = json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))['RARE']
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals='')], {})
    r = next(x for x in rows if x['column'] == 'own')
    assert r['value'] == '' and 'debt_incomplete_beside_royalty_sale: Lease liabilities' in r['flags']


def test_hymc_deferred_gain_on_a_royalty_sale_is_not_debt():
    r = _own('HYMC')   # 0001718405-24-000012 R3 + R22 (FILING-CHECKED): debt 2,330 + 142,617; perpetual royalty sale, deferred gain 29,839
    assert D(r['value']) == D('144947000') and 'DeferredGainOnSaleOfRoyalty' not in r['tags']
    for lb in ('Deferred gain on sale of royalty', 'Gain on sale of royalty', 'Sale of royalty', 'Deferred gain on royalty financing obligation'):
        assert not total_debt.royalty_sale_debt(lb, 'DeferredGainOnSaleOfRoyaltyNoncurrent'), lb


def test_ions_without_the_dims_column_is_held_not_served_short():
    f = {k: v for k, v in FX.items() if k != 'dims'}
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    r = next(x for x in rows if x['period_end'] == '2025-12-31')
    assert r['value'] == '' and r['status'] == 'combined'   # served 1,011,419 thousand without the member-only convertibles
    assert 'debt_line_without_value_needs_dims_extract' in r['flags']


def test_assemble_keeps_an_empty_dims_column_and_no_key_for_an_old_extract(tmp_path):
    import standard_run
    row = dict(cik='1', a='x', p='2025-12-31', lines='', calc='')
    for extra, want in ((dict(dims=None), ''), (dict(), None)):
        (tmp_path / 'lines.jsonl').write_text(json.dumps(dict(row, **extra)) + '\n')
        standard_run.assemble(str(tmp_path))
        assert json.load(open(tmp_path / 'filings.json'))[0].get('dims') == want


def test_uniqure_royalty_note_total_includes_the_part_in_accrued_expenses():
    r = _own('QURE')   # 0001104659-26-021898: face 473,199; note balance 478,722 includes 5,523 in accrued; long-term debt 49,699
    assert D(r['value']) == D('528421000') and 'OtherAccountsPayableAndAccruedLiabilities=5523000.0000 [NOTE' in r['parts']
    assert r['flags'].startswith('perimeter:includes Liability from royalty financing agreement')


def test_uniqure_note_total_with_no_matching_accrued_amount_is_held_never_served_face_only():
    fx = json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))['QURE']
    vals = '~'.join(x for x in fx['vals'].split('~') if not x.startswith('OtherAccountsPayableAndAccruedLiabilities|'))
    rows = total_debt.run([dict(fx, vals=vals)], [dict(cik=fx['cik'], a=fx['a'], p=fx['p'], vals=vals)], {})
    r = next(r for r in rows if r['column'] == 'own')
    assert r['value'] == '' and 'royalty_note_total_exceeds_face: 478722000' in r['flags']


def test_a_royalty_column_without_the_notes_extract_is_held():
    fx = dict(json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))['QURE'])
    del fx['notes']
    rows = total_debt.run([fx], [dict(cik=fx['cik'], a=fx['a'], p=fx['p'], vals=fx['vals'])], {})
    r = next(r for r in rows if r['column'] == 'own')
    assert r['value'] == '' and 'royalty_note_total_needs_notes_extract' in r['flags']


def test_phathom_revenue_interest_financing_tagged_as_contract_liability_is_debt_not_deferred_revenue():
    r = _own('PHAT')   # 0000950170-25-034183: 19,777 + 333,261 royalty financing + 201,409 debt; 11,500 end-of-term fee stays out
    assert D(r['value']) == D('554447000') and 'ContractWithCustomerLiability' in r['tags']
