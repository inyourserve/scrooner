"""X253 (Dhairya 2026-12-26): one interest rule, the interest-expense parent, the equity-method line, and the badges.

Real filings: BKH FY2015 2,781 (interest income 1,621 has its own cell); KNTK FY2020 0001784031-21-000004: -36,080 + 58,739
equity-method - 2,306 = 20,353; PNW FY2018/FY2023 face 'Total' 109,040 / 102,376 (borrowed-funds AFUDC on
...ConstructionAdditions is a calc child of InterestExpense); FE FY2014 'Investment income' 72 serves interest_income, so
other income is -8."""
import csv
import glob
import json
import os
import re
import sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'pipeline', 'src'))
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402
from scrooner_pipeline.metrics import registry  # noqa: E402

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_interest_basis.json')))
EXCLUDES = registry.EXCLUDES_INTEREST_BADGE
# FE's interest_income cell is served by the combined step, outside the band pass (committed row)
FE_II = dict(data_point='interest_income', status='mapped', value=D(72000000), flags='combined:Investment income',
             nodes='InvestmentIncomeInterestAndDividend=72000000 [R2.htm:18]')


def cells(k, extra=()):
    f = FIX[k]
    got = resolve_is.resolve_band(*resolve_is.parse(f), {}, f['a'])
    rows = [dict(v, accession=f['a'], period_end=k, column='own', flags=v.get('flags', ''))
            for dp, v in got.items() if dp == 'other_income_expense_net' or (dp == 'interest_income' and v['status'] != 'combined')]
    rows += [dict(x, accession=f['a'], period_end=k, column='own') for x in extra]
    resolve_all.apply_interest_basis_step(rows)
    return {r['data_point']: r for r in rows}


@pytest.mark.parametrize('k,extra,value,badged', [
    ('BKH2015', (), 2781000, True),
    ('KNTK2020', (), 20353000, True),
    ('PNW2018', (), 109040000, False),
    ('PNW2023', (), 102376000, False),
    ('FE2014', (FE_II,), -8000000, True),
    ('FE2014', (), 64000000, False),   # no interest_income cell of its own: the combined figure stays
])
def test_other_income_beside_interest_income(k, extra, value, badged):
    r = cells(k, extra)['other_income_expense_net']
    assert D(str(r['value'])) == value
    assert (EXCLUDES in r['flags'].split(';')) is badged, r['flags']


def test_the_badge_is_the_registry_row_and_only_the_flag_names_it():
    row = dict(decision='component_sum', flags=f'roles;band;{EXCLUDES}', nodes='')
    assert registry.badge_for('other_income_expense_net', 'general', row) == EXCLUDES
    assert registry.badge_for('other_income_expense_net', 'general', dict(row, flags='roles;band')) != EXCLUDES


def test_every_badge_the_resolver_emits_has_a_registry_row():
    allowed = {b for d in registry.load_data_points().values() for b in d.badges}
    files = [p for p in glob.glob(os.path.join(HERE, '*.py')) if not os.path.basename(p).startswith('test_')]
    files += [os.path.join(ROOT, 'pipeline', 'src', 'scrooner_pipeline', 'mapper', 'cell_rules.py')]
    emitted = {m for p in files for m in re.findall(r"""['"]((?:derived|perimeter|combined|as_printed):[\w<][^'"\[\\{]*)['"]""", open(p).read())}
    emitted |= {registry.COMBINED_INTEREST_BADGE, registry.EXCLUDES_INTEREST_BADGE, registry.INTEREST_SPLIT_BADGE}
    missing = sorted(b for b in emitted if not registry.badge_matches(registry.BADGE_ALIASES.get(b, b), tuple(allowed)))
    assert not missing, missing


def test_an_identity_that_already_subtracts_interest_income_is_not_reduced_again():
    ii = dict(data_point='interest_income', status='mapped', value=D(2000), flags='band', accession='a', period_end='p', column='own',
              nodes='InvestmentIncomeInterest=2000 [R4.htm:20]')
    other = dict(data_point='other_income_expense_net', status='component_sum', value=D(500), accession='a', period_end='p', column='own',
                 flags='band_identity', nodes='Pretax=900 [R4.htm:21]; -OperatingIncomeLoss=2400 [R4.htm:17]; -InvestmentIncomeInterest=2000 [R4.htm:20]')
    r = resolve_all.apply_interest_basis_step([ii, other])[1]
    assert r['value'] == 500 and EXCLUDES in r['flags']
