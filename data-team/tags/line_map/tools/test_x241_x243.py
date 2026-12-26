"""X241 capex label test, X242 non-trade receivable on a standard element, X243 D&A note fact without intangibles.
Fixtures are the printed lines of the filings read 2026-12-26 (USD millions)."""
import csv, json, os, subprocess, sys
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
M = 1000000


def da(value, cik='9', end='2024-12-31', **kw):
    return dict(dict(cik=cik, data_point='depreciation_and_amortization', period_end=end, status='mapped', value=D(value) * M, tags=DDA,
                     nodes=f'{DDA}={value * M} [NOTE]', accession='a', column='own', flags='da_incl_accretion;note_split', why=''), **kw)


def da_filing(*is_lines, cik='9', end='2024-12-31', a='a'):
    lines = '~'.join(f"IS|2|{i + 1}|{t}|0|0||{lb}|{v * M}" for i, (t, v, lb) in enumerate(is_lines))
    return dict(cik=cik, a=a, p=end, fd='2025-02-01', lines=lines, calc='')


def facts(dda, am, dep=None, a='a'):
    f = f'{DDA}|4|{dda * M}~{AM}|4|{am * M}'
    return {a: f + (f'~Depreciation|4|{dep * M}' if dep is not None else '')}


def check(value, am, dep=None, is_lines=(), evidence=None, reads=None, **row):
    f = da_filing(*is_lines)
    return ra.apply_da_note_check([da(value, **row)], [f], facts(value, am, dep), {}, evidence or {}, reads or {})[0]


def held(r):
    return r['status'] == 'no_role' and r['value'] is None and 'x243_no_structural_evidence' in r['flags'].split(';')


def test_x243_amp_fy2024_is_summed_from_the_filing_read():
    # 0000820027-26-000016 R64 142, R99 56; the R8 line 159 nets accretion. The committed read file
    r = ra.apply_da_note_check([da(142, cik='0000820027')], [], facts(142, 56), {}, {})[0]
    assert r['value'] == D(198 * M) and r['status'] == 'component_sum'
    assert 'derived:depreciation+amortization' in r['flags'].split(';') and 'R64' in r['why'] and 'R99' in r['why']


# the known-wrong cells of the seeded sample (.runs/2026-12-26-x243-da-sample-15.md), USD millions
def test_x243_amp_fy2020_is_held():
    assert held(check(153, 31))   # R69 153 (PP&E), R105 31; correct 184


def test_x243_cwen_fy2022_and_fy2025_are_held():
    impure = 'Depreciation, amortization and accretion'
    assert held(check(512, 174, dep=502, is_lines=[('DepreciationAmortizationAndAccretionNet', 512, impure)]))
    assert held(check(682, 189, dep=662, is_lines=[('DepreciationAmortizationAndAccretionNet', 682, impure)]))


def test_x243_evr_takes_the_income_statement_total():
    for note, am, total in ((23, 8, 31), (27, 1, 28)):   # FY2019 22,946 vs 31,023; FY2021 27,737 vs 28,099
        r = check(note, am, is_lines=[('DepreciationAndAmortization', total, 'Depreciation and Amortization')])
        assert r['value'] == D(total * M) and r['status'] == 'mapped' and '[R2.htm:1]' in r['nodes'] and 'da_is_total' in r['flags']


def test_x243_lpx_fy2020_and_tds_fy2023_are_held():
    assert held(check(106, 5))
    assert held(check(865, 22, is_lines=[('DepreciationAmortizationAndAccretionNet', 915, 'Depreciation, amortization and accretion')]))


def test_x243_a_face_total_equal_to_the_fact_leaves_the_cell():
    r = check(303, 71, is_lines=[('DepreciationAndAmortization', 303, 'Depreciation and amortization')])
    assert r['value'] == D(303 * M) and r['status'] == 'mapped' and '[NOTE]' in r['nodes']


