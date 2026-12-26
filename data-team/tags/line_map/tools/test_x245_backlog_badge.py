"""X245 condition (Dhairya 2026-12-26): a combined other-income line that is not split is served with the badge naming it
(includes interest income), never as pure other income. Fixture: the 11 cells of the coverage-backlog class
x245_no_calc_breakdown (../_x245-coverage-backlog.csv): AMAT, CMI, CYTK, MKC x6, PPL FY2022, PDFS. Each filing's lines and
interest facts go through the band rule, the combined-line step (X141) and the X218 step, in resolve_all's order.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x245_backlog_badge.py. Mutation-checked: dropping the badge in
resolve_is.resolve_band, in the combined-line step or in apply_interest_split_step fails it."""
import csv, json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402

sys.path.insert(0, os.path.join(HERE, '..', '..', '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.mapper import cell_rules  # noqa: E402
from scrooner_pipeline.metrics import registry  # noqa: E402

with open(os.path.join(HERE, 'fixture_x245_backlog.json')) as h:
    CASES = json.load(h)


def test_the_fixture_is_the_backlog_class():
    with open(os.path.join(HERE, '..', '_x245-coverage-backlog.csv'), newline='') as h:
        listed = {(r['ticker'], r['accession']) for r in csv.DictReader(h)}
    assert len(CASES) == 11 and listed == {(c['ticker'], c['a']) for c in CASES}


@pytest.mark.parametrize('case', CASES, ids=lambda c: f"{c['ticker']}-{c['p']}")
def test_the_combined_line_is_served_with_its_badge(case):
    L, arcs = resolve_all.parse(case)
    band = resolve_is.resolve_band(L, arcs, resolve_all.note_facts(case['notes']), case['a'])['other_income_expense_net']
    rows = [dict(r, value=D(r['value']) if r['value'] else None) for r in case['rows']]
    row = next(r for r in rows if r['data_point'] == 'other_income_expense_net')
    # the other-income row as the band rule emits it today, not the committed one
    row.update(status=band['status'], value=band['value'], flags=band['flags'], nodes=band['nodes'], why=band['why'])
    resolve_all.apply_combined_band_and_dividends(rows, [case])
    resolve_all.apply_interest_split_step(rows, [case], {case['a']: case['notes']})
    assert row['status'] == 'mapped' and row['value'] is not None, row
    assert abs(row['value']) == abs(D(case['printed'])), row   # the printed line, not split
    badge = registry.badge_for('other_income_expense_net', 'general', dict(decision=row['status'], flags=row['flags'], nodes=row['nodes']))
    assert badge == cell_rules.COMBINED_INTEREST_BADGE, (badge, row)
