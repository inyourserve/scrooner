"""X265: printed debt lines placed by the filing's own structure (verifier 0f9d0a165, all five were false holds). Totals are
filing-checked against the filers' balance sheets and debt notes."""
import json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt

FX = json.load(open(os.path.join(HERE, 'fixture_debt_primary_facts.json')))


def _row(f, column):
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == column)


@pytest.mark.parametrize(('name', 'column', 'total', 'badge'), [
    # 104,586 + related-party convertible notes 'and accrued interest' 576,951 + revenue interest 155,415 + finance lease 64
    ('IBRX', 'comparative', '837016000', 'Related-party convertible notes and accrued interest'),
    # 461,877 (note carried at fair value) + 284,404
    ('IBRX', 'own', '746281000', 'Related-party convertible note payable'),
    # convertible notes 103,100 + royalty obligation 276: the debt note totals them as debt
    ('PCRX', 'comparative', '103376000', 'royalty interest obligation'),
    # 1,360,448 + consolidated VIE 'Debt, at fair value' 855,461
    ('APO', 'comparative', '2215909000', 'consolidated variable interest entities'),
    ('CBL', 'own', '2208604000', None),      # 1,813,209 + 10% senior secured notes at fair value 395,395
    ('AMH', 'comparative', '2803543000', None),   # revolver 250,000 + term loan 99,232 (one face line, two axes) + 2,454,311
])
def test_placed_total(name, column, total, badge):
    r = _row(FX[name], column)
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])
    if badge:
        assert 'perimeter:includes' in r['flags'] and badge in r['flags']


def test_a_royalty_line_the_debt_note_does_not_total_stays_held():
    f = dict(FX['PCRX'])
    f['vals'] = '~'.join(x for x in f['vals'].split('~') if not x.startswith('LongTermDebtIncludingRoyaltyInterestObligation'))
    f['facts'] = '~'.join(x for x in f['facts'].split('~') if not x.startswith('LongTermDebtIncludingRoyaltyInterestObligation'))
    r = _row(f, 'comparative')
    assert not r['value'] and 'royalty_named_line_not_claimed' in r['flags']


def test_two_axis_members_that_do_not_tie_stay_held():
    f = dict(FX['AMH'], calc='')
    r = _row(f, 'comparative')
    assert not r['value'] and 'debt_line_without_value' in r['flags']


def test_a_debt_line_under_a_vie_header_with_a_plain_label_is_badged():
    f = dict(cik='1', a='x', p='2020-12-31', calc='', dims='', notes='', facts='',
             lines='~'.join('|'.join(['BS', '2', str(n), tag, '0', '0', '', lb, val]) for n, tag, lb, val in (
                 (1, 'Assets', 'Total assets', '1000'), (2, 'LongTermDebt', 'Debt', '100'),
                 (3, 'LiabilitiesAbstract', 'Liabilities of consolidated variable interest entities:', ''),
                 (4, 'LongTermDebtNoncurrent', 'Notes', '50'), (5, 'Liabilities', 'Total liabilities', '500'),
                 (6, 'StockholdersEquity', 'Total equity', '500'))),
             vals='LongTermDebt|0|2020-12-31|100~LongTermDebtNoncurrent|0|2020-12-31|50')
    r = _row(f, 'own')
    assert D(r['value']) == D('150') and 'perimeter:includes Notes of consolidated variable interest entities' in r['flags']
    assert 'Debt of consolidated' not in r['flags']


def test_interest_and_fair_value_disclosures_are_still_not_debt():
    assert not total_debt.carried_at_fair_value(dict(tag='DebtInstrumentFairValue', lb='Long-term debt (fair value $5)'))
    assert not total_debt.carried_at_fair_value(dict(tag='DerivativeLiabilities', lb='Derivatives on debt, at fair value'))
    assert total_debt.NOTE_WITH_INTEREST.sub(r'\1', 'Accounts payable and accrued interest') == 'Accounts payable and accrued interest'


# X265 verify 2026-12-27 (data verifier on 5480282ce)
@pytest.mark.parametrize(('column', 'total'), [('own', '830028000'), ('comparative', '497083000')])
def test_securitization_debt_the_filing_tags_under_consolidated_vies_is_badged(column, total):
    r = _row(FX['ELL'], column)   # Ellington: the face label names no VIE; the 2018 column has no VIE-member fact of its own
    assert D(r['value']) == D(total), (r['value'], r['flags'])
    assert 'Other secured borrowings%2C at fair value of consolidated variable interest entities' in r['flags']


def test_a_line_with_no_vie_member_fact_gets_no_vie_badge():
    f = dict(FX['ELL'])
    f['facts'] = '~'.join(x for x in f['facts'].split('~') if 'VariableInterestEntity' not in x)
    r = _row(f, 'own')
    assert D(r['value']) == D('830028000') and 'variable interest' not in r['flags']


