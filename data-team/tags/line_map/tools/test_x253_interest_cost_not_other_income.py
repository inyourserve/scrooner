"""X253: a capitalized-interest or interest-incurred element never serves other_income or its components.

Real filings: WMB FY2021 (0000107263-22-000007 R3: 608 + 0 + 7 + 6 = 621; interest incurred 1,190 and capitalized 11 are
interest), PNW FY2014 (borrowed-funds AFUDC -15,457 sits under interest expense; the printed 'Total other income' is 18,652),
FE FY2022 (0001031296-23-000014: -171 + 168 + 415 + 72 = 484, plus the 56 equity AFUDC inside 'Capitalized
financing costs' 84 = 540; the 28 capitalized interest stays out)."""
import json
import os
import sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_interest_cost.json')))


def band_row(k):
    L, arcs = resolve_is.parse(FIX[k])
    return resolve_is.resolve_band(L, arcs, {}, FIX[k]['a'])


@pytest.mark.parametrize('k,expected', [('WMB2021', 621000000), ('PNW2014', 18652000), ('FE2022', 540000000)])
def test_band_leaves_borrowing_cost_out(k, expected):
    r = band_row(k)['other_income_expense_net']
    r.update(data_point='other_income_expense_net', accession=FIX[k]['a'])
    resolve_all.apply_equity_afudc_step([r], [FIX[k]], {FIX[k]['a']: FIX[k].get('notefacts')})
    assert D(str(r['value'])) == expected
    assert not any(resolve_is.interest_cost_element(n.lstrip('-').split('=')[0]) for n in r['nodes'].split('; '))


# `served` is the committed value of the cell before this rule
@pytest.mark.parametrize('k,served,expected', [('WMB2021', -569000000, 621000000),
                                                ('FE2022', 568000000, 540000000)])
def test_derived_band_identity_leaves_borrowing_cost_out(k, served, expected):
    f = FIX[k]
    other = dict(data_point='other_income_expense_net', accession=f['a'], column='own', flags='', nodes='',
                 status='component_sum', value=str(served))
    rows = [dict(f['rows']['operating_income']), dict(f['rows']['income_before_tax']), other]
    out = resolve_all.apply_other_income_band(rows, [f])[2]
    resolve_all.apply_equity_afudc_step([out], [f], {f['a']: f.get('notefacts')})
    assert D(str(out['value'])) == expected


def test_shape_rule():
    cost = resolve_is.interest_cost_element
    assert cost('InterestCostsIncurred') == 'IE'
    assert cost('InterestCostsCapitalizedAdjustment') == 'IEcap'
    assert cost('PublicUtilitiesAllowanceForFundsUsedDuringConstructionCapitalizedInterest') == 'IEcap'
    assert cost('InterestCostsIncurredCapitalized') == 'IEcap'
    # equity AFUDC is other income; a balance (instant) and interest income are not borrowing cost
    assert cost('PublicUtilitiesAllowanceForFundsUsedDuringConstructionCapitalizedCostOfEquity') is None
    assert cost('AccumulatedCapitalizedInterestCosts') is None
    assert cost('InvestmentIncomeInterest') is None


def test_interest_expense_is_not_moved_to_the_gross_figure():
    # a line no label claims as interest expense stays out of interest_expense too (gross vs net of capitalization)
    line = dict(tag='InterestCostsIncurred', lb='Interest incurred')
    assert resolve_is.kind(line) == 'IEcost'
