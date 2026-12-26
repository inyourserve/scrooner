"""X245 (Dhairya 2026-12-26): X218 takes interest income out of a combined other-income line only from a same-period
income-statement or note fact that is the line's interest; otherwise the printed line stays, badged combined.
Fixture: resolver rows, IS and CF face lines and interest note facts of 12 10-Ks (FSN, read 2026-12-26; wrong values
FILING-CHECKED in .runs/2026-12-26-x218-filing-check-10.md). LOPE: a March 2013 gain (2,187) tagged again in later
contexts. SSII FY2024: the fact is the cash-flow add-back; FY2025: lease-only 14,697 beside 625,883. SHAK: securities-only
(FY2017, FY2018) or part only (FY2025), rules/partial_interest_facts.csv. BCO and PDFS are the negatives. BCO FY2021 keeps
-7.0 by the older X218 face guard (its NCI line prints the same 12.1), not by X245.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x245_interest_part.py. Mutation-checked: dropping any one guard of
cell_rules.interest_part_rejected, or its call, fails a test."""
import json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all  # noqa: E402

sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.mapper import cell_rules  # noqa: E402

with open(os.path.join(HERE, 'fixture_x245_interest_part.json')) as h:
    CASES = json.load(h)
SPLIT = {('BCO', '2022-12-31'), ('BCO', '2023-12-31'), ('BCO', '2024-12-31'), ('PDFS', '2025-12-31')}
KEPT = {('LOPE', '2014-12-31'), ('LOPE', '2015-12-31'), ('SHAK', '2017-12-31'), ('SHAK', '2018-12-31'), ('SHAK', '2025-12-31'),
        ('SSII', '2024-12-31'), ('SSII', '2025-12-31'), ('BCO', '2021-12-31')}


def _run():
    rows = [dict(r, value=D(r['value']) if r['value'] else None) for c in CASES for r in c['rows']]
    notes = {c['a']: c['notes'] for c in CASES}
    out = resolve_all.apply_interest_split_step(rows, CASES, notes)
    return {(r['ticker'], r['period_end']): r for r in out if r['data_point'] == 'other_income_expense_net'}


OUT = _run()


def test_every_case_is_covered():
    assert set(OUT) == SPLIT | KEPT and len(OUT) == 12


@pytest.mark.parametrize('case', CASES, ids=lambda c: f"{c['ticker']}-{c['p']}")
def test_served_value_and_badge(case):
    key = (case['ticker'], next(r['period_end'] for r in case['rows']))
    r = OUT[key]
    flags = r['flags'].split(';')
    assert r['value'] == D(case['want']), r
    if key in SPLIT:
        assert r['status'] == 'component_sum' and cell_rules.INTEREST_SPLIT_BADGE in flags, r
    else:
        assert r['status'] == 'mapped' and cell_rules.COMBINED_INTEREST_BADGE in flags, r


def test_lease_only_element_is_rejected():
    ask = lambda el: cell_rules.interest_part_rejected(el, D(5), set(), [], [], False)
    assert ask('SalesTypeLeaseInterestIncome') and ask('LessorInterestIncome') and ask('InvestmentIncomeInterest') is None
