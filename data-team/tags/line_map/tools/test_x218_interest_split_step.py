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


# X245: the calculation group reconciling the printed line (interest income 69.8, FX -3.5, other -2.9 = 63.4)
def _breakdown(line, ii, rest, tag='OtherNonoperatingIncomeExpenseNet', el='InterestIncomeOther'):
    return '~'.join(f'1|{tag}|{child}|1|{line}|{v}' for child, v in ((el, ii), ('OtherNonoperatingIncomeMiscellaneous', rest)))


FILED = [dict(a=ACC, cik='0001327567', p='2019-07-31', lines='', calc='', iicalc=_breakdown(63400000, 69800000, -6400000))]


def _run(rows):
    o = [r for r in resolve_all.apply_interest_split_step(rows, FILED) if r['data_point'] == 'other_income_expense_net'][0]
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
    return dict(a=ACC, cik='0001327567', p='2019-07-31', face=lines, iicalc=FILED[0]['iicalc'])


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


def test_wms_fy2026_amount_also_tagged_interest_and_other_is_not_split(monkeypatch):
    """WMS FY2026 (0001604028-26-000019; Ritwik 2026-12-26): face line 'Interest income and other, net' 34,455,000; interest_income 25,000,000
    (InterestIncomeOther, NOTE) is the same fact as InterestAndOtherIncome, a round figure under the note label 'Interest and Other Income'.
    pretax 559,788,000 - OI 619,202,000 + IE 93,869,000 - II 25,000,000 ties to 9,455,000, but nothing shows the 25.0M is interest only:
    the printed line stays, badged combined. Without the notefacts guard the step splits it (mutation)."""
    acc = '0001604028-26-000019'
    mk = lambda dp, v, nodes, status='mapped', flags='roles': dict(ticker='WMS', cik='0001604028', accession=acc, period_end='2026-03-31', data_point=dp,
                                                                  status=status, value=D(v), nodes=nodes, why='', flags=flags, column='own')
    line = 'OtherNonoperatingIncomeExpense=34455000 [R5.htm:11]'
    rows = [mk('income_before_tax', 559788000, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments=559788000 [R5.htm:12]'),
            mk('operating_income', 619202000, 'OperatingIncomeLoss=619202000 [R5.htm:8]'), mk('interest_expense', 93869000, 'InterestIncomeExpenseNonoperatingNet=-93869000 [R5.htm:10]'),
            mk('interest_income', 25000000, 'InterestIncomeOther=25000000 [NOTE]'),
            mk('other_income_expense_net', 34455000, line, flags="roles;combined:interest income")]
    rows[-1]['why'] = "the only printed line is the combined line 'Interest income and other, net'"
    import copy
    filed = [dict(a=acc, cik='0001604028', p='2026-03-31', lines='', calc='', iicalc=_breakdown(34455000, 25000000, 9455000, 'OtherNonoperatingIncomeExpense'))]
    # without the combined-element fact the split goes ahead (control: the ordinary case)
    o = resolve_all.apply_interest_split_step(copy.deepcopy(rows), filed, {acc: 'InterestIncomeOther|4|25000000.0000'})[-1]
    assert o['value'] == D(9455000) and o['status'] == 'component_sum', o
    nf = {acc: 'InterestIncomeOther|4|25000000.0000~InterestAndOtherIncome|4|25000000.0000'}
    o = resolve_all.apply_interest_split_step(copy.deepcopy(rows), filed, nf)[-1]
    assert o['value'] == D(34455000) and o['status'] == 'mapped' and COMBINED in o['flags'], o
