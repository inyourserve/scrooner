"""X253, filing check 2026-12-27 and Dhairya's VHI ruling.

VHI FY2019 (0001564590-20-010472): the calculation linkbase adds 'dividends and interest' 10.9M
(InterestAndDividendIncomeSecurities) through securities earnings into the face 'Other income' 40.9M: other income serves
40.9M badged includes interest income; interest_income stays not_presented. A dividends-and-interest figure inside a broader
other-income line never serves interest_income, on its own line it does (narrow ruling); FE FY2014's withdrawn cell carries no stale combined badge."""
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

VHI = json.load(open(os.path.join(HERE, 'fixture_x253_vhi.json')))
FE = json.load(open(os.path.join(HERE, 'fixture_x253_verify4.json')))['FE2014']
BADGE = cell_rules.COMBINED_INTEREST_BADGE
NOTE = 'InvestmentIncomeInterestAndDividend=10900000.0000 [NOTE]'


def row(dp, value, nodes, flags='roles', status='mapped'):
    return dict(data_point=dp, status=status, value=D(value), flags=flags, nodes=nodes, column='own', accession=VHI['a'],
                period_end='2019-12-31', cik=VHI['cik'], why='')


def run(rows, iicalc=VHI['iicalc']):
    out = resolve_all.apply_x253_steps(rows, [dict(VHI, iicalc=iicalc)], {VHI['a']: VHI['notefacts']}, {})
    return {r['data_point']: r for r in out}


def other():
    return row('other_income_expense_net', 40900000, 'OtherIncome=40900000.0000 [R4.htm:3]', 'roles;presented_within_expenses')


def test_interest_the_calculation_linkbase_adds_into_the_line_is_badged():
    r = run([other()])['other_income_expense_net']
    assert D(str(r['value'])) == 40900000 and BADGE in r['flags'].split(';'), r['flags']
    assert registry.badge_for('other_income_expense_net', 'general', dict(r, decision=r['status'])) == BADGE


def test_no_calculation_arc_no_badge():
    assert BADGE not in run([other()], iicalc='')['other_income_expense_net']['flags'].split(';')


VHI_NOTE = 'InterestAndDividendIncomeSecurities=10900000.0000 [NOTE]'


def test_a_dividends_and_interest_component_of_a_broader_line_is_not_interest_income():
    got = run([other(), row('interest_income', 10900000, VHI_NOTE)])
    ii = got['interest_income']
    assert ii['value'] is None and ii['status'] == 'combined', ii
    assert D(str(got['other_income_expense_net']['value'])) == 40900000   # nothing is split out of other income


@pytest.mark.parametrize('nodes', [
    'InterestAndDividendIncomeOperating=10900000.0000 [NOTE]',      # a bank's own interest and dividend income total
    'InvestmentIncomeInterestAndDividend=10900000.0000 [NOTE]',     # a non-bank's own line, not a part of 'Other income'
    VHI_NOTE.replace('[NOTE]', '[R4.htm:2]'),                       # printed on the face as its own line
])
def test_interest_and_dividend_income_presented_on_its_own_stays(nodes):
    ii = run([other(), row('interest_income', 10900000, nodes)])['interest_income']
    assert ii['value'] == D(10900000), ii


def test_the_line_that_is_only_that_figure_is_not_broader():
    alone = row('other_income_expense_net', 10900000, 'SecuritiesEarnings=10900000.0000 [R4.htm:3]')
    assert run([alone, row('interest_income', 10900000, VHI_NOTE)])['interest_income']['value'] == D(10900000)


def test_the_pretax_term_of_an_identity_is_not_an_other_income_line():
    pretax = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest'
    identity = row('other_income_expense_net', 40900000, f'{pretax}=900000000.0000 [R4.htm:14]', 'band_identity')
    arc = f'1|{pretax}|InterestAndDividendIncomeSecurities|1|900000000.0000|10900000.0000'
    got = run([identity, row('interest_income', 10900000, VHI_NOTE)], iicalc=arc)
    assert got['interest_income']['value'] == D(10900000)


def test_a_pure_interest_note_fact_stays():
    ii = run([row('interest_income', 10900000, 'InvestmentIncomeInterest=10900000.0000 [NOTE]')])['interest_income']
    assert ii['value'] == D(10900000)


def test_the_withdrawn_fe_cell_carries_no_combined_badge():
    rows = [dict(r, value=None if r['value'] in (None, 'None') else D(r['value'])) for r in FE['rows']]
    out = resolve_all.apply_x253_steps(rows, FE['filings'], {f['a']: f['notefacts'] for f in FE['filings']},
                                       {f['a']: f['compfacts'] for f in FE['filings']})
    ii = next(r for r in out if r['data_point'] == 'interest_income')
    assert ii['value'] is None and not any(x.startswith('combined:') for x in ii['flags'].split(';')), ii['flags']
