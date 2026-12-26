"""X245 (Dhairya 2026-12-26): X218 takes interest income out of a combined other-income line only when the SAME filing has a
breakdown reconciling to that line (interest + the other part(s) = the printed amount; the filing's calculation linkbase).
Otherwise the printed line stays, badged combined. Fixture: resolver rows, IS and CF face lines, interest facts and the
calculation groups holding an interest-income child of 13 10-Ks (FSN, read 2026-12-26). LOPE, SSII and SHAK were the five
wrong values (.runs/2026-12-26-x218-filing-check-10.md, FILING-CHECKED): a lone tagged fact, no breakdown. PDFS states the
interest only in prose: combined. BCO and PPL FY2021 (nested subtotals) reconcile. BCO FY2021 also needs the guard that its
noncontrolling-interest line, which prints the same 12.1, is never taken for the interest income.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x245_interest_part.py. Mutation-checked: dropping the breakdown
call, the sum check, the nested walk, the other-part requirement or either noncontrolling-interest guard fails a test."""
import json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402

sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.mapper import cell_rules  # noqa: E402

with open(os.path.join(HERE, 'fixture_x245_interest_part.json')) as h:
    CASES = json.load(h)
SPLIT = {('BCO', '2021-12-31'), ('BCO', '2022-12-31'), ('BCO', '2023-12-31'), ('BCO', '2024-12-31'), ('PPL', '2021-12-31')}
KEPT = {('LOPE', '2014-12-31'), ('LOPE', '2015-12-31'), ('SHAK', '2017-12-31'), ('SHAK', '2018-12-31'), ('SHAK', '2025-12-31'),
        ('SSII', '2024-12-31'), ('SSII', '2025-12-31'), ('PDFS', '2025-12-31')}


def _run():
    rows = [dict(r, value=D(r['value']) if r['value'] else None) for c in CASES for r in c['rows']]
    notes = {c['a']: c['notes'] for c in CASES}
    out = resolve_all.apply_interest_split_step(rows, CASES, notes)
    return {(r['ticker'], r['period_end']): r for r in out if r['data_point'] == 'other_income_expense_net'}


OUT = _run()


def test_every_case_is_covered():
    assert set(OUT) == SPLIT | KEPT and len(OUT) == 13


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


def _reconciles(arcs, line=10, never=lambda t: False):
    return cell_rules.reconciling_breakdown(arcs, D(line), 'InterestIncomeOther', D(4), lambda *v: D(0), never)


def test_breakdown_must_sum_and_have_another_part():
    good = '1|Line|InterestIncomeOther|1|10|4~1|Line|Gain|1|10|6'
    assert _reconciles(good)
    assert not _reconciles('1|Line|InterestIncomeOther|1|10|4~1|Line|Gain|1|10|5')   # does not sum
    assert not _reconciles('1|Line|InterestIncomeOther|1|4|4', line=4)   # no other part
    assert not _reconciles('1|Line|InterestIncomeOther|1|10|4', line=10)   # a lone fact
    assert not _reconciles(None)


def test_noncontrolling_interest_is_never_a_part():
    arcs = '1|Line|InterestIncomeOther|1|10|4~1|Line|NetIncomeLossAttributableToNoncontrollingInterest|1|10|6'
    assert _reconciles(arcs)
    assert not _reconciles(arcs, never=resolve_is.NCI_TAG.search)
