"""Resolver rule X145 (Stage 3 Resolve, 2026-12-05): a roles.csv fallback=Y line must also fit the role by its own label.
Fixture: Citigroup FY2020 10-K (0000831001-21-000042) income statement R2.htm, lines 1-32 exactly as the FSN store holds them (DATA-INFERRED
from fsn.line / fsn.value; the filing's R2.htm:22 prints 'Total provisions for credit losses and for benefits and claims' = 17,495M, tagged
CostOfRevenue by the filer: a mistag, Tag Expert ruling X144 finding). Before the guard the fallback served 17,495M as cost_of_revenue.
Run: python3 -m pytest data-team/tags/line_map/tools/test_x145_fallback_label.py. Mutation-checked: with fallback_label_misfit returning
None (or the roles.csv cost_of_revenue label columns blank) the C tests fail."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

C_IS = 'IS|2|1|RevenuesAbstract|0|0|terseLabel|Revenues|~IS|2|2|InterestAndDividendIncomeOperating|0|0|terseLabel|Interest revenue|58089000000.0000~IS|2|3|InterestExpense|0|0|terseLabel|Interest expense|14541000000.0000~IS|2|4|InterestIncomeExpenseNet|0|0|totalLabel|Net interest revenue|43548000000.0000~IS|2|5|InvestmentBankingAdvisoryBrokerageAndUnderwritingFeesAndCommissions|0|0|terseLabel|Commissions and fees|11385000000.0000~IS|2|6|PrincipalTransactionsRevenue|0|0|terseLabel|Principal transactions|13885000000.0000~IS|2|7|AdministrationAndOtherFiduciaryFees|0|0|terseLabel|Administration and other fiduciary fees|3472000000.0000~IS|2|8|MarketableSecuritiesRealizedGainLossExcludingOtherThanTemporaryImpairments|0|0|terseLabel|Realized gains on sales of investments, net|1756000000.0000~IS|2|9|OtherThanTemporaryImpairmentLossesInvestmentsAbstract|0|0|terseLabel|Impairment losses on investments:|~IS|2|10|ImpairmentOfInvestmentsAndEquityMethodInvestmentOtherThanTemporaryImpairment|0|1|negatedTerseLabel|Impairment losses on investments and other assets|165000000.0000~IS|2|11|DebtSecuritiesAvailableForSaleChangeInPresentValueExpenseReversal|0|1|negatedTerseLabel|Provision for credit losses on AFS debt securities|3000000.0000~IS|2|12|OtherthanTemporaryImpairmentLossesInvestmentsPortionRecognizedinEarningsNetEquityMethodInvestmentOtherthanTemporaryImpairmentAndInvestmentImpairmentMeasurementAlternative|0|1|negatedTotalLabel|Net impairment losses recognized in earnings|168000000.0000~IS|2|13|OtherNonoperatingIncomeExpense|0|0|terseLabel|Other revenue|420000000.0000~IS|2|14|NoninterestIncome|0|0|totalLabel|Total non-interest revenues|30750000000.0000~IS|2|15|Revenues|0|0|totalLabel|Total revenues, net of interest expense|74298000000.0000~IS|2|16|ProvisionForLoanLeaseAndOtherLossesAbstract|0|0|terseLabel|Provisions for credit losses and for benefits and claims|~IS|2|17|ProvisionForLoanLossesExpensed|0|0|terseLabel|Provision for credit losses on loans|15922000000.0000~IS|2|18|DebtSecuritiesHeldToMaturityCreditLossExpenseReversal|0|0|terseLabel|Provision for credit losses on held-to-maturity (HTM) debt securities|7000000.0000~IS|2|19|FinancingReceivableOtherAssetsCreditLossExpenseReversal|0|0|terseLabel|Provision for credit losses on other assets|7000000.0000~IS|2|20|PolicyholderBenefitsAndClaimsIncurredNet|0|0|terseLabel|Policyholder benefits and claims|113000000.0000~IS|2|21|OffBalanceSheetCreditLossLiabilityCreditLossExpenseReversal|0|0|terseLabel|Provision for credit losses on unfunded lending commitments|1446000000.0000~IS|2|22|CostOfRevenue|0|0|totalLabel|Total provisions for credit losses and for benefits and claims|17495000000.0000~IS|2|23|OperatingExpensesAbstract|0|0|terseLabel|Operating expenses|~IS|2|24|LaborAndRelatedExpense|0|0|terseLabel|Compensation and benefits|22214000000.0000~IS|2|25|OccupancyNet|0|0|terseLabel|Premises and equipment|2333000000.0000~IS|2|26|CommunicationsAndInformationTechnology|0|0|terseLabel|Technology/communication|7383000000.0000~IS|2|27|MarketingAndAdvertisingExpense|0|0|terseLabel|Advertising and marketing|1217000000.0000~IS|2|28|OtherNoninterestExpense|0|0|terseLabel|Other operating|10024000000.0000~IS|2|29|NoninterestExpense|0|0|totalLabel|Total operating expenses|43171000000.0000~IS|2|30|IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest|0|0|totalLabel|Income from continuing operations before income taxes|13632000000.0000~IS|2|31|IncomeTaxExpenseBenefit|0|0|terseLabel|Provision for income taxes|2525000000.0000~IS|2|32|IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest|0|0|totalLabel|Income from continuing operations|11107000000.0000'
ACC = '0000831001-21-000042'


def _filing(lines):
    return dict(cik='0000831001', a=ACC, p='2020-12-31', fd='2021-02-26', lines=lines, calc='')


def _cor(rows):
    return next(r for r in rows if r['data_point'] == 'cost_of_revenue')


def _run(lines):
    return resolve_all.run([_filing(lines)], {}, {'0000831001': 'C'}, {})


def test_c_mistagged_provisions_line_is_not_served_as_cost_of_revenue():
    cor = _cor(_run(C_IS))
    assert cor['status'] == 'no_role' and cor['value'] is None, cor
    assert 'fallback_label_rejected' in cor['flags'].split(';')
    assert 'X145 fallback rejected' in cor['why'] and 'R2.htm:22' in cor['why'] and 'CostOfRevenue' in cor['why']


def test_the_same_element_on_a_cost_line_still_serves_the_fallback():
    lines = C_IS.replace('Total provisions for credit losses and for benefits and claims', 'Total cost of revenue')
    cor = _cor(_run(lines))
    assert (cor['status'], cor['value'], cor['source']) == ('mapped', D('17495000000'), 'core_fallback'), cor
    assert 'fallback_label_rejected' not in (cor['flags'] or '')


def test_rejected_fallback_blocks_the_comparative_fill_from_the_same_line():
    rows = _run(C_IS)
    prior = dict(ticker='C', cik='0000831001', accession='0000831001-20-000031', period_end='2018-12-31', data_point='cost_of_revenue',
                 status='not_presented', tags='', value=None, r_page='', nodes='', why='x', source='core', calc_check='', flags='', column='own')
    resolve_all.EXT['cf'] = {(prior['accession'], 'cost_of_revenue'): dict(accession=ACC, value='7568000000', tag='CostOfRevenue', loc='R2.htm:22', window='FY-2')}
    try:
        out = resolve_all.fill_printed_zero_and_comparative(rows + [prior], {})
    finally:
        resolve_all.EXT.pop('cf', None)
    assert next(r for r in out if r is prior or r['period_end'] == '2018-12-31')['status'] == 'not_presented'


def test_roles_csv_label_columns_exist_only_where_ruled():
    ruled = {r['data_point'] for r in resolve_all.ROLES if r.get('fallback_label') or r.get('fallback_label_not')}
    assert ruled == {'cost_of_revenue'}