def test_a_zero_revolver_part_still_counts_and_a_member_only_sibling_ties():
    r = _row(FX['AMH16'], 'comparative')   # 0 + 321,735 + 2,442,863 + 108,148 + 49,828
    assert r['value'] and D(r['value']) == D('2922574000'), (r['value'], r['flags'])
    assert 'LineOfCredit[CreditFacility=RevolvingCreditFacility]=0' in r['parts']


def test_a_printed_total_borrowings_line_is_served_alone():
    r = _row(FX['SYF'], 'own')   # 655 related party + 14,967 securitization + 8,245 + 3,593 term loans = 27,460 (millions)
    assert r['value'] and D(r['value']) == D('27460000000'), (r['value'], r['flags'])
    assert r['tags'] == 'LongTermDebtandDuetoRelatedParties'
    assert 'Borrowings of consolidated securitization entities' in r['flags'] and 'Related party debt' in r['flags']


def test_a_total_borrowings_line_its_section_does_not_tie_to_is_not_served_alone():
    f = dict(FX['SYF'])
    f['dims'] = f['dims'].replace('8245000000', '1000000000')
    r = _row(f, 'own')
    assert not r['value'], (r['value'], r['flags'])


def test_note_finance_leases_are_added_to_immunitybio_fy2022():
    r = _row(FX['IBRX22'], 'comparative')   # 431,901 + 241,271 + finance leases 141
    assert r['value'] and D(r['value']) == D('673313000') and 'FinanceLeaseLiability=141000' in r['parts']


def test_a_vie_figure_that_is_not_the_lines_own_gets_no_vie_badge():
    f = dict(FX['ELL'])   # the same element under the VIE member with another amount is other debt (Invesco CIP beside 'Debt')
    f['facts'] = '~'.join(x.rsplit('|', 1)[0] + '|7000000.0000' if 'VariableInterestEntity' in x else x for x in f['facts'].split('~'))
    r = _row(f, 'own')
    assert D(r['value']) == D('830028000') and 'variable interest' not in r['flags']


def test_one_member_part_that_is_vie_debt_badges_a_portion_not_the_line():
    line = dict(tag='LongTermDebt', lb='Long-term debt')
    facts = {('LongTermDebt', '2025-12-31'): [('', 'ConsolidatedEntities=VariableInterestEntityPrimaryBeneficiary;LongtermDebtType=SecuritizedDebtObligation;', D('2139719000'))]}
    part = 'LongTermDebt[LongtermDebtType=SecuritizedDebtObligation]'
    assert total_debt.vie_member_badge(facts, line, part, D('2139719000'), '2025-12-31', None) == 'VIE portion of Long-term debt'


# X265 verify-2 2026-12-27 (data verifier on 6a260ad87)
@pytest.mark.parametrize(('name', 'column', 'total'), [
    # Ford FY2020: segment current debt 51,343 + long-term 291 consolidated + 22,342 + 87,708 (ties total liabilities)
    ('F20', 'own', '161684000000'),
    # BK: commercial paper 3,075 is under the operating-segments member and not in the extract's debt-worded `dims`
    ('BK17', 'own', '34082000000'),
    # Cytokinetics: term loan 47,367 + custom convertible notes 95,471 + revenue participation liability 179,072
    ('CYTK21', 'own', '321910000'),
    # Omega: the operating partnership's intercompany loan is not company debt
    ('OHI16', 'comparative', '4366854000'),
])
def test_false_holds_are_served(name, column, total):
    r = _row(FX[name], column)
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_ford_long_term_segments_that_do_not_tie_stay_held():
    f = dict(FX['F20'])
    f['facts'] = f['facts'].replace('87708000000', '80000000000')
    r = _row(f, 'own')
    assert not r['value'] and 'debt_segment_split_untied' in r['flags'], (r['value'], r['flags'])


def test_derivative_and_conversion_captions_are_not_convertible_notes():
    for lb in ('Convertible notes derivative liability', 'Conversion option of convertible notes', 'Accrued interest on convertible notes'):
        assert not total_debt.custom_convertible(dict(tag='CustomLine', lb=lb)), lb
    assert total_debt.custom_convertible(dict(tag='ConvertibleNotesNet', lb='Convertible notes, net'))


def test_a_consolidated_figure_that_already_holds_the_segments_is_not_added_to_them():
    f = dict(FX['F20'])   # long-term debt 110,341 consolidated = 291 + 22,342 + 87,708: total liabilities tie without adding
    for k in ('facts', 'vals', 'lines'):
        f[k] = f[k].replace('291000000.0000', '110341000000.0000')
    r = _row(f, 'own')
    assert r['value'] and D(r['value']) == D('161684000000'), (r['value'], r['flags'], r['parts'])
