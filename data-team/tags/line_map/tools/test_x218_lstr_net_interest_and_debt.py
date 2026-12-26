"""X218 follow-up, LSTR (10-Ks 0001193125-24-044902, -25-033543, -26-064756; FILING-CHECKED R4 of -26-064756 and its footnote 2):
the only line between operating income and pretax is 'Interest and debt (income) expense' (FY2025 'expense (income)'), pure net
interest (FY2024: interest income 9.495 - interest expense 4.076 = 5.419). Served before: other income 3.946 / 5.419 for FY2023 /
FY2024 (correct: none printed) and net 0.996 as FY2025 gross interest expense (footnote: 5.586). The fixture is the standard
extract's income-statement lines, calc arcs and interest note facts.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x218_lstr_net_interest_and_debt.py. Mutation-checked: without the
DEBT_NET_LB test in kind() every case fails; without its guard on the interest_income branch the interest_income assertion fails."""
import json, os, sys
from decimal import Decimal as D

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixture_x218_lstr.json')) as h:
    FILINGS = {f['a']: f for f in json.load(h)}


@pytest.mark.parametrize('acc,gross', [('0001193125-24-044902', None), ('0001193125-25-033543', D(4076000)), ('0001193125-26-064756', D(5586000))])
def test_net_interest_and_debt_line_is_neither_other_income_nor_gross_expense(acc, gross):
    f = FILINGS[acc]
    L, arcs = resolve_all.parse(f)
    out = resolve_is.resolve_band(L, arcs, resolve_all.note_facts(f['notes']), acc)
    oi = out['other_income_expense_net']
    assert oi['status'] == 'not_presented' and oi['value'] is None, oi
    ie = out['interest_expense']
    if gross is None:   # no gross fact in this filing: held as combined, never the net amount
        assert ie['status'] == 'combined' and ie['value'] is None, ie
    else:
        assert ie['status'] == 'mapped' and D(ie['value']) == gross, ie
    # LSTR prints 'Investment income' as revenue; the net line must not replace it
    assert 'interest_income' not in out, out['interest_income']
