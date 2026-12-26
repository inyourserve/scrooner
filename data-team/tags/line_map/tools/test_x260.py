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
    r = run(LOOP)   # patent amortization under the financing-cost element, and no debt
    assert r['value'] == D(211845) and r['flags'] == '', r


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
    assert ra.apply_debt_cost_not_da([row(CACC)], [f, far], {}, {})[0]['value'] == D(26600000)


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