def test_x243_a_partial_or_impure_face_line_is_no_total():
    for tag, v, lb in (('DepreciationAndAmortization', 90, 'Depreciation and amortization'),   # smaller: a part
                       ('DepreciationAndAmortization', 200, 'Depreciation and amortization, excluding cost of sales'),
                       ('DepreciationAndAmortization', 200, 'Depreciation, amortization and impairment')):
        assert held(check(100, 30, is_lines=[(tag, v, lb)])), lb
    assert held(check(100, 30, is_lines=[('DepreciationAndAmortization', 120, 'Depreciation and amortization'),
                                         ('DepreciationAndAmortization', 130, 'Depreciation and amortization')]))


def test_x243_no_separate_amortization_leaves_the_fact():
    f = {'a': f'{DDA}|4|{100 * M}'}
    assert ra.apply_da_note_check([da(100)], [da_filing()], f, {}, {}, {})[0]['value'] == D(100 * M)


def test_x243_a_note_cell_that_split_no_combined_line_is_not_touched():
    assert check(100, 30, flags='note_only')['value'] == D(100 * M)


def test_x243_coverage_shown_by_calc_label_or_tie_leaves_the_fact():
    for kw in (dict(evidence={'a': {'dda_calc': [AM], 'dda_labels': []}}),
               dict(evidence={'a': {'dda_calc': [], 'dda_labels': ['Depreciation and amortization of intangible assets']}}),
               dict(dep=70)):
        r = check(100, 30, **kw)
        assert r['value'] == D(100 * M) and r['status'] == 'mapped', kw
    assert held(check(100, 30, evidence={'a': {'dda_calc': ['Depreciation'], 'dda_labels': ['Depreciation and amortization expense']}}))


def test_x243_the_tie_allows_rounding_and_no_more():
    assert check(706, 164, dep=540)['value'] == D(706 * M)   # CE FY2023
    assert held(check(706, 164, dep=530))


def test_x243_a_comparative_column_is_checked_against_its_own_year():
    comp = {'a': f'{AM}|4|{31 * M}|2020-12-31'}
    later = dict(cik='9', a='a', p='2022-12-31', fd='2023-02-01', lines='', calc='')
    r = ra.apply_da_note_check([da(153, end='2020-12-31', column='comparative')], [later], {}, comp, {}, {})[0]
    assert held(r)


def test_x243_the_face_total_is_read_in_the_cited_filings_own_column_for_the_year():
    # EXC FY2020: the FY2020 10-K prints 5,014, the FY2022 10-K restates the year without the spun-off business (note fact 2,891)
    original = da_filing(('DepreciationAndAmortization', 5014, 'Depreciation and amortization'), end='2020-12-31', a='old')
    later = da_filing(('DepreciationAndAmortization', 3325, 'Depreciation and amortization'), end='2022-12-31')
    row = da(2891, end='2020-12-31', column='comparative')
    comp = {'a': f'DepreciationAndAmortization|4|{2891 * M}|2020-12-31'}
    r = ra.apply_da_note_check([row], [original, later], {}, comp, {}, {})[0]
    assert r['value'] == D(2891 * M) and r['status'] == 'mapped'
    r = ra.apply_da_note_check([da(100, end='2020-12-31', column='comparative')], [later], {}, {'a': f'DepreciationAndAmortization|4|{130 * M}|2020-12-31'}, {}, {})[0]
    assert r['value'] == D(130 * M) and '2020-12-31 column' in r['nodes']


def test_x243_a_fact_smaller_than_the_intangible_amortization_cannot_hold_it():
    assert check(40, 55)['value'] == D(95 * M)


def test_x243_a_read_does_not_apply_to_a_restated_fact():
    r = ra.apply_da_note_check([da(150, cik='0000820027')], [da_filing(cik='0000820027')], facts(150, 56), {}, {})[0]
    assert held(r)


