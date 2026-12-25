"""X221 (resolver .next): with no GrossProfit line printed, cost_of_revenue includes every printed cost-of-services / cost-of-revenue line of the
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


# ---- X221 v2 / X222: ENSG (divestiture, litigation lines inside the cost block) and MUSA (other operating item below the opex total)
# Fixture x165_ensg_musa_real_extract_fixture.json: real IS faces of ENSG 0001125376-17-000013 (FY2016), 0001125376-18-000028 (FY2017) and
# MUSA 0001573516-18-000010 (FY2017), cut from the standard extract run 47624167347 (extract.sql). Filing-checked values (Dhairya 2026-12-25):
# MUSA FY2017 opex 774,795K = 'Total operating expenses' 12,539,410 - cost of revenue 11,764,615; 'Loss on sale of assets' -3,950 is below the total.
FX2 = {f['a']: f for f in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x165_ensg_musa_real_extract_fixture.json')))}


def _dp(a, k): return resolve.resolve(FX2[a])[0][k]


def test_divestiture_and_litigation_lines_stay_out_of_cost_of_revenue_ensg():
    r = _dp('0001125376-18-000028', 'cost_of_revenue')   # FY2017 own face: 1,497,703 cost of services + 131,919 rent; not the 2,321 divestiture loss nor the -11,000 charge
    assert D(r['value']) == D(1629622000) and 'BusinessExitCosts1' not in r['tags'] and 'GainLossRelatedToLitigationSettlement' not in r['tags']
    assert D(_dp('0001125376-17-000013', 'cost_of_revenue')['value']) == D(1466395000)
    assert D(_dp('0001125376-17-000013', 'operating_expenses')['value']) == D(96622000)


def test_other_operating_item_below_the_opex_total_is_not_opex_musa():
    r = _dp('0001573516-18-000010', 'operating_expenses')
    assert D(r['value']) == D(774795000) and 'GainLossOnSaleOfPropertyPlantEquipment' not in r['tags'] and 'X222' in r['path']
    assert D(_dp('0001573516-18-000010', 'cost_of_revenue')['value']) == D(11764615000)


# ---- X222 fix (calc child of the total is not 'below'), X223 (D&A tag, equity income) and X224 (equity-REIT template)
# Fixture x167_real_extract_fixture.json: real IS faces cut from the standard extract run 47624167347 / 47617071832 / 47572310765 / 47562036268.
# Filing-checked expected values (.runs/x166-verify.csv): GLPI FY2022 opex 281,770K; WES FY2016 opex 685,887K; EXC FY2025 opex 10,446K;
# CEG 0001868275-23-000014: cost of revenue = purchased power and fuel 17,457M + 5M (affiliates), opex 23,946M - 17,462M = 6,484M;
# VMRK FY2021 / ESS FY2020: equity-REIT template, cost of revenue and gross profit not in template, opex = printed 'Total expenses'.
FX3 = {f['a']: f for f in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x167_real_extract_fixture.json')))}


def _r(a): return resolve.resolve(FX3[a])[0]


def test_glpi_calc_child_printed_after_oi_stays_in_opex():
    assert D(_r('0001575965-23-000007')['operating_expenses']['value']) == D(281770000)


def test_wes_equity_income_is_never_opex():
    assert D(_r('0001423902-17-000012')['operating_expenses']['value']) == D(685887000)


def test_da_line_tagged_cost_of_goods_da_is_not_cost_of_revenue_exc_ceg():
    assert D(_r('0001109357-26-000018')['operating_expenses']['value']) == D(10446000000) and 'cost_of_revenue' not in _r('0001109357-26-000018')
    d = _r('0001868275-23-000014')
    assert D(d['cost_of_revenue']['value']) == D(17462000000) and D(d['operating_expenses']['value']) == D(6484000000)


def test_equity_reit_template_vmrk_ess():
    for a, tot in (('0001564590-22-005566', 1843570000), ('0000920522-21-000015', 1069274000)):
        d = _r(a)
        assert d['cost_of_revenue']['status'] == 'not_in_template' and d['gross_profit']['status'] == 'not_in_template'
        assert D(d['operating_expenses']['value']) == D(tot)
