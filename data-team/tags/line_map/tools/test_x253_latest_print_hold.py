"""X253 (Dhairya 2026-12-26, ruling a): a cell X253 derives that stays on the filing's own column, while decision 12's later
10-K gives another figure (X198 or X213 refused the move), is held as latest_print_unavailable and shows 'not yet verified'.

Real filings: FE FY2021 (own 0001031296-22-000013, later 0001031296-24-000008: 947M own, 945M later, X213), PNW FY2016
(26,820K own, 47,193K later) and FY2017 (25,981K own, 50,645K later; X198 all-or-nothing). KNTK FY2020: the latest print is the accounting predecessor's column
(0001692787-23-000009), another figure than the own 20,353K: held (X263/X267 serve it). PNW FY2024 is printed the same
later: not held."""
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

FIX = json.load(open(os.path.join(HERE, 'fixture_x253_latest_print_hold.json')))
HOLD = cell_rules.LATEST_PRINT_UNAVAILABLE


def run(k):
    x = FIX[k]
    filings = [x['own'], x['later']]
    rows = [dict(r, value=None if r['value'] in (None, 'None') else D(r['value'])) for r in x['rows']]
    notes = {f['a']: f['notefacts'] for f in filings}
    facts = {f['a']: f['compfacts'] for f in filings}
    out = resolve_all.apply_x253_steps(rows, filings, notes, facts)
    return {r['data_point']: r for r in out}


@pytest.mark.parametrize('k', ['FE2021', 'PNW2016', 'PNW2017', 'KNTK2020'])
def test_a_restated_year_that_cannot_move_is_held_with_its_reason(k):
    r = run(k)['other_income_expense_net']
    assert r['value'] is None and r['status'] == 'no_role', r
    assert HOLD in r['flags'].split(';'), r['flags']


def test_a_year_the_later_print_repeats_is_served():
    r = run('PNW2024')['other_income_expense_net']
    assert D(str(r['value'])) == 77646000 and HOLD not in r['flags']


def test_every_x253_hold_code_has_a_reason_the_display_gate_reads():
    codes = {cell_rules.LATEST_PRINT_UNAVAILABLE, cell_rules.X253_AFUDC_NOT_SPLIT, cell_rules.X253_INTEREST_NOT_PLACED,
             cell_rules.X253_ONLY_INTEREST_LINE}
    assert codes <= set(cell_rules.HELD_REASONS)