def test_x243_linkbase_reader():
    import da_note_evidence as ev
    ns = 'xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink"'
    loc = lambda lb, el: f'<link:loc xlink:label="{lb}" xlink:href="x.xsd#us-gaap_{el}"/>'
    terse = 'http://www.xbrl.org/2003/role/terseLabel'
    doc = (f'<link:linkbase {ns}><link:presentationLink>{loc("p", "Root")}{loc("d", DDA)}<link:presentationArc xlink:from="p" xlink:to="d" preferredLabel="{terse}"/></link:presentationLink>'
           f'<link:calculationLink>{loc("d", DDA)}{loc("x", "Mid")}{loc("am", AM)}<link:calculationArc xlink:from="d" xlink:to="x"/><link:calculationArc xlink:from="x" xlink:to="am"/></link:calculationLink>'
           f'<link:labelLink>{loc("d", DDA)}<link:label xlink:label="l" xlink:role="{terse}">Depreciation and amortization of intangibles</link:label><link:labelArc xlink:from="d" xlink:to="l"/></link:labelLink></link:linkbase>')
    assert ev.read_linkbases([doc]) == (['Depreciation and amortization of intangibles'], [AM, 'Mid'])


# ---- X243 third route: the single cash-flow D&A line
def cf_check(value, am, label, *more, tag='DepreciationDepletionAndAmortization', calc='', line=None, end='2024-12-31', comp=None, impair=None, **row):
    head = ('NetCashProvidedByUsedInOperatingActivitiesAbstract', '', 'Cash flows from operating activities')   # the real shape
    rows = [head, (tag, (value if line is None else line) * M, label), *[(t, v * M, lb) for t, v, lb in more], OP, INV, FIN]
    f = dict(filing(rows, a='a'), cik='9', calc=calc, p=end)
    return ra.apply_da_note_check([da(value, **row)], [f], facts(value, am) if end == '2024-12-31' else {}, comp or {}, {}, {}, {'a': impair} if impair else {})[0]


# TTC 0001047469-16-017295 / -15-009397: one tagged write-down, 1,383 in FY2015. In each fixture the cell's year is 2024.
TTC_IMPAIR = [['ImpairmentOfLongLivedAssetsHeldForUse', '2023-12-31', '1383000']]
TTC_LINE = 'Provision for depreciation, amortization, and impairment loss'


def test_x243_ttc_fy2015_holds_because_its_line_includes_a_write_down():
    # 63,143 = 50,322 depreciation + 11,438 amortization + 1,383 write-down
    r = cf_check(D('63.143'), D('11.438'), TTC_LINE, impair=[['ImpairmentOfLongLivedAssetsHeldForUse', '2024-12-31', '1383000']])
    assert r['status'] == 'no_role' and r['value'] is None and 'x243_impairment_in_line' in r['flags']


def test_x243_an_impairment_line_needs_a_shown_zero():
    check = lambda impair, label=TTC_LINE: cf_check(100, 30, label, impair=impair)['status']
    fact = lambda end, v, tag='ImpairmentOfIntangibleAssetsFinitelived': [tag, end, v]
    assert check(None) == 'no_role'                                                        # nothing fetched
    assert check([fact('2024-12-31', '0')]) == 'mapped'                                    # tagged zero (TTC FY2017, CG)
    assert check([fact('2024-12-31', '0'), fact('2024-12-31', '5', 'GoodwillImpairmentLoss')]) == 'no_role'
    for tag in ('InventoryWriteDown', 'AllowanceForDoubtfulAccountsReceivableWriteOffs'):  # not a long-lived impairment: shows nothing
        assert check([fact('2023-12-31', '5', tag)]) == 'no_role' and check([fact('2024-12-31', '0', tag)]) == 'no_role', tag
    assert check([fact('2023-12-31', '0')]) == 'no_role'                                   # a zero for another year says nothing
    assert check(None, 'Depreciation, amortization and write-downs') == 'no_role'
    assert check(None, 'Depreciation and amortization') == 'mapped'                         # CG FY2018: no such wording, no proof needed


