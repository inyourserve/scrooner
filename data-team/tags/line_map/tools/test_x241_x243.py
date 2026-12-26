"""X241 capex label test, X242 non-trade receivable on a standard element, X243 D&A note fact without intangibles.
Fixtures are the printed lines of the filings read 2026-12-26 (USD millions)."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as ra
from resolve_cf import resolve_cf

OP = ('NetCashProvidedByUsedInOperatingActivities', 100, 'Net cash from operating activities')
INV = ('NetCashProvidedByUsedInInvestingActivities', -50, 'Net cash used in investing activities')
FIN = ('NetCashProvidedByUsedInFinancingActivities', -20, 'Net cash used in financing activities')
PPE, NET = 'PaymentsToAcquirePropertyPlantAndEquipment', 'PaymentsForProceedsFromProductiveAssets'


def filing(rows, a='0000000001-25-000001'):
    lines = '~'.join(f"CF|8|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, v, lb) in enumerate(rows))
    return dict(cik='1', a=a, p='2024-12-31', fd='2025-02-01', lines=lines, calc='')


def capex(*investing):
    return resolve_cf(filing([OP, *investing, INV, FIN]), {})['capex']


def test_x241_wmb_dispositions_line_is_not_capex():
    # 0000107263-18-000006 R8
    r = capex((PPE, 2399, 'Capital expenditures'), (NET, 41, 'Dispositions - net'))
    assert r['value'] == D(2399) and r['tags'] == PPE


def test_x241_dks_deposits_line_is_not_capex():
    # 0001089063-18-000029 R8
    r = capex((PPE, D('474.347'), 'Capital expenditures'), (NET, D('2.344'), 'Deposits and purchases of other assets'))
    assert r['value'] == D('474.347')


def test_x241_a_net_line_alone_that_names_no_asset_is_open_with_the_reason():
    r = capex((NET, 7, 'Decrease (increase) in other assets'))
    assert r['status'] == 'no_role' and r['value'] is None and 'names no property' in r['why']


def test_x241_negative_lines_that_name_an_asset_are_unchanged():
    assert capex((PPE, 30, 'Capital expenditures'))['value'] == D(30)
    assert capex((PPE, 30, 'Capital expenditures'), (NET, 4, 'Purchases of equipment, net'))['value'] == D(34)
    assert capex((NET, 9, 'Capital expenditures, net of dispositions'))['value'] == D(9)
    # the label test is for the net element only: a PP&E element with a bare label stays
    assert capex((PPE, 12, 'Additions'))['value'] == D(12)


def test_x241_is_the_quarter_paths_test():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'scripts', 'slot_records'))
    import cf_da_capex_variants as lane
    from scrooner_pipeline.mapper import cell_rules
    assert lane.names_capex_asset is cell_rules.names_capex_asset


AR = 'IncreaseDecreaseInReceivables'
RJF = 'Brokerage client receivables and other receivables, net'   # 0000720005-26-000086 R8


def test_x242_rjf_brokerage_receivables_never_serve_the_ar_change():
    f = filing([(AR, 579, RJF), OP, INV, FIN])
    r = resolve_cf(f, {(AR, 4): D(579)})['cf_ar_change']   # the barred element's own fact is no way back in
    assert r['status'] == 'no_role' and r['value'] is None and 'X242' in r['why']


def test_x242_the_last_guard_holds_a_later_refill():
    f = filing([(AR, 579, RJF), OP, INV, FIN])
    row = dict(data_point='cf_ar_change', status='mapped', value=D(579), tags=AR, nodes=f'{AR}=579 [R8.htm:1]', accession=f['a'], flags='combined:x', why='')
    out = ra.apply_non_trade_ar_change([row], [f])[0]
    assert out['status'] == 'no_role' and out['value'] is None and out['flags'] == 'non_trade_receivable'


def test_x242_negative_trade_receivables_are_unchanged():
    for tag, label in (('IncreaseDecreaseInAccountsReceivable', 'Accounts receivable'), (AR, 'Receivables'), (AR, 'Client receivables'), (AR, 'Trade and other receivables')):
        f = filing([(tag, 7, label), OP, INV, FIN])
        r = resolve_cf(f, {})['cf_ar_change']
        assert r['status'] == 'mapped' and r['value'] == D(7), label
        row = dict(data_point='cf_ar_change', status='mapped', value=D(7), nodes=f'{tag}=7 [R8.htm:1]', accession=f['a'], flags='', why='')
        assert ra.apply_non_trade_ar_change([row], [f])[0]['value'] == D(7), label


def test_x242_negative_a_line_led_by_trade_receivables_stays_served():
    for label in ('Accounts and interest receivable',   # CQP
                  '(Increase) decrease in accounts receivable and income taxes receivable',   # BCO
                  'Change in accrued interest and fees receivable, net',   # STT
                  'Accounts receivable and interest receivable from university partners'):
        f = filing([(AR, 7, label), OP, INV, FIN])
        r = resolve_cf(f, {})['cf_ar_change']
        assert r['status'] == 'mapped' and r['value'] == D(7), label
        row = dict(data_point='cf_ar_change', status='mapped', value=D(7), nodes=f'{AR}=7 [R8.htm:1]', accession=f['a'], flags='', why='')
        assert ra.apply_non_trade_ar_change([row], [f])[0]['value'] == D(7), label


def test_x242_non_trade_receivables_are_still_held():
    for label in (RJF, 'Accrued interest receivable and other assets', 'Accrued interest and other receivables', 'Interest receivable',
                  'Change in Refundable Income Taxes', 'Accounts receivable from brokers'):
        assert resolve_cf(filing([(AR, 7, label), OP, INV, FIN]), {})['cf_ar_change']['value'] is None, label


def test_x241_chtr_cable_system_acquisitions_are_not_capex():
    # 0001091667-17-000030 R7: PP&E 5,325 printed beside 'Sales (purchases) of cable systems, net' 28,810
    r = capex((PPE, 5325, 'Purchases of property, plant and equipment'), (NET, 28810, 'Sales (purchases) of cable systems, net'))
    assert r['value'] == D(5325)


DDA, AM = 'DepreciationDepletionAndAmortization', 'AmortizationOfIntangibleAssets'


def da(value, cik='820027', end='2024-12-31', **kw):
    return dict(dict(cik=cik, data_point='depreciation_and_amortization', period_end=end, status='mapped', value=D(value), tags=DDA,
                     nodes=f'{DDA}={value} [NOTE]', accession='a', column='own', flags='da_incl_accretion;note_split', why=''), **kw)


def facts(dda, am):
    return {'a': f'{DDA}|4|{dda}~{AM}|4|{am}'}


def test_x243_amp_note_fact_without_intangibles_is_summed_from_the_filing_read():
    # 0000820027-26-000016 R64 142, R99 56; the R8 line 159 nets accretion
    r = ra.apply_da_note_intangibles([da(142000000, cik='0000820027')], facts(142000000, 56000000))[0]
    assert r['value'] == D(198000000) and r['status'] == 'component_sum'
    assert 'derived:depreciation+amortization' in r['flags'].split(';') and 'R64' in r['why'] and 'R99' in r['why']
    assert DDA in r['nodes'] and AM in r['nodes']


def test_x243_negative_a_fact_that_covers_intangibles_is_unchanged():
    # RSG: the note fact holds the intangible amortization; no read says otherwise
    r = ra.apply_da_note_intangibles([da(1677, cik='1060391')], facts(1677, 79))[0]
    assert r['value'] == D(1677) and r['status'] == 'mapped'


def test_x243_a_fact_smaller_than_the_intangible_amortization_cannot_hold_it():
    r = ra.apply_da_note_intangibles([da(40, cik='9')], facts(40, 55), reads={})[0]
    assert r['value'] == D(95)


def test_x243_a_read_does_not_apply_to_a_restated_fact():
    r = ra.apply_da_note_intangibles([da(150000000)], facts(150000000, 56000000))[0]
    assert r['value'] == D(150000000)


def test_x242_a_brokerage_line_outside_the_ar_elements_stays_no_line():
    # SCHW: IncreaseDecreaseInBrokerageReceivables was never a candidate, so there is no held line to name
    f = filing([('IncreaseDecreaseInBrokerageReceivables', -44, 'Receivables from brokerage clients'), OP, INV, FIN])
    assert resolve_cf(f, {})['cf_ar_change']['status'] == 'not_presented'
