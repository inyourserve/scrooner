"""X253 on the column decision 12 serves. A cell moved to a later 10-K's comparative column is judged on that column's own
figures; the filing's own-year values belong to another period.

Real filings, latest prints: FE FY2014 121M (0001031296-17-000015: 72 + 0 + equity AFUDC 49), FE FY2021 945M
(0001031296-24-000008: -2 + 31 + 486 + 382 + 48), PNW FY2016 47,193K (0000764622-19-000019: 48,077 - 884), PNW FY2017
50,645K (0000764622-20-000017: 54,142 - 3,497). FE FY2020 4M: the FY2022 10-K shows 2M of equity-method earnings inside
'Miscellaneous income, net' (432 = 430 + 2)."""
import json
import os
import sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_all  # noqa: E402
from scrooner_pipeline.metrics import registry  # noqa: E402

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_latest_print.json')))
POISON = '777000000'


def poisoned(f):
    """The same filing with every own-year value replaced: a step that reads one of them gives another answer."""
    lines = '~'.join('|'.join(x.split('|')[:8] + [POISON]) for x in f['lines'].split('~'))
    iicalc = '~'.join('|'.join(x.split('|')[:4] + [POISON, POISON]) for x in (f.get('iicalc') or '').split('~') if x.count('|') == 5)
    facts = '~'.join(f"{t}|4|{POISON}" for t in {x.split('|')[0] for x in f['compfacts'].split('~')})
    return dict(f, lines=lines, iicalc=iicalc), facts


def run(filings, rows, notefacts, compfacts):
    rows = [dict(r, value=D(r['value'])) for r in rows]
    resolve_all.apply_equity_afudc_step(rows, filings, notefacts, compfacts)
    resolve_all.apply_interest_basis_step(rows, filings, notefacts, compfacts)
    return next(r for r in rows if r['data_point'] == 'other_income_expense_net')


CASES = [
    ('FE2014L', 121000000, registry.COMBINED_INTEREST_BADGE),
    ('FE2021L', 945000000, registry.EQUITY_METHOD_BADGE),
    ('PNW2016L', 47193000, registry.EXCLUDES_INTEREST_BADGE),
    ('PNW2017L', 50645000, registry.EXCLUDES_INTEREST_BADGE),
]


@pytest.mark.parametrize('k,value,badge', CASES)
def test_the_steps_use_the_served_column_and_never_the_own_year(k, value, badge):
    f = FIX[k]
    for filing, notes in ((f, None), (poisoned(f)[0], {f['a']: poisoned(f)[1]})):
        r = run([filing], f['rows'], notes, {f['a']: f['compfacts']})
        assert D(str(r['value'])) == value, (r['value'], r['why'])
        assert badge in r['flags'].split(';'), r['flags']
        assert registry.badge_for('other_income_expense_net', 'general', dict(r, decision=r['status'])) == badge


def test_equity_method_income_a_later_print_shows_inside_the_line_is_badged():
    own, later = FIX['FE2020own'], FIX['FE2020later']
    r = run([own, later], own['rows'], {own['a']: own['notefacts']}, {later['a']: later['compfacts']})
    assert D(str(r['value'])) == 4000000
    assert registry.badge_for('other_income_expense_net', 'general', dict(r, decision=r['status'])) == registry.COMBINED_INTEREST_EQUITY_BADGE
    alone = run([own], own['rows'], {own['a']: own['notefacts']}, {})
    assert registry.COMBINED_INTEREST_EQUITY_BADGE not in alone['flags'].split(';')
