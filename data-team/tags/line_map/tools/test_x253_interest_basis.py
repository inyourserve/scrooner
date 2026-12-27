"""X253 (Dhairya 2026-12-26): one interest rule, the interest-expense parent, the equity-method line, and the badges.

Real filings: BKH FY2015 2,781 (interest income 1,621 has its own cell); KNTK FY2020 0001784031-21-000004: -36,080 + 58,739
equity-method - 2,306 = 20,353; PNW FY2018/FY2023 face 'Total' 109,040 / 102,376 (borrowed-funds AFUDC on
...ConstructionAdditions is a calc child of InterestExpense); FE FY2014 'Investment income' 72 is mixed (not interest
income); FE FY2014 serves from its latest print, 121M (test_x253_served_column.py)."""
import csv
import glob
import itertools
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
import total_debt  # noqa: E402
from scrooner_pipeline.metrics import registry  # noqa: E402

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_interest_basis.json')))
EXCLUDES = registry.EXCLUDES_INTEREST_BADGE
# FE's interest_income cell is served by the combined step, outside the band pass (committed row)
FE_II = dict(data_point='interest_income', status='mapped', value=D(72000000), flags='combined:Investment income',
             nodes='InvestmentIncomeInterestAndDividend=72000000 [R2.htm:18]')
EQUITY = registry.EQUITY_METHOD_BADGE
BOTH = registry.EXCLUDES_INTEREST_EQUITY_BADGE
MIXED = registry.COMBINED_INTEREST_BADGE
MIXED_EQUITY = registry.COMBINED_INTEREST_EQUITY_BADGE


FLAG = {BOTH: registry.EXCLUDES_INTEREST_EQUITY_FLAG}


def note_ii(value):
    # interest_income served from the note fact (PNW committed rows)
    return (dict(data_point='interest_income', status='mapped', value=D(value), flags='roles',
                 nodes=f'InvestmentIncomeInterest={value}.0000 [NOTE]'),)


def cells(k, extra=()):
    f = FIX[k]
    got = resolve_is.resolve_band(*resolve_is.parse(f), {}, f['a'])
    rows = [dict(v, accession=f['a'], period_end='2000-12-31', column='own', flags=v.get('flags', ''))
            for dp, v in got.items() if dp == 'other_income_expense_net' or (dp == 'interest_income' and v['status'] != 'combined')]
    rows += [dict(x, accession=f['a'], period_end='2000-12-31', column='own') for x in extra]
    notes = {f['a']: f.get('notefacts')}
    resolve_all.apply_equity_afudc_step(rows, [f], notes)
    resolve_all.apply_interest_basis_step(rows, [f], notes)
    return {r['data_point']: r for r in rows}


@pytest.mark.parametrize('k,extra,value,badge', [
    ('BKH2015', (), 2781000, EXCLUDES),
    ('PNW2018', (), 109040000, None),
    ('PNW2023', (), 102376000, None),
    # interest income is one part of the printed 'Other income' total, and serves as its own cell from the note
    ('PNW2015', note_ii(493000), 17520000, EXCLUDES),
    ('PNW2016', note_ii(884000), 26820000, EXCLUDES),
    ('PNW2024', note_ii(24322000), 77646000, EXCLUDES),
    # no interest_income cell of its own: the combined figure stays
    ('PNW2015', (), 18013000, MIXED),
    # equity AFUDC 56M stays, capitalized interest goes out (FE FY2014: test_x253_served_column.py, latest print)
    ('FE2022', (), 540000000, EQUITY),
])
def test_other_income_beside_interest_income(k, extra, value, badge):
    got = cells(k, extra)
    r = got['other_income_expense_net']
    assert D(str(r['value'])) == value, (r['value'], r['why'])
    named = [b for b in (EXCLUDES, EQUITY, registry.EXCLUDES_INTEREST_EQUITY_FLAG, MIXED, MIXED_EQUITY) if b in r['flags'].split(';')]
    assert named == ([FLAG.get(badge, badge)] if badge else []), r['flags']
    if badge:
        assert registry.badge_for('other_income_expense_net', 'general', dict(r, decision=r['status'])) == badge


