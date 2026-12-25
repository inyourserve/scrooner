"""Tests for total_debt.py region and resolve.py pretax position (run: python3 this file)."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import total_debt, resolve


def _f(lines, calc=''):
    return dict(cik='753308', a='0000753308-18-000013', p='2017-12-31', fd='2018-02-16', calc=calc,
                lines='~'.join(f"{st}|5|{i + 1}|{t}|0|0||{lb}|{'' if v is None else v}" for i, (st, t, lb, v) in enumerate(lines)))


def test_utility_capitalization_debt_after_the_equity_line_is_debt():
    # NEE FY2017: CAPITALIZATION (common equity, long-term debt) is printed before current liabilities
    f = _f([('BS', 'Assets', 'Total assets', 97), ('BS', 'StockholdersEquity', 'Common shareholders equity', 30),
            ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 31463), ('BS', 'CommercialPaper', 'Commercial paper', 1687),
            ('BS', 'LongTermDebtCurrent', 'Current maturities of long-term debt', 1676), ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 97)])
    rows = total_debt.run([f], [], {})
    own = next(r for r in rows if r['column'] == 'own')
    assert own['status'] == 'component_sum' and D(own['value']) == D(34826)


def test_pretax_is_found_by_position_under_any_node_that_subtracts_tax():
    # COP FY2015: the node above tax is IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest
    calc = 'g|IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest|IncomeFromContinuingOperationsBeforeIncomeTaxes|1~g|IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest|IncomeTaxExpenseBenefit|-1'
    f = _f([('IS', 'Revenues', 'Revenues', 30), ('IS', 'IncomeFromContinuingOperationsBeforeIncomeTaxes', 'Income before income taxes', -7239),
            ('IS', 'IncomeTaxExpenseBenefit', 'Income tax', -2868), ('IS', 'IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest', 'Income from continuing operations', -4371)], calc)
    out, _ = resolve.resolve(f)
    assert out['income_before_tax']['value'] == D(-7239)


def test_debt_to_affiliates_is_debt_when_its_label_names_debt():
    # TMUS FY2016: 'Long-term debt to affiliates' (DueToAffiliateNoncurrent); 'Payables to affiliates' is not debt
    f = _f([('BS', 'Assets', 'Total assets', 65), ('BS', 'DueToAffiliateCurrent', 'Payables to affiliates', 125), ('BS', 'DebtCurrent', 'Short-term debt', 354),
            ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 21832), ('BS', 'DueToAffiliateNoncurrent', 'Long-term debt to affiliates', 5600),
            ('BS', 'StockholdersEquity', 'Total stockholders equity', 20)])
    own = next(r for r in total_debt.run([f], [], {}) if r['column'] == 'own')
    assert D(own['value']) == D(27786)


def test_pre842_capital_lease_is_the_present_value_not_the_gross_total():
    # AMZN FY2015: CapitalLeaseObligations 7,452 (gross) beside Current 3,027 + Noncurrent 4,212 (present value 7,239)
    calc = 'g|OtherLiabilitiesNoncurrent|CapitalLeaseObligationsNoncurrent|1'
    f = _f([('BS', 'Assets', 'Total assets', 65), ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 8235), ('BS', 'OtherLiabilitiesNoncurrent', 'Other long-term liabilities', 9249),
            ('BS', 'StockholdersEquity', 'Total stockholders equity', 13)], calc)
    vals = [dict(a=f['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in (('CapitalLeaseObligations', 7452), ('CapitalLeaseObligationsCurrent', 3027), ('CapitalLeaseObligationsNoncurrent', 4212))))]
    own = next(r for r in total_debt.run([f], vals, {}) if r['column'] == 'own')
    assert D(own['value']) == D(8235 + 7239), own
    # the nodes cite the present-value parts, not CapitalLeaseObligations (whose stored fact is the gross 7,452: AMZN perimeter DISAGREE)
    assert own['tags'].split('+') == ['LongTermDebtNoncurrent', 'CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent'], own['tags']



def test_current_ltd_inside_accrued_and_build_to_suit_obligations_are_debt():
    # Dhairya 2026-11-16, AMZN FY2016: LTD 7,694 + capital leases 3,997 + 5,080 + current LTD 1,056 (inside 'Accrued expenses and other')
    # + pre-842 finance lease obligations 144 + 2,439 = 20,410
    calc = 'g|OtherLiabilitiesNoncurrent|CapitalLeaseObligationsNoncurrent|1'
    face_ = [('BS', 'Assets', 'Total assets', 83), ('BS', 'AccruedLiabilitiesCurrent', 'Accrued expenses and other', 13739), ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 7694),
             ('BS', 'OtherLiabilitiesNoncurrent', 'Other long-term liabilities', 12607), ('BS', 'StockholdersEquity', 'Total stockholders equity', 19)]
    notes = (('CapitalLeaseObligations', 9406), ('CapitalLeaseObligationsCurrent', 3997), ('CapitalLeaseObligationsNoncurrent', 5080), ('LongTermDebtCurrent', 1056),
             ('FinanceLeaseObligationsCurrent', 144), ('FinanceLeaseObligationsNoncurrent', 2439))
    f = _f(face_, calc)
    vals = [dict(a=f['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in notes))]
    own = next(r for r in total_debt.run([f], vals, {}) if r['column'] == 'own')
    assert D(own['value']) == D(20410), own
    # a current-debt line already claimed: the note's current portion is not added again
    g = _f(face_[:2] + [('BS', 'DebtCurrent', 'Short-term debt', 1056)] + face_[2:], calc)
    vals = [dict(a=g['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in notes))]
    own = next(r for r in total_debt.run([g], vals, {}) if r['column'] == 'own')
    assert D(own['value']) == D(20410), own
    # an ASC 842 finance lease beside them: the pre-842 obligations are not added
    vals = [dict(a=f['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in notes + (('FinanceLeaseLiability', 500),)))]
    own = next(r for r in total_debt.run([f], vals, {}) if r['column'] == 'own')
    assert 'FinanceLeaseObligationsCurrent' not in own['tags'], own
    # the long-term line is the total including the current portion (no noncurrent element): nothing added
    h = _f([face_[0], face_[1], ('BS', 'LongTermDebt', 'Long-term debt', 8750)] + face_[3:], calc)
    vals = [dict(a=h['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in notes))]
    assert 'LongTermDebtCurrent' not in next(r for r in total_debt.run([h], vals, {}) if r['column'] == 'own')['tags']
    # a calc arc places the current portion inside a claimed line: not added again
    k = _f(face_, calc + '~g|LongTermDebtNoncurrent|LongTermDebtCurrent|1')
    vals = [dict(a=k['a'], vals='~'.join(f"{t}|0|2017-12-31|{v}" for t, v in notes))]
    assert 'LongTermDebtCurrent' not in next(r for r in total_debt.run([k], vals, {}) if r['column'] == 'own')['tags']

if __name__ == '__main__':
    n = 0
    for k, v in list(globals().items()):
        if k.startswith('test_'): v(); n += 1
    print(n, 'tests passed')


def test_pre842_capital_lease_with_only_the_current_part_is_cited_under_that_element():
    # NVDA FY2018 (0001045810-18-000010): only CapitalLeaseObligationsCurrent 5 is tagged at 2018-01-28 (no total, no
    # noncurrent). The 5 is added (calc parent not a debt line) and cited as CapitalLeaseObligationsCurrent, the fact the
    # filing carries; citing CapitalLeaseObligations left the served sum with no stored fact for the part
    calc = 'g|OtherLiabilitiesCurrent|CapitalLeaseObligationsCurrent|1'
    f = _f([('BS', 'Assets', 'Total assets', 900), ('BS', 'OtherLiabilitiesCurrent', 'Accrued and other current liabilities', 50),
            ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 100), ('BS', 'StockholdersEquity', 'Total stockholders equity', 300)], calc)
    own = _own(total_debt.run([f], _vals(f, ('CapitalLeaseObligationsCurrent', '2017-12-31', 5)), {}))
    assert D(own['value']) == D(105), own
    assert own['tags'].split('+') == ['LongTermDebtNoncurrent', 'CapitalLeaseObligationsCurrent'], own['tags']


# ---- RULEBOOK D07 / D10 / D12 (Ritwik measurement 2026-11-17: total_debt rules without a test)
_FACE = [('BS', 'Assets', 'Total assets', 900), ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 100),
         ('BS', 'OtherLiabilitiesNoncurrent', 'Other long-term liabilities', 70), ('BS', 'StockholdersEquity', 'Total stockholders equity', 300)]


def _vals(f, *facts):
    return [dict(a=f['a'], vals='~'.join(f'{t}|0|{d}|{v}' for t, d, v in facts))]


def _own(rows):
    return next(r for r in rows if r['column'] == 'own')


def test_d07_both_columns_and_the_most_precise_of_several_facts():
    f = _f(_FACE)
    vals = _vals(f, ('LongTermDebtNoncurrent', '2016-12-31', 9000), ('LongTermDebtNoncurrent', '2016-12-31', 9012), ('LongTermDebtNoncurrent', '2017-12-31', 100))
    rows = total_debt.run([f], vals, {})
    comp = next(r for r in rows if r['column'] == 'comparative')
    assert comp['period_end'] == '2016-12-31' and D(comp['value']) == D(9012)   # a rounded copy (9,000) never wins
    assert D(_own(rows)['value']) == D(100)


def test_d10_note_finance_lease_follows_its_location():
    f = _f(_FACE)
    vals = _vals(f, ('FinanceLeaseLiability', '2017-12-31', 50))
    assert D(_own(total_debt.run([f], vals, {f['a']: 'out'}))['value']) == D(150)    # ExtensibleList 'out': added
    assert D(_own(total_debt.run([f], vals, {f['a']: 'in'}))['value']) == D(100)     # 'in': inside a debt line
    g = _f(_FACE, 'g|OtherLiabilitiesNoncurrent|FinanceLeaseLiability|1')            # no list, a non-debt calc parent: added
    r = _own(total_debt.run([g], _vals(g, ('FinanceLeaseLiability', '2017-12-31', 50)), {}))
    assert D(r['value']) == D(150) and 'calc parent OtherLiabilitiesNoncurrent' in r['parts']   # the calc arc is the evidence, not absence
    h = _f(_FACE, 'g|LongTermDebtNoncurrent|FinanceLeaseLiability|1')                # under a debt node: not added
    assert D(_own(total_debt.run([h], _vals(h, ('FinanceLeaseLiability', '2017-12-31', 50)), {}))['value']) == D(100)


def test_d12_pre842_capital_lease_by_location_member_calc_arc_or_reader_check():
    f = _f(_FACE)
    vals = _vals(f, ('CapitalLeaseObligations', '2017-12-31', 40))
    try:
        total_debt.LEASES[f['a']] = {'2017-12-31': [('CapitalLeaseObligations', 'us-gaap:OtherLiabilitiesNoncurrentMember', D(40))]}
        assert D(_own(total_debt.run([f], vals, {}))['value']) == D(140)               # located outside debt: added
        total_debt.LEASES[f['a']] = {'2017-12-31': [('CapitalLeaseObligations', 'us-gaap:LongTermDebtNoncurrentMember', D(40))]}
        r = _own(total_debt.run([f], vals, {}))
        assert D(r['value']) == D(100) and 'located in a debt line' in r['flags']      # a debt member: inside, skipped
    finally:
        total_debt.LEASES.pop(f['a'], None)
    r = _own(total_debt.run([f], vals, {}))                                            # no member, no calc arc: a reader decides
    assert D(r['value']) == D(100) and 'READER CHECK' in r['flags']
    g = _f(_FACE, 'g|OtherLiabilitiesNoncurrent|CapitalLeaseObligations|1')           # a non-debt calc parent: added
    assert D(_own(total_debt.run([g], _vals(g, ('CapitalLeaseObligations', '2017-12-31', 40)), {}))['value']) == D(140)


def test_tower_obligation_failed_sale_leaseback_is_debt():
    # TMUS FY2015 (wave 4A, perimeter definition 2026-11-17): 182 + 20,461 + 5,600 + 'Tower obligations' 2,658 = 28,901
    f = _f([('BS', 'Assets', 'Total assets', 900), ('BS', 'DebtCurrent', 'Short-term debt', 182), ('BS', 'LongTermDebtNoncurrent', 'Long-term debt', 20461),
            ('BS', 'DueToAffiliateNoncurrent', 'Long-term debt to affiliates', 5600), ('BS', 'SaleLeasebackTransactionAmountDueUnderFinancingArrangement', 'Tower obligations', 2658),
            ('BS', 'StockholdersEquity', 'Total stockholders equity', 300)])
    assert D(_own(total_debt.run([f], [], {}))['value']) == D(28901)


def test_fhlb_advances_and_warehouse_lines_are_debt_population_audit_2026_12_21():
    # FDBC FY2019: 'FHLB advances' tagged AdvancesFederalHomeLoanBank beside short-term borrowings and a finance lease line;
    # CPSS FY2016: 'Warehouse lines of credit' (WarehouseAgreementBorrowings) beside subordinated renewable notes
    for t, v in (('AdvancesFederalHomeLoanBank', 15000), ('WarehouseAgreementBorrowings', 103358)):
        assert total_debt.DEBT.match(t)
        f = _f([('BS', 'Assets', 'Total assets', 900), ('BS', 'Deposits', 'Total deposits', 835),
                ('BS', 'ShortTermBorrowings', 'Short-term borrowings', 37839), ('BS', t, 'Advances', v),
                ('BS', 'Liabilities', 'Total liabilities', 903), ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 900)])
        own = next(r for r in total_debt.run([f], [], {}) if r['column'] == 'own')
        assert D(own['value']) == D(37839 + v), own


def test_d21_failed_sale_leaseback_current_portion_tagged_per_transaction_is_debt():
    # VIAV FY2017 10-K 0000912093-17-000022 (ruling 2026-12-25): face 'Long-term debt' ConvertibleDebtNoncurrent 931.4M; the
    # Eningen and Santa Rosa financing obligations sit in other non-current liabilities (calc arc) as the undimensioned
    # CapitalLeaseObligationsNoncurrent 27.8M; their current portions 0.1M + 0.8M exist ONLY per SaleLeasebackTransactionDescriptionAxis
    # member (R100, committed evidence _debt-sale-leaseback-instance-2026-12-25.csv). Total debt 931.4 + 27.8 + 0.9 = 960.1M.
    a = '0000912093-17-000022'
    f = dict(cik='912093', a=a, p='2017-06-30', fd='2017-08-29', calc='g|OtherLiabilitiesNoncurrent|CapitalLeaseObligationsNoncurrent|1',
             lines='~'.join(f"BS|4|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, lb, v) in enumerate((
                 ('Assets', 'Total assets', 2600000000), ('ConvertibleDebtNoncurrent', 'Long-term debt', 931400000),
                 ('OtherLiabilitiesNoncurrent', 'Other non-current liabilities', 200000000),
                 ('StockholdersEquity', 'Total stockholders equity', 900000000)))))
    vals = _vals(f, ('CapitalLeaseObligationsNoncurrent', '2017-06-30', 27800000), ('CapitalLeaseObligationsNoncurrent', '2016-06-30', 28700000),
                 ('ConvertibleDebtNoncurrent', '2016-06-30', 583300000))
    saved = total_debt.LEASES.pop(a, None)
    try:
        total_debt.load_slb()
        rows = total_debt.run([f], vals, {})
        own = _own(rows)
        assert D(own['value']) == D(960100000), own
        assert ('CapitalLeaseObligationsCurrent[SaleLeasebackTransactionDescription=EningenSiteSaleAndLeasebackTransaction]' in own['tags']
                and 'CapitalLeaseObligationsCurrent[SaleLeasebackTransactionDescription=SantaRosaSaleLeasebackTransaction]' in own['tags']), own['tags']
        comp = next(r for r in rows if r['column'] == 'comparative')
        assert D(comp['value']) == D(583300000 + 28700000 + 900000), comp
        # the members do not partition the taken noncurrent (another obligation in it): nothing added
        vals2 = _vals(f, ('CapitalLeaseObligationsNoncurrent', '2017-06-30', 30000000))
        assert D(_own(total_debt.run([f], vals2, {}))['value']) == D(931400000 + 30000000)
    finally:
        total_debt.LEASES.pop(a, None)
        if saved is not None: total_debt.LEASES[a] = saved


def test_d22_other_capital_lease_part_located_only_by_member_is_added():
    # YUMC FY2016 10-K 0001564590-17-003681: face 'Capital lease obligations' (noncurrent) 28M; the current portion 1M exists only
    # under BalanceSheetLocationAxis = AccountsPayableAndOtherCurrentLiabilities (R69; committed pre-842 location evidence). 28 + 1 = 29M.
    a = '0001564590-17-003681'
    f = dict(cik='1673358', a=a, p='2016-12-31', fd='2017-02-28', calc='',
             lines='~'.join(f"BS|5|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, lb, v) in enumerate((
                 ('Assets', 'Total assets', 7000000000), ('AccountsPayableAndAccruedLiabilitiesCurrent', 'Accounts payable and other current liabilities', 1000000000),
                 ('CapitalLeaseObligationsNoncurrent', 'Capital lease obligations', 28000000), ('StockholdersEquity', 'Total equity', 3000000000)))))
    vals = _vals(f, ('CapitalLeaseObligationsNoncurrent', '2016-12-31', 28000000))
    saved = total_debt.LEASES.pop(a, None)
    try:
        total_debt.LEASES.clear(); total_debt.load_evidence()
        own = _own(total_debt.run([f], vals, {}))
        assert D(own['value']) == D(29000000), own
        assert 'CapitalLeaseObligationsCurrent[BalanceSheetLocation=AccountsPayableAndOtherCurrentLiabilities]' in own['tags'], own['tags']
        # a debt member: inside a debt line, not added
        total_debt.LEASES[a] = {'2016-12-31': [('CapitalLeaseObligationsCurrent', 'us-gaap:ShortTermBorrowingsMember', D(1000000))]}
        r = _own(total_debt.run([f], vals, {}))
        assert D(r['value']) == D(28000000) and 'located in a debt line' in r['flags'], r
    finally:
        total_debt.LEASES.pop(a, None)
        if saved is not None: total_debt.LEASES[a] = saved


def _face(a, rows, calc=''):
    return dict(cik='1', a=a, p='2019-12-31', fd='2020-02-20', calc=calc,
                lines='~'.join(f"BS|4|{i + 1}|{t}|{1 if c else 0}|0||{lb}|{'' if v is None else v}" for i, (t, c, lb, v) in enumerate(rows)))


def test_d24_face_finance_lease_or_financing_obligation_line_is_debt():
    # NEM FY2019 (0001164727-21-000027, FY2020 10-K comparative): debt 0 + 6,138 and the custom face lines 'Current lease and other
    # financing obligations' 100 and 'Lease and other financing obligations' 596 -> 6,834 (ruling D24, 2026-12-25)
    rows = [('Assets', 0, 'Total assets', 40000), ('LeaseAndOtherFinancingObligationsCurrent', 1, 'Current lease and other financing obligations (Note 26)', 100),
            ('DebtCurrent', 0, 'Debt (Note 25)', 0), ('LongTermDebtNoncurrent', 0, 'Debt (Note 25)', 6138),
            ('LeaseAndOtherFinancingObligationsNoncurrent', 1, 'Lease and other financing obligations (Note 26)', 596),
            ('OperatingLeaseLiabilityNoncurrent', 0, 'Operating lease and other financing obligations', 77),
            ('OtherLiabilitiesNoncurrent', 0, 'Other liabilities, including financing obligations', 900),
            ('StockholdersEquity', 0, 'Total equity', 20000)]
    own = _own(total_debt.run([_face('0001164727-21-000027', rows)], [], {}))
    assert D(own['value']) == D(6834), own
    # CRM FY2018: build-to-suit 'Financing obligation, leased facility' (custom) 198,226 beside debt 1,719,498 (us-gaap tag line too)
    rows = [('Assets', 0, 'Total assets', 21000000), ('LongTermDebtCurrent', 0, 'Debt, current', 1024717), ('LongTermDebtNoncurrent', 0, 'Debt, noncurrent', 694781),
            ('FinancingObligationLeasedFacility', 1, 'Financing obligation, leased facility', 198226), ('StockholdersEquity', 0, 'Total stockholders equity', 9000000)]
    own = _own(total_debt.run([_face('0001108524-18-000011', rows)], [], {}))
    assert D(own['value']) == D(1024717 + 694781 + 198226), own


def test_d23_capital_lease_outside_an_exactly_tied_debt_note_total():
    # DIS FY2019: face current 8,857 + noncurrent 38,129 = note LongTermDebt 46,986 = commercial paper 5,342 + notes 39,424 + other 2,220
    # (no lease component) -> the note capital leases 5 + 146 are outside the debt total: 47,137 (ruling D23, 2026-12-25)
    rows = [('Assets', 0, 'Total assets', 190000), ('LongTermDebtCurrent', 0, 'Current portion of borrowings', 8857),
            ('LongTermDebtNoncurrent', 0, 'Borrowings', 38129), ('StockholdersEquity', 0, 'Total equity', 90000)]
    calc = '9|LongTermDebt|CommercialPaper|1~9|LongTermDebt|SeniorNotes|1~9|LongTermDebt|OtherLongTermDebt|1'
    f = _face('0001744489-19-000225', rows, calc)
    notes = (('LongTermDebt', 46986), ('CommercialPaper', 5342), ('SeniorNotes', 39424), ('OtherLongTermDebt', 2220),
             ('CapitalLeaseObligationsCurrent', 5), ('CapitalLeaseObligationsNoncurrent', 146))
    own = _own(total_debt.run([f], _vals(f, *((t, '2019-12-31', v) for t, v in notes)), {}))
    assert D(own['value']) == D(47137) and 'D23 tie: LongTermDebt 46986' in own['parts'], own
    # no exact tie (the components miss by 1): a reader decides
    off = tuple((t, v + (1 if t == 'OtherLongTermDebt' else 0)) for t, v in notes)
    r = _own(total_debt.run([f], _vals(f, *((t, '2019-12-31', v) for t, v in off)), {}))
    assert D(r['value']) == D(46986) and 'READER CHECK' in r['flags'], r
    # the face current/noncurrent split of the same total is not an instrument list
    g = _face('0001744489-19-000225', rows, '9|LongTermDebt|LongTermDebtCurrent|1~9|LongTermDebt|LongTermDebtNoncurrent|1')
    r = _own(total_debt.run([g], _vals(g, *((t, '2019-12-31', v) for t, v in notes)), {}))
    assert D(r['value']) == D(46986) and 'READER CHECK' in r['flags'], r


def test_d23_a_maturity_schedule_is_not_an_instrument_list():
    # WFC FY2015: LongTermDebt ties to its maturities by year; WFC keeps capital leases inside the debt-note total: no D23 tie
    rows = [('Assets', 0, 'Total assets', 1800000), ('LongTermDebt', 0, 'Long-term debt', 199536), ('StockholdersEquity', 0, 'Total equity', 190000)]
    calc = '9|LongTermDebt|LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths|1~9|LongTermDebt|LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive|1'
    f = _face('0000072971-16-001045', rows, calc)
    notes = (('LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths', 36), ('LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive', 199500),
             ('CapitalLeaseObligations', 8))
    r = _own(total_debt.run([f], _vals(f, *((t, '2019-12-31', v) for t, v in notes)), {}))
    assert D(r['value']) == D(199536) and 'READER CHECK' in r['flags'], r
