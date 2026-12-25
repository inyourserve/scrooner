"""X218 (Dhairya ruling 2026-12-25): when the filing splits interest income out of the printed 'Other income, net' and
pretax - OI + IE - II ties to that split, other income is the formula value (registry step 3), ahead of the printed combined
line (step 4). With no split the printed line is served badged as combined. Rows are PANW FY2019 (10-K 0001327567-19-000032;
filing_read flags as served) as the resolver emits them.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x218_interest_split_step.py. Mutation-checked: drop the
apply_interest_split_step body and the split cases fail; drop the COMBINED rename and the no-split case fails."""
import os, sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.metrics import registry  # noqa: E402

ACC = '0001327567-19-000032'
SPLIT = 'derived:pretax−OI+IE−II (interest income split per note)'
COMBINED = 'combined:includes interest income'
LINE = 'OtherNonoperatingIncomeExpenseNet=63400000.0000 [R4.htm:18]'


def _r(dp, value, nodes, status='mapped', flags='roles', why=''):
    return dict(ticker='PANW', cik='0001327567', accession=ACC, period_end='2019-07-31', data_point=dp, status=status,
                value=None if value is None else D(value), nodes=nodes, why=why, flags=flags, column='own')


def _rows(oi_row, ii_status='mapped', pretax=-74600000, ie_nodes='InterestExpense=83900000 [R4.htm:17]'):
    ii = _r('interest_income', 69800000, 'InterestIncomeOther=69800000 [NOTE]') if ii_status == 'mapped' \
        else _r('interest_income', None, '', status=ii_status)
    return [_r('income_before_tax', pretax, 'Pretax=%s [R4.htm:19]' % pretax), _r('operating_income', -54100000, 'OperatingIncomeLoss=-54100000 [R4.htm:16]'),
            _r('interest_expense', 83900000, ie_nodes), ii, oi_row]


def _run(rows):
    o = [r for r in resolve_all.apply_interest_split_step(rows) if r['data_point'] == 'other_income_expense_net'][0]
    badge = registry.badge_for('other_income_expense_net', 'general', dict(decision=o['status'], flags=o['flags'], nodes=o['nodes']))
    return o, badge


def _line(**kw):
    base = dict(value=63400000, nodes=LINE, status='mapped', flags='roles;combined:interest income', why="'Interest and other income, net' holds interest income")
    base.update(kw)
    return _r('other_income_expense_net', base.pop('value'), base.pop('nodes'), **base)


def test_panw_fy2019_already_split_line_takes_the_split_badge():
    oi = _r('other_income_expense_net', -6400000, LINE + '; -InterestIncomeOther=69800000.0000 [NOTE]', status='component_sum',
            flags='roles;interest_split;filing_read;derived:sum(printed nonoperating lines) (interest_split)')
    o, badge = _run(_rows(oi))
    assert o['value'] == D(-6400000) and badge == SPLIT, (o, badge)


def test_panw_fy2019_combined_line_with_a_split_is_served_ex_interest():
    for line in (_line(), _line(value=None, status='combined', flags='roles', why="'Interest and other income, net' holds interest")):
        o, badge = _run(_rows(line))
        assert o['value'] == D(-6400000) and o['status'] == 'component_sum' and badge == SPLIT, (o, badge)
        assert o['nodes'] == 'OtherNonoperatingIncomeExpenseNet=63400000.0000 [R4.htm:18]; -InterestIncomeOther=69800000 [NOTE]'


def test_no_split_keeps_the_printed_line_with_the_combined_badge():
    o, badge = _run(_rows(_line(), ii_status='not_presented'))
    assert o['value'] == D(63400000) and o['status'] == 'mapped' and badge == COMBINED, (o, badge)


def test_a_split_that_does_not_tie_keeps_the_printed_line():
    o, badge = _run(_rows(_line(), pretax=-60000000))
    assert o['value'] == D(63400000) and badge == COMBINED, (o, badge)


def test_interest_expense_only_in_a_note_and_a_reviewed_read_keep_the_line():
    o, badge = _run(_rows(_line(), ie_nodes='InterestExpense=83900000 [NOTE]'))
    assert o['value'] == D(63400000) and badge == COMBINED
    o, badge = _run(_rows(_line(flags='roles;filing_read;combined:interest income')))
    assert o['value'] == D(63400000) and badge == COMBINED


def _filing(extra=()):
    lines = [('IS', 'Revenues', 'Total revenue', 2899600000), *extra, ('IS', 'OtherNonoperatingIncomeExpenseNet', 'Other income, net', 63400000)]
    return dict(a=ACC, cik='0001327567', p='2019-07-31', face=lines)


def test_without_interest_in_the_label_the_face_must_not_print_the_interest_income(monkeypatch):
    monkeypatch.setattr(resolve_all, 'parse', lambda f: (f['face'], {}))
    monkeypatch.setattr(resolve_all, 'face', lambda L, st: [dict(tag=t, val=D(v)) for s, t, lb, v in L if s == st])
    line = lambda why="'Other income, net' is one line": _line(why=why)
    for extra, want in (((), D(-6400000)), ((('IS', 'InterestIncomeOther', 'Investment income', 69800000),), D(63400000)),
                        ((('IS', 'RevenueFromRelatedParties', 'Investment income', 69800000),), D(63400000))):
        rows = resolve_all.apply_interest_split_step(_rows(line()), [_filing(extra)])
        assert rows[-1]['value'] == want, (extra, rows[-1])
    # HUM FY2015: the single band line is not an other-income line at all
    rows = resolve_all.apply_interest_split_step(_rows(line("'Gain on sale of business' is one line")), [_filing()])
    assert rows[-1]['value'] == D(63400000)
    # no face to read and no 'interest' in the label: kept
    assert resolve_all.apply_interest_split_step(_rows(line()))[-1]['value'] == D(63400000)


def test_committed_rows_with_the_earlier_combined_flag_still_badge():
    assert registry.badge_for('other_income_expense_net', 'general',
                              dict(decision='mapped', flags='combined:interest income', nodes=LINE)) == COMBINED
    # the split step is never picked for a row that does not flag it
    assert registry.badge_for('other_income_expense_net', 'general',
                              dict(decision='component_sum', flags='', nodes=LINE)) == 'derived:sum(printed nonoperating lines)'
