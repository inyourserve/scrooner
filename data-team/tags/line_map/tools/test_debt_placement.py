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