def test_note_interest_with_no_arc_and_no_breakdown_holds_the_cell(monkeypatch):
    monkeypatch.setitem(FIX, 'PNW2015_noarc', dict(FIX['PNW2015'], iicalc=None))
    r = cells('PNW2015_noarc', note_ii(493000))['other_income_expense_net']
    assert r['value'] is None and r['status'] == 'no_role', r


def test_each_badge_pair_is_one_registry_badge():
    for pair in (BOTH, MIXED_EQUITY):
        row = dict(decision='component_sum', flags=f'roles;band;{FLAG.get(pair, pair)}', nodes='')
        assert registry.badge_for('other_income_expense_net', 'general', row) == pair


def test_mixed_investment_income_is_not_interest_income():
    ii = cells('FE2014', (FE_II,))['interest_income']
    assert ii['status'] == 'combined' and ii['value'] is None


def test_equity_method_income_inside_the_filers_other_income_total_is_badged():
    f = FIX['KNTK2020']
    got = resolve_is.resolve_band(*resolve_is.parse(f), {}, f['a'])
    rows = [dict(got['other_income_expense_net'], accession=f['a'], period_end='p', column='own')]
    rows[0]['flags'] = rows[0].get('flags', '')
    resolve_all.apply_interest_basis_step(rows, [f])
    assert EQUITY in rows[0]['flags'].split(';'), rows[0]['flags']


def test_the_badge_is_the_registry_row_and_only_the_flag_names_it():
    row = dict(decision='component_sum', flags=f'roles;band;{EXCLUDES}', nodes='')
    assert registry.badge_for('other_income_expense_net', 'general', row) == EXCLUDES
    assert registry.badge_for('other_income_expense_net', 'general', dict(row, flags='roles;band')) != EXCLUDES


def test_every_badge_the_resolver_emits_has_a_registry_row():
    allowed = {b for d in registry.load_data_points().values() for b in d.badges}
    files = [p for p in glob.glob(os.path.join(HERE, '*.py')) if not os.path.basename(p).startswith('test_')]
    files += [os.path.join(ROOT, 'pipeline', 'src', 'scrooner_pipeline', 'mapper', 'cell_rules.py')]
    emitted = {m for p in files for m in re.findall(r"""['"]((?:derived|perimeter|combined|as_printed):[\w<][^'"\[\\{]*)['"]""", open(p).read())}
    emitted |= {registry.COMBINED_INTEREST_BADGE, registry.INTEREST_SPLIT_BADGE, registry.COMBINED_INTEREST_EQUITY_BADGE,
                *registry.PERIMETER_FLAG_BADGES}
    # one literal is only a prefix (total_debt completes it at run time): its completed badges are checked instead
    emitted.remove(total_debt.REPO_NET_BADGE)
    names = list(total_debt.EXCLUDED.values())  # total_debt joins what it took out in this order
    taken_out = [' and '.join(c) for n in range(1, len(names) + 1) for c in itertools.combinations(names, n)]
    completed = [total_debt.REPO_NET_BADGE + out + ')' for out in taken_out]
    emitted |= {*completed, completed[0] + ' and includes securitization debt'}
    missing = sorted(b for b in emitted if not registry.badge_matches(registry.BADGE_ALIASES.get(b, b), tuple(allowed)))
    assert not missing, missing


def test_an_identity_that_already_subtracts_interest_income_is_not_reduced_again():
    ii = dict(data_point='interest_income', status='mapped', value=D(2000), flags='band', accession='a', period_end='p', column='own',
              nodes='InvestmentIncomeInterest=2000 [R4.htm:20]')
    other = dict(data_point='other_income_expense_net', status='component_sum', value=D(500), accession='a', period_end='p', column='own',
                 flags='band_identity', nodes='Pretax=900 [R4.htm:21]; -OperatingIncomeLoss=2400 [R4.htm:17]; -InvestmentIncomeInterest=2000 [R4.htm:20]')
    r = resolve_all.apply_interest_basis_step([ii, other])[1]
    assert r['value'] == 500 and EXCLUDES in r['flags']
