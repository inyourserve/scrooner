"""X253, filing check 2026-12-27.

RPT FY2019 (0001628280-20-002804): 'Interest income' 112,416 has its own line; the 95.1M interest note fact is accretion
inside it, so the only other-income line, 'Loss on debt extinguishment' (429), is not badged as holding interest.
FE FY2014: 'Investment income' 72 is mixed investment income, counted in other income (121M from the later column); the
interest_income cell read off a note fact of the same 72 is withdrawn (ruling (d): never both)."""
import json
import os
import sys
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402
from scrooner_pipeline.mapper import cell_rules  # noqa: E402

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_verify4.json')))


def test_interest_on_its_own_line_is_not_inside_the_other_income_line():
    f = FIX['RPT2019']
    got = resolve_is.resolve_band(*resolve_is.parse(f), resolve_is.note_facts(f['notefacts']), f['a'])
    r = got['other_income_expense_net']
    assert D(str(r['value'])) == -429000
    assert cell_rules.COMBINED_INTEREST_BADGE not in r['flags'].split(';'), r['flags']


def fe(served_interest=None):
    x = FIX['FE2014']
    rows = [dict(r, value=None if r['value'] in (None, 'None') else D(r['value'])) for r in x['rows']]
    if served_interest is not None:   # a pure-interest figure of its own, not the dividends-and-interest one
        ii = next(r for r in rows if r['data_point'] == 'interest_income')
        ii.update(value=D(served_interest), nodes=f'InvestmentIncomeInterest={served_interest}.0000 [NOTE]')
    out = resolve_all.apply_x253_steps(rows, x['filings'], {f['a']: f['notefacts'] for f in x['filings']},
                                       {f['a']: f['compfacts'] for f in x['filings']})
    return {r['data_point']: r for r in out}


def test_mixed_investment_income_never_serves_interest_income_beside_other_income():
    got = fe()
    assert got['interest_income']['value'] is None and got['interest_income']['status'] == 'combined'
    assert D(str(got['other_income_expense_net']['value'])) == 121000000


def test_a_figure_nothing_splits_out_of_a_line_badged_includes_interest_is_withdrawn():
    """Verify 7 invariant: a served interest_income never sits beside other income badged includes interest income."""
    assert fe(40000000)['interest_income']['value'] is None
