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
LOOP = [('Depreciation', 'Depreciation expense', 333866), ('AmortizationOfFinancingCosts', 'Amortization expense', 63579)]   # 0001477932-17-002605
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


def test_x260_loop_fy2017_the_element_names_the_debt_cost_when_the_label_does_not():
    r = run(LOOP)
    assert r['value'] == D(333866) and r['tags'] == 'Depreciation', r


def test_x260_csw_fy2024_a_line_that_mixes_debt_cost_with_intangibles_is_held():
    assert held(run(CSW))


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
