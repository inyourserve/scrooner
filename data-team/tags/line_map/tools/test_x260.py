"""X260: amortization of debt-issuance cost and of debt discount is interest, never D&A. Fixtures are the printed cash-flow
lines of the filings read 2026-12-26 (full dollars)."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as ra
from test_x241_x243 import pipeline

CR = ra.resolve_cf._cell_rules()
OCF = 'NetCashProvidedByUsedInOperatingActivities'
DEP = ('Depreciation', 'Depreciation', 5000)
VBIO = [DEP, ('AdjustmentForAmortization', 'Amortization of debt discount and debt issuance costs', 97000)]   # 0001437749-26-010343 R6
LOOP = [('Depreciation', 'Depreciation expense', 148266), ('AmortizationOfFinancingCosts', 'Amortization expense', 63579)]   # 0001477932-16-010876
CACC = [('Depreciation', 'Depreciation', 3600000), ('AmortizationOfFinancingCostsAndDiscounts', 'Amortization', 23000000)]   # 0000885550-26-000047
DLHC = [('DepreciationAmortizationAndDebtCosts', 'Depreciation and amortization', 1724),   # 0001628280-17-012307
        ('AmortizationOfFinancingCosts', 'Amortization of debt financing costs as interest expense', 268)]
CPRT = [('DepreciationAmortizationAndAccretionNet', 'Depreciation and amortization, including debt cost', 57441000)]   # 0000900075-17-000044
CSW = [('Depreciation', 'Depreciation', 13961000),   # 0001624794-24-000032
       ('AmortizationofIntangiblesandDebtIssuanceCost', 'Amortization of intangible and other assets', 23688000)]


def filing(lines, a='a', end='2024-12-31'):
    body = [f"CF|6|{14 + i}|{t}|0|0||{lb}|{v}" for i, (t, lb, v) in enumerate(lines)]
    body.append(f"CF|6|40|{OCF}|0|0||Net cash from operating activities|1")
    return dict(cik='9', a=a, p=end, fd='2025-02-01', lines='~'.join(body), calc='')


def row(lines, n=None, end='2024-12-31', **kw):
    used = lines if n is None else lines[:n]
    return dict(dict(cik='9', data_point='depreciation_and_amortization', period_end=end, accession='a', column='own', flags='', why='',
                     status='mapped' if len(used) == 1 else 'component_sum', tags='+'.join(t for t, _, _ in used),
                     value=D(sum(v for _, _, v in used)),
                     nodes='; '.join(f"{t}={v} [R6.htm:{14 + i}]" for i, (t, _, v) in enumerate(used))), **kw)


def run(lines, n=None, notes='', **kw):
    return ra.apply_debt_cost_not_da([row(lines, n, **kw)], [filing(lines)], {'a': notes} if notes else {}, {})[0]


def held(r):
    return r['status'] == 'no_role' and r['value'] is None and CR.X260_HOLD in r['flags'].split(';')


def test_x260_vbio_fy2025_debt_discount_is_taken_out_of_the_sum():
    r = run(VBIO)
    assert r['value'] == D(5000) and r['tags'] == 'Depreciation' and r['status'] == 'mapped', r
    assert 'x260_debt_cost_removed' in r['flags'] and '97000' not in r['nodes']


def test_x260_csw_fy2024_a_line_that_mixes_debt_cost_with_intangibles_is_held():
    assert held(run(CSW, notes='UnamortizedDebtIssuanceExpense|0|2100000'))


def test_x260_the_only_line_is_debt_cost():
    assert held(run(VBIO[1:]))


def test_x260_never_short_of_the_filings_intangible_amortization():
    assert held(run(VBIO, notes='AmortizationOfIntangibleAssets|4|20000'))
    lines = VBIO + [('AmortizationOfAcquiredIntangibleAssets', 'Amortization of acquired intangibles', 20000)]
    assert held(run(lines, n=2))


def test_x260_never_short_of_the_filings_total():
    assert held(run(VBIO, notes='DepreciationAndAmortization|4|40000'))


def test_x260_a_note_figure_equal_to_the_debt_cost_line_is_held():
    r = row(VBIO, tags='DepreciationAndAmortization', value=D(97000), nodes='DepreciationAndAmortization=97000 [NOTE]', status='mapped')
    assert held(ra.apply_debt_cost_not_da([r], [filing(VBIO)], {}, {})[0])


def test_x260_a_total_that_says_it_leaves_debt_cost_out_stands():
    lines = [('DepreciationAndAmortizationExcludingAmortizationOfDebtIssuanceCosts', 'Depreciation and amortization, excluding amortization of debt issuance costs', 900)]
    r = run(lines)
    assert r['value'] == D(900) and r['flags'] == '', r


def test_x260_an_element_or_label_that_leaves_debt_cost_out_is_clean():
    for tag in ('DepreciationDepletionAndAmortizationOtherThanAmortizationOfDebtDiscountPremium', 'DepreciationandAmortizationNetofAmortizationofDebtIssuanceCosts',
                'DepreciationandAmortizationLessAmortizationofDeferredFinancingCosts'):   # SSB, BAND, TSQ
        assert CR.da_debt_cost('Depreciation and amortization', tag) is None, tag
    assert CR.da_debt_cost('Amortization of deferred loan origination costs', 'AdjustmentForAmortization') is None
    assert CR.da_debt_cost('Amortization of debt discount', 'OtherDepreciationAndAmortization') == 'debt'   # ZDPY
    assert CR.da_debt_cost('Depreciation and amortization', 'DepreciationAndAmortizationIncludingDebtIssuanceCosts') == 'mixed_da'   # ODFL


def test_x260_loop_fy2016_an_element_alone_removes_nothing():
    r = run(LOOP, notes='DepreciationAndAmortization|4|211845')   # patent amortization under the financing-cost element, and no debt
    assert r['value'] == D(211845) and r['flags'] == '', r
    assert held(run(LOOP))   # without the filing's own total the figure is not released


def test_x260_cacc_fy2025_the_element_with_disclosed_debt_cost_is_removed():
    lines = CACC + [('PaymentsOfDebtIssuanceCosts', 'Debt issuance costs paid', 19800000)]
    r = run(lines, n=2)
    assert r['value'] == D(3600000) and 'x260_debt_cost_removed' in r['flags'], r
    r = run(CACC, notes='UnamortizedDebtIssuanceExpense|0|33900000')
    assert r['value'] == D(3600000), r


def test_x260_the_disclosure_may_sit_in_the_10k_a_year_either_side():
    other = filing([('PaymentsOfDebtIssuanceCosts', 'Debt issuance costs paid', 2328000)], a='b', end='2023-12-31')
    f = filing(CACC)
    assert ra.apply_debt_cost_not_da([row(CACC)], [f, other], {}, {})[0]['value'] == D(3600000)
    far = filing([('PaymentsOfDebtIssuanceCosts', 'Debt issuance costs paid', 2328000)], a='b', end='2021-12-31')
    assert held(ra.apply_debt_cost_not_da([row(CACC)], [f, far], {}, {})[0])   # not classified, and never released unproven


def test_x260_dlhc_fy2017_a_da_line_beside_its_own_debt_cost_line_is_clean():
    r = run(DLHC, n=1)
    assert r['value'] == D(1724) and r['flags'] == '', r


def test_x260_cprt_fy2017_the_note_total_without_debt_cost_is_served():
    notes = 'DepreciationDepletionAndAmortization|4|57000000~Depreciation|4|39600000~AmortizationOfIntangibleAssets|4|6800000'
    r = run(CPRT, notes=notes)
    assert r['value'] == D(57000000) and r['tags'] == 'DepreciationDepletionAndAmortization' and 'x260_debt_cost_removed' in r['flags'], r
    assert held(run(CPRT))
    assert held(run(CPRT, notes='DepreciationDepletionAndAmortization|4|39600000~Depreciation|4|39600000'))   # a part is no total
    assert held(run(CPRT, notes='DepreciationDepletionAndAmortization|4|57440000~Depreciation|4|39600000'))   # rounding takes no debt cost out


AVGO = [('Amortizationofintangibleandrightofuseassets', 'Amortization of intangible and right-of-use assets', 6335000000),   # 0001730168-20-000226 R6
        ('Depreciation', 'Depreciation', 570000000), ('AmortizationOfFinancingCostsAndDiscounts', 'Non-cash interest expense', 108000000)]
DRIO = [('Depreciation', 'Depreciation and impairment', 1327000),   # 0001558370-25-002527 R6
        ('AmortizationOfAcquiredIntangibleAssets', 'Amortization of acquired intangible assets', 6100000),
        ('AmortizationOfFinancingCosts', 'Non-Cash financial expenses', 516000)]


def only_depreciation(lines, notes=''):
    i = next(n for n, (t, _, _) in enumerate(lines) if t == 'Depreciation')
    r = row([lines[i]], tags='Depreciation', nodes=f"Depreciation={lines[i][2]} [R6.htm:{14 + i}]")
    return ra.apply_debt_cost_not_da([r], [filing(lines)], {'a': notes} if notes else {}, {})[0]


def incomplete(r):
    return r['status'] == 'no_role' and r['value'] is None and CR.DA_INCOMPLETE in r['flags'].split(';')


def test_x260_avgo_fy2020_depreciation_alone_is_held_incomplete():
    assert incomplete(only_depreciation(AVGO))
    assert CR.DA_INCOMPLETE in CR.X243_REASONS
    r = only_depreciation(AVGO[1:])   # no amortization outside it: nothing to hold
    assert r['value'] == D(570000000) and r['flags'] == '', r


def test_x260_drio_fy2024_depreciation_alone_is_held_incomplete():
    assert incomplete(only_depreciation(DRIO, 'AmortizationOfIntangibleAssets|4|6100000'))
    assert incomplete(only_depreciation(DRIO))


def test_x260_an_adjacent_year_classifies_but_never_gives_an_amount():
    other = filing([('Depreciation', 'Depreciation', 999), ('AmortizationOfFinancingCostsAndDiscounts', 'Amortization', 888),
                    ('PaymentsOfDebtIssuanceCosts', 'Debt issuance costs paid', 777)], a='b', end='2023-12-31')
    r = ra.apply_debt_cost_not_da([row(CACC)], [filing(CACC), other], {'b': 'DepreciationDepletionAndAmortization|4|555'}, {})[0]
    assert r['value'] == D(3600000) and r['nodes'] == 'Depreciation=3600000 [R6.htm:14]', r   # the cited filing's own figure
    total = 'DepreciationDepletionAndAmortization|4|57000000~Depreciation|4|39600000~AmortizationOfIntangibleAssets|4|6800000'
    r = ra.apply_debt_cost_not_da([row(CPRT)], [filing(CPRT), dict(other, a='b')], {'b': total}, {})[0]
    assert held(r), r   # another year's D&A total is never served


ODFL = [('DepreciationAndAmortizationIncludingDebtIssuanceCosts', 'Depreciation and amortization', 324449000)]   # 0000950170-24-020176 R7
AVGO23 = [('Amortizationofintangibleandrightofuseassets', 'Amortization of intangible and right-of-use assets', 3333000000),   # 0001730168-23-000096
          ('Depreciation', 'Depreciation', 502000000), ('AmortizationOfFinancingCostsAndDiscounts', 'Non-cash interest expense', 132000000)]
CORT = [('AmortizationOfFinancingCosts', 'Depreciation and amortization of property and equipment', 0),   # 0001628280-20-002122 R6, rows shifted
        ('DeferredIncomeTaxExpenseBenefit', 'Amortization of debt financing costs', 14000)]
CSW22 = [('Depreciation', 'Depreciation', 11572000),   # 0001624794-22-000040 R9
         ('AmortizationofIntangiblesandDebtIssuanceCost', 'Amortization of intangible and other assets', 25314000)]


def test_x260_odfl_fy2023_serves_the_income_statement_total_without_debt_cost():
    for notes in ('DepreciationAndAmortization|4|324435000~Depreciation|4|324000000',):
        r = run(ODFL, notes=notes)
        assert r['value'] == D(324435000) and r['tags'] == 'DepreciationAndAmortization', r
    f = filing(ODFL)
    f['lines'] += '~IS|4|9|DepreciationAndAmortization|0|0||Depreciation and amortization|324435000'
    r = ra.apply_debt_cost_not_da([row(ODFL)], [f], {'a': 'DepreciationAndAmortization|4|324435000'}, {})[0]
    assert r['value'] == D(324435000), r
    assert held(run(ODFL))   # no total in the filing: never released to the old figure


def test_x260_avgo_fy2023_is_held_incomplete():
    assert incomplete(only_depreciation(AVGO23))


def test_x260_cort_fy2019_a_shifted_zero_row_serves_the_tagged_total():
    r = run(CORT, n=1, notes='DepreciationDepletionAndAmortization|4|703000')
    assert r['value'] == D(703000) and r['tags'] == 'DepreciationDepletionAndAmortization', r
    assert held(run(CORT, n=1))   # no total tagged: the zero is never served
    assert held(run(CORT[:1], notes='DepreciationDepletionAndAmortization|4|703000'))   # no debt-cost line of its own


CDT = [('DepreciationExpense', 'Depreciation expense', 21000),   # 0001493152-26-016858 R6
       ('AdjustmentForAmortization', 'Amortization of prepaid directors and officers insurance', 1440000),
       ('AmortizationOfDebtIssuanceCosts', 'Amortization expense', 2404000)]


def test_x260_cdt_fy2025_prepaid_amortization_is_not_da():
    for lines in (CDT, CDT[:2]):
        r = run(lines, notes='Depreciation|4|21000')
        assert r['status'] == 'no_role' and r['value'] is None and CR.DA_PREPAID in r['flags'].split(';'), r
    assert CR.DA_PREPAID in CR.X243_REASONS
    assert not CR.da_prepaid('Depreciation and amortization, excluding prepaid insurance', 'DepreciationAndAmortization')


def test_x260_csw_fy2022_a_total_that_repeats_the_other_assets_is_not_served():
    notes = ('DepreciationDepletionAndAmortization|4|36408000~Depreciation|4|11572000~AmortizationOfIntangibleAssets|4|24800000'
             '~UnamortizedDebtIssuanceExpense|0|2100000')
    assert held(run(CSW22, notes=notes))


def test_x260_labels():
    for lb in ('Amortization of debt discount', 'Amortization of deferred financing fees', 'Write-off of debt issuance costs',
               'Amortization of discount on notes payable', 'Amortization of original issue discount'):
        assert CR.da_debt_cost(lb, 'AdjustmentForAmortization') == 'debt', lb
    assert CR.da_debt_cost('Depreciation, amortization and deferred financing costs', 'DepreciationAndAmortization') == 'mixed_da'
    for lb in ('Depreciation and amortization', 'Amortization of premium on debt securities', 'Amortization of intangible assets'):
        assert CR.da_debt_cost(lb, 'AdjustmentForAmortization') is None, lb


def test_x260_the_pipeline_never_serves_vbio_with_the_debt_discount(tmp_path):
    f = dict(filing(VBIO), cik='1', a='0001437749-26-010343')
    r = pipeline(tmp_path, [f], {})['depreciation_and_amortization']
    assert str(r['value']) == '5000' and 'x260_debt_cost_removed' in r['flags'], r
