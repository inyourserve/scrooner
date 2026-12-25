"""X225 (X198 tie, resolver .next): the one-vintage bridge move (apply_bridge_vintage) accepts a later column whose opex ties to gross profit
(or revenue - cost) and operating income only after adding back the face lines that are OI calc children but neither the top line, cost of
revenue nor an opex part (equity income, a gain printed below the opex total): GP - opex +- other operating items = OI. Without it, the
X222-X224 opex perimeter (equity income and below-total lines are never opex, REIT opex = printed total expenses) made the later column fail the
tie, the year stayed on the own filing and X199 flagged a mixed vintage (EXR FY2016/17, DAR FY2017, HRL FY2023: the old, later-vintage values were right).
Fixture x225_bridge_fixture.json: REAL later-10-K IS faces, calc arcs and the company-facts column of the year (FSN extract runs 47572310765,
47624167347, 47631719505): EXR 0001628280-19-001968 (FY2016 column) and -20-002202 (FY2017), DAR 0000916540-20-000007 (FY2017),
HRL 0000048465-25-000059 (FY2023), ACM 0001104659-23-118329 (FY2021). Mutation check: with bridge_other_op_adj returning (0, []) the tie tests fail.
Not covered: the end-to-end move of every cell (needs a resolver run on the extracts)."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import resolve_all as RA, resolve_is
from resolve import children, tol

FX = {f['a']: f for f in json.load(open(os.path.join(HERE, 'x225_bridge_fixture.json')))}


def _col(a, drop_arc_child=None):
    f = FX[a]; notes = {(t, 4): D(v[0]) for t, v in f['facts'].items() if len(v) == 1}
    L, arcs = resolve_is.parse(dict(f))
    if drop_arc_child:   # negative case: the printed line is not a calc child of OI
        arcs = {p: {g: [x for x in ch if x[0] != drop_arc_child] for g, ch in grp.items()} for p, grp in arcs.items()}
    lines = [dict(l, val=notes.get((l['tag'], 4))) for l in L if l['st'] == 'IS']
    onf = {l['tag']: l for l in resolve_is.face(lines, 'IS') if l['val'] is not None}
    return onf, arcs


def _ties(onf, arcs, top, v, covered):
    oi = onf['OperatingIncomeLoss']['val']
    adj, items = RA.bridge_other_op_adj(onf, arcs, 'OperatingIncomeLoss', covered)
    return adj != 0 and abs(top - v + adj - oi) <= tol(top, v, oi, adj), adj, items


def test_exr_reit_total_expenses_ties_with_the_gain_inside_oi_fy2016_and_fy2017():
    for a, adj_ in (('0001628280-19-001968', 8465000), ('0001628280-20-002202', 112789000)):
        onf, arcs = _col(a)
        rev, v = onf['Revenues']['val'], onf['CostsAndExpenses']['val']
        assert abs(rev - v - onf['OperatingIncomeLoss']['val']) > tol(rev, v)   # the plain tie fails: the gain is inside OI
        ok, adj, items = _ties(onf, arcs, rev, v, {'Revenues', 'CostsAndExpenses'})
        assert ok and adj == D(adj_) and len(items) == 1   # the gain, once; the total and the revenue are covered


def test_dar_equity_income_in_the_cost_block_fy2017():
    onf, arcs = _col('0000916540-20-000007')
    top = onf['RevenueFromContractWithCustomerExcludingAssessedTax']['val'] - onf['CostOfGoodsAndServicesSold']['val']
    v = onf['CostsAndExpenses']['val'] - onf['CostOfGoodsAndServicesSold']['val']   # opex = total - cost of revenue = 645,365K
    ok, adj, items = _ties(onf, arcs, top, v, {'RevenueFromContractWithCustomerExcludingAssessedTax', 'CostOfGoodsAndServicesSold', 'CostsAndExpenses'})
    assert ok and items == ['EquityInIncomeLossfromSubsidiarybeforeTax'] and adj == D(28239000)


def test_hrl_equity_income_fy2023_with_gross_profit_top_line():
    onf, arcs = _col('0000048465-25-000059')
    v = onf['SellingGeneralAndAdministrativeExpense']['val'] + onf['GoodwillAndIntangibleAssetImpairment']['val']
    ok, adj, items = _ties(onf, arcs, onf['GrossProfit']['val'], v, {'GrossProfit', 'SellingGeneralAndAdministrativeExpense', 'GoodwillAndIntangibleAssetImpairment'})
    assert ok and items == ['IncomeLossFromEquityMethodInvestments']


def test_a_printed_line_that_is_not_an_oi_calc_child_is_refused():   # negative: the EXR gain would tie, but with no calc arc to OI it is no item
    onf, arcs = _col('0001628280-19-001968', drop_arc_child='GainsLossesOnRealEstateTransactionsandEarnOutFromPriorAcquisitionandSaleofOtherAssets')
    rev, v = onf['Revenues']['val'], onf['CostsAndExpenses']['val']
    ok, adj, items = _ties(onf, arcs, rev, v, {'Revenues', 'CostsAndExpenses'})
    assert not ok and adj == 0 and items == []


def test_band_perimeters_of_the_later_columns_acm_and_hrl():
    # ACM FY2021 later column: other income 10,883K and interest income 6,720K are separate lines (the own 10-K prints their sum 17,603K as 'Other income');
    # HRL FY2023: interest income is the pure 'Interest Income' line 23,501K (the own 10-K prints the combined 'Interest and Investment Income' 14,828K).
    for a, want in (('0001104659-23-118329', {'other_income_expense_net': D(10883000), 'interest_income': D(6720000)}), ('0000048465-25-000059', {'interest_income': D(23501000)})):
        f = FX[a]; notes = {(t, 4): D(v[0]) for t, v in f['facts'].items() if len(v) == 1}
        L, arcs = resolve_is.parse(dict(f)); lines = [dict(l, val=notes.get((l['tag'], 4))) for l in L if l['st'] == 'IS']
        col = '~'.join('|'.join(['IS', str(l['rep']), str(l['ln']), l['tag'], str(int(l['custom'])), str(int(l['neg'])), l['prole'], l['lb'], '' if l['val'] is None else str(l['val'])]) for l in lines)
        res = resolve_is.resolve_band(*resolve_is.parse(dict(f, lines=col)), notes)
        for dp, v in want.items():
            assert res[dp]['value'] is not None and abs(D(res[dp]['value'])) == v


# ---- X226 (Dhairya ruling 2026-12-25): AMT 'TV Azteca, net' is interest on the note receivable: interest_income at its net sign, never in interest_expense.
# FILING-CHECKED: SEC R4 of 0001053507-21-000026 prints 'Interest expense, TV Azteca, net' (0.1) beside 'Interest income' 54.7 and 'Interest expense' (825.5) for FY2018;
# the FY2019 10-K (0001053507-20-000028) prints the same line as 'Interest (expense) income, TV Azteca, net'. Same perimeter in both: IE 825.5M, II 54.6M.
def _amt_band(fixture):
    f = json.load(open(os.path.join(HERE, fixture)))
    notes = {(t, 4): D(v[0]) for t, v in f['facts'].items() if len(v) == 1}
    L, arcs = resolve_is.parse(dict(f)); lines = [dict(l, val=notes.get((l['tag'], 4))) for l in L if l['st'] == 'IS']
    col = '~'.join('|'.join(['IS', str(l['rep']), str(l['ln']), l['tag'], str(int(l['custom'])), str(int(l['neg'])), l['prole'], l['lb'], '' if l['val'] is None else str(l['val'])]) for l in lines)
    return resolve_is.resolve_band(*resolve_is.parse(dict(f, lines=col)), notes)


def test_amt_tv_azteca_net_line_is_interest_income_not_interest_expense_in_both_filings():
    for fx in ('x226_amt_fixture.json', 'x226_amt_fy2019_10k_fixture.json'):
        res = _amt_band(fx)
        assert D(res['interest_expense']['value']) == D(825500000)
        assert D(res['interest_income']['value']) == D(54600000) and 'InterestIncomeExpenseNonoperatingNet' in res['interest_income']['tags']


def test_counterparty_net_label_rule_does_not_catch_plain_net_interest_lines():
    m = resolve_is.COUNTERPARTY_NET_LB.match
    assert m('Interest expense, TV Azteca, net') and m('Interest (expense) income, TV Azteca')
    assert not any(m(x) for x in ('Interest expense, net', 'Interest (expense) income, net', 'Interest expense, net of capitalized interest', 'Interest income, net'))
