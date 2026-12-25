"""PR #4 (fsn_store cf_detector / cf_family_replay lane rules, Verifier 2026-11-08) ported into resolve_cf, 2026-11-15."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from resolve_cf import resolve_cf


def filing(lines):
    # a 5th element True marks an extension (custom) element
    s = '~'.join(f"{x[0]}|2|{i + 1}|{x[1]}|{int(len(x) > 4 and x[4])}|0|terseLabel|{x[2]}|{x[3]}" for i, x in enumerate(lines))
    return dict(cik='1', a='0000000001-26-000001', p='2025-12-31', fd='2026-02-01', lines=s, calc='')


def fin(*lines, div=True):
    head = [('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 100),
            ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing activities', -50)]
    d = [('CF', 'PaymentsOfDividendsCommonStock', 'Dividends paid', 20)] if div else []
    return filing(head + d + list(lines) + [('CF', 'NetCashProvidedByUsedInFinancingActivities', 'Net cash used in financing activities', -40)])


def test_repurchase_including_shares_surrendered_for_tax_is_combined():
    # MCK FY2019 R8:44 PaymentsForRepurchaseOfCommonStock 'Share repurchases, including shares surrendered for tax withholding' 1,639
    b = resolve_cf(fin(('CF', 'PaymentsForRepurchaseOfCommonStock', 'Share repurchases, including shares surrendered for tax withholding', 1639)), {})['share_buybacks']
    assert b['status'] == 'combined' and b['value'] is None and b['flags'] == 'buyback_label_combined'


def test_treasury_stock_and_warrants_line_is_combined():
    # JPM FY2015 R8:43 'Treasury stock and warrants repurchased' 5,616
    b = resolve_cf(fin(('CF', 'PaymentsForRepurchaseOfCommonStock', 'Treasury stock and warrants repurchased', 5616)), {})['share_buybacks']
    assert b['status'] == 'combined' and b['value'] is None


def test_plain_repurchase_line_stays_mapped():
    b = resolve_cf(fin(('CF', 'PaymentsForRepurchaseOfCommonStock', 'Repurchase of common stock', 7258)), {})['share_buybacks']
    assert b['status'] == 'mapped' and b['value'] == 7258


def test_stock_bought_under_equity_plans_is_not_a_buyback():
    # MU FY2014 R7:36 'Cash paid to purchase common stock under equity plans' 76; the same-tag fact is no note fallback
    b = resolve_cf(fin(('CF', 'PaymentsForRepurchaseOfCommonStock', 'Cash paid to purchase common stock under equity plans', 76)), {('PaymentsForRepurchaseOfCommonStock', 4): 76})['share_buybacks']
    assert b['status'] == 'not_presented' and b['value'] is None and b['flags'] == 'buyback_sbc_plan_only'


def test_preferred_only_dividend_line_is_no_common_dividend_even_without_a_preferred_fact():
    # TMUS FY2016 R6:38 PaymentsOfDividends 'Dividends on preferred stock' 55 (no separate preferred-dividend fact in the face set)
    d = resolve_cf(fin(('CF', 'PaymentsOfDividends', 'Dividends on preferred stock', 55), div=False), {})['dividends_paid']
    assert d['status'] == 'not_presented' and d['value'] is None and d['flags'] == 'dividends_preferred_only'


def test_dividends_and_distributions_to_unit_holders_is_combined():
    # AVGO FY2018 R6:36 PaymentsOfDividends 'Dividend and distribution payments' 2,998 (ordinary shares + exchangeable LP units); BXP alike
    d = resolve_cf(fin(('CF', 'PaymentsOfDividends', 'Dividend and distribution payments', 2998), div=False), {})['dividends_paid']
    assert d['status'] == 'combined' and d['value'] is None and d['flags'] == 'dividends_incl_unit_distributions'


def test_reit_distributions_to_stockholders_stay_mapped():
    # WELL 'Cash distributions to stockholders' (no preferred): REIT distributions count
    d = resolve_cf(fin(('CF', 'CashDistributionsToStockholders', 'Cash distributions to stockholders', 900), div=False), {})['dividends_paid']
    assert d['status'] == 'mapped' and d['value'] == 900


def test_declared_but_not_paid_is_never_the_cash_dividend():
    # BXP 'Dividends and distributions declared but not paid': a non-cash disclosure, even under a cash-dividend tag
    d = resolve_cf(fin(('CF', 'PaymentsOfDividends', 'Dividends declared but not paid', 300), div=False), {})['dividends_paid']
    assert d['status'] == 'not_presented' and d['value'] is None


def test_distribution_to_affiliate_is_no_common_dividend():
    # TMUS FY2014 R6:43 PaymentsOfCapitalDistribution 'Distribution to affiliate' 0
    d = resolve_cf(fin(('CF', 'PaymentsOfCapitalDistribution', 'Distribution to affiliate', 0), div=False), {})['dividends_paid']
    assert d['status'] == 'not_presented' and d['value'] is None


# ---- PR #6 bs_derive (Verifier VERIFY-BS-DERIVE-2026-11-08, KMB 10-Q 0000055785-24-000054, 2024-03-31)
import resolve

KMB = [('BS', 'Assets', 'TOTAL ASSETS', 17092), ('BS', 'LiabilitiesCurrent', 'Total Current Liabilities', 6878),
       ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Long-Term Debt', 7161),
       ('BS', 'PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent', 'Noncurrent Employee Benefits', 652),
       ('BS', 'DeferredIncomeTaxLiabilitiesNet', 'Deferred Income Taxes', 395), ('BS', 'OtherLiabilitiesNoncurrent', 'Other Liabilities', 796),
       ('BS', 'RedeemableCommonAndPreferredSecuritiesOfSubsidiaries', 'Redeemable Preferred Securities of Subsidiaries', 26),
       ('BS', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', "Total Stockholders' Equity", 1184),
       ('BS', 'LiabilitiesAndStockholdersEquity', "TOTAL LIABILITIES AND STOCKHOLDERS' EQUITY", 17092)]


def _tl(face):
    f = filing(face)
    kids = [t for _, t, _, _ in face if t not in ('Assets', 'LiabilitiesAndStockholdersEquity')]
    f['calc'] = '~'.join(f"2|LiabilitiesAndStockholdersEquity|{c}|1" for c in kids)
    return resolve.resolve(f)[0].get('total_liabilities')


def test_redeemable_line_after_the_liabilities_is_temporary_equity():
    r = _tl(KMB)
    assert r and r['status'] == 'derived' and r['value'] == 15882


def test_mandatorily_redeemable_is_a_liability_wherever_printed():
    mand = [(s, t, 'Mandatorily redeemable preferred stock', v) if t.startswith('Redeemable') else (s, t, lb, v) for s, t, lb, v in KMB]
    assert _tl(mand)['value'] == 15908


def test_redeemable_line_among_the_liabilities_stays_a_liability():
    among = KMB[:5] + [KMB[6], KMB[5]] + KMB[7:]
    assert _tl(among)['value'] == 15908


# ---- working-capital line combined by its label under another element (queue 2026-11-16, ADI FY2015-16)
def _wc(*lines):
    head = [('CF', 'NetIncomeLoss', 'Net income', 700), ('CF', 'IncreaseDecreaseInAccountsReceivable', 'Accounts receivable', 71)]
    return resolve_cf(filing(head + list(lines) + [('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 907),
                                                   ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing', -50)]), {})


def test_ap_line_naming_more_items_under_a_custom_element_is_combined():
    # ADI FY2015 R7:19 DecreaseIncreaseInAccountsPayableDeferredIncomeAndAccruedLiabilities 'Accounts payable, deferred income and accrued liabilities' 56,614
    r = _wc(('CF', 'DecreaseIncreaseInAccountsPayableDeferredIncomeAndAccruedLiabilities', 'Accounts payable, deferred income and accrued liabilities', 56614))['cf_ap_change']
    assert r['status'] == 'combined' and 'DecreaseIncreaseInAccountsPayableDeferredIncomeAndAccruedLiabilities' in r['nodes']


def test_inventory_write_down_line_is_never_the_combined_inventory_line():
    # TSLA 'Inventory and purchase commitments write-downs' is a non-cash adjustment, not the inventory change
    r = _wc(('CF', 'InventoryWriteDown', 'Inventory and purchase commitments write-downs', 100))['cf_inventory_change']
    assert r['status'] == 'not_presented'


def test_brokerage_receivables_line_is_not_trade_receivables():
    # SCHW 'Receivables from brokerage clients' (IncreaseDecreaseInBrokerageReceivables)
    head = [('CF', 'NetIncomeLoss', 'Net income', 700)]
    r = resolve_cf(filing(head + [('CF', 'IncreaseDecreaseInBrokerageReceivables', 'Receivables from brokerage clients, brokers, dealers and clearing organizations', -44),
                                  ('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 907)]), {})['cf_ar_change']
    assert r['status'] == 'not_presented'


def test_combined_working_capital_cell_takes_the_later_pure_element():
    # TSLA FY2015 'Inventories and operating lease vehicles' (own, combined); the FY2016 10-K prints IncreaseDecreaseInInventories for FY2015
    import standard_inputs
    rows = [dict(cik='1', data_point='cf_inventory_change', period_end='2015-12-31', accession='A15', status='combined', tags='X', nodes='X=1 [R7.htm:12]', value=None),
            dict(cik='1', data_point='cf_inventory_change', period_end='2016-12-31', accession='A16', status='mapped', tags='IncreaseDecreaseInInventories',
                 nodes='IncreaseDecreaseInInventories=632867000 [R7.htm:12]', value='632867000')]
    comp = {'A16': 'IncreaseDecreaseInInventories|4|369364000|2015-12-31'}
    out = standard_inputs.comparative_fill(rows, comp, set())
    assert out[('A15', 'cf_inventory_change')]['value'] in ('369364000', 369364000) or str(out[('A15', 'cf_inventory_change')]['value']).startswith('369364000')
    # a combined cell of another data point never takes a later figure (AVGO dividends incl. preferred)
    for r in rows: r['data_point'] = 'dividends_paid'
    rows[1]['tags'] = 'PaymentsOfDividends'; rows[1]['nodes'] = 'PaymentsOfDividends=1 [R7.htm:30]'
    comp = {'A16': 'PaymentsOfDividends|4|369364000|2015-12-31'}
    assert ('A15', 'dividends_paid') not in standard_inputs.comparative_fill(rows, comp, set())


def test_combined_working_capital_cell_never_takes_a_later_combined_element():
    import standard_inputs
    rows = [dict(cik='1', data_point='cf_ap_change', period_end='2015-12-31', accession='A15', status='combined', tags='X', nodes='X=1 [R7.htm:12]', value=None),
            dict(cik='1', data_point='cf_ap_change', period_end='2016-12-31', accession='A16', status='mapped', tags='IncreaseDecreaseInAccountsPayableAndAccruedLiabilities',
                 nodes='IncreaseDecreaseInAccountsPayableAndAccruedLiabilities=5 [R7.htm:12]', value='5')]
    comp = {'A16': 'IncreaseDecreaseInAccountsPayableAndAccruedLiabilities|4|4|2015-12-31'}
    assert ('A15', 'cf_ap_change') not in standard_inputs.comparative_fill(rows, comp, set())


# ---- sga_expense: PM/MO 'Marketing, administration and research costs' (queue 2026-11-16)
import resolve_all
from decimal import Decimal as D


def _sga(lines, notes):
    f = filing(lines)
    L, arcs = resolve.parse(f)
    return resolve_all.role(f, L, arcs, notes, next(r for r in resolve_all.ROLES if r['data_point'] == 'sga_expense'))


def test_marketing_administration_and_research_line_is_combined_sga():
    # PM FY2017 R4:5 MarketingAdministrationAndResearchCosts 6,725; the G&A note fact (164) is not SG&A
    r = _sga([('IS', 'GrossProfit', 'Gross profit', 18316), ('IS', 'MarketingAdministrationAndResearchCosts', 'Marketing, administration and research costs', 6725),
              ('IS', 'OperatingIncomeLoss', 'Operating income', 11503)], {('GeneralAndAdministrativeExpense', 4): D(164)})
    assert r['status'] == 'combined' and r['tags'] == 'MarketingAdministrationAndResearchCosts'


def test_lone_general_and_administrative_note_fact_is_never_sga():
    r = _sga([('IS', 'GrossProfit', 'Gross profit', 18316), ('IS', 'OperatingIncomeLoss', 'Operating income', 11503)], {('GeneralAndAdministrativeExpense', 4): D(164)})
    assert r['status'] == 'not_presented' and r['value'] is None
    # the full SG&A note fact still serves
    r = _sga([('IS', 'GrossProfit', 'Gross profit', 18316)], {('SellingGeneralAndAdministrativeExpense', 4): D(6000)})
    assert r['status'] == 'mapped' and r['value'] == D(6000)


# ---- Dhairya ruling 2026-11-16: absent_in_own_filing (a gap year inside a valued row hides only on proven absence)
def _absent(lines, notes='', later_comp='', dp='cash_paid_for_interest'):
    own = dict(filing(lines), cik='9', a='A16', p='2016-09-30')
    nxt = dict(filing([('CF', 'NetIncomeLoss', 'Net income', 1)]), cik='9', a='A17', p='2017-09-30')
    row = dict(data_point=dp, status='not_presented', accession='A16', period_end='2016-09-30', column='own', flags='roles', why='no line')
    resolve_all.apply_absent_in_own_filing([row], [own, nxt], {'A16': notes}, {'A17': later_comp})
    return 'absent_in_own_filing' in row['flags']


def test_absence_proven_when_no_face_line_no_fact_and_no_later_fact():
    # QCOM FY2016 10-K: no interest-paid line, no InterestPaid/InterestPaidNet fact (FY2015 printed 8M)
    assert _absent([('IS', 'Revenues', 'Revenues', 100)])


def test_absence_not_claimed_when_an_undimensioned_fact_exists():
    assert not _absent([('IS', 'Revenues', 'Revenues', 100)], notes='InterestPaidNet|4|8000000')


def test_absence_not_claimed_when_any_statement_prints_the_element():
    assert not _absent([('BS', 'InterestPaidNet', 'Interest paid', None)])


def test_absence_not_claimed_when_a_later_10k_prints_the_year():
    # a comparative year is filled or replayed, never hidden
    assert not _absent([('IS', 'Revenues', 'Revenues', 100)], later_comp='InterestPaidNet|4|7000000|2016-09-30')


def test_absence_not_claimed_for_a_custom_financing_line_naming_buybacks():
    assert not _absent([('CF', 'xyz_SharesBoughtBack', 'Purchases of common stock', 50)], dp='share_buybacks')
    assert _absent([('CF', 'ProceedsFromIssuanceOfLongTermDebt', 'Proceeds from debt', 50)], dp='share_buybacks')


def test_continuing_operations_ci_total_serves_only_without_discontinued_operations():
    # ADI FY2015 R3: adi_ComprehensiveIncomeFromContinuingOperations 814,553, no discontinued operations
    R = next(r for r in resolve_all.ROLES if r['data_point'] == 'comprehensive_income')
    f = filing([('IS', 'Revenues', 'Revenues', 100)]); L, arcs = resolve.parse(f)
    r = resolve_all.role(f, L, arcs, {('ComprehensiveIncomeFromContinuingOperations', 4): D(814553)}, R)
    assert r['status'] == 'mapped' and r['value'] == D(814553)
    r = resolve_all.role(f, L, arcs, {('ComprehensiveIncomeFromContinuingOperations', 4): D(814553), ('IncomeLossFromDiscontinuedOperationsNetOfTax', 4): D(5)}, R)
    assert r['status'] == 'not_presented'


def test_net_treasury_purchases_line_is_combined_buybacks():
    # GE FY2017 R6:40 ProceedsFromRepurchaseOfEquity 'Net dispositions (purchases) of GE shares for treasury' -2,550
    b = resolve_cf(fin(('CF', 'ProceedsFromRepurchaseOfEquity', 'Net dispositions (purchases) of GE shares for treasury', -2550)), {})['share_buybacks']
    assert b['status'] == 'combined' and b['value'] is None and 'dispositions/issuances, net' in b['why']


def test_share_count_line_does_not_block_proven_absence():
    # DHR FY2015 CF 'Shares held as Treasury shares' (a share count, StockRedeemed...Shares)
    assert _absent([('CF', 'StockRedeemedThroughDistributionOfABusinessDuringPeriodShares', 'Shares held as Treasury shares', 26)], dp='share_buybacks')


def test_note_natured_year_fills_from_a_later_note_comparative():
    # TSLA FY2017 amortization: the FY2019 10-K maps its own year from the note and holds AmortizationOfIntangibleAssets 40 for 2017
    import standard_inputs
    def rows(dp, tag):
        return [dict(cik='1', data_point=dp, period_end='2017-12-31', accession='A17', status='not_presented', tags='', nodes='', value=None),
                dict(cik='1', data_point=dp, period_end='2018-12-31', accession='A18', status='not_presented', tags='', nodes='', value=None),
                dict(cik='1', data_point=dp, period_end='2019-12-31', accession='A19', status='mapped', tags=tag, nodes=f'{tag}=44 [NOTE]', value='44')]
    out = standard_inputs.comparative_fill(rows('amortization_of_intangibles', 'AmortizationOfIntangibleAssets'), {'A19': 'AmortizationOfIntangibleAssets|4|40|2017-12-31'}, set())
    assert str(out[('A17', 'amortization_of_intangibles')]['value']).startswith('40')
    # a note figure never fills a face data point (PM SG&A 162M)
    out = standard_inputs.comparative_fill(rows('sga_expense', 'SellingGeneralAndAdministrativeExpense'), {'A19': 'SellingGeneralAndAdministrativeExpense|4|40|2017-12-31'}, set())
    assert ('A17', 'sga_expense') not in out


def test_total_debt_absence_reads_every_debt_element_and_debt_label():
    # FTNT FY2019: no borrowings of any kind before its 2021 notes
    assert _absent([('BS', 'AccountsPayableCurrent', 'Accounts payable', 5)], dp='total_debt')
    assert not _absent([('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 5)], dp='total_debt')
    assert not _absent([('BS', 'xyz_SeniorNotes', 'Senior notes, net', 5)], dp='total_debt')
    assert _absent([('BS', 'OperatingLeaseLiabilityNoncurrent', 'Operating lease liabilities', 5)], dp='total_debt')


def test_gross_profit_absence_needs_no_cost_of_revenue_to_derive_from():
    own = dict(filing([('IS', 'Revenues', 'Revenues', 100)]), cik='9', a='A16', p='2016-12-31')
    gp = dict(data_point='gross_profit', status='not_presented', accession='A16', period_end='2016-12-31', column='own', flags='core', why='')
    resolve_all.apply_absent_in_own_filing([gp], [own], {}, {})
    assert 'absent_in_own_filing' in gp['flags']
    gp['flags'] = 'core'
    cor = dict(data_point='cost_of_revenue', status='mapped', accession='A16', period_end='2016-12-31', column='own', flags='', why='')
    resolve_all.apply_absent_in_own_filing([gp, cor], [own], {}, {})
    assert 'absent_in_own_filing' not in gp['flags']


def test_eps_printed_only_per_class_is_combined_not_missing():
    # DELL FY2018 R4:29 'Earnings (loss) per share attributable to Dell Technologies Inc.' (DHI Group / Class V members only)
    f = dict(filing([('IS', 'NetIncomeLoss', 'Net loss', -1), ('IS', 'EarningsPerShareBasicAbstract', 'Earnings (loss) per share attributable to Dell Technologies Inc. - basic', '')]), a='A18')
    rows = [dict(data_point='basic_eps', status='not_presented', accession='A18', column='own', flags='roles', why='', value=None),
            dict(data_point='diluted_eps', status='not_presented', accession='A18', column='own', flags='roles', why='', value=None)]
    resolve_all.apply_eps_per_class(rows, [f])
    assert rows[0]['status'] == 'combined' and 'eps_per_class' in rows[0]['flags'] and 'per class of stock' in rows[0]['why']
    assert rows[1]['status'] == 'not_presented'   # no diluted line printed at all
    # a valued per-share line is never touched
    f2 = dict(filing([('IS', 'EarningsPerShareBasic', 'Basic EPS', '6.38')]), a='A20')
    r = dict(data_point='basic_eps', status='not_presented', accession='A20', column='own', flags='', why='', value=None)
    resolve_all.apply_eps_per_class([r], [f2])
    assert r['status'] == 'not_presented'


def test_custom_ppe_and_intangibles_purchase_line_is_capex():
    # NVDA FY2021 R8:21 nvda_PurchasesOfPropertyAndEquipmentAndIntangibleAssets 'Purchases related to property and equipment and intangible a' (cut at 60)
    f = filing([('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 5822),
                ('CF', 'PurchasesOfPropertyAndEquipmentAndIntangibleAssets', 'Purchases related to property and equipment and intangible a', 1128, True),
                ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing activities', -19675)])
    c = resolve_cf(f, {})['capex']
    assert c['status'] == 'mapped' and c['value'] == 1128
    # an intangibles-only purchase line stays out
    f = filing([('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 5822),
                ('CF', 'xyz_PurchasesOfIntangibles', 'Purchases of intangible assets', 50, True),
                ('CF', 'NetCashProvidedByUsedInInvestingActivities', 'Net cash used in investing activities', -19675)])
    assert resolve_cf(f, {})['capex']['status'] == 'not_presented'


def test_cf_family_flags_reach_the_output_row():
    f = filing([('CF', 'NetCashProvidedByUsedInOperatingActivities', 'Net cash provided by operating activities', 100),
                ('CF', 'PaymentsForRepurchaseOfCommonStock', 'Share repurchases, including shares surrendered for tax withholding', 1639),
                ('CF', 'NetCashProvidedByUsedInFinancingActivities', 'Net cash used in financing activities', -40)])
    assert resolve_all.family_rows(f, {}, '')['share_buybacks']['flags'] == 'buyback_label_combined'


def test_unclassified_balance_sheet_proves_current_subtotals_absent():
    # GE FY2015-18: no AssetsCurrent / LiabilitiesCurrent anywhere in the filing
    assert _absent([('BS', 'Assets', 'Total assets', 100)], dp='current_assets')
    assert _absent([('BS', 'Liabilities', 'Total liabilities', 60)], dp='current_liabilities')
    assert not _absent([('BS', 'AssetsCurrent', 'Total current assets', 40)], dp='current_assets')


def test_dash_on_a_payment_line_is_inferred_from_the_filings_other_columns():
    # BA FY2022 R8:40 'Dividends paid': 2022 -, 2021 -, 2020 (1,158); the zlines extract has no row for this filing
    import standard_inputs
    f = dict(filing([('CF', 'PaymentsOfDividendsCommonStock', 'Dividends paid', '')]), a='A22', p='2022-12-31')
    row = dict(data_point='dividends_paid', status='not_presented', accession='A22', column='own')
    roles = {'dividends_paid': ('CF', ['PaymentsOfDividendsCommonStock'])}
    pz = standard_inputs.printed_zero_inferred([row], [f], {'A22': 'PaymentsOfDividendsCommonStock|4|1158|2020-12-31'}, {}, roles)
    assert pz[('A22', 'dividends_paid')]['r_line'] == 'R2:1'
    # an own-period member fact means the year has a value: no dash
    assert not standard_inputs.printed_zero_inferred([row], [f], {'A22': 'PaymentsOfDividendsCommonStock|4|1158|2020-12-31'}, {'A22': 'PaymentsOfDividendsCommonStock|4|9|ClassOfStock=A;'}, roles)
    # no earlier-column fact: nothing to infer from
    assert not standard_inputs.printed_zero_inferred([row], [f], {}, {}, roles)
    # never outside the payment lines (GOOG EPS by class, PSX PP&E)
    eps = dict(row, data_point='basic_eps')
    assert not standard_inputs.printed_zero_inferred([eps], [f], {'A22': 'PaymentsOfDividendsCommonStock|4|1158|2020-12-31'}, {}, {'basic_eps': ('CF', ['PaymentsOfDividendsCommonStock'])})


def test_lines_the_family_excludes_never_block_proven_absence():
    # BA FY2023 'Treasury shares issued for 401(k) contribution'; PM FY2018 subsidiary shares from NCI; TSLA NCI distributions
    assert _absent([('CF', 'Employee401kTreasuryStockContributionNoncashExpense', 'Treasury shares issued for 401(k) contribution', 1515)], dp='share_buybacks')
    assert _absent([('CF', 'PaymentsToMinorityShareholders', 'Purchase of subsidiary shares from noncontrolling interests', 5)], dp='share_buybacks')
    assert _absent([('CF', 'xyz_DistributionsNci', 'Distributions paid to noncontrolling interests', 5)], dp='dividends_paid')
    assert not _absent([('CF', 'xyz_Buyback', 'Purchases of treasury stock', 5)], dp='share_buybacks')


def test_interest_income_fills_from_a_later_note_but_never_from_interest_and_dividends():
    # GE FY2017: the FY2019 10-K's note holds InvestmentIncomeInterest 105 for 2017; DELL/BLK's InvestmentIncomeInterestAndDividend is wider
    import standard_inputs
    def rows(tag):
        return [dict(cik='1', data_point='interest_income', period_end='2017-12-31', accession='A17', status='not_presented', tags='', nodes='', value=None),
                dict(cik='1', data_point='interest_income', period_end='2018-12-31', accession='A18', status='not_presented', tags='', nodes='', value=None),
                dict(cik='1', data_point='interest_income', period_end='2019-12-31', accession='A19', status='mapped', tags=tag, nodes=f'{tag}=143 [NOTE]', value='143')]
    out = standard_inputs.comparative_fill(rows('InvestmentIncomeInterest'), {'A19': 'InvestmentIncomeInterest|4|105|2017-12-31'}, set())
    assert str(out[('A17', 'interest_income')]['value']).startswith('105')
    out = standard_inputs.comparative_fill(rows('InvestmentIncomeInterestAndDividend'), {'A19': 'InvestmentIncomeInterestAndDividend|4|105|2017-12-31'}, set())
    assert ('A17', 'interest_income') not in out


def test_card_member_loans_are_the_loan_classes_of_a_member_only_line_when_classes_tie_to_total_assets():
    # AXP FY2022 R2: 'Financing receivables, net' (NotesReceivableNet) by class: Card Member loans 104,217, receivables 57,384, other 5,357
    lines = [('BS', 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents', 'Total cash and cash equivalents', 33914),
             ('BS', 'NotesReceivableNet', 'Financing receivables, net', ''), ('BS', 'DebtAndEquitySecuritiesAvailableForSale', 'Investment securities', 4578),
             ('BS', 'PropertyPlantAndEquipmentNet', 'Premises and equipment', 5215), ('BS', 'OtherAssets', 'Other assets', 17689), ('BS', 'Assets', 'Total assets', 228354)]
    f = dict(filing(lines), a='A22')
    f['calc'] = '~'.join(f"1|Assets|{t}|1" for t in ('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents', 'NotesReceivableNet', 'DebtAndEquitySecuritiesAvailableForSale', 'PropertyPlantAndEquipmentNet', 'OtherAssets'))
    seg = 'FinancingReceivableRecordedInvestmentByClassOfFinancingReceivable'
    mf = {'A22': f'NotesReceivableNet|0|104217|{seg}=CardmemberLoans;~NotesReceivableNet|0|57384|{seg}=CardMemberReceivables;~NotesReceivableNet|0|5357|{seg}=OtherLoans;'}
    def run(mf):
        r = dict(data_point='loans_net', status='not_presented', accession='A22', column='own', flags='roles', why='', value=None)
        resolve_all.apply_member_loans([r], [f], mf)
        return r
    r = run(mf)
    assert r['status'] == 'component_sum' and r['value'] == 104217 + 5357 and 'member_sum' in r['flags'] and 'CardMemberReceivables' in r['why']
    # classes that do not tie to total assets: stays open
    assert run({'A22': mf['A22'].replace('|5357|', '|5000|')})['status'] == 'not_presented'


def test_printed_all_class_share_total_beats_an_incomplete_class_sum():
    # Google Inc FY2014 R3:18 'Common and Capital Stock, Shares, Outstanding' 680,172,000; class A 286,560,000 + B 53,213,000 only
    import resolve_bs
    cpv = ('3|18|CommonandCapitalStockSharesOutstanding|Common and Capital Stock, Shares, Outstanding||680172000~'
           '3|23|CommonStockSharesOutstanding|Common stock, shares outstanding|ClassOfStock=CommonClassA;|286560000~'
           '3|23|CommonStockSharesOutstanding|Common stock, shares outstanding|ClassOfStock=CommonClassB;|53213000')
    r = resolve_bs.shares({'cpv': cpv}, {}, {})
    assert r['value'] == 680172000 and r['rule'] == 'class_total'
    # without the total the class sum stands
    r = resolve_bs.shares({'cpv': cpv.split('~', 1)[1]}, {}, {})
    assert r['value'] == 339773000 and r['rule'] == 'class_sum'


def test_combined_ci_including_nci_takes_the_later_parent_figure():
    # DIS FY2017 (predecessor 10-K prints only CI including NCI); the FY2019 10-K prints ComprehensiveIncomeNetOfTax for 2017
    import standard_inputs
    rows = [dict(cik='1', data_point='comprehensive_income', period_end='2017-09-30', accession='A17', status='combined', tags='X', nodes='X=1 [R4.htm:9]', value=None),
            dict(cik='1', data_point='comprehensive_income', period_end='2018-09-30', accession='A18', status='combined', tags='X', nodes='X=1 [R4.htm:9]', value=None),
            dict(cik='1', data_point='comprehensive_income', period_end='2019-09-30', accession='A19', status='mapped', tags='ComprehensiveIncomeNetOfTax', nodes='ComprehensiveIncomeNetOfTax=5 [R4.htm:9]', value='5')]
    out = standard_inputs.comparative_fill(rows, {'A19': 'ComprehensiveIncomeNetOfTax|4|9431|2017-09-30'}, set())
    assert str(out[('A17', 'comprehensive_income')]['value']).startswith('9431')
    rows[2]['tags'] = 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest'
    rows[2]['nodes'] = 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest=5 [R4.htm:9]'
    assert ('A17', 'comprehensive_income') not in standard_inputs.comparative_fill(rows, {'A19': 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest|4|9431|2017-09-30'}, set())


def test_a_gap_year_inside_the_run_gets_rows_from_the_next_10k_columns():
    # MRVL FY2021: predecessor 10-Ks to FY2020, successor from FY2022; the FY2022 10-K prints FY2021 in its FY-1 column
    import standard_inputs
    filings = [dict(cik='9', a='A20', p='2020-02-01'), dict(cik='9', a='A22', p='2022-01-29')]
    rows = [dict(ticker='MRVL', cik='0000000009', data_point='revenue', column='own')]
    comp = {'A22': 'Revenues|4|2969|2021-01-30', 'A20': ''}
    out = standard_inputs.before_first_10k_rows(rows, filings, comp, start='2014-01-01')
    assert [(r['period_end'], r['data_point']) for r in out] == [('2021-01-30', 'revenue')]
    # a year an own 10-K covers never gets a second row
    filings.append(dict(cik='9', a='A21', p='2021-01-30'))
    assert standard_inputs.before_first_10k_rows(rows, filings, comp, start='2014-01-01') == []


# ---- Dhairya 2026-11-16: note data points with a filer's own element; quarterly DPS
def test_custom_interest_paid_note_element_serves_and_flags_net_of_interest_received():
    # QCOM FY2016 note: qcom:Interestpaidnetofinterestreceived 282
    R = next(r for r in resolve_all.ROLES if r['data_point'] == 'cash_paid_for_interest')
    f = filing([('IS', 'Revenues', 'Revenues', 100)]); L, arcs = resolve.parse(f)
    r = resolve_all.role(f, L, arcs, {('Interestpaidnetofinterestreceived', 4): D(282)}, R)
    assert r['status'] == 'mapped' and r['value'] == D(282) and 'net_of_interest_received' in r['flags']
    # a component (ANET interest on notes payable, PANW contractual interest) is never the whole figure
    for t in ('InterestPaidNotesPayable', 'InterestPaidContractualInterest', 'InterestPaidLeaseFinancingObligation'):
        assert resolve_all.role(f, L, arcs, {(t, 4): D(3)}, R)['status'] == 'not_presented'


def test_any_element_named_for_a_note_data_point_blocks_proven_absence():
    assert not _absent([('IS', 'Revenues', 'Revenues', 100)], notes='InterestPaidNotesPayable|4|3639000')
    assert _absent([('IS', 'Revenues', 'Revenues', 100)], notes='InterestExpense|4|5')


def test_custom_amortization_element_by_location_is_the_location_total():
    # CRM FY2020: crm:AmortizationOfPurchasedIntangiblesFromBusinessCombinations, CostOfSales 440 + SellingAndMarketingExpense 352
    import standard_inputs
    mf = {'A20': 'AmortizationOfPurchasedIntangiblesFromBusinessCombinations|4|440|IncomeStatementLocation=CostOfSales;~'
                 'AmortizationOfPurchasedIntangiblesFromBusinessCombinations|4|352|IncomeStatementLocation=SellingAndMarketingExpense;'}
    x = standard_inputs.amortization_location_total({}, mf)['A20']
    assert x['value'] == 792 and x['tag'] == 'AmortizationOfPurchasedIntangiblesFromBusinessCombinations'
    # a standard AmortizationOfIntangibleAssets location set wins over a custom one
    mf['A20'] += '~AmortizationOfIntangibleAssets|4|500|IncomeStatementLocation=CostOfSales;~AmortizationOfIntangibleAssets|4|292|IncomeStatementLocation=OperatingExpense;'
    assert 'tag' not in standard_inputs.amortization_location_total({}, mf).get('A20', {})


def test_annual_dps_is_the_sum_of_four_quarterly_facts_of_the_same_filing():
    # C FY2023: 0.51 x 2 + 0.53 x 2 = 2.08, no annual fact
    import standard_inputs
    f = [dict(a='A23', p='2023-12-31')]
    nf = {'A23': 'CommonStockDividendsPerShareDeclared|1|0.53'}
    cf = {'A23': 'CommonStockDividendsPerShareDeclared|1|0.51|2023-03-31~CommonStockDividendsPerShareDeclared|1|0.51|2023-06-30~CommonStockDividendsPerShareDeclared|1|0.53|2023-09-30'}
    x = standard_inputs.quarterly_dps(nf, cf, f)['A23']
    assert x['value'] == D('2.08') and len(x['parts']) == 4
    assert 'A23' not in standard_inputs.quarterly_dps({'A23': nf['A23'] + '~CommonStockDividendsPerShareDeclared|4|2.08'}, cf, f)   # an annual fact exists
    assert 'A23' not in standard_inputs.quarterly_dps(nf, {'A23': cf['A23'].rsplit('~', 1)[0]}, f)   # only three quarters


def test_annual_dps_is_the_sum_of_four_instant_dated_payments_of_the_same_filing():
    # ACN FY2026 (per 2026-08-31): four CommonStockDividendsPerShareCashPaid facts of 1.63 tagged qtrs 0 at the payment month-ends
    import standard_inputs
    f = [dict(a='A26', p='2026-08-31')]
    pay = '~'.join(f'CommonStockDividendsPerShareCashPaid|0|1.63|{d}' for d in ('2025-10-31', '2026-01-31', '2026-04-30', '2026-07-31'))
    x = standard_inputs.quarterly_dps({'A26': pay}, {}, f)['A26']
    assert x['value'] == D('6.52') and len(x['parts']) == 4
    three = pay.rsplit('~', 1)[0]
    assert 'A26' not in standard_inputs.quarterly_dps({'A26': three}, {}, f)   # only three payments
    assert 'A26' not in standard_inputs.quarterly_dps({'A26': pay + '~CommonStockDividendsPerShareCashPaid|4|6.52|2026-08-31'}, {}, f)   # an annual fact exists
    stale = [dict(a='A26', p='2027-08-31')]
    assert 'A26' not in standard_inputs.quarterly_dps({'A26': pay}, {}, stale)   # last payment more than 62 days before the year end


# ---- Dhairya 2026-11-16 (second filing-checked sample, 8 of 20 face hides wrong)
def _ov(lines, dp, notes=''):
    f = dict(filing(lines), a='A22')
    r = dict(data_point=dp, status='not_presented', accession='A22', column='own', flags='bs_family', why='', value=None)
    resolve_all.apply_face_label_overrides([r], [f], {'A22': notes})
    return r


def test_face_label_names_the_data_point_whatever_its_element():
    # AT&T FY2022 R6:12 'Inventories' tagged PrepaidExpenseCurrent 3,123
    r = _ov([('BS', 'PrepaidExpenseCurrent', 'Inventories', 3123), ('BS', 'OtherAssetsCurrent', 'Prepaid and other current assets', 14818)], 'inventory')
    assert r['status'] == 'mapped' and r['value'] == 3123 and 'label_overrides_element' in r['flags']
    assert _ov([('BS', 'OtherAssetsCurrent', 'Prepaid and other current assets', 14818)], 'inventory')['status'] == 'not_presented'
    # and such a line blocks a proven-absence hide
    assert not _absent([('BS', 'PrepaidExpenseCurrent', 'Inventories', 3123)], dp='inventory')


def test_insurer_premiums_receivable_is_accounts_receivable():
    # PGR FY2022 R2:15 PremiumsReceivableAtCarryingValue 10,416.9 (ruling 2026-11-16)
    r = _ov([('BS', 'PremiumsReceivableAtCarryingValue', 'Premiums receivable, net of allowance for credit losses', 10416900000)], 'accounts_receivable')
    assert r['status'] == 'mapped' and 'insurer_premiums_receivable' in r['flags']


def test_trade_receivables_from_a_composition_note():
    # NFLX FY2022 'Other current assets' note: TradeReceivablesHeldForSaleAmount 988.9M
    r = _ov([('BS', 'OtherAssetsCurrent', 'Other current assets', 3208021000)], 'accounts_receivable', notes='TradeReceivablesHeldForSaleAmount|0|988898000~OtherReceivablesNetCurrent|0|1826388000')
    assert r['status'] == 'mapped' and r['value'] == 988898000 and 'from_composition_note' in r['flags']


def test_sbc_is_the_sum_of_award_type_components_without_after_tax_amounts():
    # CVX FY2022: restricted stock/units 1,013 (custom) + StockOptionPlanExpense 60; after-tax 770 / 46 never count
    notes = ('CompensationExpenseForStockAppreciationRightsRestrictedStockPerformanceUnitsAndRestrictedStockUnits|4|1013~StockOptionPlanExpense|4|60~'
             'AfterTaxCompensationExpenseForStockOptions|4|46~AfterTaxCompensationExpenseForStockAppreciationRightsRestrictedStockPerformanceUnitsAndRestrictedStockUnits|4|770')
    r = _ov([('CF', 'NetIncomeLoss', 'Net income', 35465)], 'sbc', notes=notes)
    assert r['status'] == 'component_sum' and r['value'] == 1073 and 'award_type_sum' in r['flags']
    assert _ov([('CF', 'NetIncomeLoss', 'Net income', 35465)], 'sbc', notes='StockOptionPlanExpense|4|60')['status'] == 'not_presented'


def test_bank_data_points_are_read_only_from_a_bank_income_statement():
    # WMT FY2023 R3:13 InterestIncomeExpenseNet 'Interest, net' -1,874 was served as net_interest_income (found by the library's learned labels)
    R = next(r for r in resolve_all.ROLES if r['data_point'] == 'net_interest_income')
    f = filing([('IS', 'Revenues', 'Total revenues', 611289), ('IS', 'InterestIncomeExpenseNet', 'Interest, net', -1874)]); L, arcs = resolve.parse(f)
    assert resolve_all.role(f, L, arcs, {}, R)['status'] == 'not_presented'
    f = filing([('IS', 'InterestAndDividendIncomeOperating', 'Total interest income', 100), ('IS', 'InterestIncomeExpenseNet', 'Net interest income', 60)]); L, arcs = resolve.parse(f)
    assert resolve_all.role(f, L, arcs, {}, R)['status'] == 'mapped'


def test_a_label_learned_for_the_data_point_blocks_proven_absence():
    resolve_all.LEARNED['inventory'] = {'merchandise inventories'}
    assert not _absent([('BS', 'xyz_Stock', 'Merchandise inventories', 5)], dp='inventory')
    assert _absent([('BS', 'xyz_Stock', 'Prepaid expenses', 5)], dp='inventory')


def test_bank_data_points_are_out_of_template_outside_the_bank_template():
    # Dhairya ruling 2026-11-16: DE's financing-receivable provision is OUT; a bank (net interest income face) keeps its cell
    ind = dict(filing([('IS', 'Revenues', 'Net sales', 100)]), cik='1', a='A1')
    bank = dict(filing([('IS', 'InterestIncomeExpenseNet', 'Net interest income', 60)]), cik='2', a='B1')
    rows = [dict(cik='1', data_point='provision_for_credit_losses', status='mapped', value=D(5), tags='X', nodes='X=5', flags='roles', why=''),
            dict(cik='2', data_point='provision_for_credit_losses', status='mapped', value=D(9), tags='X', nodes='X=9', flags='roles', why=''),
            dict(cik='1', data_point='revenue', status='mapped', value=D(100), tags='Revenues', nodes='', flags='', why=''),
            dict(cik='1', data_point='loans_net', status='not_presented', value=None, accession='BEFORE:1:2018-01-31', flags='before_first_10k', why='')]
    for r in rows[:3]:
        r.setdefault('accession', 'A')
    resolve_all.apply_bank_template(rows, [ind, bank])
    assert rows[3]['status'] == 'not_presented' and rows[3]['flags'] == 'before_first_10k'   # no filing: the loader needs an accession
    assert rows[0]['status'] == 'not_in_template' and rows[0]['value'] is None
    assert rows[1]['status'] == 'mapped' and rows[2]['status'] == 'mapped'


def test_text_disclosure_fills_only_open_cells_of_the_same_filing(tmp_path):
    # MRVL FY2015 'we did not have any outstanding debt' (stated_zero contract, RESOLVER-OUTPUT-FORMAT.md); MCK FY2021 R&D stated in
    # Item 1 only ('Text stated' contract, edf2cfa1). XBRL always wins.
    p = tmp_path / 't.csv'
    p.write_text('cik,ticker,data_point,period_end,accession,decision,value_source,value,section,locator,quote_period,quote,why\n'
                 '0001835632,MRVL,total_debt,2015-01-31,A1,mapped,stated_zero,0,item7a,"Item 7A, p. 52",2015-01-31,"we did not have any outstanding debt",x\n'
                 '0001835632,MRVL,total_debt,2016-01-31,A2,mapped,stated_zero,0,item7a,"Item 7A, p. 55",2016-01-31,"q",x\n'
                 '0001835632,MRVL,total_debt,2017-01-31,A3,mapped,stated_zero,0,item7a,"Item 7A, p. 42",2017-01-31,"q",x\n'
                 '0000927653,MCK,research_and_development,2021-03-31,M1,mapped,text_stated,74000000,item1,"Item 1, p. 13",2021-03-31,"R&D $74 million",x\n')
    rows = [dict(cik='1835632', data_point='total_debt', period_end='2015-01-31', accession='A1', status='not_presented', value=None, flags='total_debt', why='w', nodes='n'),
            dict(cik='1835632', data_point='total_debt', period_end='2016-01-31', accession='OTHER', status='not_presented', value=None, flags='', why=''),
            dict(cik='1835632', data_point='total_debt', period_end='2017-01-31', accession='A3', status='component_sum', value=D(5), flags='total_debt', why=''),
            dict(cik='927653', data_point='research_and_development', period_end='2021-03-31', accession='M1', status='not_presented', value=None, flags='', why='')]
    resolve_all.apply_text_disclosures(rows, str(p))
    z = rows[0]
    assert (z['status'], z['value'], z['flags'], z['nodes']) == ('mapped', D(0), 'stated_zero', '')
    assert z['quote'] and z['locator'] == 'Item 7A, p. 52' and z['quote_period'] == '2015-01-31'
    assert rows[1]['status'] == 'not_presented'                     # another filing's text never fills this cell
    assert rows[2]['value'] == D(5)                                 # XBRL wins
    assert (rows[3]['status'], rows[3]['value'], rows[3]['flags'], rows[3]['nodes']) == ('mapped', D(74000000), 'text_stated', '') and rows[3]['quote_period'] == '2021-03-31'


def test_text_disclosure_reader_pairs_the_fiscal_year_and_refuses_facility_zeros():
    import text_disclosure as td
    mck = 'Item 1. Business\nResearch and Development: Research and development ("R&D") expenses were $74 million, $96 million, and $71 million during 2021, 2020, and 2019, respectively.\n'
    assert td.read_cell(mck, dict(data_point='research_and_development', period_end='2021-03-31'))['value'] == '74000000'
    assert td.read_cell(mck, dict(data_point='research_and_development', period_end='2020-03-31'))['decision'] == 'open'   # a prior year's label is not settled from this filing
    credit = 'Item 7A. Market risk\nThe 2020 Credit Facility had no borrowings during 2021 and no amounts outstanding as of March 31, 2021.\n'
    assert td.read_cell(credit, dict(data_point='total_debt', period_end='2021-03-31'))['decision'] == 'open'
    mrvl = 'Item 7A. Market risk\nOur interest rate risk relates to our portfolio as we did not have any outstanding debt as of January 31, 2015.\n'
    r = td.read_cell(mrvl, dict(data_point='total_debt', period_end='2015-01-31'))
    assert r['value_source'] == 'stated_zero' and r['value'] == '0' and r['section'] == 'item7a' and r['quote_period'] == '2015-01-31'
    assert r['locator'].startswith('Item 7A. Market risk')
    wrapped = td.to_text('<p>Item 7A. Market risk</p><div>Our risk relates to our portfolio</div><div>as we did not have any outstanding debt as of January 31, 2015.</div>')
    assert 'Our risk relates to our portfolio as we did not have any outstanding debt' in wrapped
    split = 'Item 7A.\nQuantitative and Qualitative Disclosures About Market Risk\nWe did not have any outstanding debt as of January 31, 2015.\n52\n'
    r = td.read_cell(split, dict(data_point='total_debt', period_end='2015-01-31'))
    assert r['locator'] == 'Item 7A. Quantitative and Qualitative Disclosures About Market Risk, p. 52'
    other = 'Item 7A. Market risk\nWe did not have any outstanding debt other than finance leases as of January 31, 2015.\n'
    assert td.read_cell(other, dict(data_point='total_debt', period_end='2015-01-31'))['decision'] == 'open'
    ba = 'Item 5. Market\nAs a result, we did not pay any dividends in 2023, 2022 and 2021.\n'
    assert td.read_cell(ba, dict(data_point='dividends_paid', period_end='2023-12-31'))['value_source'] == 'stated_zero'
    assert td.read_cell(ba, dict(data_point='dividends_paid', period_end='2024-12-31'))['decision'] == 'open'   # 2024 is not named
    silent = 'Item 7. MD&A\nWe manage liquidity carefully in fiscal 2015.\n'
    assert td.read_cell(silent, dict(data_point='total_debt', period_end='2015-01-31'))['decision'] == 'open'


def test_fsn_dropped_facts_missing_path_fails_loudly(tmp_path):
    import pytest, standard_inputs
    with pytest.raises(FileNotFoundError):
        standard_inputs.fsn_dropped_facts(str(tmp_path / 'nope.csv'), {}, {})


def test_ci_parent_derived_from_total_and_nci_lines_of_the_ci_statement():
    # Ritwik draw 2026-11-16, BA FY2015: CI prints 'Comprehensive income, net of tax' 6,328 and NCI -3, no parent line -> 6,331
    a = 'BA15'
    cl = {a: 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest|4|22|Comprehensive income, net of tax~'
             'ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest|4|21|Comprehensive (loss)/income related to noncontrolling interests'}
    nf = {a: 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest|4|6328000000~ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest|4|-3000000'}
    rows = [dict(accession=a, data_point='comprehensive_income', status='combined', value=None, tags='', nodes='', why='', flags='ci_incl_nci', column='own')]
    resolve_all.apply_ci_parent(rows, cl, nf)
    r = rows[0]
    assert r['status'] == 'derived' and r['value'] == D(6331000000) and 'ci_parent_derived' in r['flags'] and 'ci_incl_nci' not in r['flags']
    assert r['nodes'].startswith('ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest=6328000000 [R4.htm:22]; -ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest=-3000000')
    only_total = [dict(rows[0], status='combined', value=None, flags='ci_incl_nci')]
    resolve_all.apply_ci_parent(only_total, {a: cl[a].split('~')[0]}, nf)
    assert only_total[0]['status'] == 'combined'                                  # no NCI line printed: stays the point reason


def test_equity_statement_dps_dash_is_a_printed_zero_unless_a_later_10k_prints_a_value():
    # BA FY2020 'Cash dividends declared, per share' 2019 8.22, 2020 -; MU FY2021 own dash but the FY2022 10-K prints 0.10 for FY2021
    import standard_inputs
    rows = [dict(accession='BA20', data_point='dividends_per_share', status='not_presented')]
    z = {'BA20': 'CommonStockDividendsPerShareDeclared|EQ|6|35|Cash dividends declared, per share'}
    roles = {'dividends_per_share': ('NOTE', ['CommonStockDividendsPerShareDeclared'])}
    pz = standard_inputs.printed_zero(rows, z, roles)
    assert pz[('BA20', 'dividends_per_share')]['stmt'] == 'EQ'
    assert standard_inputs.printed_zero(rows, {'BA20': 'CommonStockDividendsPerShareDeclared|EQ|6|35|x'}, {'dividends_per_share': ('IS', ['CommonStockDividendsPerShareDeclared'])}) == {}
    old = dict(resolve_all.EXT)
    try:
        resolve_all.EXT.clear()
        resolve_all.EXT.update(pz={('BA20', 'dividends_per_share'): pz[('BA20', 'dividends_per_share')], ('MU21', 'dividends_per_share'): dict(pz[('BA20', 'dividends_per_share')])},
                               cf={('MU21', 'dividends_per_share'): dict(tag='CommonStockDividendsPerShareDeclared', value='0.10', accession='MU22')})
        rs = [dict(accession='BA20', data_point='dividends_per_share', status='not_presented', flags='', ticker='BA'),
              dict(accession='MU21', data_point='dividends_per_share', status='not_presented', flags='', ticker='MU')]
        resolve_all.fill_printed_zero_and_comparative(rs, {})
    finally:
        resolve_all.EXT.clear(); resolve_all.EXT.update(old)
    assert rs[0]['value'] == D(0) and 'printed_zero' in rs[0]['flags']
    assert rs[1]['value'] == D('0.10') and rs[1]['column'] == 'comparative'


def test_per_share_scale_error_is_divided_and_flagged():
    # STX FY2024 10-K stores DPS 2,800,000 (own) and 2,770,000 (FY2022 column) for the printed $2.80 / $2.77
    import standard_inputs
    filings = [dict(a=f'S{y}', cik='1137789', p=f'{y}-06-30', lines='') for y in (2021, 2022, 2023, 2024)]
    notes = {'S2021': 'CommonStockDividendsPerShareDeclared|4|2.66', 'S2022': 'CommonStockDividendsPerShareDeclared|4|2.77',
             'S2023': 'CommonStockDividendsPerShareDeclared|4|2.80', 'S2024': 'CommonStockDividendsPerShareDeclared|4|2800000'}
    comp = {'S2024': 'CommonStockDividendsPerShareDeclared|4|2770000|2022-06-30~EarningsPerShareBasic|4|1.5|2023-06-30'}
    fixed = standard_inputs.per_share_scale_errors(filings, notes, comp)
    assert notes['S2024'] == 'CommonStockDividendsPerShareDeclared|4|2.8' and comp['S2024'].startswith('CommonStockDividendsPerShareDeclared|4|2.77|2022-06-30')
    assert fixed[('S2024', 'CommonStockDividendsPerShareDeclared', '2022-06-30')] == (D(2770000), D('2.77'))
    assert notes['S2021'].endswith('|2.66') and 'EarningsPerShareBasic|4|1.5' in comp['S2024']     # in-range values untouched
    rows = [dict(accession='S2024', period_end='2022-06-30', data_point='dividends_per_share', status='mapped', value=D('2.77'),
                 nodes='CommonStockDividendsPerShareDeclared=2.77 [NOTE]', flags='roles', why='w')]
    resolve_all.apply_scale_flags(rows, fixed)
    assert rows[0]['flags'] == 'roles;filer_scale_error' and '2770000' in rows[0]['why']


def test_combined_other_income_yields_to_the_later_10k_labelled_line():
    # MO FY2014: own band has only the mixed interest line (combined); the FY2015 10-K prints 'Other income, net' 0 for 2014
    import standard_inputs
    rows = [dict(cik='1', accession='M14', period_end='2014-12-31', data_point='other_income_expense_net', status='combined', tags='InterestIncomeExpenseNet', nodes='', value=None),
            dict(cik='1', accession='M15', period_end='2015-12-31', data_point='other_income_expense_net', status='mapped', tags='OtherNonoperatingIncomeExpense',
                 nodes='OtherNonoperatingIncomeExpense=5000000 [R4.htm:12]', value=D(5000000))]
    comp = {'M15': 'OtherNonoperatingIncomeExpense|4|0|2014-12-31'}
    out = standard_inputs.comparative_fill(rows, comp, set())
    assert out[('M14', 'other_income_expense_net')]['value'] == '0' and out[('M14', 'other_income_expense_net')]['accession'] == 'M15'
    rows[1]['tags'] = 'NonoperatingIncomeExpense'; rows[1]['nodes'] = 'NonoperatingIncomeExpense=5 [R4.htm:12]'
    comp = {'M15': 'NonoperatingIncomeExpense|4|0|2014-12-31'}
    assert ('M14', 'other_income_expense_net') not in standard_inputs.comparative_fill(rows, comp, set())   # only the pure labelled element


def test_suspended_dividend_and_program_buyback_statements_are_year_zeros():
    # Dhairya rulings 2026-11-16 (BA): suspension stated in the own 10-K -> dividends paid and DPS 0; the annual open-market program
    # statement naming the year -> buybacks 0; the Item 5 fourth-quarter table footnote (no year) never fills the year
    import text_disclosure as td
    rc = lambda t, dp, pe: td.read_cell(t, dict(data_point=dp, period_end=pe))
    susp = 'Item 7. MD&A\nOur dividend to common shareholders has been suspended since 2020.\n'
    assert rc(susp, 'dividends_paid', '2025-12-31')['value_source'] == 'stated_zero'
    assert rc(susp, 'dividends_per_share', '2025-12-31')['value_source'] == 'stated_zero'
    assert rc('Item 7. MD&A\nOur dividend remained suspended through 2021 and was reinstated in 2022.\n', 'dividends_paid', '2025-12-31')['decision'] == 'open'
    pay = 'Item 7. MD&A\nAs a result, we did not pay any dividends in 2023, 2022 and 2021.\n'
    assert rc(pay, 'dividends_per_share', '2023-12-31')['value'] == '0'
    assert rc(pay, 'dividends_per_share', '2024-12-31')['decision'] == 'open'
    annual = 'Item 7. MD&A\nDuring the years ended December 31, 2022, 2021 and 2020, we did not repurchase any shares through our open market share repurchase program.\n'
    assert rc(annual, 'share_buybacks', '2022-12-31')['value_source'] == 'stated_zero'
    q4 = 'Item 5. Market\nWe did not purchase any shares of our common stock in the open market pursuant to a repurchase program.\n'
    assert rc(q4, 'share_buybacks', '2023-12-31')['decision'] == 'open'


def test_stated_value_from_the_latest_later_10k_that_names_the_year(tmp_path):
    # Dhairya 2026-11-16: BA DPS FY2022 has no own-filing statement; the FY2023 and FY2024 10-Ks name 2022 -> the latest wins,
    # its accession is recorded, quote_period stays the cell's period end; an EARLIER filing never fills a later year
    p = tmp_path / 't.csv'
    p.write_text('cik,ticker,data_point,period_end,accession,own,decision,value_source,value,section,locator,quote_period,quote,why\n'
                 '12927,BA,dividends_per_share,2022-12-31,0000012927-24-000010,0,mapped,stated_zero,0,item7,"Item 7, p. 40",2022-12-31,"in 2023, 2022 and 2021",x\n'
                 '12927,BA,dividends_per_share,2022-12-31,0000012927-25-000015,0,mapped,stated_zero,0,item7,"Item 7, p. 41",2022-12-31,"in 2024, 2023 and 2022",x\n'
                 '12927,BA,dividends_per_share,2023-12-31,0000012927-23-000007,0,mapped,stated_zero,0,item7,"Item 7, p. 39",2023-12-31,"q",x\n')
    rows = [dict(cik='12927', data_point='dividends_per_share', period_end='2022-12-31', accession='0000012927-23-000007', status='not_presented', value=None, flags='roles', why=''),
            dict(cik='12927', data_point='dividends_per_share', period_end='2023-12-31', accession='0000012927-24-000010', status='not_presented', value=None, flags='roles', why='')]
    resolve_all.apply_text_disclosures(rows, str(p))
    r = rows[0]
    assert (r['status'], r['value'], r['accession'], r['column'], r['quote_period']) == ('mapped', D(0), '0000012927-25-000015', 'comparative', '2022-12-31')
    assert r['flags'] == 'stated_zero;stated_in_later_filing' and r['locator'] == 'Item 7, p. 41'
    assert rows[1]['status'] == 'not_presented'          # the FY2022 10-K (earlier) never speaks for FY2023


def test_stated_zero_keeps_the_excluded_preferred_line_in_its_reason(tmp_path):
    # BA FY2025: the CF prints only 'Dividends paid on Mandatory convertible preferred stock' 331 (excluded); the 10-K states the
    # common dividend has been suspended since 2020 -> stated_zero, flag and reason keep the excluded line
    p = tmp_path / 't.csv'
    p.write_text('cik,ticker,data_point,period_end,accession,own,decision,value_source,value,section,locator,quote_period,quote,why\n'
                 '12927,BA,dividends_paid,2025-12-31,0001628280-26-004357,1,mapped,stated_zero,0,item7,"Item 7, p. 38",2025-12-31,"Our dividend to common shareholders has been suspended since 2020.",x\n')
    rows = [dict(cik='12927', data_point='dividends_paid', period_end='2025-12-31', accession='0001628280-26-004357', status='not_presented', value=None,
                 flags='dividends_preferred_only', nodes='PaymentsOfDividends=331000000 [R8.htm:45]',
                 why="the financing dividend line 'Dividends paid on Mandatory convertible preferred stock' is preferred dividends; no common dividend line")]
    resolve_all.apply_text_disclosures(rows, str(p))
    r = rows[0]
    assert (r['status'], r['value'], r['nodes']) == ('mapped', D(0), '') and r['flags'] == 'stated_zero;dividends_preferred_only'
    assert "excluded: the financing dividend line 'Dividends paid on Mandatory convertible preferred stock'" in r['why']


def test_later_filing_reader_needs_the_year_named():
    import text_disclosure as td
    susp = 'Item 7. MD&A\nOur dividend to common shareholders has been suspended since 2020.\n'
    assert td.read_cell(susp, dict(data_point='dividends_per_share', period_end='2022-12-31', own='0'))['decision'] == 'open'
    named = 'Item 7. MD&A\nAs a result, we did not pay any dividends in 2023, 2022 and 2021.\n'
    assert td.read_cell(named, dict(data_point='dividends_per_share', period_end='2022-12-31', own='0'))['value'] == '0'


def test_table_line_amount_needs_year_header_and_scale_and_future_schedules_never_count():
    # ETN FY2024 MD&A: '(In millions ...) 2024 2023 2022' / 'Intangible asset amortization expense $ 425 $ 450 $ 499' -> 425,000,000
    # (equals ETN's CorporateNonSegment fact); a table whose first year is not the cell's, or with no scale, stays open
    import text_disclosure as td
    rc = lambda t, pe, own='1': td.read_cell(t, dict(data_point='amortization_of_intangibles', period_end=pe, own=own))
    etn = 'Item 7. MD&A\nIntangible asset amortization expense is as follows:\n(In millions except for per share data) 2024 2023 2022\nIntangible asset amortization expense $ 425 $ 450 $ 499\n'
    r = rc(etn, '2024-12-31')
    assert r['value'] == '425000000' and r['value_source'] == 'text_stated' and r['quote'].endswith('$ 425 $ 450 $ 499')
    assert rc(etn, '2023-12-31')['decision'] == 'open'                  # 2023 is not the first column
    assert rc(etn, '2024-12-31', own='0')['decision'] == 'open'         # table lines: own filing only
    assert rc(etn.replace('(In millions except for per share data) ', ''), '2024-12-31')['decision'] == 'open'   # no scale
    future = 'Item 8. Notes\nEstimated amortization expense of intangible assets is $ 400 million in 2025.\n'
    assert rc(future, '2025-12-31')['decision'] == 'open'
    said = 'Item 8. Notes\nAmortization expense of intangible assets was $ 425 million in 2024.\n'
    assert rc(said, '2024-12-31')['value'] == '425000000'


def test_sbc_reported_only_by_award_type_is_summed_or_kept_open_never_absent():
    # MO FY2019: AllocatedShareBasedCompensationExpense PerformanceShares 4 + RestrictedAndDeferredStock 28 = 32 (note text states both);
    # VZ: one member (RSU and PSU) -> open, flag reported_by_award_type, not hideable; overlapping members are never summed
    mf = {'MO19': 'AllocatedShareBasedCompensationExpense|4|4000000|AwardType=PerformanceShares;~AllocatedShareBasedCompensationExpense|4|28000000|AwardType=RestrictedAndDeferredStock;',
          'VZ19': 'ShareBasedCompensation|4|872000000|AwardType=RestrictedStockUnitsAndPerformanceStockUnits;',
          'X19': 'ShareBasedCompensation|4|10|AwardType=RestrictedStock;~ShareBasedCompensation|4|30|AwardType=RestrictedStockAndPerformanceShares;'}
    rows = [dict(accession=a, data_point='sbc', status='not_presented', value=None, flags='cf_family;never_reported', why='w', column='own') for a in ('MO19', 'VZ19', 'X19')]
    resolve_all.apply_sbc_award_members(rows, mf)
    mo, vz, x = rows
    assert mo['status'] == 'component_sum' and mo['value'] == D(32000000) and 'award_type_member_sum' in mo['flags']
    assert mo['nodes'].startswith('AllocatedShareBasedCompensationExpense[AwardType=PerformanceShares]=4000000 [NOTE]')
    assert vz['status'] == 'not_presented' and 'reported_by_award_type' in vz['flags'] and 'never_reported' not in vz['flags']
    assert x['status'] == 'not_presented' and 'reported_by_award_type' in x['flags']      # overlapping member names: not summed


def test_sbc_reported_by_award_type_is_never_flagged_absent():
    filings = [dict(a='VZ19', cik='1', p='2019-12-31', lines=''), dict(a='Z19', cik='2', p='2019-12-31', lines='')]
    rows = [dict(cik='1', accession='VZ19', data_point='sbc', period_end='2019-12-31', status='not_presented', value=None, flags='cf_family;reported_by_award_type', why='w', column='own'),
            dict(cik='2', accession='Z19', data_point='sbc', period_end='2019-12-31', status='not_presented', value=None, flags='cf_family', why='w', column='own')]
    resolve_all.apply_absent_in_own_filing(rows, filings, {}, {})
    assert 'absent_in_own_filing' not in rows[0]['flags'] and 'absent_in_own_filing' in rows[1]['flags']


def test_a_single_award_type_member_is_never_the_consolidated_value():
    import standard_inputs
    out = standard_inputs.member_facts({}, {'VZ19': 'ShareBasedCompensation|4|872000000|AwardType=RestrictedStockUnitsAndPerformanceStockUnits;'})
    assert out == []


def test_shares_outstanding_issued_less_treasury_and_printed_beats_derived():
    # ABT/CVX/LIN print shares issued and treasury shares, not outstanding: issued - treasury (C2). CVX FY2022 2,442,676,580 - 527,460,237
    # = 1,915,216,343 (CVX's own equity-statement outstanding fact). A later 10-K's printed count for the year wins (SPGI FY2014 272M)
    import resolve_bs, standard_inputs
    f = dict(cpv='4|20|CommonStockSharesIssued|Common stock, shares issued||2442676580~4|21|TreasuryStockShares|Treasury stock, shares||527460237')
    assert resolve_bs.DERIVE_SHARES                                                    # on by default (founder approval 2026-11-17)
    resolve_bs.DERIVE_SHARES = True
    r = resolve_bs.shares(f, {}, {})
    assert r['status'] == 'derived' and r['value'] == D(1915216343) and r['rule'] == 'derived_issued_less_treasury'
    assert r['nodes'] == 'CommonStockSharesIssued=2442676580 [R4.htm:20]; -TreasuryStockShares=527460237 [R4.htm:21]'
    assert resolve_bs.shares(dict(cpv='4|20|CommonStockSharesIssued|x||100'), {}, {}) is None              # no treasury line: no derivation
    rows = [dict(cik='1', accession='S14', period_end='2014-12-31', data_point='shares_outstanding', status='derived', tags='', nodes='x', value=D(272)),
            dict(cik='1', accession='S15', period_end='2015-12-31', data_point='shares_outstanding', status='mapped', tags='CommonStockSharesOutstanding',
                 nodes='CommonStockSharesOutstanding=265 [BSP]', value=D(265))]
    out = standard_inputs.comparative_fill(rows, {'S15': 'CommonStockSharesOutstanding|0|272|2014-12-31'}, {'shares_outstanding'})
    assert out[('S14', 'shares_outstanding')]['value'] == '272'


def test_an_own_derivation_yields_to_a_later_printed_figure_and_drops_its_flag():
    old = dict(resolve_all.EXT)
    try:
        resolve_all.EXT.clear()
        resolve_all.EXT.update(pz={}, cf={('BA18', 'comprehensive_income'): dict(tag='ComprehensiveIncomeNetOfTax', value='11750000000', accession='BA20', window='FY-2')})
        rs = [dict(accession='BA18', data_point='comprehensive_income', status='derived', value=D(11750000000), flags='roles;ci_parent_derived', ticker='BA', column='own')]
        resolve_all.fill_printed_zero_and_comparative(rs, {})
    finally:
        resolve_all.EXT.clear(); resolve_all.EXT.update(old)
    r = rs[0]
    assert (r['status'], r['column'], r['accession']) == ('mapped', 'comparative', 'BA20') and 'ci_parent_derived' not in r['flags'] and 'comparative_fill' in r['flags']


def test_never_declared_or_paid_a_dividend_is_a_dps_and_dividends_zero():
    import text_disclosure as td
    goog = 'Item 5. Market\nWe have never declared or paid any cash dividend on our common or capital stock.\n'
    assert td.read_cell(goog, dict(data_point='dividends_per_share', period_end='2019-12-31'))['value_source'] == 'stated_zero'
    assert td.read_cell(goog, dict(data_point='dividends_paid', period_end='2019-12-31'))['value_source'] == 'stated_zero'


def test_weighted_shares_by_class_basic_sum_diluted_open_never_absent():
    # Dhairya 2026-11-16, GOOG FY2019: basic A 299,402,000 + B 46,527,000 + C 346,667,000 = 692,596,000 (duplicates of one value are one
    # fact); diluted is not additive (Class A includes the conversion of Class B): open, reported_per_class, never absent
    mf = {'G19': 'WeightedAverageNumberOfSharesOutstandingBasic|4|299402000|ClassOfStock=CommonClassA;~WeightedAverageNumberOfSharesOutstandingBasic|4|299402000|ClassOfStock=CommonClassA;'
                 '~WeightedAverageNumberOfSharesOutstandingBasic|4|46527000|ClassOfStock=CommonClassB;~WeightedAverageNumberOfSharesOutstandingBasic|4|346667000|ClassOfStock=CapitalClassC;'
                 '~WeightedAverageNumberOfDilutedSharesOutstanding|4|346342000|ClassOfStock=CommonClassA;~WeightedAverageNumberOfDilutedSharesOutstanding|4|46527000|ClassOfStock=CommonClassB;',
          'X19': 'WeightedAverageNumberOfSharesOutstandingBasic|4|10|ClassOfStock=A;~WeightedAverageNumberOfSharesOutstandingBasic|4|11|ClassOfStock=A;~WeightedAverageNumberOfSharesOutstandingBasic|4|5|ClassOfStock=B;'}
    rows = [dict(accession='G19', data_point='weighted_basic_shares', status='not_presented', value=None, flags='roles', why='', column='own'),
            dict(accession='G19', data_point='weighted_diluted_shares', status='not_presented', value=None, flags='roles;never_reported', why='', column='own'),
            dict(accession='X19', data_point='weighted_basic_shares', status='not_presented', value=None, flags='roles', why='', column='own')]
    resolve_all.apply_weighted_class(rows, mf)
    b, d, x = rows
    assert b['status'] == 'component_sum' and b['value'] == D(692596000) and 'class_sum' in b['flags']
    assert d['status'] == 'not_presented' and 'reported_per_class' in d['flags'] and 'never_reported' not in d['flags'] and 'not additive' in d['why']
    assert x['status'] == 'not_presented'                       # one class with two different values: never summed
    filings = [dict(a='G19', cik='1', p='2019-12-31', lines='')]
    rr = [dict(d, cik='1', period_end='2019-12-31'), dict(d, cik='1', period_end='2019-12-31', flags='roles')]
    resolve_all.apply_absent_in_own_filing(rr, filings, {}, {})
    assert 'absent_in_own_filing' not in rr[0]['flags'] and 'absent_in_own_filing' in rr[1]['flags']


def test_accounts_receivable_is_out_of_the_bank_template_with_the_line_kept_as_evidence():
    # Dhairya ruling 2026-11-16 (a): JPM 'Accrued interest and accounts receivable' is not trade AR; OUT, the line kept in why
    ind = dict(filing([('IS', 'Revenues', 'Net sales', 100)]), cik='1', a='A1')
    bank = dict(filing([('IS', 'InterestIncomeExpenseNet', 'Net interest income', 60)]), cik='2', a='B1')
    rows = [dict(cik='2', accession='B1', data_point='accounts_receivable', status='mapped', value=D(70), tags='AccountsReceivableNetCurrent',
                 nodes='AccountsReceivableNetCurrent=70 [R2.htm:5] | why: face', flags='bs_family', why=''),
            dict(cik='1', accession='A1', data_point='accounts_receivable', status='mapped', value=D(9), tags='X', nodes='X=9', flags='', why='')]
    resolve_all.apply_bank_template(rows, [ind, bank])
    assert rows[0]['status'] == 'not_in_template' and rows[0]['value'] is None and 'AccountsReceivableNetCurrent=70 [R2.htm:5]' in rows[0]['why']
    assert rows[1]['status'] == 'mapped'                 # an industrial keeps its AR


def test_ppe_net_from_the_filers_own_note_element_named_for_it():
    # verifier round 4: GS FY2014 gs:PropertyPlantsAndEquipmentNet 9,344M (Other Assets note); UNH '...ExcludingCapitalizedComputerSoftwareNet'
    # is a component, never the figure
    filings = [dict(a='GS14', cik='1', p='2014-12-31', lines=''), dict(a='U14', cik='2', p='2014-12-31', lines='')]
    nf = {'GS14': 'PropertyPlantsAndEquipmentNet|0|9344000000', 'U14': 'PropertyPlantandEquipmentExcludingCapitalizedComputerSoftwareNet|0|2991000000'}
    rows = [dict(cik='1', accession='GS14', data_point='ppe_net', status='not_presented', value=None, flags='bs_family;absent_in_own_filing', why='', column='own'),
            dict(cik='2', accession='U14', data_point='ppe_net', status='not_presented', value=None, flags='bs_family', why='', column='own')]
    resolve_all.apply_face_label_overrides(rows, filings, nf)
    assert rows[0]['status'] == 'mapped' and rows[0]['value'] == D(9344000000) and rows[0]['flags'] == 'bs_family;custom_note_element'
    assert rows[1]['status'] == 'not_presented'


def test_sbc_total_from_the_note_one_sentence_or_an_in_addition_pair():
    # verifier round 4: XOM restricted stock = the complete SBC total; CVX options + 'In addition' all other awards (two exhaustive parts);
    # the ESIP (a savings-plan match) never counts; after-tax figures are dropped; a negative '$( 100 )' is a net benefit
    import text_disclosure as td
    rc = lambda t, pe: td.read_cell(t, dict(data_point='sbc', period_end=pe))
    xom = ('Item 8. Notes\nThe compensation cost charged against income for the restricted stock and restricted stock units was $ 672 million, '
           '$ 741 million, and $ 774 million for 2020, 2019, and 2018, respectively.\n')
    assert rc(xom, '2020-12-31')['value'] == '672000000'
    scale = 'Millions of dollars\nMillions of dollars\nMillions of dollars\n'
    cvx = (scale + 'Item 8. Notes\nCompensation expense for stock options for 2020, 2019 and 2018 was $ 94 ($ 74 after tax), $ 81 ($ 64 after tax) and '
           '$ 105 ($ 83 after tax), respectively.\nIn addition, compensation expense for stock appreciation rights, restricted stock, performance shares '
           'and restricted stock units was $ 96 ($ 76 after tax), $ 313 ($ 266 after tax) and $ 60 ($ 47 after tax) for 2020, 2019 and 2018, respectively.\n'
           'Compensation expense for the ESIP totaled $ 281 , $ 284 and $ 270 in 2020, 2019 and 2018, respectively.\n')
    assert rc(cvx, '2020-12-31')['value'] == '190000000'
    neg = (scale + 'Item 8. Notes\nCompensation expense for stock options for 2023, 2022 and 2021 was $ 85 ($ 65 after tax), $ 60 ($ 46 after tax) and $ 60 ($ 47 after tax), respectively.\n'
           'In addition, compensation expense for stock appreciation rights, restricted stock, performance shares and restricted stock units resulted in a net '
           'benefit of $( 100 ) ($( 76 ) after tax) for 2023, primarily as a result of reductions in the fair value of outstanding awards.\n')
    assert rc(neg, '2023-12-31')['value'] == '-15000000'
    broken = neg.replace('$( 100 ) ($( 76 ) after tax) for 2023', '$ 100 and $ 7 for 2023')
    assert rc(broken, '2023-12-31')['decision'] == 'open'          # a sentence for the year that cannot be read: never the options part alone
    nounit = cvx.replace(scale, '')
    assert rc(nounit, '2020-12-31')['decision'] == 'open'          # no unit and no declared scale: open


def test_sbc_plan_split_is_summed_like_an_award_split():
    # Dhairya 2026-11-16 (SCCO): PlanName members ESPP 2018 0.7 + ESPP 2015 0.6 + Directors 0.4 = 1.7M
    mf = {'S20': 'AllocatedShareBasedCompensationExpense|4|700000|PlanName=EmployeeStockPurchase2018Plan;~AllocatedShareBasedCompensationExpense|4|600000|PlanName=EmployeeStockPurchase2015Plan;'
                 '~AllocatedShareBasedCompensationExpense|4|400000|PlanName=DirectorsStockAwardPlan;'}
    rows = [dict(accession='S20', data_point='sbc', status='not_presented', value=None, flags='cf_family', why='w', column='own')]
    resolve_all.apply_sbc_award_members(rows, mf)
    assert rows[0]['status'] == 'component_sum' and rows[0]['value'] == D(1700000) and '[PlanName=DirectorsStockAwardPlan]' in rows[0]['nodes']


def test_an_in_text_item_reference_at_a_line_start_is_not_a_heading():
    # XOM FY2015 10-K p. 82: 'Item 1A. Risk Factors for a more complete discussion of risks.' wraps to a line start inside Item 8
    import text_disclosure as td
    t = 'Item 1A. Risk Factors\nrisks\nItem 8. Financial Statements and Supplementary Data\nnotes\nItem 1A. Risk Factors for a more complete discussion of risks.\nThe cost was $ 5 million.\n'
    assert td.section_at(td.sections(t), t.index('The cost')) == 'item8_notes'


def test_two_filer_error_rows_for_one_fact_key_by_stored_value(tmp_path):
    # STX FY2024 10-K R9 stores the FY2024 DPS (2,800,000) and the FY2022 DPS (2,770,000) under one (accession, tag, qtrs)
    p = tmp_path / 'e.csv'
    p.write_text('accession,tag,qtrs,xbrl_value,printed_value,evidence\nA1,CommonStockDividendsPerShareDeclared,4,2800000,2.80,x\n'
                 'A1,CommonStockDividendsPerShareDeclared,4,2770000,2.77,y\n')
    import standard_inputs
    errs = standard_inputs.filer_xbrl_errors(str(p))
    nf = {'A1': 'CommonStockDividendsPerShareDeclared|4|2800000~CommonStockDividendsPerShareDeclared|4|2770000'}
    standard_inputs.apply_filer_errors([], nf, errs)
    assert nf['A1'] == 'CommonStockDividendsPerShareDeclared|4|2.80~CommonStockDividendsPerShareDeclared|4|2.77'


def test_combined_ci_takes_the_later_parent_note_fact_and_profit_loss_only_net_income_the_later_parent():
    # Dhairya Group C 6 / B 2026-11-17: CRWD FY2021 CI -91,319K and net income -92,629K from the FY2022 10-K comparative column
    import standard_inputs
    rows = [dict(cik='1', data_point='comprehensive_income', period_end='2021-01-31', accession='A21', status='combined', tags='', nodes='X [R5.htm:6]', value=None),
            dict(cik='1', data_point='comprehensive_income', period_end='2022-01-31', accession='A22', status='mapped', tags='ComprehensiveIncomeNetOfTax',
                 nodes='ComprehensiveIncomeNetOfTax=-238361000 [NOTE]', value='-238361000')]
    comp = {'A22': 'ComprehensiveIncomeNetOfTax|4|-91319000|2021-01-31'}
    assert str(standard_inputs.comparative_fill(rows, comp, set())[('A21', 'comprehensive_income')]['value']).startswith('-91319000')
    ni = [dict(cik='1', data_point='net_income', period_end='2021-01-31', accession='A21', status='no_role', tags='', nodes='', value=None),
          dict(cik='1', data_point='net_income', period_end='2022-01-31', accession='A22', status='mapped', tags='NetIncomeLoss', nodes='NetIncomeLoss=-234802000 [R5.htm:24]', value='-234802000')]
    comp = {'A22': 'NetIncomeLoss|4|-92629000|2021-01-31'}
    assert str(standard_inputs.comparative_fill(ni, comp, set(), {'A21': 'ProfitLoss|4|-92629000'})[('A21', 'net_income')]['value']).startswith('-92629000')
    assert ('A21', 'net_income') not in standard_inputs.comparative_fill(ni, comp, set(), {'A21': 'ProfitLoss|4|-1~NetIncomeLoss|4|-2'})   # own parent fact: no fill
    assert ('A21', 'net_income') not in standard_inputs.comparative_fill(ni, comp, set())
    ni[1].update(tags='ProfitLoss', nodes='ProfitLoss=-234802000 [R5.htm:24]')   # the later 10-K's figure must be the parent element
    assert ('A21', 'net_income') not in standard_inputs.comparative_fill(ni, {'A22': 'ProfitLoss|4|-92629000|2021-01-31'}, set(), {'A21': 'ProfitLoss|4|-92629000'})


def test_pre_filing_fy2_instant_is_printed_when_the_element_is_the_data_point():
    # Dhairya Group B/C 2026-11-17: CRWD FY2018 cash 63,179K is the first 10-K's cash-flow beginning balance (no restricted cash: equals BS cash)
    import standard_inputs
    rows = [dict(cik='1', data_point='cash_and_equivalents', period_end='2018-01-31', accession='B', status='not_presented', tags='', nodes='', value=None, flags='before_first_10k'),
            dict(cik='1', data_point='cash_and_equivalents', period_end='2020-01-31', accession='A20', status='mapped', tags='CashAndCashEquivalentsAtCarryingValue',
                 nodes='CashAndCashEquivalentsAtCarryingValue=264798000 [R2.htm:3]', value='264798000')]
    comp = {'A20': 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents|0|63179000|2018-01-31'}
    nf = {'A20': 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents|0|264798000'}
    c = standard_inputs.comparative_fill(rows, comp, {'cash_and_equivalents'}, nf)[('B', 'cash_and_equivalents')]
    assert str(c['value']).startswith('63179000') and c['window'] == 'FY-2' and c['loc'] == 'NOTE'
    assert ('B', 'cash_and_equivalents') not in standard_inputs.comparative_fill(rows, comp, {'cash_and_equivalents'}, {'A20': 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents|0|270000000'})   # restricted cash
    rows[0]['flags'] = ''
    assert ('B', 'cash_and_equivalents') not in standard_inputs.comparative_fill(rows, comp, {'cash_and_equivalents'}, nf)   # only a pre-filing year


def test_other_income_never_fills_from_a_relabelled_line_while_interest_sits_inside():
    # Dhairya wave 2B 11 (X59 guard): NOW FY2019 'Interest income and other income (expense), net' 58,345K; the FY2021 10-K relabels it
    # 'Other income (expense), net' 58M with no interest line for 2019 -> no fill. A later filing that prints interest income for the year may fill.
    import standard_inputs
    rows = [dict(cik='1', data_point='interest_income', period_end='2019-12-31', accession='A19', status='combined', tags='', nodes='', value=None),
            dict(cik='1', data_point='other_income_expense_net', period_end='2019-12-31', accession='A19', status='not_presented', tags='', nodes='', value=None),
            dict(cik='1', data_point='other_income_expense_net', period_end='2021-12-31', accession='A21', status='mapped', tags='OtherNonoperatingIncomeExpense',
                 nodes='OtherNonoperatingIncomeExpense=20 [R5.htm:19]', value='20')]
    comp = {'A21': 'OtherNonoperatingIncomeExpense|4|58000000|2019-12-31'}
    assert ('A19', 'other_income_expense_net') not in standard_inputs.comparative_fill(rows, comp, set())
    comp = {'A21': 'OtherNonoperatingIncomeExpense|4|3000000|2019-12-31~InvestmentIncomeInterest|4|55000000|2019-12-31'}
    assert ('A19', 'other_income_expense_net') in standard_inputs.comparative_fill(rows, comp, set())


def test_class_with_issued_and_treasury_completes_the_class_sum_and_non_economic_classes_drop(monkeypatch):
    # ACN FY2025 (wave 3A, WRONG served 302,358 = the Class X count): Class A issued 657,964,764 - treasury 36,108,842 = 621,855,922;
    # OrdinaryShares 40,000 all in treasury. Class X counts for ACN (ruling Dhairya 2026-12-25: paired stand-in); the
    # non-economic path is exercised with a listed test issuer
    import resolve_bs
    monkeypatch.setitem(resolve_bs.NON_ECONOMIC, '0000000001', {'CommonClassX'})
    cpv = '~'.join(['4|10|CommonStockSharesIssued|Ordinary shares, shares issued (in shares)|ClassOfStock=CommonClassA;|657964764',
                    '4|10|CommonStockSharesIssued|Ordinary shares, shares issued (in shares)|ClassOfStock=CommonClassA;EquityComponents=CommonStock;|657965000',
                    '4|10|CommonStockSharesIssued|Ordinary shares, shares issued (in shares)|ClassOfStock=CommonClassX;|302358',
                    '4|10|CommonStockSharesIssued|Ordinary shares, shares issued (in shares)|ClassOfStock=OrdinaryShares;|40000',
                    '4|11|CommonStockSharesOutstanding|Ordinary shares, shares outstanding (in shares)|ClassOfStock=CommonClassX;|302358',
                    '4|12|TreasuryStockCommonShares|Treasury shares, ordinary shares (in shares)|ClassOfStock=CommonClassA;|36108842',
                    '4|12|TreasuryStockCommonShares|Treasury shares, ordinary shares (in shares)|ClassOfStock=OrdinaryShares;|40000'])
    r = resolve_bs.shares(dict(cik='1', cpv=cpv), {}, {})
    assert r['value'] == D(621855922) and r['rule'] == 'derived_issued_less_treasury' and 'CommonClassX' in r['why']
    assert 'OrdinaryShares' not in r['nodes'] and 'CommonClassX]' not in r['nodes']   # fully in treasury: no node; non-economic: left out
    r = resolve_bs.shares(dict(cik='999', cpv=cpv), {}, {})   # an economic Class X counts
    assert r['value'] == D(621855922 + 302358)
    assert resolve_bs.shares(dict(cik='1467373', cpv=cpv), {}, {})['value'] == D(622158280)   # ACN: Class X is in
    # the guard: a stated paired-unit count that differs from the class count replaces it, so units count once
    monkeypatch.setitem(resolve_bs.PAIRED_UNITS, ('0001467373', 'CommonClassX', 'acc'), D(290000))
    r = resolve_bs.shares(dict(a='acc', cik='1467373', cpv=cpv), {}, {})
    assert r['value'] == D(621855922 + 290000) and 'PairedExchangeableUnits[ClassOfStock=CommonClassX]=290000' in r['nodes']
    assert resolve_bs.shares(dict(a='other', cik='1467373', cpv=cpv), {}, {})['value'] == D(622158280)


def test_working_capital_sign_follows_the_element_when_the_filer_flips_its_calc_weight():
    # QCOM FY2019 (wave 3B, WRONG served +273M): 'Inventories 273' (an inflow) added to operating cash at +1; IncreaseDecreaseInInventories
    # is credit, so a valid calc uses -1: the fact's sign is inverted -> -273 (the FY2020-21 10-Ks carry -273 for 2019)
    f = dict(a='A', calc='7|NetCashProvidedByUsedInOperatingActivities|IncreaseDecreaseInInventories|1~7|NetCashProvidedByUsedInOperatingActivities|IncreaseDecreaseInAccountsPayable|1')
    rows = [dict(accession='A', data_point='cf_inventory_change', status='mapped', value='273000000', tags='IncreaseDecreaseInInventories', nodes='', flags='', column='own'),
            dict(accession='A', data_point='cf_ap_change', status='mapped', value='50', tags='IncreaseDecreaseInAccountsPayable', nodes='', flags='', column='own')]
    resolve_all.apply_cf_weight_flip(rows, [f])
    assert rows[0]['value'] == D(-273000000) and 'calc_weight_flip' in rows[0]['flags']
    assert rows[1]['value'] == '50'   # a debit element at +1 is the valid weight
    rows[0].update(value='273000000', flags='')
    resolve_all.apply_cf_weight_flip(rows, [dict(f, calc=f['calc'].replace('IncreaseDecreaseInInventories|1', 'IncreaseDecreaseInInventories|-1'))])
    assert rows[0]['value'] == '273000000'


def _lp_rows(dp, own_tag, own_val, later_tag, later_own_val, own_loc='R4.htm:14', later_loc='R4.htm:14', status='mapped', flags=''):
    return [dict(cik='1', ticker='X', data_point=dp, period_end='2016-12-31', accession='A16', status=status, value=own_val, tags=own_tag,
                 nodes=f'{own_tag}={own_val} [{own_loc}]', column='own', flags=''),
            dict(cik='1', ticker='X', data_point=dp, period_end='2017-12-31', accession='A17', status=status, value='1', tags=own_tag,
                 nodes=f'{own_tag}=1 [{own_loc}]', column='own', flags=''),
            dict(cik='1', ticker='X', data_point=dp, period_end='2018-12-31', accession='A18', status=status, value=later_own_val, tags=later_tag,
                 nodes=f'{later_tag}={later_own_val} [{later_loc}]', column='own', flags=flags)]


def _lp_face(*tags):
    return [dict(a='A18', lines='~'.join(f'IS|4|{i}|{t}|0|0|terseLabel|x|1' for i, t in enumerate(tags)))]


def test_one_vintage_per_year_takes_the_latest_print_of_the_same_line():
    # Dhairya rulings 2026-11-17 (one vintage per year): VLO FY2016 operating income 3,572 first print; the FY2018 10-K prints 3,534 (ASU 2017-07 recast)
    rows = _lp_rows('operating_income', 'OperatingIncomeLoss', '3572000000', 'OperatingIncomeLoss', '4572000000')
    comp = {'A18': 'OperatingIncomeLoss|4|3534000000|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('OperatingIncomeLoss'))[0]
    assert r['value'] == D(3534000000) and r['accession'] == 'A18' and r['column'] == 'comparative' and 'latest_print' in r['flags'] and '@A18]' in r['nodes']
    assert '[R4.htm:0@A18]' in r['nodes']   # the later filing's own line for the element, not the own filing's line
    # a rounded later copy that agrees within half its unit never replaces the precise figure (LRCX goodwill '$1.6 billion')
    rows = _lp_rows('operating_income', 'OperatingIncomeLoss', '1626528000', 'OperatingIncomeLoss', '4572000000')
    assert resolve_all.apply_latest_print(rows, {'A18': 'OperatingIncomeLoss|4|1600000000|2016-12-31'}, _lp_face('OperatingIncomeLoss'))[0]['value'] == '1626528000'
    # a ratio fact under the element is not the figure (LOW 0.0593)
    rows = _lp_rows('net_income', 'NetIncomeLoss', '4281000000', 'NetIncomeLoss', '7000000000')
    assert resolve_all.apply_latest_print(rows, {'A18': 'NetIncomeLoss|4|0.0593|2016-12-31'}, _lp_face('NetIncomeLoss'))[0]['value'] == '4281000000'


def test_latest_print_guards_line_role_note_figures_and_flipped_sources():
    # NFLX FY2015: the later filing carries the element only as a rounded note fact: no replacement of the face line
    rows = _lp_rows('research_and_development', 'ResearchAndDevelopmentExpense', '650788000', 'ResearchAndDevelopmentExpense', '981300000', later_loc='NOTE')
    comp = {'A18': 'ResearchAndDevelopmentExpense|4|570000000|2016-12-31'}
    assert resolve_all.apply_latest_print(rows, comp, _lp_face('OtherTag'))[0]['value'] == '650788000'
    # PFE FY2021: the later filing resolves revenue to a new total; the own element is now a part line: kept
    rows = _lp_rows('revenue', 'RevenueFromContractWithCustomerExcludingAssessedTax', '81288000000', 'Revenues', '58496000000')
    comp = {'A18': 'RevenueFromContractWithCustomerExcludingAssessedTax|4|73636000000|2016-12-31~Revenues|4|81288000000|2016-12-31'}
    assert resolve_all.apply_latest_print(rows, comp, _lp_face('RevenueFromContractWithCustomerExcludingAssessedTax', 'Revenues'))[0]['value'] == '81288000000'
    # FTNT FY2018: a taxonomy-deprecated element (SalesRevenueNet) follows the later filing's line
    rows = _lp_rows('revenue', 'SalesRevenueNet', '1801200000', 'RevenueFromContractWithCustomerExcludingAssessedTax', '2594400000', own_loc='R4.htm:8', later_loc='R4.htm:8')
    comp = {'A18': 'RevenueFromContractWithCustomerExcludingAssessedTax|4|1804600000|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('RevenueFromContractWithCustomerExcludingAssessedTax'))[0]
    assert r['value'] == D(1804600000) and r['tags'] == 'RevenueFromContractWithCustomerExcludingAssessedTax'
    # AVGO: a different concept in the later filing (ProfitLoss for NetIncomeLoss) is not a rename
    rows = _lp_rows('net_income', 'NetIncomeLoss', '1692000000', 'ProfitLoss', '2724000000')
    assert resolve_all.apply_latest_print(rows, {'A18': 'ProfitLoss|4|1784000000|2016-12-31'}, _lp_face('ProfitLoss'))[0]['value'] == '1692000000'
    # QCOM FY2017: a later filing whose own cell has inverted signs is no source
    rows = _lp_rows('cf_inventory_change', 'IncreaseDecreaseInInventories', '200000000', 'IncreaseDecreaseInInventories', '-273000000', flags='calc_weight_flip')
    assert resolve_all.apply_latest_print(rows, {'A18': 'IncreaseDecreaseInInventories|4|-200000000|2016-12-31'}, _lp_face('IncreaseDecreaseInInventories'))[0]['value'] == '200000000'
    # Dhairya 2026-11-17 definition: per-share figures and share counts follow the latest print too (split-adjusted history), flagged
    rows = _lp_rows('basic_eps', 'EarningsPerShareBasic', '4.80', 'EarningsPerShareBasic', '6.00')
    r = resolve_all.apply_latest_print(rows, {'A18': 'EarningsPerShareBasic|4|1.20|2016-12-31'}, _lp_face('EarningsPerShareBasic'))[0]
    assert r['value'] == D('1.20') and 'split_adjusted' in r['flags'] and '4.80' in r['why']
    rows = _lp_rows('basic_eps', 'EarningsPerShareBasic', '7.70', 'EarningsPerShareBasic', '9.00')   # a restatement, not a split
    r = resolve_all.apply_latest_print(rows, {'A18': 'EarningsPerShareBasic|4|7.92|2016-12-31'}, _lp_face('EarningsPerShareBasic'))[0]
    assert r['value'] == D('7.92') and 'split_adjusted' not in r['flags']
    rows = _lp_rows('dividends_per_share', 'CommonStockDividendsPerShareDeclared', '2.77', 'CommonStockDividendsPerShareDeclared', '2.80')   # a coarser copy
    assert resolve_all.apply_latest_print(rows, {'A18': 'CommonStockDividendsPerShareDeclared|4|2.8|2016-12-31'}, _lp_face('CommonStockDividendsPerShareDeclared'))[0]['value'] == '2.77'
    # a power-of-1000 ratio is a filer scale error, never a split (MCD weighted shares 727.9 in later filings)
    rows = _lp_rows('weighted_basic_shares', 'WeightedAverageNumberOfSharesOutstandingBasic', '727900000', 'WeightedAverageNumberOfSharesOutstandingBasic', '713400')
    assert resolve_all.apply_latest_print(rows, {'A18': 'WeightedAverageNumberOfSharesOutstandingBasic|4|727900|2016-12-31'}, _lp_face('WeightedAverageNumberOfSharesOutstandingBasic'))[0]['value'] == '727900000'


def test_latest_print_component_sum_with_one_renamed_line_and_c1_derivation():
    # MSFT FY2016 opex: the FY2018 10-K prints the impairment line under ImpairmentAndRestructuringExpenses: 32,358 -> 32,296
    own = 'GeneralAndAdministrativeExpense=4563 [R2.htm:14]; SellingAndMarketingExpense=14697 [R2.htm:13]; ImpairmentIntegrationAndRestructuringExpenses=1110 [R2.htm:15]'
    later = 'GeneralAndAdministrativeExpense=4754 [R2.htm:12]; SellingAndMarketingExpense=17469 [R2.htm:11]; ImpairmentAndRestructuringExpenses=0 [R2.htm:13]'
    rows = _lp_rows('operating_expenses', 'x', '20370', 'x', '22223', status='component_sum')
    rows[0]['nodes'], rows[2]['nodes'] = own, later
    comp = {'A18': 'GeneralAndAdministrativeExpense|4|4563|2016-12-31~SellingAndMarketingExpense|4|14635|2016-12-31~ImpairmentAndRestructuringExpenses|4|1110|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('GeneralAndAdministrativeExpense', 'SellingAndMarketingExpense', 'ImpairmentAndRestructuringExpenses'))[0]
    assert r['value'] == D(20308)
    # MPC FY2018 GP: a C1 derivation takes the latest filing's revenue and cost of revenue together (86,086 - 77,047 = 9,039)
    rows = _lp_rows('gross_profit', 'x', '11048', 'x', '4046', status='derived')
    rows[0]['nodes'] = 'RevenueFromContractWithCustomerExcludingAssessedTax=95750 [R2.htm:2]; RevenueFromRelatedParties=754 [R2.htm:4]; -CostOfGoodsAndServicesSold=85456 [R2.htm:10]'
    rows[2]['nodes'] = 'RevenueFromContractWithCustomerExcludingAssessedTax=69779 [R2.htm:2]; -CostOfGoodsAndServicesSold=65733 [R2.htm:9]'
    comp = {'A18': 'RevenueFromContractWithCustomerExcludingAssessedTax|4|86086|2016-12-31~CostOfGoodsAndServicesSold|4|77047|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('RevenueFromContractWithCustomerExcludingAssessedTax', 'CostOfGoodsAndServicesSold'))[0]
    assert r['value'] == D(9039)


def _isf(lines, calc):
    f = dict(cik='1', a='A', p='2025-12-31', fd='2026-02-01', calc=calc,
             lines='~'.join(f'IS|2|{i + 1}|{t}|0|0|terseLabel|{lb}|{v}' for i, (t, lb, v) in enumerate(lines)))
    from resolve import parse, face
    return f, [l for l in face(parse(f)[0], 'IS') if l['val'] is not None]


def test_opex_from_a_costs_block_less_cost_of_revenue_and_lines_served_as_nonoperating():
    # BMY FY2018 (wave 3C opex_split_from_combined_costs_total, exact tie): 'Total Expenses' 16,593 = cost 6,467 + MS&A 4,551 + R&D 6,332
    # + amortization 97 + other (income)/expense (854); the other line serves other income -> opex 10,980
    lines = [('Revenues', 'Total Revenues', 22561), ('CostOfGoodsAndServicesSold', 'Cost of products sold', 6467),
             ('SellingGeneralAndAdministrativeExpense', 'Marketing, selling and administrative', 4551), ('ResearchAndDevelopmentExpense', 'Research and development', 6332),
             ('AmortizationOfIntangibleAssets', 'Amortization of acquired intangible assets', 97), ('OtherNonoperatingIncomeExpense', 'Other (income)/expense, net', -854),
             ('CostsAndExpenses', 'Total Expenses', 16593)]
    calc = '~'.join(f'4|CostsAndExpenses|{t}|1' for t, _, _ in lines[1:6])
    f, isf = _isf(lines, calc)
    tot = isf[-1]
    cor = dict(accession='A', data_point='cost_of_revenue', status='mapped', tags='CostOfGoodsAndServicesSold', nodes='CostOfGoodsAndServicesSold=6467 [R2.htm:2]', column='own')
    oth = dict(accession='A', data_point='other_income_expense_net', status='mapped', tags='OtherNonoperatingIncomeExpense', nodes='OtherNonoperatingIncomeExpense=-854 [R2.htm:6]', column='own')
    r = dict(accession='A', data_point='operating_expenses')
    got = resolve_all._opex_from_costs_block([cor, oth, r], r, f, tot, isf, cor)
    assert got['value'] == D(10980) and 'OtherNonoperatingIncomeExpense' not in got['nodes']
    f2, isf2 = _isf(lines[:-1] + [('CostsAndExpenses', 'Total Expenses', 16594)], calc)   # not an exact tie: no split
    assert resolve_all._opex_from_costs_block([cor, oth, r], r, f2, isf2[-1], isf2, cor) is None


def test_opex_lines_without_an_operating_income_line_need_the_pretax_tie():
    # ETN FY2025 (wave 2A opex_without_oi_line): 27,448 - 17,131 - 4,311 - 797 - 241 + (-37) = 4,931 vs printed 4,932 (rounding): ties
    lines = [('RevenueFromContractWithCustomerExcludingAssessedTax', 'Net sales', 27448), ('CostOfRevenue', 'Cost of products sold', 17131),
             ('SellingGeneralAndAdministrativeExpense', 'Selling and administrative expense', 4311), ('ResearchAndDevelopmentExpense', 'Research and development expense', 797),
             ('InterestExpenseNonoperating', 'Interest expense - net', 241), ('OtherNonoperatingIncomeExpense', 'Other expense (income) - net', -37),
             ('IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Income before income taxes', 4932)]
    w = {'RevenueFromContractWithCustomerExcludingAssessedTax': 1, 'OtherNonoperatingIncomeExpense': 1}
    calc = '~'.join(f"3|{lines[-1][0]}|{t}|{w.get(t, -1)}" for t, _, _ in lines[:-1])
    f, isf = _isf(lines, calc)
    assert resolve_all._pretax_ties(f, isf)
    lines[-1] = (lines[-1][0], lines[-1][1], 5932)
    f, isf = _isf(lines, calc)
    assert not resolve_all._pretax_ties(f, isf)
    assert resolve_all.NONOP_NEXT.search('InterestIncomeExpenseNet Interest expense - net') and resolve_all.NONOP_NEXT.search('xyz_FinanceNet Interest income, net')


def test_absolute_no_repurchase_sentences_and_the_except_clause():
    # AMZN FY2019 10-K p. 47; DHR FY2021 Item 5 (2019 excepted: the Envista split-off exchange) - worker findings 2026-11-17
    import text_disclosure as td
    amzn = 'Item 8. Financial Statements\nThere were no repurchases of common stock in 2017 , 2018 , or 2019 .\n'
    for y in ('2017', '2018', '2019'):
        r = td.read_cell(amzn, dict(data_point='share_buybacks', period_end=f'{y}-12-31', own='1'))
        assert r['decision'] == 'mapped' and str(r['value']) == '0'
    dhr = ('Item 5. Market\nExcept in connection with the Envista Split-Off in 2019, neither the Company nor any "affiliated purchaser" repurchased any shares '
           'of Company common stock during 2021, 2020 or 2019.\n')
    assert td.read_cell(dhr, dict(data_point='share_buybacks', period_end='2020-12-31', own='1'))['decision'] == 'mapped'
    assert td.read_cell(dhr, dict(data_point='share_buybacks', period_end='2019-12-31', own='1'))['decision'] == 'open'


def test_costs_block_leaves_out_nonoperating_lines_by_element():
    # COP FY2019: 'Total Costs and Expenses' 27,146 holds purchased commodities (cost of revenue), interest and debt expense (served on
    # interest_expense), other nonoperating expense 65 and foreign-currency gains (66): opex = the operating lines only, 14,395
    lines = [('Revenues', 'Sales and other operating revenues', 32567), ('CostOfPurchasedOilAndGas', 'Purchased commodities', 11842),
             ('OperatingCostsAndExpenses', 'Production and operating expenses', 5322), ('SellingGeneralAndAdministrativeExpense', 'SG&A', 556),
             ('ExplorationExpense', 'Exploration expenses', 743), ('DepreciationDepletionAndAmortization', 'DD&A', 6090), ('AssetImpairmentCharges', 'Impairments', 405),
             ('TaxesExcludingIncomeAndExciseTaxes', 'Taxes other than income taxes', 953), ('AccretionExpenseIncludingAssetRetirementObligations', 'Accretion', 326),
             ('InterestAndDebtExpense', 'Interest and debt expense', 778), ('ForeignCurrencyTransactionGainLossBeforeTax', 'Foreign currency transaction (gains) losses', -66),
             ('OtherNonoperatingExpense', 'Other expenses', 65), ('CostsAndExpenses', 'Total Costs and Expenses', 27146)]
    calc = '~'.join(f"4|CostsAndExpenses|{t}|{-1 if t == 'ForeignCurrencyTransactionGainLossBeforeTax' else 1}" for t, _, _ in lines[1:-1])
    f, isf = _isf(lines, calc)
    cor = dict(accession='A', data_point='cost_of_revenue', status='mapped', tags='CostOfPurchasedOilAndGas', nodes='CostOfPurchasedOilAndGas=11842 [R2.htm:2]', column='own')
    ie = dict(accession='A', data_point='interest_expense', status='mapped', tags='InterestAndDebtExpense', nodes='InterestAndDebtExpense=778 [R2.htm:10]', column='own')
    r = dict(accession='A', data_point='operating_expenses')
    got = resolve_all._opex_from_costs_block([cor, ie, r], r, f, isf[-1], isf, cor)
    assert got['value'] == D(14395) and 'OtherNonoperatingExpense' not in got['nodes'] and 'ForeignCurrency' not in got['nodes']


def test_bank_cash_is_the_cash_flow_total_that_ties_to_the_two_cash_lines():
    # C FY2019 (rulings 2026-11-17): cash and due from banks 23,967 + deposits with banks 169,952 = the cash-flow total 193,919; FY2015 the own
    # cash flow used 'cash and due from banks' only, the FY2018 10-K's opening balance restates it: 133,097, flag definition_change
    rows = [dict(cik='1', ticker='C', accession='A19', data_point='cash_and_equivalents', period_end='2019-12-31', status='combined', value=None, column='own',
                 flags='label_beyond;only_combined', nodes='CashAndDueFromBanks=23967 [R4.htm:11]', why='w'),
            dict(cik='1', ticker='C', accession='A15', data_point='cash_and_equivalents', period_end='2015-12-31', status='combined', value=None, column='own', flags='', nodes='', why='w')]
    nf = {'A19': 'CashAndDueFromBanks|0|23967~InterestBearingDepositsInBanks|0|169952~CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents|0|193919',
          'A15': 'CashAndDueFromBanks|0|20900~InterestBearingDepositsInBanks|0|112197'}
    comp = {'A18': 'CashAndCashEquivalentsAtCarryingValue|0|133097|2015-12-31', 'A19': 'CashAndCashEquivalentsAtCarryingValue|0|20900|2015-12-31'}   # a newer copy that does not tie is skipped
    filings = [dict(cik='1', a='A15', p='2015-12-31'), dict(cik='1', a='A18', p='2018-12-31'), dict(cik='1', a='A19', p='2019-12-31')]
    resolve_all.apply_bank_cash(rows, nf, comp, filings)
    assert rows[0]['value'] == D(193919) and rows[0]['flags'] == 'bank_cash_cf_row'
    assert rows[1]['value'] == D(133097) and rows[1]['accession'] == 'A18' and 'definition_change' in rows[1]['flags']
    rows[0].update(status='combined', value=None); nf['A19'] = nf['A19'].replace('193919', '193900')   # no tie: stays combined
    assert resolve_all.apply_bank_cash(rows[:1], nf, {}, filings)[0]['status'] == 'combined'


def test_latest_print_replays_product_service_member_lines_and_renamed_parts():
    # RTX FY2018 (wave 4A WRONG served): the own UTC print 49,985 (product + service member lines); the FY2020 10-K recasts the year for the
    # Otis / Carrier spin: 21,083 + 6,382 = 27,465 (the extract keys comparative member facts 'Tag[ProductOrService=Member]')
    rows = _lp_rows('cost_of_revenue', 'x', '49985', 'x', '28000', status='component_sum')
    nd = lambda p, s, loc: f'CostOfGoodsAndServicesSold[ProductOrService=Product]={p} [{loc}]; CostOfGoodsAndServicesSold[ProductOrService=Service]={s} [{loc}]'
    rows[0]['nodes'], rows[2]['nodes'] = nd(36754, 13231, 'R2.htm:12'), nd(21000, 7000, 'R2.htm:10')
    comp = {'A18': 'CostOfGoodsAndServicesSold[ProductOrService=Product]|4|21083|2016-12-31~CostOfGoodsAndServicesSold[ProductOrService=Service]|4|6382|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('CostOfGoodsAndServicesSold'))[0]
    assert r['value'] == D(27465)
    # RTX FY2016: every own line renamed (CostOfGoodsSold + CostOfServices -> the member lines), same count: the later resolution
    rows = _lp_rows('cost_of_revenue', 'x', '41460', 'x', '28000', status='component_sum')
    rows[0]['nodes'], rows[2]['nodes'] = 'CostOfGoodsSold=30325 [R2.htm:7]; CostOfServices=11135 [R2.htm:8]', nd(21000, 7000, 'R2.htm:10')
    comp = {'A18': 'CostOfGoodsAndServicesSold[ProductOrService=Product]|4|30304|2016-12-31~CostOfGoodsAndServicesSold[ProductOrService=Service]|4|11167|2016-12-31'}
    assert resolve_all.apply_latest_print(rows, comp, _lp_face('CostOfGoodsAndServicesSold'))[0]['value'] == D(41471)


def test_opex_is_the_costs_total_less_cost_of_revenue_when_the_band_sum_holds_it():
    # RTX FY2021: -sum of the band = 'Total costs and expenses' 59,853 + impairment 0 - other income 423 = 59,430 (holds cost of revenue 51,897):
    # opex = 59,853 - 51,897 = 7,956; MRVL labels its operating-expense total CostsAndExpenses: untouched
    f = dict(a='A', lines='IS|2|13|CostsAndExpenses|0|0|totalLabel|Total costs and expenses|59853')
    opex = dict(accession='A', data_point='operating_expenses', status='component_sum', value=D(59430), column='own', flags='',
                nodes='CostsAndExpenses=59853000000.0000 [R2.htm:13]; GoodwillImpairmentLoss=0 [R2.htm:14]; -OtherIncome=423 [R2.htm:15]')
    cor = dict(accession='A', data_point='cost_of_revenue', status='component_sum', value=D(51897), column='own',
               nodes='CostOfGoodsAndServicesSold[ProductOrService=Product]=41095 [R2.htm:10]; CostOfGoodsAndServicesSold[ProductOrService=Service]=10802 [R2.htm:10]')
    resolve_all.apply_opex_costs_total_less_cor([opex, cor], [f])
    assert opex['value'] == D(59853000000) - D(51897) and 'opex_from_printed_totals' in opex['flags']
    o3 = dict(opex, value=D(7956), flags='', nodes='CostsAndExpenses=59853 [R2.htm:13]; -CostOfGoodsAndServicesSold[ProductOrService=Product]=41095 [R2.htm:10]; -CostOfGoodsAndServicesSold[ProductOrService=Service]=10802 [R2.htm:10]')
    resolve_all.apply_opex_costs_total_less_cor([o3, cor], [f])
    assert o3['value'] == D(7956) and not o3['flags']   # the cost of revenue is already out of the sum: untouched
    g = dict(f, lines='IS|2|13|CostsAndExpenses|0|0|totalLabel|Total operating expenses|59853')
    o2 = dict(opex, value=D(59430), flags='')
    resolve_all.apply_opex_costs_total_less_cor([o2, cor], [g])
    assert o2['value'] == D(59430)


def test_a_recast_year_is_flagged_definition_change():
    # RTX FY2018: latest-print revenue 34,701 vs own 66,501 (> 10%): the year's latest-print cells carry definition_change
    rows = _lp_rows('revenue', 'Revenues', '66501', 'Revenues', '45000')
    comp = {'A18': 'Revenues|4|34701|2016-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, _lp_face('Revenues'))[0]
    assert 'definition_change' in r['flags']
    rows = _lp_rows('revenue', 'Revenues', '66501', 'Revenues', '45000')
    r = resolve_all.apply_latest_print(rows, {'A18': 'Revenues|4|66000|2016-12-31'}, _lp_face('Revenues'))[0]
    assert 'latest_print' in r['flags'] and 'definition_change' not in r['flags']


# ---- parent equity derived from total equity minus NCI of one filing, flagged for direct serving (.87; Dhairya 2026-11-21, VZ/T/PG)
def test_parent_equity_not_printed_is_total_equity_less_nci_flagged_equity_parent_derived():
    # VZ FY2024 R6: "Noncontrolling interests | 1,338"; "Total equity | 100,575"; no parent-equity line
    face = [('BS', 'Assets', 'Total assets', 384711), ('BS', 'Liabilities', 'Total liabilities', 284136),
            ('BS', 'CommonStockValue', 'Common stock', 429), ('BS', 'RetainedEarningsAccumulatedDeficit', 'Reinvested earnings', 98808),
            ('BS', 'MinorityInterest', 'Noncontrolling interests', 1338),
            ('BS', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'Total equity', 100575),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total liabilities and equity', 384711)]
    f = filing(face)
    eq = 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'
    f['calc'] = '~'.join([f"2|LiabilitiesAndStockholdersEquity|{c}|1" for c in ('Liabilities', eq)]
                         + [f"2|{eq}|{c}|1" for c in ('CommonStockValue', 'RetainedEarningsAccumulatedDeficit', 'MinorityInterest')])
    r = resolve.resolve(f)[0]['stockholders_equity']
    assert r['status'] == 'derived' and r['value'] == 99237
    assert 'equity_parent_derived' in r['note'].split(';')
    assert r['nodes'].startswith(eq + '=') and '-MinorityInterest=1338' in r['nodes']


# ---- X148 (approver FAIL LKSP FY2025, b742be713, 10-K 0001477932-26-000781 R4): a SPAC prints no revenue; its first line
# 'General and administrative expenses' (GeneralAndAdministrativeExpense 360,173) was served as revenue by the top-line fallback
LKSP = [('IS', 'GeneralAndAdministrativeExpense', 'General and administrative expenses', 360173),
        ('IS', 'OperatingIncomeLoss', 'Loss from Operations', -360173),
        ('IS', 'InvestmentIncomeInterest', 'Interest earned on investments held in Trust Account', 2000000),
        ('IS', 'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest', 'Income (loss) before income taxes', 1639827),
        ('IS', 'NetIncomeLoss', 'Net Income (Loss)', 1639827)]


def _rev(face, calc=''):
    f = filing(face); f['calc'] = calc
    return resolve.resolve(f)[0].get('revenue')


def test_x148_an_expense_first_line_is_never_the_revenue_top_line():
    for calc in ('', '2|OperatingIncomeLoss|GeneralAndAdministrativeExpense|-1'):
        r = _rev(LKSP, calc)
        assert r is None or r.get('value') is None, r
    # a custom element neither its name nor its label marks as an expense, which the calc subtracts, is not revenue either
    r = _rev([('IS', 'SponsorCharges', 'Sponsor charges', 5, True)] + LKSP[1:2], '2|OperatingIncomeLoss|SponsorCharges|-1')
    assert r is None or r.get('value') is None, r
    # a real top line still serves: 'Net sales' first
    r = _rev([('IS', 'Revenues', 'Net sales', 100), ('IS', 'CostOfRevenue', 'Cost of sales', 60), ('IS', 'NetIncomeLoss', 'Net income', 40)])
    assert r is not None and r['value'] == D(100)
