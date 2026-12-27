"""X274: a line whose caption names a profit is never revenue. The statements are the filings' own (lines and calc arcs shortened).

MPLX FY2019 10-K 0001552000-20-000007 R2: 'Income from operations' 2,377 was served as revenue; MTD FY2019 10-K 0001037646-20-000005 R2:
'Gross profit' 1,741.2 was served, 'Revenues' 3,008.7 stands above it; MPLX FY2024 0001552000-25-000012: two lease lines (611) were served
as the whole revenue of a statement whose total is 11,933."""
import os
import sys
from decimal import Decimal as D

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_all as ra  # noqa: E402
from resolve import resolve  # noqa: E402
from scrooner_pipeline.common.role_label import names_a_profit  # noqa: E402

PRETAX = 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest'


def filing(lines, calc):
    return dict(a='x', p='2019-12-31', lines='~'.join(f'IS|2|{ln}|{tag}|0|0|terseLabel|{lb}|{v if v is not None else ""}' for ln, tag, lb, v in lines),
                calc='~'.join(f'4|{p}|{c}|{w}' for p, c, w in calc))


MPLX = [(21, 'RevenueFromContractWithCustomerExcludingAssessedTax', 'Service revenue', 7041000000),
        (22, 'RevenuefromContractwithCustomerExcludingAssessedTaxRelatedParties', 'Service revenue - related parties', None),
        (23, 'OperatingLeasesIncomeStatementLeaseRevenue', 'Rental income', 388000000),
        (24, 'OperatingLeaseIncomeStatementLeaseRevenueRelatedParties', 'Rental income - related parties', 1196000000),
        (25, 'IncomeLossFromEquityMethodInvestments', 'Income from equity method investments', 290000000),
        (26, 'OtherOperatingIncome', 'Other income', 12000000),
        (27, 'RelatedPartyTransactionOtherRevenuesFromTransactionsWithRelatedParty', 'Other income - related parties', 114000000),
        (28, 'Revenues', 'Total revenues and other income', 9041000000),
        (38, 'CostsAndExpenses', 'Total costs and expenses', 6664000000),
        (39, 'IncomeLossFromContinuingOperations', 'Income from operations', 2377000000),
        (43, PRETAX, 'Income before income taxes', 1462000000)]
MPLX_CALC = [('IncomeLossFromContinuingOperations', 'Revenues', 1), ('IncomeLossFromContinuingOperations', 'CostsAndExpenses', -1),
             (PRETAX, 'IncomeLossFromContinuingOperations', 1), (PRETAX, 'InterestExpense', -1)]
INT = [(41, 'InterestExpense', 'Interest expense', 915000000)]
MTD = [(7, 'Revenues', 'Revenues', 3008652000), (8, 'CostOfGoodsAndServicesSold', 'Cost of Sales', None), (9, 'GrossProfit', 'Gross profit', 1741211000),
       (10, 'ResearchAndDevelopmentExpense', 'Research and development', 143950000), (16, PRETAX, 'Earnings Before Taxes', 681394000)]
MTD_CALC = [(PRETAX, 'GrossProfit', 1), (PRETAX, 'ResearchAndDevelopmentExpense', -1)]


def test_income_from_operations_is_not_revenue_the_calc_names_the_line():
    out = resolve(filing(sorted(MPLX + INT), MPLX_CALC))[0]
    assert (out['revenue']['tags'], out['revenue']['value']) == ('Revenues', D(9041000000))


def test_gross_profit_is_not_revenue_the_line_above_is():
    assert resolve(filing(MTD, MTD_CALC))[0]['revenue']['value'] == D(3008652000)


def test_two_revenue_lines_above_are_not_guessed():
    two = [(6, 'SalesRevenueServicesNet', 'Service revenues', 5000000)] + MTD
    r = resolve(filing(two, MTD_CALC))[0]['revenue']
    assert (r['status'], r['value']) == ('combined', None) and "'Gross profit'" in r['path']


def test_no_revenue_line_is_held_with_the_reason():
    r = resolve(filing([x for x in MTD if x[1] != 'Revenues'], MTD_CALC))[0]['revenue']
    assert (r['status'], r['value']) == ('combined', None) and 'profit line' in r['path']


def lines(rows): return [dict(st='IS', rep=2, ln=ln, tag=t, lb=lb, val=D(v) if v is not None else None) for ln, t, lb, v in rows]


def test_revenue_above_other_income_is_whole_when_the_valued_lines_tie_to_the_total():
    sl, whole = ra.sales_lines_above(lines(MPLX), 28, D(9041000000))
    assert whole and sum(l['val'] for l in sl) == D(8625000000)


def test_a_part_of_the_revenue_lines_is_never_the_revenue():
    fy24 = [(19, 'RevenueFromContractWithCustomerExcludingAssessedTaxThirdParties', 'Service revenue', None), (22, 'SalesTypeLeaseRevenue', 'Sales-type lease revenue', 136000000),
            (23, 'SalesTypeLeaseRevenueRelatedParties', 'Sales-type lease revenue, related parties', 475000000),
            (24, 'IncomeLossFromEquityMethodInvestments', 'Income from equity method investments', 802000000)]
    sl, whole = ra.sales_lines_above(lines(fy24), 26, D(11933000000))
    assert len(sl) == 2 and not whole


def test_gross_profit_is_not_derived_from_a_depreciation_line():
    def row(dp, st, v, tags): return dict(ticker='T', cik='1', accession='a', period_end='2022-12-31', data_point=dp, status=st, value=v, tags=tags, column='own', flags='')
    rows = [row('revenue', 'mapped', D(11613), 'Revenues'), row('cost_of_revenue', 'mapped', D(1230), 'CostOfGoodsAndServicesSoldDepreciationAndAmortization'),
            row('gross_profit', 'not_presented', None, '')]
    ra.derive_gross_profit(rows)
    assert rows[2]['status'] == 'not_presented'
    rows[1]['tags'] = 'CostOfRevenue'
    ra.derive_gross_profit(rows)
    assert rows[2]['value'] == D(10383)


@pytest.mark.parametrize('label', ['Income from operations', 'Gross profit', '(LOSS) FROM OPERATIONS', 'Net loss', 'Income before income taxes', 'Equity in loss of unconsolidated entities',
                                   'Net increase (decrease) in net assets resulting from operations', 'Operating income before gain on sales of real estate', 'Store operating income'])
def test_profit_captions(label):
    assert names_a_profit(label)


@pytest.mark.parametrize('label', ['Revenues', 'Net sales', 'Total Operating Revenues', 'Total revenues and other income', 'Total income (loss)', 'Total income', 'Total operating income, net',
                                   'Royalty Income', 'Total investment income', 'Total interest income', 'Net interest income', 'Revenues, net of interest expense', 'Sales and other operating revenues',
                                   'Total net revenues', 'Rental income', 'Net revenues before provision for loan losses', 'Total revenue, net of interest expense and before provision'])
def test_revenue_captions_whatever_the_element(label):
    assert not names_a_profit(label)