def test_x243_impairment_facts_are_loaded_per_accession(tmp_path):
    import da_note_evidence
    out = str(tmp_path / 'i.jsonl')
    rows = [('ImpairmentOfLongLivedAssetsHeldForUse', '2015-10-31', D('1383000'))]
    conn = type('C', (), {'execute': lambda self, sql, args: type('R', (), {'fetchall': lambda s: rows})()})()
    da_note_evidence.fetch_impairments(conn, ['x'], out)
    da_note_evidence.fetch_impairments(conn, ['x'], out)
    assert da_note_evidence.load_impairments(out) == {'x': [['ImpairmentOfLongLivedAssetsHeldForUse', '2015-10-31', '1383000']]}
    assert len(open(out).readlines()) == 1 and da_note_evidence.load_impairments(str(tmp_path / 'none')) == {}


def test_x243_cg_fy2018_and_ttc_fy2016_pass_on_their_cash_flow_line():
    # CG: a later 10-K's comparative column (0001527166-20-000006 R8, 46.9; intangible amortization 10.0)
    comp = {'a': f'{DDA}|4|46900000|2018-12-31~{AM}|4|10000000|2018-12-31'}
    r = cf_check(D('46.9'), 10, 'Depreciation and amortization', line=D('41.1'), end='2020-12-31', comp=comp,
                 period_end='2018-12-31', column='comparative')
    assert r['status'] == 'mapped' and r['value'] == D('46.9') * M
    # TTC 0001047469-16-017295 R8: 64,097; intangibles 9,550
    r = cf_check(D('64.097'), D('9.55'), 'Provision for depreciation, amortization, and impairment loss',
                 tag='DepreciationDepletionAndAmortizationAndAssetImpairment', end='2024-12-31', impair=TTC_IMPAIR)
    assert r['status'] == 'mapped' and r['value'] == D('64.097') * M


def test_x243_an_impure_cash_flow_label_holds():
    for label in ('Depreciation, amortization and accretion', 'Depreciation, amortization and other',
                  'Depreciation and amortization, including debt issuance costs', 'Depreciation and amortization of deferred financing costs',
                  'Depreciation and amortization of right-of-use assets', 'Depreciation', 'Amortization'):
        assert held(cf_check(100, 30, label)), label


def test_x243_the_route_needs_one_line_and_the_same_figure():
    label = 'Depreciation and amortization'
    assert not held(cf_check(100, 30, label))
    assert held(cf_check(100, 30, label, line=111))   # LPX FY2020
    assert held(cf_check(100, 30, label, ('AmortizationOfIntangibleAssets', 30, 'Amortization of intangibles')))
    assert held(cf_check(100, 30, label, ('Depreciation', 5, 'Depreciation of leased equipment')))
    assert held(cf_check(100, 30, label, ('xx_Contract', 5, 'Amortization of lease intangibles')))   # names intangibles
    assert not held(cf_check(100, 30, label, ('AmortizationOfFinancingCosts', 5, 'Amortization of debt issuance costs')))


def test_x243_a_line_stored_more_than_once_is_one_line():
    # CG 0001527166-20-000006 R8: the extract repeats a printed line once per stored value of it
    f = dict(filing([OP, INV, FIN], a='a'), cik='9')
    line = lambda v: f'CF|8|0|{DDA}|0|0||Depreciation and amortization|{v * M}'
    check = lambda *vals: ra.apply_da_note_check([da(100)], [dict(f, lines='~'.join([*map(line, vals), f['lines']]))], facts(100, 30), {}, {}, {})[0]
    assert not held(check(100, 100))
    assert held(check(100, 90))


def test_x243_calc_children_of_the_line_must_be_depreciation_or_intangibles():
    arcs = lambda *c: '~'.join(f'8|{DDA}|{x}|1' for x in c)
    label = 'Depreciation and amortization'
    assert not held(cf_check(100, 30, label, calc=arcs('Depreciation', AM)))
    for other in ('AccretionExpense', 'AmortizationOfFinancingCosts', 'DepreciationAndAccretion'):
        assert held(cf_check(100, 30, label, calc=arcs('Depreciation', other))), other


