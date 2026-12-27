"""X270 verify-6 findings and the 2026-12-27 rulings, one real filing each (fixture_debt_x270_v6.json: the resolver's inputs and
the captions read from that filing, so the result does not depend on which caption file is hydrated)."""
import json
import os
from decimal import Decimal as D

import pytest

import total_debt

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, 'fixture_debt_x270_v6.json')) as fh:
    FX = json.load(fh)
EVIDENCE = total_debt.load_evidence()


def _column(monkeypatch, name):
    f = FX[name]
    caps = {k: v for k, v in total_debt.PRINTED_CAPTION.items() if k[0] != f['a']}
    reviewed = {k: v for k, v in total_debt.PRINTED_CAPTION.items()
                if k[0] == f['a'] and not any(r.get('machine') for r in (v if isinstance(v, list) else [v]))}
    for row in f['captions']:
        key = (row['accession'], row['tag'])
        if key not in reviewed:
            caps.setdefault(key, []).append(dict(row, machine=True))
    caps.update(reviewed)
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', caps)
    inp = {k: f[k] for k in ('cik', 'a', 'p', 'fd', 'lines', 'calc', 'dims', 'notes', 'facts')}
    rows = total_debt.run([inp], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], EVIDENCE)
    return next(r for r in rows if r['period_end'] == f['end'])


@pytest.mark.parametrize('name', sorted(n for n in FX if FX[n]['want']))
def test_the_column_is_the_filing_value(monkeypatch, name):
    r = _column(monkeypatch, name)
    assert r['value'] and D(r['value']) == D(FX[name]['want']), (r['value'], r['flags'], r['parts'])


def test_a_secured_financings_line_mixing_a_repo_program_holds(monkeypatch):
    r = _column(monkeypatch, 'JEF19')   # the repo notes are stated as $2.5 billion only: no split
    assert r['value'] == '' and 'repos_inside_line_without_one_amount: OtherSecuredFinancings' in r['flags'], (r['value'], r['flags'])


@pytest.mark.parametrize('name,words', [
    ('INIS25', 'mandatorily redeemable preferred stock'),
    ('ARES19', 'consolidated investment entities'),
    ('AMBC20', 'consolidated variable interest entities'),
    ('DHI17', 'excludes repurchase agreements'),
    ('NWBI19', 'excludes repurchase agreements'),
])
def test_the_total_says_what_it_holds_or_leaves_out(monkeypatch, name, words):
    r = _column(monkeypatch, name)
    assert words in r['flags'].replace('%2C', ','), r['flags']


@pytest.mark.parametrize('caption,borrowing', [
    ('Asset-specific financings', True),
    ('Trade financing', True),
    ('Secured credit facility', True),
    ('Mortgages payable, net of deferred financing costs of $12', True),
    ('Deferred financing costs', False),
    ('Unamortized revolving funding facility issuance costs', False),
    ('Interest and facility fees payable', False),
    ('Gaming facility mandated payment', False),
    ('Facility closing liability', False),
    ('Accounts payable-inventory financing', False),
    ('Obligations under inventory financing agreements', False),
    ('Mortgage repurchase facility', False),
    ('Securities lending facility', False),
])
def test_financing_and_facility_are_borrowing_words_with_their_guards(monkeypatch, caption, borrowing):
    line = dict(tag='CustomLine', lb=caption, prole='terseLabel', ln=1, rep=2)
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {('acc', 'CustomLine'): [dict(printed_caption=caption, header='Liabilities', face_row='x | 100', row='1:1')]})
    found = total_debt.unclaimed_borrowing_captions([line], lambda l: D(100), 'acc')
    claimed, _ = total_debt.claim_borrowing_lines(found, lambda l: D(100), [])
    assert bool(claimed) is borrowing, (found, claimed)


def test_a_derivative_split_off_a_note_is_not_the_note():
    assert total_debt.DERIVATIVE_PART_LB.search('Conversion feature derivative, notes payable')
    assert not total_debt.DERIVATIVE_PART_LB.search('Notes payable and derivative liabilities')


def test_a_lease_the_note_calls_operating_is_not_added_from_the_note(monkeypatch):
    r = _column(monkeypatch, 'EP23')   # EP tags its operating lease liability FinanceLeaseLiability
    assert r['value'] and 'FinanceLease' not in r['tags'], (r['value'], r['tags'], r['parts'])
