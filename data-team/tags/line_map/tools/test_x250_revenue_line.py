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


def test_band_of_only_interest_lines_derives_zero_once_the_revenue_line_is_gone():
    """SXC FY2015 10-K 0001628280-16-011369 R2: 'Other income, net' 11.4 is inside 'Total revenues' 1,362.7; operating income
    79.8, interest expense, net 56.7, pretax 23.1. The registry identity gives 0 (derived), not a blank."""
    pt_tag = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest'
    sxc = [(1, 'RevenuesAbstract', 'Revenues', ''), (2, 'SalesRevenueNet', 'Sales and other operating revenue', 1351300000),
           (3, 'OtherOperatingIncomeExpenseNet', 'Other income, net', 11400000), (4, 'Revenues', 'Total revenues', 1362700000),
           (10, 'CostsAndExpenses', 'Total costs and operating expenses', 1282900000), (11, 'OperatingIncomeLoss', 'Operating income (loss)', 79800000),
           (12, 'InterestExpense', 'Interest expense, net', 56700000), (13, pt_tag, '(Loss) income before income tax expense', 23100000)]

    def end(dp, tag, v, ln):
        return dict(data_point=dp, accession=ACC, status='mapped', value=D(v), nodes=f'{tag}={v} [R4.htm:{ln}]', why='', flags='', column='own')

    other = _row('OtherOperatingIncomeExpenseNet=11400000.0000 [R4.htm:3]')
    other['value'] = D(11400000)
    rows = [end('operating_income', 'OperatingIncomeLoss', 79800000, 11), end('income_before_tax', pt_tag, 23100000, 13), other]
    o = resolve_all.apply_revenue_line_step(rows, [_filing(sxc)])[2]
    assert o['status'] == 'component_sum' and o['value'] == 0 and 'revenue_line' in o['flags'], o


def test_a_profit_element_labelled_total_revenues_is_not_a_revenue_total():
    """NXDT FY2024 10-K 0001356115-25-000003 R5 (FILING-CHECKED): the filer labels ProfitLoss -56,573 'Total Revenues'; the
    gains and losses its calc adds into pretax income are not revenue."""
    nxdt = [(1, 'RevenuesAbstract', 'Revenues', ''), (12, 'Revenues', 'Total revenues', 83222000),
            (24, 'CostsAndExpenses', 'Total expenses', 87373000), (25, 'OperatingIncomeLoss', 'Operating income (loss)', -4151000),
            (29, 'RealizedInvestmentGainsLosses', 'Realized gains (losses)', -21479000),
            (30, 'IncomeLossAttributableToParent', 'Net income (loss) before income taxes', -55201000),
            (32, 'ProfitLoss', 'Total Revenues', -56573000)]
    calc = '5|ProfitLoss|IncomeLossAttributableToParent|1~5|IncomeLossAttributableToParent|RealizedInvestmentGainsLosses|1'
    revenue = resolve_is.revenue_lines(*resolve_all.parse(_filing(nxdt, calc)))
    assert (4, 29) not in revenue and (4, 30) not in revenue, revenue
