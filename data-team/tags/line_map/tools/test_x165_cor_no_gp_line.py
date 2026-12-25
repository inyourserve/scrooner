"""X165 (resolver .107): with no GrossProfit line printed, cost_of_revenue includes every printed cost-of-services / cost-of-revenue line of the
cost block, including a rent or occupancy line LABELLED as cost of services (registry option 3; Dhairya ruling 2026-12-25). PNTG (The Pennant
Group, CIK 1766400): 'Cost of services' + 'Rent-cost of services' (OperatingLeaseExpense; the dash is blanked in the extract).
Fixture x165_pntg_real_extract_fixture.json: the REAL income-statement face lines and calc arcs of the 10-Ks 0001766400-20-000034 (FY2019, R4) and
0001766400-21-000037 (FY2020), read from fsn.* with the standard extract SQL (extract.sql via standard_run.py), trimmed to the IS statement.
Expected FY2019 293,916K = 258,941 + 34,975; FY2020 336,065K = 296,874 + 39,191. (FY2018 243,620K = 212,421 + 31,199 and served gross profit 42,438K
come from the later-filing column of the same lines; end to end in the CHANGELOG row.)
Mutation check: with cos_nature_inner returning False the first two tests fail."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve

FX = {f['a']: f for f in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x165_pntg_real_extract_fixture.json')))}


def _cor(a): return resolve.resolve(FX[a])[0]['cost_of_revenue']


def test_rent_cost_of_services_joins_cost_of_revenue_fy2019():
    r = _cor('0001766400-20-000034')
    assert D(r['value']) == D(293916000) and r['status'] == 'component_sum' and 'OperatingLeaseExpense' in r['tags']


def test_rent_cost_of_services_joins_cost_of_revenue_fy2020():
    assert D(_cor('0001766400-21-000037')['value']) == D(336065000)


def test_g_and_a_and_d_and_a_never_join():
    for a in FX:
        t = _cor(a)['tags'].split('+')
        assert t == ['CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization', 'OperatingLeaseExpense']


def test_label_guard_counterexamples():
    n = resolve.cos_nature_inner
    assert n('OperatingLeaseExpense', 'Rentcost of services (Note 13)') and n('X', 'Rent - cost of revenue')
    assert not n('SellingGeneralAndAdministrativeExpense', 'Selling, general and administrative (excluding cost of services)')
    assert not n('CostsAndExpenses', 'Total costs and expenses') and not n('X', 'Total cost of services')
    assert not n('DepreciationAndAmortization', 'Depreciation and amortization related to cost of services')
    assert not n('GeneralAndAdministrativeExpense', 'General and administrative') and not n('X', 'Operating expenses, net of cost of revenue')
