"""X250 (2026-12-26): a line in the revenue section, or added into total revenue by the filer's calc, never serves
other_income_expense_net. Fixture: CACC FY2015 10-K 0000885550-16-000083 R4 (FILING-CHECKED): 'Other Income' 46.6 is a line of
'Total revenue' 825.3; it was served as other income.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x250_revenue_line.py. Mutation-checked: dropping the pass body, the
section test or the calc test each fails a case."""
import os, sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all  # noqa: E402
import resolve_is  # noqa: E402

ACC = '0000885550-16-000083'


def _filing(rows, calc=''):
    return dict(a=ACC, cik='0000885550', p='2015-12-31', calc=calc,
                lines='~'.join(f'IS|4|{ln}|{tag}|0|0||{lb}|{v}' for ln, tag, lb, v in rows))


CACC = [(1, 'RevenuesAbstract', 'Revenues', ''), (2, 'FinancialServicesRevenue', 'Finance charges', 730500000), (3, 'PremiumsEarnedNet', 'Premiums earned', 48200000),
        (4, 'OtherIncome', 'Other Income', 46600000), (5, 'Revenues', 'Total revenue', 825300000), (14, 'CostsAndExpenses', 'Total costs and expenses', 350800000),
        (15, 'IncomeLossFromContinuingOperationsBeforeIncomeTaxes', 'Income before provision for income taxes', 474500000)]


def _row(nodes, status='mapped', flags='roles;presented_within_expenses'):
    return dict(data_point='other_income_expense_net', accession=ACC, status=status, value=D(46600000), nodes=nodes, why='', flags=flags, column='own')


def _run(row, filing):
    return resolve_all.apply_revenue_line_step([row], [filing])[0]


def test_cacc_other_income_inside_total_revenue_is_not_served():
    o = _run(_row('OtherIncome=46600000.0000 [R4.htm:4]'), _filing(CACC))
    assert o['status'] == 'not_presented' and o['value'] is None and 'revenue_line' in o['flags'], o


def test_calc_parent_is_enough_when_the_line_is_printed_after_the_total():
    rows = [r for r in CACC if r[1] != 'OtherIncome'] + [(6, 'OtherIncome', 'Other Income', 46600000)]
    calc = '1|Revenues|OtherIncome|1~1|Revenues|PremiumsEarnedNet|1'
    assert (4, 6) in resolve_is.revenue_lines(*resolve_all.parse(_filing(rows, calc)))
    assert (4, 6) not in resolve_is.revenue_lines(*resolve_all.parse(_filing(rows)))


def test_a_nonoperating_line_and_a_total_holding_other_income_are_untouched():
    below = CACC[:5] + [(14, 'OtherNonoperatingIncomeExpense', 'Other income, net', 5000000)] + CACC[6:]
    o = _run(_row('OtherNonoperatingIncomeExpense=5000000.0000 [R4.htm:14]', flags='roles'), _filing(below))
    assert o['status'] == 'mapped' and o['value'] == D(46600000), o
    cvx = [r if r[1] != 'Revenues' else (5, 'Revenues', 'Total revenues and other income', 825300000) for r in CACC]
    assert resolve_is.revenue_lines(*resolve_all.parse(_filing(cvx))) == set()


def test_a_total_reprinted_below_the_expenses_does_not_make_them_revenue():
    rows = [(1, 'RevenuesAbstract', 'REVENUE:', ''), (2, 'OtherIncome', 'Other revenue', 5), (3, 'CostsAndExpensesAbstract', 'EXPENSES:', ''),
            (4, 'GeneralAndAdministrativeExpense', 'General and Administrative Expense', 29), (9, 'Revenues', 'Total revenue', 286)]
    assert resolve_is.revenue_lines(*resolve_all.parse(_filing(rows))) == {(4, 1), (4, 2)}


def test_a_sum_with_one_revenue_part_is_held():
    nodes = 'OtherIncome=46600000.0000 [R4.htm:4]; OtherNonoperatingIncomeExpense=1.0000 [R4.htm:14]'
    o = _run(_row(nodes, status='component_sum'), _filing(CACC))
    assert o['status'] == 'no_role' and o['value'] is None, o


def test_a_reviewed_filing_read_is_not_overwritten():
    o = _run(_row('OtherIncome=46600000.0000 [R4.htm:4]', flags='roles;filing_read'), _filing(CACC))
    assert o['status'] == 'mapped', o
