"""X253, Dhairya's ruling 2026-12-27 (ii), on rows and filings of a resolver run.

An interest component itemized with its own amount serves interest_income ('interest and dividend income' too: dividends are
inside the perimeter) and other income serves the remainder, badged excludes interest income. Only interest bundled with
non-interest items in one amount is withdrawn (FE FY2014 'Investment income'). Where interest_income is withdrawn, other
income never subtracts it and is badged includes interest income."""
import copy
import json
import os
import sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_all  # noqa: E402
from scrooner_pipeline.mapper import cell_rules  # noqa: E402
from scrooner_pipeline.metrics import registry  # noqa: E402

CASES = json.load(open(os.path.join(HERE, 'fixture_x253_itemized.json')))
FE = json.load(open(os.path.join(HERE, 'fixture_x253_verify4.json')))['FE2014']
BADGE = cell_rules.COMBINED_INTEREST_BADGE
M = 1000000


def run(name, withdraw=False):
    case = copy.deepcopy(CASES[name])
    rows = [dict(r, value=None if r['value'] is None else D(r['value']), why='') for r in case['rows']]
    if withdraw:
        for r in rows:
            if r['data_point'] == 'interest_income': r.update(status='combined', value=None)
    out = resolve_all.apply_x253_steps(rows, case['filings'], case['notefacts'], case['compfacts'])
    return {r['data_point']: r for r in out}


@pytest.mark.parametrize('name,interest,other', [
    ('AAPL', 3763, -87), ('DELL', 207, -154), ('BKNG', 54, 1500), ('TR', D('4.423'), D('11.987')),
    ('XYL', 7, -12), ('VHI', D('10.9'), 30),
])
def test_an_itemized_component_is_interest_income_and_other_income_excludes_it(name, interest, other):
    got = run(name)
    ii, oi = got['interest_income'], got['other_income_expense_net']
    assert ii['value'] is not None and D(str(ii['value'])) == interest * M, ii
    assert D(str(oi['value'])) == other * M and BADGE not in oi['flags'].split(';'), (oi['value'], oi['flags'])
    if name in ('XYL', 'VHI'):
        assert registry.badge_for('other_income_expense_net', 'general', dict(oi, decision=oi['status'])) == cell_rules.EXCLUDES_INTEREST_BADGE


@pytest.mark.parametrize('name,printed', [('AAPL', 3676), ('DELL', 53), ('BKNG', 1554), ('TR', D('16.41'))])
def test_other_income_never_subtracts_an_interest_figure_that_is_not_served(name, printed):
    got = run(name, withdraw=True)
    oi = got['other_income_expense_net']
    assert got['interest_income']['value'] is None
    assert D(str(oi['value'])) == printed * M, oi['value']
    assert registry.badge_for('other_income_expense_net', 'general', dict(oi, decision=oi['status'])) == BADGE, oi['flags']
    assert 'Interest' not in ''.join(p for p in oi['nodes'].split('; ') if p.startswith('-')), oi['nodes']


def test_interest_bundled_with_other_items_stays_withdrawn():
    rows = [dict(r, value=None if r['value'] in (None, 'None') else D(r['value'])) for r in FE['rows']]
    out = resolve_all.apply_x253_steps(rows, FE['filings'], {f['a']: f['notefacts'] for f in FE['filings']},
                                       {f['a']: f['compfacts'] for f in FE['filings']})
    by = {r['data_point']: r for r in out}
    ii = by['interest_income']
    assert ii['value'] is None and not any(x.startswith('combined:') for x in ii['flags'].split(';')), ii['flags']
    assert BADGE in by['other_income_expense_net']['flags'].split(';'), by['other_income_expense_net']['flags']


def test_a_bundled_investment_income_line_is_withdrawn_and_other_income_says_it_includes_it():
    """UPS FY2019 shape: 'Investment income (expense) and other' is the line other income serves; interest_income never serves it."""
    lines = 'IS|4|18|InvestmentIncomeNonoperating|0|0||Investment income (expense) and other|-1493000000'
    ii = dict(data_point='interest_income', status='mapped', value=D(-1493 * M), flags='roles', column='own', accession='a', period_end='2019-12-31',
              cik='1', why='', nodes='InvestmentIncomeNonoperating=-1493000000 [R4.htm:18]')
    oi = dict(ii, data_point='other_income_expense_net', flags='roles;band', nodes='InvestmentIncomeNonoperating=-1493000000 [R4.htm:18]')
    ii.update(accession='b', column='comparative', nodes='InvestmentIncomeNet=-1493000000 [R4.htm:18@b]')   # served from a later 10-K's column
    filings = [dict(a=a, cik='1', p=p, lines=lines, calc='', iicalc='') for a, p in (('a', '2019-12-31'), ('b', '2020-12-31'))]
    out = resolve_all.apply_x253_steps([ii, oi], filings, {}, {'b': 'InvestmentIncomeNet|4|-1493000000|2019-12-31'})
    got = {r['data_point']: r for r in out}
    assert got['interest_income']['value'] is None, got['interest_income']
    o = got['other_income_expense_net']
    assert o['value'] == D(-1493 * M) and registry.badge_for('other_income_expense_net', 'general', dict(o, decision=o['status'])) == BADGE, o['flags']