def test_x243_the_route_reads_the_cited_filing_only():
    cited = dict(filing([OP, INV, FIN], a='a'), cik='9')
    other = dict(filing([('DepreciationAndAmortization', 100 * M, 'Depreciation and amortization'), OP, INV, FIN], a='other'), cik='9')
    assert held(ra.apply_da_note_check([da(100)], [cited, other], facts(100, 30), {}, {}, {})[0])


# ---- X242 combined and other-receivables filters
def test_x242_a_non_trade_combined_line_is_never_the_combined_ar_line():
    f = filing([('IncreaseDecreaseInReceivablesAndOtherAssets', 7, 'Accrued interest receivable and other assets'), OP, INV, FIN])
    r = resolve_cf(f, {})['cf_ar_change']
    assert r['status'] == 'no_role' and r['value'] is None and 'X242' in r['why']


def test_x242_a_non_trade_other_receivables_line_is_not_the_ar_change():
    f = filing([('IncreaseDecreaseInOtherReceivables', 7, 'Interest receivable'), OP, INV, FIN])
    assert resolve_cf(f, {})['cf_ar_change']['value'] is None
    f = filing([('IncreaseDecreaseInOtherReceivables', 7, 'Current receivables'), OP, INV, FIN])
    assert resolve_cf(f, {})['cf_ar_change']['value'] == D(7)


# ---- the two guards are called by the pipeline itself (resolve_all as a program)
TOOLS = os.path.dirname(os.path.abspath(__file__))


def pipeline(tmp_path, filings, notefacts, setup=''):
    (tmp_path / 'filings.json').write_text(json.dumps(filings))
    (tmp_path / 'notefacts.json').write_text(json.dumps(notefacts))
    (tmp_path / 'tk.csv').write_text('TST,0000000001\n')
    code = f"import sys, runpy; sys.path.insert(0, {TOOLS!r}); import resolve_cf\n{setup}\nsys.argv = ['resolve_all.py', 'test', 'out.csv']; runpy.run_path({os.path.join(TOOLS, 'resolve_all.py')!r}, run_name='__main__')"
    env = dict(os.environ, PYTHONPATH=os.path.join(TOOLS, '..', '..', '..', '..', 'pipeline', 'src'))
    p = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-2000:]
    return {r['data_point']: r for r in csv.DictReader(open(tmp_path / 'resolved_all.csv'))}


def test_x242_the_pipeline_holds_a_non_trade_line_an_earlier_step_served(tmp_path):
    # the family resolver is made to serve the barred line, as a combined step or a later fill would
    setup = f"""real = resolve_cf.resolve_cf
def served(f, notes):
    out = real(f, notes)
    out['cf_ar_change'] = dict(status='mapped', tags='{AR}', value=579, nodes='{AR}=579 [R8.htm:1]', why='', flags='', alt=None)
    return out
resolve_cf.resolve_cf = served"""
    r = pipeline(tmp_path, [filing([(AR, 579, RJF), OP, INV, FIN])], {}, setup)['cf_ar_change']
    assert r['value'] == '' and 'non_trade_receivable' in r['flags']


def test_x243_the_pipeline_runs_the_da_note_check(tmp_path):
    a = '0000000001-25-000001'
    f = filing([('NetIncomeLoss', 500, 'Net income'), ('DepreciationAmortizationAndAccretionNet', 150 * M, 'Depreciation, amortization and accretion'), OP, INV, FIN])
    r = pipeline(tmp_path, [f], {a: f'{DDA}|4|{100 * M}~{AM}|4|{30 * M}'})['depreciation_and_amortization']
    assert r['value'] == '' and 'x243_no_structural_evidence' in r['flags']
