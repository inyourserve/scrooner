"""X228-X231: X87 picks the filing (latest 10-K column), X140 asks whether its line is the same concept as OUR definition.
Values and accessions are the real filings' (FILING-CHECKED, sec.gov R pages, 2026-12-26):
  GILD FY2019 R&D: FY2020 10-K 0000882095-21-000008 R4 prints R&D 4,055 and acquired IPR&D 5,051 on its own line (own print 9,106)
  MRK FY2019 cfo: FY2021 10-K 0000310158-22-000003 R9 prints continuing 8,884 and discontinued 4,556, no total (own total 13,440)
  PFE FY2020 revenue R3 of 0000078003-23-000024; FY2016-17 DPS declared (R155 of 0000078003-19-000015) 1.22 / 1.30
  PFE FY2015 total assets R4 of 0000078003-17-000014 167,381; FY2017 cfi 4,740; MRK FY2020 taxes R99 of 0001628280-23-005061 2,740
  LRCX FY2017 cfi R6 of 0000707549-19-000124 (2,052,829K); JNJ FY2015 cf_ap_change 287; MA FY2016 sbc 149"""
import json, os, subprocess, sys
from datetime import date, timedelta
from decimal import Decimal as D

import random

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all
from scrooner_pipeline.mapper import cell_rules, derived_vintage
from scrooner_pipeline.metrics import registry


def _rows(dp, own_tag, own, later_tag, later_own, own_year=2019, later_year=2021, loc='R4.htm:11'):
    mk = lambda y, acc, tag, v: dict(cik='1', ticker='X', data_point=dp, period_end=f'{y}-12-31', accession=acc, status='mapped', value=v,
                                     tags=tag, nodes=f'{tag}={v} [{loc}]', column='own', flags='', why='')
    return [mk(own_year, 'OWN', own_tag, own), mk(later_year, 'LATER', later_tag, later_own)]


def _face(stmt, *tags):
    return [dict(a='LATER', lines='~'.join(f'{stmt}|4|{i}|{t}|0|0|role|label|1' for i, t in enumerate(tags)))]


def _run(rows, facts, face, year, qtrs=4):
    comp = {'LATER': '~'.join(f'{t}|{qtrs}|{v}|{year}-12-31' for t, v in facts)}
    return resolve_all.apply_latest_print(rows, comp, face)[0]


RD, RDX = 'ResearchAndDevelopmentExpense', 'ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost'
CFO, CONT, DISC = cell_rules.SECTION_TOTALS['cfo']


def test_gild_rd_takes_the_latest_line_that_matches_our_definition():
    rows = _rows('research_and_development', RD, '9106000000', RDX, '5039000000', later_year=2020)
    r = _run(rows, [(RDX, 4055000000)], _face('IS', RDX), 2019)
    assert r['value'] == D(4055000000) and r['accession'] == 'LATER' and r['status'] == 'mapped' and r['tags'] == RDX


def test_gild_rd_keeps_the_own_print_while_the_own_element_is_still_reported():
    rows = _rows('research_and_development', RD, '9106000000', RDX, '5039000000', later_year=2020)
    r = _run(rows, [(RDX, 4055000000), (RD, 9106000000)], _face('IS', RDX, RD), 2019)
    assert r['value'] == '9106000000'


def test_an_element_change_outside_our_definition_keeps_the_own_print():
    rows = _rows('net_income', 'NetIncomeLoss', '1692000000', 'ProfitLoss', '1', later_year=2020)
    assert _run(rows, [('ProfitLoss', 1784000000)], _face('IS', 'ProfitLoss'), 2019)['value'] == '1692000000'


def test_mrk_cfo_is_continuing_plus_discontinued_from_the_latest_column_even_when_it_ties():
    rows = _rows('cfo', CFO, '13440000000', CONT, '13122000000', loc='R8.htm:20')
    r = _run(rows, [(CONT, 8884000000), (DISC, 4556000000)], _face('CF', CONT, DISC), 2019)
    assert r['value'] == D(13440000000) and r['status'] == 'component_sum' and r['accession'] == 'LATER'
    assert cell_rules.SECTION_SUM_BADGE in r['flags'].split(';')
    badge = registry.badge_for('cfo', 'general', {'decision': r['status'], 'flags': r['flags'], 'nodes': r['nodes']})
    assert badge == cell_rules.SECTION_SUM_BADGE


@pytest.mark.parametrize('facts', [[(CONT, 8884000000)], [(DISC, 4556000000)]])
def test_cfo_keeps_the_original_total_when_the_latest_column_lacks_a_part(facts):
    rows = _rows('cfo', CFO, '13440000000', CONT, '13122000000', loc='R8.htm:20')
    r = _run(rows, facts, _face('CF', CONT, DISC), 2019)
    assert r['value'] == '13440000000' and r['accession'] == 'OWN'


def test_lrcx_continuing_tagged_total_follows_the_later_total_element():
    T, C, _ = cell_rules.SECTION_TOTALS['cash_flow_investing']
    rows = _rows('cash_flow_investing', C, '-2058613000', T, '1', own_year=2017, later_year=2019)
    r = _run(rows, [(T, -2052829000)], _face('CF', T), 2017)
    assert r['value'] == D(-2052829000) and r['status'] == 'mapped'


def test_pfe_revenue_follows_the_total_revenues_re_tag():
    old = 'RevenueFromContractWithCustomerExcludingAssessedTax'
    rows = _rows('revenue', old, '41908000000', 'Revenues', '58496000000', own_year=2020, later_year=2022)
    assert _run(rows, [('Revenues', 41651000000)], _face('IS', 'Revenues'), 2020)['value'] == D(41651000000)


@pytest.mark.parametrize('year,own,declared', [(2016, '1.2000', '1.2200'), (2017, '1.2800', '1.3000')])
def test_pfe_dividends_per_share_is_declared_not_cash_paid(year, own, declared):
    paid, dec = 'CommonStockDividendsPerShareCashPaid', 'CommonStockDividendsPerShareDeclared'
    rows = _rows('dividends_per_share', paid, own, dec, '1.4600', own_year=year, later_year=year + 2, loc='NOTE')
    r = _run(rows, [(dec, declared)], [], year)
    assert r['value'] == D(declared) and r['tags'] == dec


def test_ma_sbc_takes_the_cash_flow_add_back_over_the_note_expense():
    note, face = 'AllocatedShareBasedCompensationExpense', 'ShareBasedCompensation'
    rows = _rows('sbc', note, '148000000', face, '1', own_year=2016, later_year=2018, loc='NOTE')
    rows[1]['nodes'] = f'{face}=1 [R8.htm:6]'
    r = _run(rows, [(face, 149000000), (note, 148000000)], _face('CF', face), 2016)
    assert r['value'] == D(149000000) and r['tags'] == face


def test_x229_a_narratives_rounded_copy_does_not_block_the_precise_figure():
    assert cell_rules.finest_print([D(167381000000), D(167000000000)]) == D(167381000000)
    assert cell_rules.finest_print([D(2700000000), D(2740000000)]) == D(2740000000)
    assert cell_rules.finest_print([D(2740000000), D(3100000000)]) is None
    rows = _rows('total_assets', 'Assets', '167460000000', 'Assets', '171615000000', own_year=2015, later_year=2016, loc='R4.htm:15')
    r = _run(rows, [('Assets', 167381000000), ('Assets', 167000000000)], _face('BS', 'Assets'), 2015, qtrs=0)
    assert r['value'] == D(167381000000)


def test_x230_a_face_figure_at_the_statements_scale_is_a_restatement_not_a_rounded_copy():
    T = 'NetCashProvidedByUsedInInvestingActivities'
    other = 'NetCashProvidedByUsedInFinancingActivities'
    mk = lambda: _rows('cash_flow_investing', T, '-4741000000', T, '1', own_year=2017, later_year=2018, loc='R9.htm:31')
    r = _run(mk(), [(T, -4740000000), (other, -6572000000)], _face('CF', T, other), 2017)
    assert r['value'] == D(-4740000000)
    # the later statement prints in tens of millions or coarser: -4,740 is then its rounding of 4,741
    r = _run(mk(), [(T, -4740000000), (other, -6570000000)], _face('CF', T, other), 2017)
    assert r['value'] == '-4741000000'


def test_jnj_a_working_capital_line_served_badged_follows_the_latest_print():
    T = 'IncreaseDecreaseInAccountsPayableAndAccruedLiabilities'
    rows = _rows('cf_ap_change', T, '-3000000', T, '2725000000', own_year=2015, later_year=2017, loc='R8.htm:15')
    comp = {'LATER': f'{T}|4|287000000|2015-12-31'}
    other = [dict(rows[0], data_point='cfo'), dict(rows[1], data_point='cfo')]
    out = resolve_all.apply_badged_latest_print(rows + other, comp, _face('CF', T), {id(rows[0])})
    assert out[0]['value'] == D(287000000) and out[2]['value'] == '-3000000'   # only the rows served badged


def test_x231_an_investment_income_line_in_the_other_income_band_is_not_also_interest_income():
    tag = 'InvestmentIncomeNet'
    held = cell_rules.interest_income_held_by_band
    assert held('Investment income', tag, [tag, 'OtherNonoperatingIncomeExpense'])
    assert not held('Interest income', tag, [tag])
    assert not held('Investment income', tag, ['OtherNonoperatingIncomeExpense'])
    f = dict(a='A', lines=f'IS|4|10|{tag}|0|0|role|Investment income|25000000', calc='')
    base = dict(cik='1', ticker='MA', period_end='2015-12-31', accession='A', column='own', why='', tags=tag)
    oie = dict(base, data_point='other_income_expense_net', status='component_sum', value=D(-59000000), flags='',
               nodes=f'{tag}=25000000 [R4.htm:10]; OtherNonoperatingIncomeExpense=-84000000 [R4.htm:12]')
    ii = lambda: dict(base, data_point='interest_income', status='combined', value=None, flags='', nodes=f'{tag}=25000000 [R4.htm:10]')
    assert resolve_all.apply_combined_badged_lines([oie, ii()], [f])[1]['status'] == 'combined'
    assert resolve_all.apply_combined_badged_lines([ii()], [f])[0]['status'] == 'mapped'   # no band holds it: served as before


def _cf(a, lines, calc='', p='2015-12-31', cik='1', fd=''):
    """A filing's cash-flow face: lines = (tag, line, own value)."""
    return dict(a=a, calc=calc, p=p, cik=cik, fd=fd, lines='~'.join(f'CF|9|{n}|{t}|0|0|role|label|{v}' for t, n, v in lines))


def _section(dp, own, later_disc_line=48):
    """MRK FY2021 (own 10-K 0000310158-22-000003 R9) and the latest column, 0001628280-24-006850 R9."""
    total, cont, disc = cell_rules.SECTION_TOTALS[dp]
    mk = lambda y, a: dict(cik='1', ticker='MRK', data_point=dp, period_end=f'{y}-12-31', accession=a, status='mapped', value=str(own[0]),
                           tags=cont, nodes=f'{cont}={own[0]} [R9.htm:22]', column='own', flags='', why='')
    rows = [mk(2021, 'OWN'), mk(2023, 'LATER')]
    faces = [_cf('OWN', [(cont, 22, own[0]), (disc, 48, own[1])]), _cf('LATER', [(cont, 22, 1), (disc, later_disc_line, 0)])]
    return rows, faces, total, cont, disc


MRK_2021 = [('cfo', (13122000000, 987000000), 14109000000), ('cash_flow_investing', (-16421000000, -134000000), -16555000000)]


@pytest.mark.parametrize('dp,own,total', MRK_2021)
def test_mrk_fy2021_is_the_sum_from_the_latest_column_though_the_own_print_was_continuing(dp, own, total):
    rows, faces, _, cont, disc = _section(dp, own)
    comp = {'LATER': f'{cont}|4|{own[0]}|2021-12-31~{disc}|4|{own[1]}|2021-12-31'}
    r = resolve_all.apply_latest_print(rows, comp, faces)[0]   # without the own-column pass: the latest column alone decides
    assert r['value'] == D(total) and r['status'] == 'component_sum' and r['accession'] == 'LATER'
    assert cell_rules.SECTION_SUM_BADGE in r['flags'].split(';')


@pytest.mark.parametrize('dp,own,total', MRK_2021)
def test_own_column_with_two_parts_and_no_total_is_their_sum_and_stays_when_the_latest_column_lacks_a_part(dp, own, total):
    rows, faces, _, cont, disc = _section(dp, own)
    out = resolve_all.apply_own_section_totals(rows, faces)
    assert out[0]['value'] == D(total) and out[0]['accession'] == 'OWN' and cell_rules.SECTION_SUM_BADGE in out[0]['flags']
    r = resolve_all.apply_latest_print(out, {'LATER': f'{cont}|4|{own[0]}|2021-12-31'}, faces)[0]
    assert r['value'] == D(total) and r['accession'] == 'OWN'


def test_a_later_column_that_prints_the_total_replaces_the_sum_and_its_badge():
    rows, faces, total, cont, disc = _section('cfo', (13122000000, 987000000))
    faces[1] = _cf('LATER', [(total, 22, 1)])
    out = resolve_all.apply_own_section_totals(rows, faces)
    r = resolve_all.apply_latest_print(out, {'LATER': f'{total}|4|14100000001|2021-12-31'}, faces)[0]
    assert r['value'] == D(14100000001) and r['status'] == 'mapped' and cell_rules.SECTION_SUM_BADGE not in r['flags']


def test_a_discontinued_line_already_inside_the_continuing_line_is_never_added():
    total, cont, disc = cell_rules.SECTION_TOTALS['cfo']
    ok = {cont: (9, 22), disc: (9, 48)}
    assert cell_rules.section_parts_printed('cfo', ok, set())
    assert not cell_rules.section_parts_printed('cfo', {cont: (9, 22), disc: (9, 20)}, set())   # above the total: inside it
    assert not cell_rules.section_parts_printed('cfo', ok, {(cont, disc)})                      # its calc child
    assert not cell_rules.section_parts_printed('cfo', {**ok, total: (9, 50)}, set())           # a total is printed
    assert not cell_rules.section_parts_printed('cfo', {cont: (9, 22)}, set())                  # note fact only
    rows, faces, _, cont, disc = _section('cfo', (13122000000, 987000000), later_disc_line=20)
    faces[0] = _cf('OWN', [(disc, 20, 987000000), (cont, 22, 13122000000)])
    out = resolve_all.apply_own_section_totals(rows, faces)
    r = resolve_all.apply_latest_print(out, {'LATER': f'{cont}|4|13122000000|2021-12-31~{disc}|4|987000000|2021-12-31'}, faces)[0]
    assert r['value'] == '13122000000'


def test_a_pair_recast_needs_the_own_element_of_the_pair():
    assert cell_rules.recast_parts('research_and_development', RD, {RDX}, {RDX}) == ([RDX], None)
    assert cell_rules.recast_parts('research_and_development', 'CustomResearchCost', {RDX}, {RDX}) is None


def test_a_pair_recast_needs_the_later_filing_to_resolve_the_data_point_with_that_element():
    assert cell_rules.recast_parts('research_and_development', RD, set(), {RDX}) is None


def test_parts_printed_on_two_different_statements_are_not_added():
    _, cont, disc = cell_rules.SECTION_TOTALS['cfo']
    assert not cell_rules.section_parts_printed('cfo', {cont: (9, 22), disc: (12, 48)}, set())


def test_the_own_pass_only_widens_a_cell_served_from_the_continuing_line():
    rows, faces, _, cont, disc = _section('cfo', (13122000000, 987000000))
    rows[0].update(tags='CustomCashFlow', nodes='CustomCashFlow=13122000000 [R9.htm:30]')
    r = resolve_all.apply_own_section_totals(rows, faces)[0]
    assert r['value'] == '13122000000' and r['status'] == 'mapped' and r['tags'] == 'CustomCashFlow'


def test_the_resolver_script_runs_the_own_column_section_totals(tmp_path):
    """The wiring: resolve_all run as data_refresh runs it (script, extract files in the working directory) sums the two parts."""
    _, cont, disc = cell_rules.SECTION_TOTALS['cfo']
    line = lambda n, t, v: f'CF|9|{n}|{t}|0|0|role|label|{v}'
    f = dict(a='0000310158-22-000003', cik='310158', p='2021-12-31', fd='2022-02-25',
             lines='~'.join([line(22, cont, 13122000000), line(48, disc, 987000000)]),
             calc=f'18|CashAndCashEquivalentsPeriodIncreaseDecrease|{cont}|1~18|NetCashProvidedByUsedInDiscontinuedOperations|{disc}|1')
    (tmp_path / 'filings.json').write_text(json.dumps([f]))
    (tmp_path / 'notefacts.json').write_text('{}')
    (tmp_path / 'tk.csv').write_text('MRK,0000310158\n')
    tools = os.path.dirname(os.path.abspath(__file__))
    subprocess.run([sys.executable, os.path.join(tools, 'resolve_all.py'), 't', 'out.csv'], cwd=tmp_path, check=True, capture_output=True)
    row = [x for x in (tmp_path / 'out.csv').read_text().splitlines() if ',cfo,' in x]
    assert len(row) == 1 and ',14109000000,' in row[0]


def _latest(dp, own_tag, own, facts, lines, calc, year=2019):
    """The latest column of a section total: facts = {tag: value} of `year`, lines = (tag, line), calc = 'grp|parent|child|1' arcs."""
    rows = _rows(dp, own_tag, own, own_tag, '1', own_year=year, later_year=year + 2)
    comp = {'LATER': '~'.join(f'{t}|4|{v}|{year}-12-31' for t, v in facts.items())}
    return resolve_all.apply_latest_print(rows, comp, [_cf('LATER', [(t, n, 1) for t, n in lines], calc)])[0]


def test_angpd_the_continuing_tagged_line_that_holds_the_discontinued_line_is_the_total():
    """ANG-PD FY2023, 10-K 0001039828-26-000004 R8: 'discontinued' -3 printed above 1,186; 1,186 - 1,301 + 1,918 = 1,803."""
    r = _latest('cfo', CFO, '3939809000', {CONT: 1186000000, DISC: -3000000}, [(DISC, 25), (CONT, 26)], f'9|{CONT}|{DISC}|1')
    assert r['value'] == D(1186000000) and r['accession'] == 'LATER' and r['status'] == 'mapped'


def test_ftft_two_parts_summed_by_one_calc_parent_are_added_though_discontinued_is_printed_first():
    """FTFT FY2019, 10-K 0001213900-21-021762 R6: -4,240,466 above -5,900,368; only the sum ties the cash change 519,575."""
    r = _latest('cfo', CFO, '-15839843', {CONT: -5900368, DISC: -4240466}, [(DISC, 25), (CONT, 26)],
                f'1|CashChange|{CONT}|1~1|CashChange|{DISC}|1')
    assert r['value'] == D(-10140834) and r['status'] == 'component_sum'


def test_bgms_a_discontinued_figure_outside_the_calc_is_a_memo_line():
    """BGMS FY2014, 10-K 0001571049-16-013439 R7: investing 75 ties the cash change; 384 is printed after it."""
    total, cont, disc = cell_rules.SECTION_TOTALS['cash_flow_investing']
    r = _latest('cash_flow_investing', cont, '75000', {cont: 75000, disc: 384000},
                [(cont, 14), ('CashAndCashEquivalentsPeriodIncreaseDecrease', 21), (disc, 29)], f'1|CashChange|{cont}|1')
    assert D(r['value']) == D(75000) and r['accession'] == 'OWN'


@pytest.mark.parametrize('extra,disc_line', [([], 39), ([('NetCashProvidedByUsedInDiscontinuedOperations', 39)], 44)])
def test_a_real_discontinued_line_the_calc_leaves_out_is_still_added(extra, disc_line):
    """GFF FY2013 (0000050725-14-000006): printed above the cash-change line. FISV (0000798354-19-000005): below it, under a
    discontinued subtotal. Neither has a calc arc."""
    r = _latest('cfo', CFO, '1', {CONT: 93301000, DISC: -1528000},
                [(CONT, 19), ('CashAndCashEquivalentsPeriodIncreaseDecrease', 42 if not extra else 30), (DISC, disc_line), *extra],
                f'1|CashChange|{CONT}|1')
    assert r['value'] == D(91773000)


def test_htz_a_note_total_does_not_replace_the_two_printed_parts():
    """HTZ FY2016 investing, 10-K 0001657853-19-000005 R7: -2,048 and -77; the -2,048 'total' fact is a guarantor schedule."""
    total, cont, disc = cell_rules.SECTION_TOTALS['cash_flow_investing']
    r = _latest('cash_flow_investing', total, '-2073000000', {total: -2048000000, cont: -2048000000, disc: -77000000},
                [(cont, 44), (disc, 62)], f'1|Disc|{disc}|1')
    assert r['value'] == D(-2125000000) and r['status'] == 'component_sum'


def test_hmmr_the_next_year_being_moved_to_a_later_print_does_not_hide_its_10k():
    """HMMR FY2024: the FY2025 cell takes the FY2026 10-K's print first; FY2024 must still read the FY2025 10-K (-726,319)."""
    mk = lambda y, a, v: dict(cik='1', ticker='HMMR', data_point='cfo', period_end=f'{y}-07-31', accession=a, status='mapped', value=v,
                              tags=CFO, nodes=f'{CFO}={v} [R6.htm:18]', column='own', flags='', why='')
    rows = [mk(2025, 'FY25', '1'), mk(2024, 'FY24', '-760238'), mk(2026, 'FY26', '-553425')]
    faces = [_cf(a, [(CONT, 12, 1), (DISC, 21, 0)]) for a in ('FY25', 'FY26')]
    facts = lambda y, c, d: f'{CONT}|4|{c}|{y}-07-31~{DISC}|4|{d}|{y}-07-31'
    comp = {'FY25': facts(2024, -871731, 145412), 'FY26': facts(2025, -855780, -18954)}
    out = resolve_all.apply_latest_print(rows, comp, faces)
    assert [r['value'] for r in out[:2]] == [D(-874734), D(-726319)] and out[1]['accession'] == 'FY25'


# the latest column's face for DSGR FY2015 (10-K 0000703604-18-000013 R7) and LDOS FY2016 (0001336920-19-000004 R8)
_I, _F = cell_rules.SECTION_TOTALS['cash_flow_investing'][1], cell_rules.SECTION_TOTALS['cash_flow_financing'][1]
_IDISC = cell_rules.SECTION_TOTALS['cash_flow_investing'][2]
_DSGR_CHANGE, _FX = 'CashAndCashEquivalentsPeriodIncreaseDecrease', 'EffectOfExchangeRateOnCashAndCashEquivalents'
_LDOS_CHANGE = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect'
DSGR_2015 = {CONT: 9533000, _I: -2780000, _F: 727000, _FX: -922000, _DSGR_CHANGE: 6558000}
LDOS_2016 = {CONT: 449000000, _I: 26000000, _IDISC: -1000000, _F: -751000000, _LDOS_CHANGE: -277000000}


@pytest.mark.parametrize('column,own,want', [(DSGR_2015, ('9314000', '-29000'), 9533000), (LDOS_2016, ('446000000', '0'), 449000000)],
                         ids=['dsgr', 'ldos'])
def test_a_later_column_without_the_discontinued_line_that_ties_its_cash_change_is_the_complete_total(column, own, want):
    rows = _summed_own_row(own)
    r = _latest_column(rows, column)
    assert r['value'] == D(want) and r['accession'] == 'LATER' and r['status'] == 'mapped' and r['tags'] == CONT
    assert cell_rules.LATEST_PRINT_BADGE in r['flags'].split(';') and cell_rules.SECTION_SUM_BADGE not in r['flags']
    assert registry.badge_for('cfo', 'general', {'decision': r['status'], 'flags': r['flags'], 'nodes': r['nodes']}) == cell_rules.LATEST_PRINT_BADGE


def test_a_later_column_without_the_discontinued_line_that_does_not_tie_keeps_the_original_total():
    rows = _summed_own_row(('9314000', '-29000'))
    r = _latest_column(rows, {**DSGR_2015, CONT: 9600000})
    assert r['value'] == D(9285000) and r['accession'] == 'OWN'


def _summed_own_row(own):
    total = str(D(own[0]) + D(own[1]))
    nodes = f'{CONT}={own[0]} [R7.htm:20]; {DISC}={own[1]} [R7.htm:32]'
    mk = lambda y, a, st, v, n: dict(cik='1', ticker='X', data_point='cfo', period_end=f'{y}-12-31', accession=a, status=st, value=v,
                                     tags=f'{CONT}+{DISC}', nodes=n, column='own', flags=cell_rules.SECTION_SUM_BADGE, why='')
    return [mk(2015, 'OWN', 'component_sum', D(total), nodes), mk(2017, 'LATER', 'mapped', '1', f'{CONT}=1 [R7.htm:16]')]


def _latest_column(rows, column):
    comp = {'LATER': '~'.join(f'{t}|4|{v}|2015-12-31' for t, v in column.items())}
    face = [_cf('LATER', [(t, i, 1) for i, t in enumerate(column)])]
    return resolve_all.apply_latest_print(rows, comp, face)[0]


def test_mchp_a_rounded_later_copy_of_the_continuing_total_never_replaces_the_precise_figure():
    """MCHP FY2017 operating cash flow: 1,059,452,000 printed; the FY2019 10-K (0000827054-19-000143) prints 1,059.5 million."""
    r = _latest('cfo', CFO, '1059452000', {CONT: 1059500000, DISC: -1000000}, [(DISC, 30), (CONT, 32)], f'9|{CONT}|{DISC}|1')
    assert r['value'] == '1059452000' and r['accession'] == 'OWN'


def test_a_rounded_later_complete_total_never_replaces_the_precise_figure():
    """TRMB FY2014 (0000864749-17-000007): 407,083,000 printed; the FY2016 10-K column prints 407.1 million."""
    column = {CONT: 407100000, _I: -100000000, _F: -300000000, _DSGR_CHANGE: 7100000}
    rows = _summed_own_row(('407000000', '83000'))
    assert _latest_column(rows, column)['value'] == D(407083000)


# (own two-part sum, later column): every way a later column can lack the printed discontinued line
_NO_PRINTED_DISC = {
    'ties': (DSGR_2015, None),
    'does_not_tie': ({**DSGR_2015, CONT: 9600000}, None),
    'discontinued_only_in_a_note_ties': (DSGR_2015, -29000),
    'discontinued_only_in_a_note_does_not_tie': ({**DSGR_2015, CONT: 9600000}, -29000),
    'no_cash_change': ({k: v for k, v in DSGR_2015.items() if k != _DSGR_CHANGE}, -29000),
}


@pytest.mark.parametrize('case', _NO_PRINTED_DISC)
def test_the_discontinued_badge_never_appears_without_a_printed_discontinued_line(case):
    column, note = _NO_PRINTED_DISC[case]
    rows = _summed_own_row(('9314000', '-29000'))
    comp = {'LATER': '~'.join(f'{t}|4|{v}|2015-12-31' for t, v in {**column, **({DISC: note} if note else {})}.items())}
    r = resolve_all.apply_latest_print(rows, comp, [_cf('LATER', [(t, i, 1) for i, t in enumerate(column)])])[0]
    badge = registry.badge_for('cfo', 'general', {'decision': r['status'], 'flags': r['flags'], 'nodes': r['nodes']})
    if badge == cell_rules.SECTION_SUM_BADGE or cell_rules.SECTION_SUM_BADGE in r['flags']:
        assert cell_rules.section_sum_is_printed('cfo', r['nodes']) and r['accession'] == 'OWN'   # the own filing prints it
    else:
        assert r['accession'] == 'LATER'


def test_a_complete_total_equal_to_the_first_print_is_not_called_restated():
    rows = _summed_own_row(('9533000', '0'))
    r = _latest_column(rows, DSGR_2015)
    assert cell_rules.RESTATED not in r['flags'].split(';') and cell_rules.LATEST_PRINT_BADGE not in r['flags']


def test_section_sum_is_printed_needs_the_discontinued_element_at_a_statement_line():
    assert cell_rules.section_sum_is_printed('cfo', f'{CONT}=1 [R7.htm:20]; {DISC}=-2 [R7.htm:32@0000-1]')
    assert not cell_rules.section_sum_is_printed('cfo', f'{CONT}=1 [R7.htm:20]; {DISC}=-2 [NOTE@0000-1]')
    assert not cell_rules.section_sum_is_printed('cfo', f'{CONT}=1 [R7.htm:20]')


# Verifier sample 2026-12-26 (FILING-CHECKED): a filer tags its one printed section total ...ContinuingOperations with no
# discontinued line. PSMT FY2015 cfo (0001041803-17-000037 R7); LAKE FY2015 cff (0001144204-16-095568 R8, column footnoted
# "[1] Restated for discontinued operations"; the discontinued lines it prints are operating ones).
_PSMT = {CONT: 109582000, _I: -89082000, _F: -16955000, _FX: -11412000, _DSGR_CHANGE: -7867000}
_LAKE = {CONT: 2926000, _I: -938000, _F: 261000, _FX: -95000, _DSGR_CHANGE: 2154000}


@pytest.mark.parametrize('dp,column,own,want,rfoot,badge', [
    ('cfo', _PSMT, 110503000, 109582000, None, cell_rules.LATEST_PRINT_BADGE),
    ('cash_flow_financing', _LAKE, -116059, 261000, '2015-12-31|4|Restated for discontinued operations', cell_rules.RESTATED),
    ('cash_flow_financing', _LAKE, -116059, 261000, '2016-12-31|4|Restated for discontinued operations', cell_rules.LATEST_PRINT_BADGE),
], ids=['psmt', 'lake', 'footnote_on_another_year'])
def test_a_single_printed_continuing_total_is_the_section_total_with_its_badge(dp, column, own, want, rfoot, badge):
    total, cont, _ = cell_rules.SECTION_TOTALS[dp]
    mk = lambda y, a, t, v: dict(cik='1', ticker='X', data_point=dp, period_end=f'{y}-12-31', accession=a, status='mapped', value=str(v),
                                 tags=t, nodes=f'{t}={v} [R7.htm:20]', column='own', flags='', why='')
    comp = {'LATER': '~'.join(f'{t}|4|{v}|2015-12-31' for t, v in column.items())}
    face = _cf('LATER', [(t, i, 1) for i, t in enumerate(column)])
    if rfoot: face['rfoot'] = rfoot
    r = resolve_all.apply_latest_print([mk(2015, 'OWN', total, own), mk(2016, 'LATER', cont, 1)], comp, [face])[0]
    assert r['value'] == D(want) and r['accession'] == 'LATER' and r['tags'] == cont and r['status'] == 'mapped'
    assert registry.badge_for(dp, 'general', {'decision': r['status'], 'flags': r['flags'], 'nodes': r['nodes']}) == badge
    assert cell_rules.SECTION_SUM_BADGE not in r['flags']


@pytest.mark.parametrize('text,want', [('Restated for discontinued operations', True), ('Prior year amounts have been recast.', True),
                                       ('Amounts have not been restated.', False), ('Restatement of prior period.', False),
                                       ('Includes restricted cash.', False)])
def test_column_labelled_restated(text, want):
    assert cell_rules.column_labelled_restated([text]) is want


@pytest.mark.parametrize('later_accepted_last,want,source', [(True, 188071035, 'A17'), (False, 191297042, 'A16')])
def test_lft_on_one_filing_date_the_latest_print_is_the_one_accepted_last(later_accepted_last, want, source):
    """LFT FY2015 investing: two filings of 2018-11-13. The one accepted 14:32 still prints 191,297,042 (cash and cash equivalents
    only); the one accepted 21:26 prints 188,071,035 (with restricted cash)."""
    inv = cell_rules.SECTION_TOTALS['cash_flow_investing'][0]
    mk = lambda y, a, v: dict(cik='1', ticker='LFT', data_point='cash_flow_investing', period_end=f'{y}-12-31', accession=a, status='mapped',
                              value=v, tags=inv, nodes=f'{inv}={v} [R7.htm:20]', column='own', flags='', why='')
    early, late = '2018-11-13 14:32:45+00', '2018-11-13 21:26:57+00'
    at = {'A16': early, 'A17': late} if later_accepted_last else {'A16': late, 'A17': early}
    faces = [dict(_cf(a, [(inv, 30, 1)]), acc=at[a], fd='2018-11-13') for a in ('A16', 'A17')]
    comp = {'A16': f'{inv}|4|191297042|2015-12-31', 'A17': f'{inv}|4|188071035|2015-12-31'}
    r = resolve_all.apply_latest_print([mk(2015, 'OWN', '1'), mk(2016, 'A16', '2'), mk(2017, 'A17', '3')], comp, faces)[0]
    assert r['value'] == D(want) and r['accession'] == source


def test_a_note_discontinued_figure_is_never_added_from_a_later_column():
    """The own row's discontinued part is a note fact and the later statement prints no such line: the later note figure is not summed."""
    rows = _summed_own_row(('9314000', '-29000'))
    rows[0]['nodes'] = f'{CONT}=9314000 [R7.htm:20]; {DISC}=-29000 [NOTE]'
    comp = {'LATER': '~'.join(f'{t}|4|{v}|2015-12-31' for t, v in {**DSGR_2015, CONT: 9600000, DISC: -40000}.items())}
    r = resolve_all.apply_latest_print(rows, comp, [_cf('LATER', [(t, i, 1) for i, t in enumerate(DSGR_2015)])])[0]
    assert r['accession'] == 'OWN' and r['value'] == D(9285000)


@pytest.mark.parametrize('fd16,fd17', [('2018-11-13', '2018-03-16'), ('2017-03-10', '2018-03-16'), (None, None)],
                         ids=['fy16_filed_later', 'fy17_filed_later', 'no_filing_date'])
def test_acceptance_time_never_reorders_filings_of_different_dates(fd16, fd17):
    """Acceptance time is a tie-break only: with two filing dates (or none) the FY+2 column stays first, even when the FY+1 filing
    was accepted after it."""
    inv = cell_rules.SECTION_TOTALS['cash_flow_investing'][0]
    mk = lambda y, a, v: dict(cik='1', ticker='X', data_point='cash_flow_investing', period_end=f'{y}-12-31', accession=a, status='mapped',
                              value=v, tags=inv, nodes=f'{inv}={v} [R7.htm:20]', column='own', flags='', why='')
    faces = [dict(_cf('A16', [(inv, 30, 1)]), fd=fd16, acc='2018-11-13 21:26:57+00'),
             dict(_cf('A17', [(inv, 30, 1)]), fd=fd17, acc='2018-03-16 16:56:00+00')]
    comp = {'A16': f'{inv}|4|191297042|2015-12-31', 'A17': f'{inv}|4|188071035|2015-12-31'}
    r = resolve_all.apply_latest_print([mk(2015, 'OWN', '1'), mk(2016, 'A16', '2'), mk(2017, 'A17', '3')], comp, faces)[0]
    assert r['value'] == D(188071035) and r['accession'] == 'A17'


# ---- Ritwik 2026-12-26 serve conditions: one column per year, derived holds, printed net change ----
SEC3 = ('cfo', 'cash_flow_investing', 'cash_flow_financing')
TOT = {d: cell_rules.SECTION_TOTALS[d][0] for d in SEC3}
CNT = {d: cell_rules.SECTION_TOTALS[d][1] for d in SEC3}
DIS = {d: cell_rules.SECTION_TOTALS[d][2] for d in SEC3}
CHG = 'CashAndCashEquivalentsPeriodIncreaseDecrease'


def _cell(dp, acc, value, tag, ticker='X', end='2014-12-31', **kw):
    return dict(dict(cik='1', ticker=ticker, data_point=dp, period_end=end, accession=acc, status='mapped', value=str(value),
                     tags=tag, nodes=f'{tag}={value} [R6.htm:1]', column='own', flags='', why=''), **kw)


def _resolve_sections(rows, columns, faces, end):
    comp = {a: '~'.join(f'{t}|4|{v}|{end}' for t, v in c.items()) for a, c in columns.items()}
    before = {id(r): dict(r) for r in rows}
    rows = resolve_all.apply_latest_print(rows, comp, faces)
    return resolve_all.apply_one_column_sections(rows, before, comp, faces)


def test_adc_the_precise_investing_total_moves_with_the_other_two_sections():
    """ADC FY2014: own 10-K 0001144204-15-014605 (dollars), FY2016 10-K 0001144204-17-010652 (thousands, continuing lines)."""
    own = {'cfo': 35095054, 'cash_flow_investing': -147697836, 'cash_flow_financing': 103465359}
    later = {'cfo': 34951000, 'cash_flow_investing': -147698000, 'cash_flow_financing': 103609000}
    rows = [_cell(d, 'OWN', own[d], TOT[d]) for d in SEC3] + [_cell(d, 'LATER', 1, TOT[d], end='2016-12-31') for d in SEC3]
    column = {**{CNT[d]: later[d] for d in SEC3}, CHG: -9138000}
    faces = [_cf('LATER', [(CNT['cfo'], 19, 1), (CNT['cash_flow_investing'], 25, 1), (CNT['cash_flow_financing'], 39, 1), (CHG, 40, 1)])]
    out = _resolve_sections(rows, {'LATER': column}, faces, '2014-12-31')[:3]
    assert [r['accession'] for r in out] == ['LATER'] * 3 and [D(r['value']) for r in out] == [D(later[d]) for d in SEC3]


def test_ftft_2024_in_window_all_three_move_when_the_discontinued_line_has_no_figure_and_the_column_ties():
    """FTFT FY2024, FY2025 10-K 0001213900-26-030833 R7: investing discontinued is printed with no FY2024 figure."""
    end = '2024-12-31'
    rows = [_cell('cfo', 'OWN', -11142927, TOT['cfo'], end=end), _cell('cash_flow_investing', 'OWN', -3694379, TOT['cash_flow_investing'], end=end),
            _cell('cash_flow_financing', 'OWN', 2507171, TOT['cash_flow_financing'], end=end)]
    rows += [_cell(d, 'LATER', 1, TOT[d], end='2025-12-31') for d in SEC3]
    change = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect'
    fx = 'EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations'
    column = {CNT['cfo']: -20434271, DIS['cfo']: 8567715, CNT['cash_flow_investing']: -1720443, CNT['cash_flow_financing']: 2478258,
              fx: -141708, change: -11250449}
    lines = [CNT['cfo'], DIS['cfo'], CNT['cash_flow_investing'], DIS['cash_flow_investing'], CNT['cash_flow_financing'], DIS['cash_flow_financing'], fx, change]
    faces = [_cf('LATER', [(t, i, 1) for i, t in enumerate(lines)])]
    out = _resolve_sections(rows, {'LATER': column}, faces, end)[:3]
    assert [r['accession'] for r in out] == ['LATER'] * 3
    assert [D(r['value']) for r in out] == [D(-11866556), D(-1720443), D(2478258)]


def test_sdev_no_section_moves_when_the_later_column_lacks_one():
    """SDEV FY2024: the FY2025 10-K 0001437749-26-009090 restates operating cash flow but states no investing figure."""
    end = '2024-12-31'
    own = {'cfo': -5183000, 'cash_flow_investing': 1064000, 'cash_flow_financing': 1500000}
    rows = [_cell(d, 'OWN', own[d], TOT[d], end=end) for d in SEC3] + [_cell(d, 'LATER', 1, TOT[d], end='2025-12-31') for d in SEC3]
    column = {TOT['cfo']: -7497000, TOT['cash_flow_financing']: 1499000}
    faces = [_cf('LATER', [(TOT['cfo'], 35, 1), (TOT['cash_flow_financing'], 49, 1)])]
    out = _resolve_sections(rows, {'LATER': column}, faces, end)[:3]
    assert [r['accession'] for r in out] == ['OWN'] * 3 and [D(r['value']) for r in out] == [D(own[d]) for d in SEC3]


# DBRG FY2015, 10-K 0001679688-18-000008 R10
_HELD = 'CashHeldByInvestmentEntities'
DBRG = {TOT['cfo']: 373126000, TOT['cash_flow_investing']: -1458814000, TOT['cash_flow_financing']: 1060674000,
        _HELD: 75412000, _FX: -6480000, CHG: 43918000}
DBRG_FACE = {t: (10, i) for i, t in enumerate(DBRG)}


def test_dbrg_a_line_between_the_sections_and_the_net_change_is_part_of_the_tie():
    values = {t: D(v) for t, v in DBRG.items()}
    assert cell_rules.cash_tie(values, DBRG_FACE) == D(43918000)
    assert cell_rules.cash_tie(values, {t: p for t, p in DBRG_FACE.items() if t != _HELD}) is None


def _derived(rows, columns, faces=()):
    comp = {a: '~'.join(f'{t}|4|{v}|2015-12-31' for t, v in c.items()) for a, c in columns.items()}
    return resolve_all.apply_derived_holds(rows, comp, list(faces))


def _flags(rows):
    return {f for r in rows for f in r['flags'].split(';') if f}


def test_dbrg_net_change_in_cash_serves_the_printed_line():
    rows = [_cell(d, 'LATER', DBRG[TOT[d]], TOT[d], end='2015-12-31') for d in SEC3]
    face = [_cf('LATER', [(t, i, 1) for i, t in enumerate(DBRG)])]
    flags = _flags(_derived(rows, {'LATER': DBRG}, face))
    assert 'printed_net_change=43918000|-25014000|R9.htm:5@LATER' in flags and not any(f.startswith('derived_hold:net_change') for f in flags)
    source = derived_vintage.from_rows(rows)
    end, start = date(2015, 12, 31), date(2015, 1, 1)
    assert derived_vintage._decided(end, start, D(-25014000), source, [], 'FY')[0] == D(43918000)
    assert derived_vintage._decided(end, start, D(1), source, [], 'FY') == (D(1), None)   # other inputs: not this column, and no FX line anywhere


def test_inputs_no_one_column_prints_are_held_and_a_column_that_prints_both_is_not():
    cfo, capex = TOT['cfo'], 'PaymentsToAcquirePropertyPlantAndEquipment'
    mixed = lambda: [_cell('cfo', 'LATER', 121000000, cfo, end='2015-12-31'), _cell('capex', 'OWN', 40000000, capex, end='2015-12-31')]
    rows = mixed()
    flags = _flags(_derived(rows, {'LATER': {cfo: 121000000, capex: 45000000}, 'OWN': {cfo: 103000000, capex: 40000000}}))
    assert 'derived_hold:fcf:mixed_vintage_inputs' in flags
    source = derived_vintage.from_rows(rows)
    for period in ('FY', 'Q4'):   # a held year holds its fourth quarter too
        assert derived_vintage.apply('fcf', date(2015, 12, 31), D(81000000), None, source, period) == (None, 'not yet verified: mixed_vintage_inputs')
    assert not _flags(_derived(mixed(), {'LATER': {cfo: 121000000, capex: 40000000}, 'OWN': {cfo: 103000000, capex: 40000000}}))


def test_a_total_cfo_with_a_capex_line_without_its_discontinued_part_is_held():
    """Doc 02 definition ruling 6: fcf is on one perimeter."""
    cfo, capex = TOT['cfo'], 'PaymentsToAcquirePropertyPlantAndEquipment'
    column = {cfo: 100, DIS['cfo']: 7, capex: 40}
    rows = [_cell('cfo', 'A', 100, cfo, end='2015-12-31'), _cell('capex', 'A', 40, capex, end='2015-12-31')]
    assert 'derived_hold:fcf:mixed_perimeter_inputs' in _flags(_derived(rows, {'A': column}))


# ---- the net-change line and FX (Dhairya pre-review of 96f9b80d8) ----
_EXCL = 'CashAndCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect'
_SECTIONS = {TOT['cfo']: D(100), TOT['cash_flow_investing']: D(-30), TOT['cash_flow_financing']: D(-20)}


def _face_of(*tags):
    return {t: (6, i) for i, t in enumerate(tags)}


@pytest.mark.parametrize('excl', [_EXCL, 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect'])
def test_an_excluding_fx_subtotal_is_never_the_net_change(excl):
    values = {**_SECTIONS, excl: D(50), _FX: D(-7), CHG: D(43)}
    face = _face_of(*_SECTIONS, excl, _FX, CHG)
    assert cell_rules.net_change_line(values, face) == (CHG, True)
    assert cell_rules.cash_tie(values, face) == D(43) and cell_rules.printed_net_change(values, face) == D(43)
    after = _face_of(*_SECTIONS, _FX, CHG, excl)   # the subtotal printed below the total is still not it
    assert cell_rules.net_change_line(values, after) == (CHG, True)


def test_a_generic_line_with_fx_printed_after_it_excludes_fx():
    values = {**_SECTIONS, CHG: D(50), _FX: D(-7)}
    face = _face_of(*_SECTIONS, CHG, _FX)
    assert cell_rules.net_change_line(values, face) == (CHG, False)
    assert cell_rules.printed_net_change(values, face) == D(43)
    # the calc adds FX into the line: it includes FX wherever FX is printed
    assert cell_rules.net_change_line(values, face, {(CHG, _FX)}) == (CHG, True)


def test_printed_net_change_paths_of_one_column():
    face = _face_of(*_SECTIONS, _EXCL, _FX)
    assert cell_rules.printed_net_change({**_SECTIONS, _EXCL: D(50), _FX: D(-7)}, face) == D(43)   # excluding + FX line
    assert cell_rules.printed_net_change({**_SECTIONS, _EXCL: D(50)}, _face_of(*_SECTIONS, _EXCL)) == D(50)   # no FX line: that is the change
    assert cell_rules.printed_net_change({**_SECTIONS, _EXCL: D(50)}, face) == D(50)   # the FX line has no figure in this column
    assert cell_rules.printed_net_change({**_SECTIONS, _EXCL: D(50), _FX + 'ContinuingOperations': D(-7), _FX + 'DiscontinuedOperations': D(-1)},
                                         _face_of(*_SECTIONS, _EXCL, _FX + 'ContinuingOperations', _FX + 'DiscontinuedOperations')) == D(42)
    own = 'EffectOfForeignCurrencyTranslationOnCash'   # the filer's own FX element: printed, not addable
    assert cell_rules.printed_net_change({**_SECTIONS, _EXCL: D(50), own: D(-7)}, _face_of(*_SECTIONS, _EXCL, own)) is None


def test_a_column_that_does_not_tie_still_serves_its_including_fx_line():
    column = {TOT['cfo']: 100, TOT['cash_flow_investing']: -30, TOT['cash_flow_financing']: -20, CHG: 999}
    rows = [_cell(d, 'LATER', column[TOT[d]], TOT[d], end='2015-12-31') for d in SEC3]
    flags = _flags(_derived(rows, {'LATER': column}, [_cf('LATER', [(t, i, 1) for i, t in enumerate(column)])]))
    assert 'printed_net_change=999|50|R9.htm:3@LATER' in flags


def _fact(tag, start, end, value, filing=1, ok=True, face=True, annual=True):
    return (tag, date(*start), date(*end), D(value), filing, ok, face, annual, filing)   # filed in the order of the number


def test_net_change_from_the_printed_facts_for_quarters_and_uncovered_years():
    end, start = date(2015, 12, 31), date(2015, 10, 1)
    none = derived_vintage.Source()
    fy, nine = _fact(CHG, (2015, 1, 1), (2015, 12, 31), 43), _fact(CHG, (2015, 1, 1), (2015, 9, 30), 30)
    assert derived_vintage._decided(end, start, D(20), none, [fy, nine], 'Q4') == (D(13), None)
    assert derived_vintage._decided(end, date(2015, 1, 1), D(50), none, [fy], 'FY') == (D(43), None)
    excl = _fact(_EXCL, (2015, 1, 1), (2015, 12, 31), 50)
    assert derived_vintage._decided(end, date(2015, 1, 1), D(50), none, [excl, _fact(_FX, (2015, 1, 1), (2015, 12, 31), -7)], 'FY') == (D(43), None)
    generic, fx = _fact(CHG, (2015, 1, 1), (2015, 12, 31), 50000000), _fact(_FX, (2015, 1, 1), (2015, 12, 31), -7000000)
    assert derived_vintage._decided(end, date(2015, 1, 1), D(50000000), none, [generic, fx], 'FY') == (D(43000000), None)   # generic element on the subtotal before FX
    assert derived_vintage._decided(end, date(2015, 1, 1), D(57000000), none, [generic, fx], 'FY') == (D(50000000), None)
    y = date(2015, 1, 1)
    other = _fact(_FX, (2015, 1, 1), (2015, 12, 31), -7, filing=2)
    for facts in ([excl], [excl, other], []):   # no FX line in that column: no badge
        assert derived_vintage._decided(end, y, D(50), none, facts, 'FY') == (D(50), None)
    unused = _fact(_FX, (2015, 1, 1), (2015, 12, 31), -7, ok=False)   # printed in the column, never a value
    assert derived_vintage._decided(end, y, D(50), none, [excl, unused], 'FY') == (D(50), 'perimeter:excludes FX effect')
    assert derived_vintage._decided(end, y, D(50), none, [unused], 'FY') == (D(50), 'perimeter:excludes FX effect')
    for bad in (_fact(CHG, (2015, 1, 1), (2015, 12, 31), 43, ok=False), _fact('CashPeriodIncreaseDecrease', (2015, 1, 1), (2015, 12, 31), 43, ok=False)):
        assert derived_vintage._decided(end, y, D(50), none, [bad], 'FY') == (None, 'printed_line_not_authoritative')   # a printed line that cannot be used
    assert derived_vintage._decided(end, y, D(50), none, [_fact('CashPeriodIncreaseDecrease', (2015, 1, 1), (2015, 12, 31), 43)], 'FY') == (D(43), None)
    sub = _fact(CHG, (2015, 1, 1), (2015, 12, 31), 50000000)   # generic subtotal before FX, the FX figure unusable: held
    assert derived_vintage._decided(end, y, D(50000000), none, [sub, _fact(_FX, (2015, 1, 1), (2015, 12, 31), -7000000, ok=False)], 'FY') == (None, 'printed_fx_not_authoritative')


# ---- the four badged cells the verifier found wrong, and ROG FY2021 ----
_EXCL_R = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect'
_INCL_R = _EXCL_R.replace('Excluding', 'Including')
_FX_R = 'EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents'


@pytest.mark.parametrize('cfo,cfi,cff,change,start,end', [
    (-8269993, -147243, 3652425, -4764811, date(2023, 5, 1), date(2024, 4, 30)),      # ALZN 0001214659-24-013191
    (-16299223, -13349261, 18238776, -11409708, date(2022, 1, 1), date(2022, 12, 31)),   # CYN 0001213900-23-020719
    (68402000, 11084000, -124283000, -44797000, date(2018, 1, 1), date(2018, 12, 31)),   # ASPS 0001462418-19-000009
    (21373000, -41831000, 19297000, -1161000, date(2025, 1, 1), date(2025, 12, 31)),     # PEBK 0001654954-26-002154
], ids=['ALZN', 'CYN', 'ASPS', 'PEBK'])
def test_an_excluding_fx_line_with_no_fx_line_is_the_net_change_without_a_badge(cfo, cfi, cff, change, start, end):
    values = dict(zip([TOT[d] for d in SEC3], map(D, (cfo, cfi, cff))))
    values[_EXCL_R] = D(change)
    assert cell_rules.printed_net_change(values, _face_of(*values)) == D(change)
    facts = [(_EXCL_R, start, end, D(change), 1, True, True, True, 1), (_EXCL_R, start, end, D(change), 2, False, True, True, 2)]
    summed = D(cfo + cfi + cff)
    assert derived_vintage._decided(end, start, summed, derived_vintage.Source(), facts, 'FY') == (D(change), None)


_ROG = {TOT['cfo']: 124363000, TOT['cash_flow_investing']: -238615000, TOT['cash_flow_financing']: 159057000,
        _FX_R: -4294000, _INCL_R: 40511000}
_ROG_M = {TOT['cfo']: 124400000, TOT['cash_flow_investing']: -238600000, TOT['cash_flow_financing']: 159000000,
          _FX_R: -4300000, _INCL_R: 40500000}   # the FY2023 10-K prints in millions
_OWN, _MID, _LATE = '0000084748-22-000019', '0000084748-23-000019', '0000084748-24-000018'
_ROG_END = date(2021, 12, 31)


def _rog(later, face_tags=None, late_p='2023-12-31', late_column=None):
    """The FY2021 cells served from the own 10-K, then the latest print's derived holds. later: the FY2023 10-K's column."""
    faces = [_cf(a, [(t, n, v if a == _OWN else 1) for n, (t, v) in zip((25, 33, 38, 40, 41), _ROG.items())], p=p, fd=fd)
             for a, p, fd in ((_OWN, '2021-12-31', '2022-02-22'), (_MID, '2022-12-31', '2023-03-01'))]
    faces.append(_cf(_LATE, [(t, n, 1) for n, (t, v) in zip((22, 30, 35, 38, 39), _ROG.items()) if t in (face_tags or _ROG)],
                     p=late_p, fd='2024-02-27'))
    comp = {a: '~'.join(f'{t}|4|{v}|2021-12-31' for t, v in c.items()) for a, c in ((_MID, _ROG), (_LATE, later))}
    rows = [_cell(d, _OWN, _ROG[TOT[d]], TOT[d], end='2021-12-31') for d in SEC3]
    return _flags(resolve_all.apply_derived_holds(rows, comp, faces)), derived_vintage.from_rows(rows)


def _rog_facts(*values):
    return [(_INCL_R, date(2021, 1, 1), _ROG_END, D(v), n, False, True, True, n) for n, v in enumerate(values)]


def test_rog_fy2021_serves_the_latest_finest_face_print_and_cites_its_fsn_line():
    """A later eligible rounded reprint (40.5M) never replaces 40,511K (ruling 15); the latest filing printing 40,511K is
    cited. core.fact holds no authoritative copy; canonical sections are the rounded ones (sum 44.8M)."""
    flags, source = _rog(_ROG_M)
    cite = f'R9.htm:41@{_MID}'
    assert f'printed_net_change=40511000|44805000|{cite}' in flags
    facts = _rog_facts(40511000, 40511000, 40500000)
    y = date(2021, 1, 1)
    got = derived_vintage._decided(_ROG_END, y, D(44800000), source, facts, 'FY')
    assert got == (D(40511000), derived_vintage.CITED_BADGE + cite)
    for empty in (derived_vintage.Source(), source):
        sums = D(44800000) if empty.printed == {} else D(45300000)   # no resolver row, or other sections: not this column
        assert derived_vintage._decided(_ROG_END, y, sums, empty, facts, 'FY') == (None, 'printed_line_not_authoritative')


def test_a_later_eligible_face_print_of_another_figure_holds_the_cell():
    flags, source = _rog({**_ROG_M, _INCL_R: 44800000})
    assert 'printed_net_change_hold=printed_line_superseded' in flags and not any(f.startswith('printed_net_change=') for f in flags)
    assert derived_vintage.net_change(_ROG_END, date(2021, 1, 1), D(44800000), source, [], 'FY') == (None, 'printed_line_superseded')
    # X230: a figure ending in a zero on a statement printed as finely as ours is a restatement, not a rounded copy
    flags, _ = _rog({**_ROG, _INCL_R: 40510000})
    assert 'printed_net_change_hold=printed_line_superseded' in flags


@pytest.mark.parametrize('kw', [dict(late_p='2024-12-31'),                             # out of the window
                                dict(face_tags=[t for t in _ROG if t != _INCL_R])],     # a note print only
                         ids=['out-of-window', 'note-only'])
def test_a_print_outside_the_window_or_in_a_note_never_counts(kw):
    flags, _ = _rog({**_ROG_M, _INCL_R: 44800000}, **kw)
    assert f'printed_net_change=40511000|44805000|R9.htm:41@{_MID}' in flags


def test_with_no_eligible_face_print_nothing_is_cited_and_the_cell_is_held():
    """The net change stands only in a note of the own filing: no face line to cite."""
    column = {t: v for t, v in _ROG.items() if t != _INCL_R}
    rows = [_cell(d, _OWN, _ROG[TOT[d]], TOT[d], end='2021-12-31') for d in SEC3]
    comp = {_OWN: f'{_INCL_R}|4|40511000|2021-12-31'}
    flags = _flags(resolve_all.apply_derived_holds(rows, comp, [_cf(_OWN, [(t, n, v) for n, (t, v) in enumerate(column.items())], p='2021-12-31')]))
    assert not any(f.startswith('printed_net_change') for f in flags)
    got = derived_vintage.net_change(_ROG_END, date(2021, 1, 1), D(44800000), derived_vintage.from_rows(rows), _rog_facts(40511000), 'FY')
    assert got == (None, 'printed_line_not_authoritative')


def test_the_in_window_print_two_years_after_counts():
    flags, _ = _rog({**_ROG_M, _INCL_R: 44800000}, late_p='2023-12-31')
    assert 'printed_net_change_hold=printed_line_superseded' in flags


# ---- fail closed, the loader, the fourth quarter ----
def test_without_resolver_files_every_source_cell_is_held(monkeypatch):
    monkeypatch.setattr(derived_vintage, '_source_path', lambda: None)
    source = derived_vintage.load('1')
    assert source.missing
    for metric in derived_vintage.METRIC_INPUTS:
        assert derived_vintage.apply(metric, date(2015, 12, 31), D(1), None, source) == (None, 'not yet verified: resolver_files_missing')
    assert derived_vintage.apply('gross_margin', date(2015, 12, 31), D(1), None, source) == (D(1), None)


def test_load_reads_the_flags_of_one_company_from_the_resolver_files(monkeypatch, tmp_path):
    (tmp_path / 'X.csv').write_text('cik,ticker,data_point,period_end,flags\n'
                                    '7,X,cfo,2015-12-31,core;derived_hold:fcf:mixed_vintage_inputs;restated_year=100\n'
                                    '7,X,capex,2016-12-31,restated_year=\n'
                                    '8,Y,cfo,2015-12-31,derived_hold:fcf:mixed_perimeter_inputs\n')
    monkeypatch.setattr(derived_vintage, '_source_path', lambda: tmp_path)
    source = derived_vintage.load('0000000007')
    assert source.holds == {('fcf', date(2015, 12, 31)): 'mixed_vintage_inputs'} and not source.missing
    assert source.restated == {('cfo', date(2015, 12, 31)): D(100), ('capex', date(2016, 12, 31)): None}


def test_the_resolver_marks_a_year_that_is_not_the_own_print():
    own_rows = [_cell('cfo', 'OWN', 100000000, TOT['cfo']), _cell('capex', 'OWN', 40000000, 'P'),
                _cell('revenue', 'LATER', 7, 'R', column='comparative')]
    own = resolve_all.own_prints(own_rows)
    own_rows[0].update(value=D(121000000), column='comparative')
    out = resolve_all.mark_restated_years(own_rows, own)
    assert [r['flags'] for r in out] == ['restated_year=100000000', '', 'restated_year=']


MIL = 1000000
_PERIODS = {1: (date(2015, 1, 1), date(2015, 12, 31), 'duration'), 2: (date(2015, 10, 1), date(2015, 12, 31), 'duration'),
            3: (date(2015, 1, 1), date(2015, 3, 31), 'duration')}
_CONCEPTS = {10: ('cfo_resolved', 'cash_flow'), 11: ('revenue_resolved', 'income_statement')}


def _q4(fy_value, source, subtracted=frozenset()):
    cell = lambda cid, pid, v, ids: dict(canonical_concept_id=cid, period_id=pid, value=D(v), source_fact_ids=ids)
    cells = [cell(10, 1, fy_value * MIL, [1]), cell(10, 2, 30 * MIL, [2]), cell(10, 3, 9 * MIL, [3]), cell(11, 1, 500 * MIL, [4]), cell(11, 2, 90 * MIL, [5])]
    stats = {'held': [], 'blanks': []}
    n = derived_vintage.apply_q4_holds(cells, stats, source, _PERIODS, _CONCEPTS, set(subtracted))
    return n, [(c['canonical_concept_id'], c['period_id']) for c in cells], stats


def test_a_fourth_quarter_cut_from_a_restated_year_is_held_with_a_reason():
    end = date(2015, 12, 31)
    source = derived_vintage.Source(restated={('cfo', end): D(100) * MIL, ('revenue', end): D(400) * MIL})
    n, kept, stats = _q4(121, source)
    assert n == 1 and (10, 2) not in kept and (10, 3) in kept and (11, 2) in kept   # a printed revenue quarter is no subtraction
    assert stats['held'] == [dict(canonical_concept_id=10, period_id=2, reason='mixed_vintage_inputs')]
    assert stats['blanks'][0]['reason'].startswith('not yet verified') and stats['blanks'][0]['reason_code'] == 'mixed_vintage_inputs'
    assert _q4(121, source, subtracted={5})[0] == 2
    assert _q4(100, source)[0] == 0   # the served year is the own print: one vintage
    assert _q4(121, derived_vintage.Source(missing=True))[0] == 1


def test_a_q4_metric_of_a_restated_year_is_held_unless_the_served_year_is_the_own_print():
    end = date(2015, 12, 31)
    source = derived_vintage.Source(restated={('cfo', end): D(100) * MIL})
    held = derived_vintage.apply('fcf', end, D(1), None, source, 'Q4', {'cfo': D(121) * MIL})
    assert held == (None, 'not yet verified: mixed_vintage_inputs')
    assert derived_vintage.apply('fcf', end, D(1), None, source, 'Q4', {'cfo': D(100) * MIL}) == (D(1), None)
    assert derived_vintage.apply('fcf', end, D(1), None, source, 'FY', {'cfo': D(121) * MIL}) == (D(1), None)


def test_htz_q4_2016_investing_is_never_the_figure_cut_from_the_recast_year():
    """HTZ: own 10-K 0001657853-17-000010 prints 2016 investing (2,073)M in all; the FY2018 10-K 0001657853-19-000005 recasts
    the served year to (2,048)M; nine months (2,139)M (10-Q 0001657853-16-000057). Recast year less 9M = 91M: held."""
    end, cfi = date(2016, 12, 31), 'cash_flow_investing'
    year = [_cell(cfi, 'OWN', -2073000000, TOT[cfi], end='2016-12-31')]
    own = resolve_all.own_prints(year)
    year[0].update(value=D(-2048000000), column='comparative')
    source = derived_vintage.from_rows(resolve_all.mark_restated_years(year, own))
    cells = [dict(canonical_concept_id=12, period_id=1, value=D(-2048000000), source_fact_ids=[1]),
             dict(canonical_concept_id=12, period_id=2, value=D(91000000), source_fact_ids=[2])]
    stats = {'held': [], 'blanks': []}
    periods = {1: (date(2016, 1, 1), end, 'duration'), 2: (date(2016, 10, 1), end, 'duration')}
    assert derived_vintage.apply_q4_holds(cells, stats, source, periods, {12: (cfi + '_resolved', 'cash_flow')}, set()) == 1
    assert D(91000000) not in [c['value'] for c in cells] and stats['held'][0]['reason'] == 'mixed_vintage_inputs'


def test_btct_an_fx_fact_that_is_not_on_the_cash_flow_statement_is_never_added():
    """BTCT FY2023 (10-K 0001213900-24-032825 R7): no FX line; 'net decrease (5)' in thousands, cash 48 to 43. The XBRL
    also carries an FX fact of (2,537)K that no statement line presents."""
    y, end = date(2023, 1, 1), date(2023, 12, 31)
    values = {TOT['cfo']: D(3808000), TOT['cash_flow_investing']: D(-4620000), TOT['cash_flow_financing']: D(807000), _EXCL_R: D(-5000)}
    assert cell_rules.printed_net_change({**values, _FX_R: D(-2537000)}, _face_of(*values)) == D(-5000)
    facts = [(_EXCL_R, y, end, D(-5000), 1, True, True, True, 1), (_FX_R, y, end, D(-2537000), 1, True, False, True, 1)]
    assert derived_vintage._decided(end, y, D(-5000), derived_vintage.Source(), facts, 'FY') == (D(-5000), None)
    printed = [facts[0], (_FX_R, y, end, D(-2537000), 1, True, True, True, 1)]   # an FX line that is printed is added
    assert derived_vintage._decided(end, y, D(-5000), derived_vintage.Source(), printed, 'FY') == (D(-2542000), None)
    unloaded = [facts[0], (_FX_R, y, end, D(-2537000), 1, True, None, True, 1)]   # the face is not loaded: neither figure
    assert derived_vintage._decided(end, y, D(-5000), derived_vintage.Source(), unloaded, 'FY') == (None, 'printed_fx_unverified')
    note = [(_INCL_R, y, end, D(-2542000), 1, True, False, True, 1), facts[0]]   # a note print is no printed line either
    assert derived_vintage._decided(end, y, D(-5000), derived_vintage.Source(), note, 'FY') == (D(-5000), None)


def test_cycn_a_full_year_value_from_a_10q_is_never_the_year():
    """CYCN FY2018: the Q3 2019 10-Q 0001104659-19-062590 tags the nine months of 2019 with the 2018 year (124,760,000);
    the FY2019 10-K prints 2018 sections that add to 0, cash 0 at both ends."""
    y, end = date(2018, 1, 1), date(2018, 12, 31)
    q = (_INCL_R, y, end, D(124760000), 1, True, True, False, 1)
    assert derived_vintage._decided(end, y, D(0), derived_vintage.Source(), [q], 'FY') == (D(0), None)
    agreeing = (_INCL_R, y, end, D(124760000), 2, False, True, True, 2)   # an annual filing states it too
    assert derived_vintage._decided(end, y, D(0), derived_vintage.Source(), [q, agreeing], 'FY') == (D(124760000), None)
    nine = (_INCL_R, y, date(2018, 9, 30), D(30), 3, True, True, False, 3)   # a 10-Q's own nine months still cuts the fourth quarter
    year = (_INCL_R, y, end, D(43), 2, True, True, True, 2)
    assert derived_vintage._decided(end, date(2018, 10, 1), D(20), derived_vintage.Source(), [nine, year], 'Q4') == (D(13), None)


# ---- decision 12: the latest print wins the line choice (verifier, ASU 2016-18 recasts) ----
@pytest.mark.parametrize('own,recast,y,end,sections', [
    (-127319000, -122317000, date(2016, 1, 1), date(2016, 12, 31), -122317000),   # ANIP 0001144204-17-012507 / -18-011197
    (-22401000, -21112000, date(2016, 1, 1), date(2016, 12, 31), -21112000),      # ALGT 0001362468-17-000006 / -19-000010
    (-68907000, -60041000, date(2016, 10, 1), date(2017, 9, 30), -60041000),      # UTI 0001261654-17-000046 / -19-000060
    (357535, 5365000, date(2016, 1, 1), date(2016, 12, 31), 5365000),             # PRTH 0001615774-17-001024 / 0001628280-19-003666
], ids=['ANIP', 'ALGT', 'UTI', 'PRTH'])
def test_the_latest_restricted_cash_recast_is_served_though_its_element_says_excluding_fx(own, recast, y, end, sections):
    old, new = (CHG, y, end, D(own), 1, True, True, True, 1), (_EXCL_R, y, end, D(recast), 2, True, True, True, 2)
    none = derived_vintage.Source()
    assert derived_vintage._decided(end, y, D(sections), none, [old, new], 'FY') == (D(recast), None)
    unbacked = new[:5] + (False,) + new[6:]   # the latest print has no authoritative copy: held, never the older figure
    assert derived_vintage._decided(end, y, D(sections), none, [old, unbacked], 'FY') == (None, 'printed_line_not_authoritative')


def test_sj_a_later_print_in_another_currency_holds_and_is_never_served_as_usd():
    """SJ FY2019: the later 20-F 0001213900-21-024136 prints 72,057K CNY; the 10-K's (41,327) USD is superseded."""
    y, end = date(2019, 1, 1), date(2019, 12, 31)
    usd = (CHG, y, end, D(-41327), 1, True, True, True, 1)
    cny = (_INCL_R, y, end, None, 2, False, True, True, 2)
    got = derived_vintage.net_change(end, y, D(-41327), derived_vintage.Source(), [usd, cny], 'FY')
    assert got == (None, 'printed_currency_mismatch')


def test_plag_the_fx_amount_is_authoritative_when_any_filing_holds_an_authoritative_copy():
    """PLAG FY2016: the later 10-K 0001062993-18-001699 R6 prints (17,836,545) then FX 1,120,365; the original 10-K
    0001062993-17-004593 R5 prints the same two figures and holds the authoritative copy of the FX amount."""
    y, end, sections, served = date(2016, 1, 1), date(2016, 12, 31), D(-17836545), D(-16716180)   # sections: before FX
    line = lambda n: (CHG, y, end, D(-17836545), n, True, True, True, n)
    fx = lambda n, ok: (_FX, y, end, D(1120365), n, ok, True, True, n)
    none = derived_vintage.Source()
    facts = [line(1), fx(1, True), line(2), fx(2, False)]
    assert derived_vintage._decided(end, y, sections, none, facts, 'FY') == (served, None)
    no_copy = [line(1), fx(1, False), line(2), fx(2, False)]
    assert derived_vintage._decided(end, y, sections, none, no_copy, 'FY') == (None, 'printed_fx_not_authoritative')
    other = [line(1), (_FX, y, end, D(999), 1, True, True, True, 1), line(2), fx(2, False)]   # another amount is no copy
    assert derived_vintage._decided(end, y, sections, none, other, 'FY') == (None, 'printed_fx_not_authoritative')


# ---- an excluding-FX element on a line that already holds FX (POST FY2017) ----
_BAL = 'CashAndCashEquivalentsAtCarryingValue'


def test_post_an_excluding_fx_line_that_equals_the_cash_roll_is_the_whole_change():
    """POST FY2017, 10-K 0001530950-19-000262 R6: sections 386.7, -2,095.0, 2,053.1, FX 33.3, then the change 378.1 tagged
    "ExcludingExchangeRateEffect"; cash 1,152.0 to 1,530.1. FX is inside 378.1."""
    y, end, m = date(2016, 10, 1), date(2017, 9, 30), 1000000
    cfo, cfi, cff = D(386700000), D(-2095000000), D(2053100000)
    line, fx = D(378100000), D(33300000)
    values = dict(zip([TOT[d] for d in SEC3], (cfo, cfi, cff)))
    values[_EXCL_R], values[_FX_R] = line, fx
    assert cell_rules.printed_net_change(values, _face_of(*values)) == line
    fact = lambda tag, s, e, v: (tag, s, e, v, 1, True, True, True, 1)
    opening, closing = date(2016, 9, 30), end
    balances = [fact(_BAL, opening, opening, D(1152000000)), fact(_BAL, closing, closing, D(1530100000))]
    flows = [fact(_EXCL_R, y, end, line), fact(_FX_R, y, end, fx)]
    sections = [fact(TOT[d], y, end, v) for d, v in zip(SEC3, (cfo, cfi, cff))]
    none, summed = derived_vintage.Source(), cfo + cfi + cff
    for facts in (flows + balances, flows + sections, flows + sections + balances, flows):   # flows: the served sections
        assert derived_vintage._decided(end, y, summed, none, facts, 'FY') == (line, None)
    # the cash roll alone decides when the sections leave a line out
    assert derived_vintage._decided(end, y, D(300 * m), none, flows + balances, 'FY') == (line, None)
    # the line before FX is still added: by the cash roll, and by the sections
    before = D(344800000)
    plain = [fact(_EXCL_R, y, end, before), fact(_FX_R, y, end, fx)]
    for facts, total in ((plain + balances, summed), (plain + sections, summed), (plain, summed)):
        assert derived_vintage._decided(end, y, total, none, facts, 'FY') == (line, None)
    # a line that ties neither with nor without FX is held
    odd = [fact(_EXCL_R, y, end, D(500 * m)), fact(_FX_R, y, end, fx)]
    assert derived_vintage._decided(end, y, summed, none, odd + balances + sections, 'FY') == (None, 'net_change_does_not_tie_cash_roll')
    assert cell_rules.printed_net_change({**values, _EXCL_R: D(500 * m)}, _face_of(*values)) is None


# ---- the gate: a figure is served only when it equals ending less beginning cash (verify-3) ----
_FXC = 'EffectOfExchangeRateOnCash'   # an FX element outside FX_TAGS
_UNTIED = (None, 'net_change_does_not_tie_cash_roll')
_MISS = (None, 'cash_roll_tie_miss')   # a sum we add up is within one unit of the roll: never served


def _gate(lines, begin, end_cash, summed, start=date(2016, 1, 1), end=date(2016, 12, 31), older=()):
    """lines: (tag, value) of the latest column (filing 2); older: (tag, value) of filing 1, with balances ob/oe."""
    opening = date.fromordinal(start.toordinal() - 1)
    facts = []
    for f, column, ob, oe in [(2, lines, begin, end_cash), *[(1, *o) for o in older]]:
        facts += [(t, start, end, D(v), f, True, True, True, f) for t, v in column]
        facts += [(_BAL, opening, opening, D(ob), f, True, True, True, f), (_BAL, end, end, D(oe), f, True, True, True, f)]
    return derived_vintage.net_change(end, start, D(summed), derived_vintage.Source(), facts, 'FY')


def test_vate_an_older_figure_that_does_not_round_to_the_latest_print_never_replaces_it():
    """VATE FY2017: latest 10-K 0001006837-19-000018 R7 (17.0)M, cash 115.9 to 98.9; the 0001006837-18-000023 figure
    (17,486)K is cash only and ties its own column."""
    older = [([(CHG, -17486000)], 115371000, 97885000)]
    assert _gate([(_INCL_R, -17000000)], 115900000, 98900000, -17000000, older=older) == (D(-17000000), None)
    fine = [([(CHG, -17032000)], 115917000, 98885000)]   # a finer print of the same figure does replace it
    assert _gate([(_INCL_R, -17000000)], 115900000, 98900000, -17000000, older=fine) == (D(-17032000), None)


def test_mpt_an_fx_element_outside_the_usual_names_is_added_when_the_cash_roll_says_so():
    """MPT FY2015, 0001193125-18-067584 R8: 62,065 before FX (11,065); cash 144,541 to 195,541."""
    assert _gate([(CHG, 62065000), (_FXC, -11065000)], 144541000, 195541000, 62065000) == (D(51000000), None)


def test_sobr_a_zero_on_the_including_element_never_beats_the_printed_line():
    """SOBR FY2025, 0001477932-26-002117 R6: (3,624,672), cash 8,384,042 to 4,759,370; a 0 fact on the including element."""
    got = _gate([(_INCL_R, 0), (_EXCL_R, -3624672)], 8384042, 4759370, -3624672)
    assert got == (D(-3624672), None)


@pytest.mark.parametrize('lines,begin,end_cash,summed,want', [
    # FMBM FY2022: the FX element holds year-end cash, no FX row; the sections add to the line too
    ([(_EXCL_R, -53168000), (_FX_R, 34953000), *zip([TOT[d] for d in SEC3], (17571000, -125566000, 54827000))], 88121000, 34953000, -53168000, -53168000),
    # CEIN FY2024: FX printed inside the operating block, so line, sections and roll are one figure
    ([(_EXCL_R, -791412), (_FX_R, 113898), *zip([TOT[d] for d in SEC3], (-1468439, 0, 677027))], 906060, 114648, -791412, -791412),
    # POST FY2017: FX already inside the "excluding" figure
    ([(_EXCL_R, 378100000), (_FX_R, 33300000)], 1152000000, 1530100000, 344800000, 378100000),
], ids=['FMBM', 'CEIN', 'POST'])
def test_the_line_that_equals_the_cash_roll_serves(lines, begin, end_cash, summed, want):
    assert _gate(lines, begin, end_cash, summed) == (D(want), None)


def test_brt_a_tying_line_without_an_authoritative_copy_serves_when_the_authoritative_sections_add_to_it():
    """BRT FY2022: the 10-K 0000014846-24-000019 R9 prints (13,747), only the older (17,768) has an authoritative copy;
    the authoritative sections 15,450, (15,775), (13,422) add to (13,747); cash 41,468 to 27,721."""
    y, end = date(2022, 1, 1), date(2022, 12, 31)
    opening = date(2021, 12, 31)
    facts = [(CHG, y, end, D(-17768000), 1, True, True, True, 1), (CHG, y, end, D(-13747000), 2, False, True, True, 2),
             (_BAL, opening, opening, D(41468000), 2, False, True, True, 2), (_BAL, end, end, D(27721000), 2, False, True, True, 2)]
    none = derived_vintage.Source()
    assert derived_vintage.net_change(end, y, D(-13747000), none, facts, 'FY') == (D(-13747000), None)
    assert derived_vintage.net_change(end, y, D(-13000000), none, facts, 'FY') == (None, 'printed_line_not_authoritative')
    # a face line the resolver cites serves the tying figure the same way
    source = derived_vintage.Source(printed={end: (D(-13747000), D(-13000000), 'R9.htm:30@a')})
    assert derived_vintage.net_change(end, y, D(-13000000), source, facts, 'FY') == (D(-13747000), derived_vintage.CITED_BADGE + 'R9.htm:30@a')


def test_a_figure_that_ties_no_reading_is_held_and_without_balances_the_old_rules_apply():
    assert _gate([(CHG, 500000000), (_FX_R, 33300000)], 1152000000, 1530100000, 500000000) == _UNTIED
    # no printed line: the sum of the sections passes the same gate
    y, end = date(2016, 1, 1), date(2016, 12, 31)
    balances = [(_BAL, date(2015, 12, 31), date(2015, 12, 31), D(100), 1, True, True, True, 1), (_BAL, end, end, D(150000), 1, True, True, True, 1)]
    balances.append((TOT['cfo'], y, end, D(1), 1, True, True, True, 1))   # the filing states the year's column
    none = derived_vintage.Source()
    assert derived_vintage._decided(end, y, D(149900), none, balances, 'FY') == (D(149900), None)
    assert derived_vintage._decided(end, y, D(70000), none, balances, 'FY') == _UNTIED
    assert derived_vintage._decided(end, y, D(70000), none, balances[-1:], 'FY') == (D(70000), None)
    # the resolver's face line does not pass either
    source = derived_vintage.Source(printed={end: (D(70000), D(70000), 'R4.htm:9@x')})
    assert derived_vintage._decided(end, y, D(70000), source, balances, 'FY') == _UNTIED


def test_a_cited_face_line_of_another_currency_is_never_served():
    """SJ, SSM: the latest column states the year only in CNY or EUR (no value here); the resolver's face line is that
    figure and its row would carry no source fact for the writer's currency guard."""
    y, end = date(2022, 1, 1), date(2022, 12, 31)
    facts = [(CHG, y, end, None, 1, False, True, True, 1)]
    source = derived_vintage.Source(printed={end: (D(-65655000), D(-9740000), 'R7.htm:9@x')})
    assert derived_vintage.net_change(end, y, D(-9740000), source, facts, 'FY') == (None, 'printed_currency_mismatch')


def test_without_a_line_only_a_filing_that_states_the_years_column_is_the_cash_roll():
    """NABL FY2025: a later 10-Q states both year-end balances and no column of the year; the 10-K's FX is added."""
    y, end = date(2025, 1, 1), date(2025, 12, 31)
    opening = date(2024, 12, 31)
    balances = lambda f, a, b: [(_BAL, opening, opening, D(a), f, True, True, True, f), (_BAL, end, end, D(b), f, True, True, True, f)]
    facts = [(_FX, y, end, D(3022000), 1, True, True, True, 1), *balances(1, 85196000, 111837000), *balances(2, 85196000, 111837000)]
    got = derived_vintage.net_change(end, y, D(23619000), derived_vintage.Source(), facts, 'FY')
    assert got == (D(26641000), None)


def test_the_balance_sheet_cash_decides_when_the_face_balances_tie_no_reading():
    """ONAR FY2024: the statement's restricted-cash balances are not the total the line ties; the balance sheet's are."""
    y, end = date(2024, 1, 1), date(2024, 12, 31)
    opening = date(2023, 12, 31)
    restricted = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents'
    bal = lambda t, d, v, face: (t, d, d, D(v), 1, True, face, True, 1)
    facts = [(CHG, y, end, D(338184), 1, True, True, True, 1),
             bal(restricted, opening, 1015, True), bal(restricted, end, 33609, True),
             bal(_BAL, opening, 1015, False), bal(_BAL, end, 339199, False)]
    assert derived_vintage.net_change(end, y, D(338184), derived_vintage.Source(), facts, 'FY') == (D(338184), None)


# ---- exact before rounding, printed before built up (verify-5) ----
def test_qsr_a_built_up_figure_never_serves_when_the_column_prints_one():
    """QSR FY2025, 0001618756-26-000017 R10: the change (171)M ties cash 1,334 to 1,163."""
    assert _gate([(_INCL_R, -171000000), (_FX_R, 16000000)], 1334000000, 1163000000, -40000000) == (D(-171000000), None)
    # printed within one unit beats a built-up figure that ties exactly, on a line that includes FX
    assert _gate([(_INCL_R, -171000000), (_FX_R, 1000000)], 1334000000, 1164000000, -171000000) == (D(-171000000), None)
    # the same column on the excluding-FX element: (171) is before FX, the change is (170)
    assert _gate([(_EXCL_R, -171000000), (_FX_R, 1000000)], 1334000000, 1164000000, -171000000) == (D(-170000000), None)
    # and a built-up figure one unit off never serves
    assert _gate([(_INCL_R, -105000000), (_FX_R, 16000000)], 1334000000, 1246000000, -105000000) == _MISS


# ---- a line before FX is never the change beside an FX figure (tie verify) ----
@pytest.mark.parametrize('lines,begin,end_cash,summed,want', [
    # YOU FY2023, 0001856314-24-000023 R8 (thousands): (6,482) before FX (1); cash 68,884 to 62,401
    ([(_EXCL_R, -6482000), (_FX_R, -1000)], 68884000, 62401000, -6482000, -6483000),
    # CLF FY2024, 0000764065-25-000058 R7 (millions): (137) before FX (1); cash 198 to 60
    ([(_EXCL_R, -137000000), (_FX_R, -1000000)], 198000000, 60000000, -137000000, -138000000),
    # the generic element equal to its sections is that same line
    ([(CHG, -137000000), (_FX_R, -1000000), (TOT['cfo'], 105000000), (TOT['cash_flow_investing'], -1000000000),
      (TOT['cash_flow_financing'], 758000000)], 198000000, 60000000, -137000000, -138000000),
    # KD FY2020 type: the including-FX line (13) stands one unit from the roll (12) with FX 1
    ([(_INCL_R, -13000000), (_FX_R, 1000000)], 50000000, 38000000, -14000000, -13000000),
    # POST type: the excluding-named line already includes FX (no sum with FX ties)
    ([(_EXCL_R, 378100000), (_FX_R, 33300000)], 1000000000, 1378100000, 344800000, 378100000),
])
def test_a_line_before_fx_is_never_served_alone_beside_an_fx_figure(lines, begin, end_cash, summed, want):
    assert _gate(lines, begin, end_cash, summed) == (D(want), None)


def test_an_excluding_element_that_is_the_sections_plus_fx_includes_fx():
    """RMR FY2017, 0001644378-19-000036 R6 (thousands): sections 42,808, FX (1), the excluding-named line 42,807,
    cash 65,833 to 108,640."""
    lines = [(_EXCL_R, 42807000), (_FX_R, -1000), (TOT['cfo'], 125936000), (TOT['cash_flow_investing'], -12829000),
             (TOT['cash_flow_financing'], -70299000)]
    assert _gate(lines, 65833000, 108640000, 42808000) == (D(42807000), None)


@pytest.mark.parametrize('below,want', [
    # APOG FY2020, 0000006845-22-000010 R6 (thousands): the including-tagged (14,290) is the sections and stands above
    # the FX line 1; cash 29,241 to 14,952
    (True, -14289000),
    # KD / SERV layout: the FX line stands above the net change, which includes it; the printed figure is served
    (False, -14290000),
])
def test_an_including_element_printed_above_the_fx_line_is_before_fx(below, want):
    y, end, o = date(2019, 3, 3), date(2020, 2, 29), date(2019, 3, 2)
    row = lambda t, s, e, v: (t, s, e, D(v), 2, True, True, True, 2)
    facts = derived_vintage.CashFacts([row(_INCL_R, y, end, -14290000), row(_FX_R, y, end, 1000), row(_BAL, o, o, 29241000),
                                       row(_BAL, end, end, 14952000), row(TOT['cfo'], y, end, 107262000),
                                       row(TOT['cash_flow_investing'], y, end, -47038000),
                                       row(TOT['cash_flow_financing'], y, end, -74514000)])
    facts.fx_below = frozenset({(2, _INCL_R)} if below else ())
    assert derived_vintage.net_change(end, y, D(-14290000), derived_vintage.Source(), facts, 'FY') == (D(want), None)


def test_sections_plus_fx_does_not_move_the_fx_into_a_line_that_does_not_tie_the_roll():
    """A before-FX line (99) that is the sections (100) plus FX (1) by rounding only: the roll is (98), line plus FX."""
    lines = [(_EXCL_R, 99000000), (_FX_R, -1000000), (TOT['cfo'], 100000000), (TOT['cash_flow_investing'], 0),
             (TOT['cash_flow_financing'], 0)]
    assert _gate(lines, 100000000, 198000000, 100000000) == (D(98000000), None)


@pytest.mark.parametrize('end_cash', [59000000, 61000000])
def test_line_plus_fx_one_unit_from_the_roll_is_held_not_rounded_onto_it(end_cash):
    """Line plus FX is (138), the roll (139) or (137): a sum we add up ties exactly or not at all, and the line before FX
    never stands alone beside it (DBMM's shape)."""
    assert _gate([(_EXCL_R, -137000000), (_FX_R, -1000000)], 198000000, end_cash, -137000000) == _MISS


def test_oss_an_earlier_filing_that_ties_exactly_serves_when_the_latest_sum_misses_by_one():
    """OSS FY2023: 0000950170-25-041974 R7 prints 909,776 before FX 26,977 (936,753); cash 3,112,196 to 4,048,948 is
    936,752, which the original 10-K 0000950170-24-034668 R7 (FX 26,976) ties exactly."""
    y, end, o = date(2023, 1, 1), date(2023, 12, 31), date(2022, 12, 31)
    column = lambda f, fx: [_row(_EXCL_R, y, end, 909776, f), _row(_FX_R, y, end, fx, f), _row(_AC, o, o, 3112196, f),
                            _row(_AC, end, end, 4048948, f)]
    none = derived_vintage.Source()
    ask = lambda facts: derived_vintage.net_change(end, y, D(909776), none, facts, 'FY')
    assert ask(column(1, 26976) + column(2, 26977)) == (D(936752), derived_vintage.EARLIER_BADGE)
    assert ask(column(2, 26977)) == _MISS   # no earlier print: held, never ending less beginning cash
    # an earlier total that only rounds to the roll is not an exact print
    near = [_row(_INCL_R, y, end, 936753, 1), _row(_AC, o, o, 3112196, 1), _row(_AC, end, end, 4048948, 1)]
    assert ask(near + column(2, 26977)) == _MISS
    # and it does not stand in the way of an exact print further back
    exact = column(0, 26976)
    assert ask(exact + near + column(2, 26977)) == (D(936752), derived_vintage.EARLIER_BADGE)


@pytest.mark.parametrize('end_cash,want', [(4518, _MISS), (4519, (D(4519 - 27831), None))])
def test_dbmm_the_same_rule_holds_a_misadded_statement(end_cash, want):
    """DBMM FY2016 0001127475-18-000007 R6 (dollars): line (2,546), FX (20,766), cash 27,831 to 4,518 = (23,313)."""
    y, end, o = date(2015, 9, 1), date(2016, 8, 31), date(2015, 8, 31)
    facts = [_row(_EXCL_R, y, end, -2546), _row(_FX_R, y, end, -20766), _row(_AC, o, o, 27831), _row(_AC, end, end, end_cash)]
    assert derived_vintage.net_change(end, y, D(-2546), derived_vintage.Source(), facts, 'FY') == want


def test_qsr_the_printed_change_under_the_continuing_element_serves_on_an_exact_tie():
    """QSR/QSP FY2025 0001618756-26-000017 R10: (105) with held-for-sale cash, less (66), is the printed (171);
    cash 1,334 to 1,163."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(_INCL_R, y, end, -105000000), _row(_FX_R, y, end, 16000000),
             _row(derived_vintage.CONTINUING_CHANGE_TAGS[0], y, end, -171000000),
             _row(derived_vintage.DISCONTINUED_CHANGE_TAGS[0], y, end, 66000000),
             _row(_AC, o, o, 1334000000), _row(_AC, end, end, 1163000000)]
    ask = lambda rows: derived_vintage.net_change(end, y, D(-40000000), derived_vintage.Source(), rows, 'FY')
    assert ask(facts) == (D(-171000000), None)
    # without the line that makes the column's total from it, a continuing-operations figure is no net change
    assert ask([r for r in facts if r[0] != derived_vintage.DISCONTINUED_CHANGE_TAGS[0]])[0] is None
    wrong = [r if r[0] != derived_vintage.DISCONTINUED_CHANGE_TAGS[0] else (*r[:3], D(50000000), *r[4:]) for r in facts]
    assert ask(wrong)[0] is None
    # one unit off the roll: held
    assert ask([r if r[3] != D(1163000000) else (*r[:3], D(1162000000), *r[4:]) for r in facts])[0] is None


def test_rei_a_stray_balance_superseded_by_a_later_annual_filing_does_not_block_the_original():
    """REI FY2018: a 2021 10-Q states 10,004,622 for 2018-12-31; the 10-K filed after it states 3,363,726 again."""
    y, end, o = date(2018, 1, 1), date(2018, 12, 31), date(2017, 12, 31)
    line = -11642855
    facts = [_row(_EXCL_R, y, end, line, 1), _row(_AC, o, o, 15006581, 1), _row(_AC, end, end, 3363726, 1),
             _row(_EXCL_R, y, end, line, 2), _row(_AC, o, o, 3363726, 2), _row(_AC, end, end, 3363726, 2)]
    stray = (_AC, end, end, D(10004622), 3, False, True, False, 3)
    ask = lambda rows: derived_vintage.net_change(end, y, D(line), derived_vintage.Source(), rows, 'FY')
    assert ask(facts + [stray]) == _UNTIED   # nothing later says otherwise
    assert ask(facts + [stray, _row(_AC, end, end, 3363726, 4)]) == (D(line), derived_vintage.EARLIER_BADGE)


def test_a_line_before_fx_that_only_rounds_to_the_roll_does_not_stand_alone():
    """(137) before FX (5), roll (138): line plus FX is (142), and the line by itself only rounds to the roll."""
    assert _gate([(_EXCL_R, -137000000), (_FX_R, -5000000)], 198000000, 60000000, -137000000) == _UNTIED


_AMB = (None, 'ambiguous_element_values')


def _qsr(*older):
    """The same element holds (171), 66 and (105) in the latest column; older: extra rows."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    row = lambda t, s, e, v, f: (t, s, e, D(v), f, True, True, True, f)
    facts = [row(_INCL_R, y, end, v, 2) for v in (-171000000, 66000000, -105000000)]
    facts += [row(_BAL, o, o, 1334000000, 2), row(_BAL, end, end, 1163000000, 2)]
    return y, end, facts + [row(_INCL_R, y, end, v, f) for f, v in older]


def _all_orders(facts, run):
    """run() on several orders of the same facts: one and the same answer."""
    shuffled = [list(facts), list(reversed(facts))]
    for seed in range(40):
        rows = list(facts)
        random.Random(seed).shuffle(rows)
        shuffled.append(rows)
    answers = {run(rows) for rows in shuffled}
    assert len(answers) == 1, answers
    return answers.pop()


def test_several_figures_under_one_element_are_chosen_by_the_cited_line_then_the_latest_print_else_held():
    none = derived_vintage.Source()
    y, end, facts = _qsr()
    ask = lambda source: lambda rows: derived_vintage.net_change(end, y, D(-40000000), source, rows, 'FY')
    assert _all_orders(facts, ask(none)) == _AMB
    cited = derived_vintage.Source(printed={end: (D(-171000000), D(-40000000), 'R10.htm:30@a')})
    assert _all_orders(facts, ask(cited)) == (D(-171000000), derived_vintage.CITED_BADGE + 'R10.htm:30@a')
    # an older column that holds several takes the figure the latest filing states
    later = [(_INCL_R, y, end, D(-171000000), 3, True, True, True, 3), (_BAL, date(2024, 12, 31), date(2024, 12, 31), D(1334000000), 3, True, True, True, 3),
             (_BAL, end, end, D(1163000000), 3, True, True, True, 3)]
    assert _all_orders(facts + later, ask(none)) == (D(-171000000), None)
    # and its authoritative copy of that figure backs the latest print
    unbacked = [(*r[:5], False, *r[6:]) if r[0] == _INCL_R else r for r in later]
    assert _all_orders(facts + unbacked, ask(none)) == (D(-171000000), None)


def test_two_figures_of_an_fx_or_balance_element_never_depend_on_the_order():
    y, end, o = date(2016, 1, 1), date(2016, 12, 31), date(2015, 12, 31)
    none = derived_vintage.Source()
    row = lambda t, s, e, v: (t, s, e, D(v), 1, True, True, True, 1)
    ask = lambda rows: derived_vintage.net_change(end, y, D(50000000), none, rows, 'FY')
    balances = [row(_BAL, o, o, 100000000), row(_BAL, end, end, 143000000)]
    two_fx = [row(_FX_R, y, end, -7000000), row(_FX_R, y, end, -2000000)]
    # a printed figure that ties needs no FX figure; a built-up one would: held
    assert _all_orders([row(CHG, y, end, 43000000), *two_fx, *balances], ask) == (D(43000000), None)
    assert _all_orders([row(CHG, y, end, 50000000), *two_fx, *balances], ask) == _AMB
    two_ends = [row(CHG, y, end, 43000000), *balances, row(_BAL, end, end, 90000000)]
    assert _all_orders(two_ends, ask) == _AMB


def test_one_unit_of_rounding_serves_and_records_its_margin():
    y, end, o = date(2016, 1, 1), date(2016, 12, 31), date(2015, 12, 31)
    facts = [(CHG, y, end, D(43000000), 1, True, True, True, 1), (_BAL, o, o, D(100000000), 1, True, True, True, 1),
             (_BAL, end, end, D(144000000), 1, True, True, True, 1)]
    margins = []
    got = derived_vintage.net_change(end, y, D(43000000), derived_vintage.Source(), facts, 'FY', margins)
    assert got == (D(43000000), None) and margins == [D(1000000)]


def test_one_and_a_half_units_is_not_a_tie():
    assert _gate([(CHG, 4000000)], 100000000, 105500000, 4000000) == _UNTIED   # 1.5 units of the coarser figure
    assert _gate([(CHG, 43000000)], 100000000, 145000000, 43000000) == _UNTIED   # two units
    assert not cell_rules.ties(D(4000000), D(5500000), D(1000000))   # 1.5 units of the printed precision
    assert not cell_rules.ties(D(4000000), D(5500000))
    assert cell_rules.ties(D(4000000), D(5000000))


def test_without_a_line_the_sum_of_the_sections_ties_exactly_or_not_at_all():
    y, end, o = date(2016, 1, 1), date(2016, 12, 31), date(2015, 12, 31)
    facts = [(TOT['cfo'], y, end, D(1), 1, True, True, True, 1), (_BAL, o, o, D(100000000), 1, True, True, True, 1),
             (_BAL, end, end, D(144000000), 1, True, True, True, 1)]
    none = derived_vintage.Source()
    assert derived_vintage.net_change(end, y, D(44000000), none, facts, 'FY') == (D(44000000), None)
    assert derived_vintage.net_change(end, y, D(43000000), none, facts, 'FY') == _MISS


def test_the_balances_set_the_printed_precision():
    """A line and a roll in whole millions beside balances in tenths: one million apart is ten units, not a tie."""
    assert _gate([(CHG, 4000000)], 100100000, 105100000, 4000000) == _UNTIED


# ---- readings tried when nothing plainer ties (verify-4) ----
_AC = 'CashAndCashEquivalentsAtCarryingValue'
_TOTAL_CASH = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents'
_DISC = 'NetCashProvidedByUsedInDiscontinuedOperations'
_VIVK_END = _TOTAL_CASH + 'DisposalGroupIncludingDiscontinuedOperations'


def _row(tag, start, end, value, filing=1, ok=True, face=True):
    return (tag, start, end, D(value), filing, ok, face, True, filing)


def test_djco_a_beginning_balance_printed_in_parts_ties():
    """DJCO FY2025, 0001437749-26-040689 R6: cash 12,986 plus restricted 2,191; ending total 22,838; change 7,661."""
    y, end, o = date(2024, 10, 1), date(2025, 9, 30), date(2024, 9, 30)
    facts = [_row(_INCL_R, y, end, 7661000), _row(_AC, o, o, 12986000), _row('RestrictedCashAndCashEquivalents', o, o, 2191000),
             _row(_TOTAL_CASH, end, end, 22838000)]
    assert derived_vintage.net_change(end, y, D(7661000), derived_vintage.Source(), facts, 'FY') == (D(7661000), None)


@pytest.mark.parametrize('line_tag', [_INCL_R, None], ids=['RENX', 'CCI'])
def test_discontinued_operations_beside_a_continuing_figure_complete_the_net_change(line_tag):
    """RENX FY2025 0001213900-26-037999 R7: (581,841) continuing, 408,141 discontinued, cash 227,766 to 54,066.
    CCI FY2015 0001051470-18-000082 R5: the same with no net-change element, the sections being continuing only."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(_DISC, y, end, 408141), _row(_TOTAL_CASH, o, o, 227766), _row(_TOTAL_CASH, end, end, 54066)]
    facts += [_row(line_tag, y, end, -581841)] if line_tag else []
    # the three sections are continuing only: they add to the line, so the discontinued figure is not inside it
    facts += [_row(TOT['cfo'], y, end, -581841), _row(TOT['cash_flow_investing'], y, end, 0), _row(TOT['cash_flow_financing'], y, end, 0)]
    got = derived_vintage.net_change(end, y, D(-581841), derived_vintage.Source(), facts, 'FY')
    assert got == (D(-173700), None)
    no_copy = [(*r[:5], False, *r[6:]) if r[0] == _DISC else r for r in facts]   # no authoritative copy: not served
    assert derived_vintage.net_change(end, y, D(-581841), derived_vintage.Source(), no_copy, 'FY')[0] is None


def test_rei_an_earlier_filing_that_ties_serves_when_the_latest_balances_are_wrong():
    """REI FY2018: the latest comparative 0001104659-21-037791 R6 repeats the ending cash as the beginning; the original
    10-K 0001144204-19-011298 prints 15,006,581 to 3,363,726 and the same (11,642,855)."""
    y, end, o = date(2018, 1, 1), date(2018, 12, 31), date(2017, 12, 31)
    line = -11642855
    facts = [_row(_EXCL_R, y, end, line, 1), _row(_AC, o, o, 15006581, 1), _row(_AC, end, end, 3363726, 1),
             _row(_EXCL_R, y, end, line, 2), _row(_AC, o, o, 3363726, 2), _row(_AC, end, end, 3363726, 2)]
    none = derived_vintage.Source()
    assert derived_vintage.net_change(end, y, D(line), none, facts, 'FY') == (D(line), derived_vintage.EARLIER_BADGE)
    # a latest column that states another figure is a restatement: held
    other = [r if not (r[0] == _EXCL_R and r[4] == 2) else (*r[:3], D(-9000000), *r[4:]) for r in facts]
    assert derived_vintage.net_change(end, y, D(line), none, other, 'FY') == _UNTIED


def test_vivk_the_ending_total_under_its_second_element_name_ties():
    """VIVK FY2025 0001829126-26-003530 R6: 3,676,992 to 2,095,896."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(_EXCL_R, y, end, -1581096), _row(_VIVK_END, o, o, 3676992), _row(_VIVK_END, end, end, 2095896),
             _row(_AC, o, o, 651022), _row(_AC, end, end, 265019)]
    assert derived_vintage.net_change(end, y, D(-1581096), derived_vintage.Source(), facts, 'FY') == (D(-1581096), None)


def test_cnc_a_held_for_sale_reclass_row_stays_undecided():
    """CNC FY2025 0001071739-26-000049 R9: 3,939 printed, a (138) reclass row, cash 14,156 to 17,957. Held: the
    held-for-sale cash is added to a beginning balance only, never to the ending one."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(_INCL_R, y, end, 3939), _row(_TOTAL_CASH, o, o, 14156), _row(_TOTAL_CASH, end, end, 17957),
             _row(_AC, o, o, 14063), _row('RestrictedCashAndCashEquivalents', o, o, 93),   # the parts of 14,156
             _row('CashAndCashEquivalentsAtCarryingValueHeldForSale', end, end, 138)]
    assert derived_vintage.net_change(end, y, D(3939), derived_vintage.Source(), facts, 'FY') == _UNTIED


# ---- verify-5: a built-up figure, an older filing that contradicts itself, a bridge line ----
_DISC_PARTS = [f'CashProvidedByUsedIn{k}ActivitiesDiscontinuedOperations' for k in ('Operating', 'Investing', 'Financing')]
_HFS = 'DisposalGroupIncludingDiscontinuedOperationCashAndCashEquivalents'


def _qsr_twin(sections, discontinued, line, fx, begin, end_cash):
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(TOT[d], y, end, v) for d, v in zip(SEC3, sections)]
    facts += [_row(t, y, end, v) for t, v in zip(_DISC_PARTS, discontinued)]
    facts += [_row(_INCL_R, y, end, line), _row(_FX_R, y, end, fx), _row(_AC, o, o, begin), _row(_AC, end, end, end_cash)]
    return derived_vintage.net_change(end, y, D(sum(sections)), derived_vintage.Source(), facts, 'FY')


@pytest.mark.parametrize('accession', ['0001618756-26-000017 (QSR)', '0001618755-26-000009 (QSP)'])
def test_qsr_qsp_a_line_that_already_holds_discontinued_and_fx_gets_neither_again(accession):
    """R10: (105) is the line, (171) the total printed below it, which core.fact does not hold; -105 + 16 - 81 = -170 is one
    unit from the roll and is no figure of the filing: held."""
    got = _qsr_twin((1714000000, -318000000, -1436000000), (0, -81000000, 0), -105000000, 16000000,
                    1334000000, 1163000000)
    assert got == _UNTIED


def test_a_discontinued_figure_is_added_exactly_or_not_at_all():
    """A continuing figure (its sections add to it) plus discontinued ties exactly, never within one unit."""
    assert _qsr_twin((-105000000, 0, 0), (0, -66000000, 0), -105000000, 0, 1334000000, 1163000000) == (D(-171000000), None)
    assert _qsr_twin((-105000000, 0, 0), (0, -65000000, 0), -105000000, 0, 1334000000, 1163000000) == _UNTIED
    # the same figure on a line the sections do not make: it may hold the discontinued already
    assert _qsr_twin((-100000000, 0, 0), (0, -66000000, 0), -105000000, 0, 1334000000, 1163000000) == _UNTIED


_KAYS_Y = date(2016, 1, 1), date(2016, 12, 31), date(2015, 12, 31)


def _kays(older_end, older_carrying, later_end, older_tag=_AC):
    y, end, o = _KAYS_Y
    line = -32466
    older_begin = older_end - line
    facts = [_row(CHG, y, end, line, 1), _row(older_tag, o, o, older_begin, 1), _row(older_tag, end, end, older_end, 1)]
    if older_carrying is not None and older_tag != _AC:
        facts.append(_row(_AC, end, end, older_carrying, 1))
    facts += [_row(CHG, y, end, line, 2), _row(_AC, o, o, later_end, 2), _row(_AC, end, end, later_end, 2)]
    return derived_vintage.net_change(end, y, D(line), derived_vintage.Source(), facts, 'FY')


def test_kays_an_older_filing_whose_cash_flow_contradicts_its_balance_sheet_is_no_fallback():
    """KAYS FY2016, 0000721748-17-000257: R6 ends at 91,441 (element Cash), R2 shows 306,884, as every later filing does."""
    assert _kays(91441, 306884, 306884, older_tag='Cash') == _UNTIED
    # its own balance sheet agrees but the later filings state another cash for the date
    assert _kays(91441, None, 306884) == _UNTIED
    # its cash flow disagrees with its own balance sheet alone
    assert _kays(91441, 306884, 91441, older_tag='Cash') == _UNTIED
    # both agree: the fallback stands
    assert _kays(91441, None, 91441) == (D(-32466), derived_vintage.EARLIER_BADGE)


@pytest.mark.parametrize('facts_of,want', [
    # CAG FY2015, 0001628280-17-007184 R8: held-for-sale cash added at the beginning, taken off at the end
    ('cag', 0),
    # MRK FY2020, 0001628280-23-005061 R9: (1,769), "Less: cash related to discontinued operations 12" at the end
    ('mrk', -1769000000),
    # DVA FY2015, 0000927066-18-000030 R6: 533,875, less discontinued 25,855
    ('dva', 533875000),
])
def test_a_figure_the_latest_column_ties_through_a_printed_line_is_badged_as_that(facts_of, want):
    y, end, o = date(2020, 1, 1), date(2020, 12, 31), date(2019, 12, 31)
    begin, close, extra, older_begin, older_end = {
        'cag': (92500000, 134100000, [(_HFS, o, 90600000), (_HFS, end, 49000000)], 183100000, 183100000),
        'mrk': (9934000000, 8153000000, [(_HFS, end, 12000000)], 9934000000, 8165000000),
        'dva': (736897000, 1244917000, [(_DISC, end, 25855000)], 965241000, 1499116000),
    }[facts_of]
    facts = [_row(CHG, y, end, want, 1), _row(_AC, o, o, older_begin, 1), _row(_AC, end, end, older_end, 1),
             _row(CHG, y, end, want, 2), _row(_AC, o, o, begin, 2), _row(_AC, end, end, close, 2)]
    facts += [_row(t, o if d == o else (y if t == _DISC else d), d, v, 2) for t, d, v in extra]
    facts = derived_vintage.CashFacts(facts)
    ask = lambda: derived_vintage.net_change(end, y, D(want), derived_vintage.Source(), facts, 'FY')
    facts.captions = {(2, extra[0][0]): [('Less: cash of discontinued operations', 'R9.htm:52@acc')]}
    assert ask() == (D(want), derived_vintage.BRIDGE_BADGE + ': "Less: cash of discontinued operations" R9.htm:52@acc')
    facts.captions = {}   # a line it cannot name: the earlier filing's rules decide
    assert ask()[1] != derived_vintage.BRIDGE_BADGE


def test_a_roll_added_up_from_parts_is_matched_exactly():
    """DJCO's shape with the restricted part one unit off: nothing rounds onto a beginning balance we add up."""
    y, end, o = date(2024, 10, 1), date(2025, 9, 30), date(2024, 9, 30)
    facts = [_row(_INCL_R, y, end, 7661000), _row(_AC, o, o, 12986000), _row('RestrictedCashAndCashEquivalents', o, o, 2192000),
             _row(_TOTAL_CASH, end, end, 22838000)]
    assert derived_vintage.net_change(end, y, D(7661000), derived_vintage.Source(), facts, 'FY')[0] is None


# ---- tie verify 2: three right values the gate did not reach ----
def test_thg_a_discontinued_change_line_completes_the_continuing_sections():
    """THG FY2025, 0001193125-26-060983 R7 (millions): 687.1 continuing, 0.1 discontinued, cash 435.5 to 1,122.7."""
    y, end, o = date(2025, 1, 1), date(2025, 12, 31), date(2024, 12, 31)
    facts = [_row(TOT['cfo'], y, end, 687100000), _row(TOT['cash_flow_investing'], y, end, 0), _row(TOT['cash_flow_financing'], y, end, 0),
             _row(derived_vintage.DISCONTINUED_CHANGE_TAGS[0], y, end, 100000), _row(_TOTAL_CASH, o, o, 435500000),
             _row(_TOTAL_CASH, end, end, 1122700000)]
    assert derived_vintage.net_change(end, y, D(687100000), derived_vintage.Source(), facts, 'FY') == (D(687200000), None)


def test_cci_an_fx_line_without_an_authoritative_copy_is_read_from_the_statement():
    """CCI FY2017, 0001051470-20-000077 R5 (millions): sections (258), FX 1, cash 697 to 440."""
    y, end, o = date(2017, 1, 1), date(2017, 12, 31), date(2016, 12, 31)
    rows = [_row(TOT['cfo'], y, end, -258000000), _row(TOT['cash_flow_investing'], y, end, 0),
            _row(TOT['cash_flow_financing'], y, end, 0), _row(_FX_R, y, end, 1000000, ok=False),
            _row(_AC, o, o, 697000000), _row(_AC, end, end, 440000000)]
    facts = derived_vintage.CashFacts(rows)
    ask = lambda: derived_vintage.net_change(end, y, D(-258000000), derived_vintage.Source(), facts, 'FY')
    assert ask() == _MISS   # the non-authoritative core.fact copy is never the value
    facts.face_fx = {(1, end): {D(1000000): 'R5.htm:40@acc'}}
    assert ask() == (D(-257000000), derived_vintage.FSN_FX_BADGE + 'R5.htm:40@acc')
    facts.face_fx = {(1, end): {D(2000000): 'R5.htm:40@acc'}}   # does not tie exactly
    assert ask() == _MISS


@pytest.mark.parametrize('misprint_column_adds_up,want', [(False, (D(0), 'earlier')), (True, _UNTIED)])
def test_jfil_a_later_balance_that_breaks_its_own_column_does_not_block_the_original(misprint_column_adds_up, want):
    """JFIL FY2016: original 10-K 0001477932-16-011114 R6 prints 4,998 to 4,998; 0001477932-17-002170 R6 misprints the
    opening 4,988; 0001477932-18-002584 states 4,988 for 2016-02-29, and its own next column (-1,345 to 3,653) then
    does not add."""
    o0, y, end, y2, end2 = date(2015, 2, 28), date(2015, 3, 1), date(2016, 2, 29), date(2016, 3, 1), date(2017, 2, 28)
    sections = lambda f: [_row(TOT['cfo'], y, end, -98445, f), _row(TOT['cash_flow_investing'], y, end, -25000, f),
                          _row(TOT['cash_flow_financing'], y, end, 123445, f)]
    facts = sections(1) + [_row(_AC, o0, o0, 4998, 1), _row(_AC, end, end, 4998, 1)]
    facts += sections(2) + [_row(_AC, o0, o0, 4988, 2), _row(_AC, end, end, 4998, 2)]
    change = -1335 if misprint_column_adds_up else -1345
    facts += [_row(CHG, y2, end2, change, 3), _row(_AC, end, end, 4988, 3), _row(_AC, end2, end2, 3653, 3)]
    got = derived_vintage.net_change(end, y, D(0), derived_vintage.Source(), facts, 'FY')
    assert got == ((D(0), derived_vintage.EARLIER_BADGE) if want[1] == 'earlier' else want)


def test_a_printed_line_takes_its_fx_from_the_statement_when_no_copy_is_authoritative():
    """CCI's figures with a net-change line: (258) before FX, FX 1 read from R5 line 40, cash 697 to 440."""
    y, end, o = date(2017, 1, 1), date(2017, 12, 31), date(2016, 12, 31)
    facts = derived_vintage.CashFacts([_row(_EXCL_R, y, end, -258000000), _row(_FX_R, y, end, 1000000, ok=False),
                                       _row(_AC, o, o, 697000000), _row(_AC, end, end, 440000000)])
    ask = lambda: derived_vintage.net_change(end, y, D(-258000000), derived_vintage.Source(), facts, 'FY')
    assert ask() == (None, 'printed_fx_not_authoritative')
    facts.face_fx = {(1, end): {D(1000000): 'R5.htm:40@acc'}}
    assert ask() == (D(-257000000), derived_vintage.FSN_FX_BADGE + 'R5.htm:40@acc')


def test_a_finer_sum_of_an_earlier_filing_replaces_the_print_only_when_it_ties_its_own_column_exactly():
    """An earlier filing's line plus FX (17,032)K is finer than the latest (17.0)M and is its cash roll exactly."""
    older = [([(_EXCL_R, -17030000), (_FX_R, -2000)], 115917000, 98885000)]
    assert _gate([(_INCL_R, -17000000)], 115900000, 98900000, -17000000, older=older) == (D(-17032000), None)


@pytest.mark.parametrize('nine_months_end,want', [
    (130000000, (D(20000000), 'derived:fy-9m:original_basis (filing 2 less filing 1)')),   # 50 less 30 = 150 less 130
    (131000000, _MISS),                      # one unit off: a difference we take is never rounded onto the roll
    (125000000, _UNTIED),
])
def test_a_quarter_taken_as_a_difference_serves_only_on_an_exact_tie_with_its_own_balances(nine_months_end, want):
    o, y, nine, q, end = date(2015, 12, 31), date(2016, 1, 1), date(2016, 9, 30), date(2016, 10, 1), date(2016, 12, 31)
    facts = [_row(CHG, y, end, 50000000, 2), _row(_AC, o, o, 100000000, 2), _row(_AC, end, end, 150000000, 2),
             _row(CHG, y, nine, 30000000, 1), _row(_AC, o, o, 100000000, 1), _row(_AC, nine, nine, nine_months_end, 1)]
    assert derived_vintage.net_change(end, q, D(20000000), derived_vintage.Source(), facts, 'Q4') == want


def test_an_earlier_filing_is_no_fallback_when_the_latest_column_restated_its_sections():
    y, end, o = date(2016, 1, 1), date(2016, 3, 31), date(2015, 12, 31)
    facts = [_row(TOT['cfo'], y, end, -2831, 1), _row(TOT['cash_flow_investing'], y, end, 0, 1),
             _row(TOT['cash_flow_financing'], y, end, 0, 1), _row(_AC, o, o, 10000, 1), _row(_AC, end, end, 7169, 1),
             _row(TOT['cfo'], y, end, -755, 2), _row(TOT['cash_flow_investing'], y, end, 0, 2),
             _row(TOT['cash_flow_financing'], y, end, 0, 2), _row(_AC, o, o, 8000, 2), _row(_AC, end, end, 7169, 2)]
    assert derived_vintage.net_change(end, y, D(-2831), derived_vintage.Source(), facts, 'Q1')[0] is None


def test_oss_as_core_holds_it_no_authoritative_fx_copy_the_exact_earlier_statement_prints_the_fx():
    """Both OSS FX copies are non-authoritative in core.fact; 0000950170-24-034668 R7 prints 26,976."""
    y, end, o = date(2023, 1, 1), date(2023, 12, 31), date(2022, 12, 31)
    column = lambda f, fx: [_row(_EXCL_R, y, end, 909776, f), _row(_FX_R, y, end, fx, f, ok=False),
                            _row(_AC, o, o, 3112196, f), _row(_AC, end, end, 4048948, f)]
    facts = derived_vintage.CashFacts(column(1, 26976) + column(2, 26977))
    facts.face_fx = {(1, end): {D(26976): 'R7.htm:30@0000950170-24-034668'}}
    ask = lambda: derived_vintage.net_change(end, y, D(909776), derived_vintage.Source(), facts, 'FY')
    assert ask() == (D(936752), derived_vintage.EARLIER_BADGE)
    # without the statement's print of that FX figure it is not served
    facts.face_fx = {(2, end): {D(26977): 'R7.htm:30@0000950170-25-041974'}}
    assert ask()[0] is None


_NINE, _Q4 = date(2016, 9, 30), date(2016, 10, 1)
_BASIS = (None, derived_vintage.Q4_BASIS_CODE)


def _year_and_nine(year_line, nine_line):
    """A year and its nine months, each with sections of 50/30 and FX 5/3; only the lines differ (no balances). A line
    under the including-FX element that equals the sections is a before-FX figure taken as printed."""
    y, end = date(2016, 1, 1), date(2016, 12, 31)
    column = lambda e, f, line, total, fx: [
        _row(_INCL_R, y, e, line, f), _row(_FX_R, y, e, fx, f), _row(TOT['cfo'], y, e, total, f),
        _row(TOT['cash_flow_investing'], y, e, 0, f), _row(TOT['cash_flow_financing'], y, e, 0, f)]
    return column(end, 2, year_line, 50000000, 5000000) + column(_NINE, 1, nine_line, 30000000, 3000000)


@pytest.mark.parametrize('year_line,nine_line,want', [
    (55000000, 30000000, _BASIS),            # the year includes FX, the nine months do not
    (50000000, 33000000, _BASIS),            # the reverse
    (55000000, 33000000, (D(22000000), None)),
    (50000000, 30000000, (D(20000000), None)),
])
def test_a_q4_never_subtracts_across_fx_bases(year_line, nine_line, want):
    facts, end = _year_and_nine(year_line, nine_line), date(2016, 12, 31)
    got = derived_vintage._decided(end, _Q4, D(20000000), derived_vintage.Source(), facts, 'Q4')
    assert got[0] == want[0] and (want != _BASIS or got == _BASIS)


def test_the_q4_basis_reason_is_registered():
    from scrooner_pipeline.fsn_store import select
    assert select.REASONS[derived_vintage.Q4_BASIS_CODE] == ('period', 'period_engineer')
    assert select.REASON_TEXT[derived_vintage.Q4_BASIS_CODE]


# ---- X274: every served net_change_in_cash cell ties the cash it states ----
def _col(start, end, filing, flows, begin=None, ending=None, tag=_AC):
    """One filing's column: flows as (element, value); cash before the period and at its end."""
    rows = [_row(t, start, end, v, filing) for t, v in flows]
    before = start - timedelta(days=1)
    rows += [_row(tag, before, before, begin, filing)] if begin is not None else []
    return rows + ([_row(tag, end, end, ending, filing)] if ending is not None else [])


def _cite(kind='fy-9m', long=2, short=1, basis='original_basis'):
    return f'derived:{kind}:{basis} (filing {long} less filing {short})'


def _x274_of(facts, start, end, summed=0, label='FY'):
    return derived_vintage.net_change(end, start, D(summed), derived_vintage.Source(), facts, label)


@pytest.mark.parametrize('opening,q1_end,h1_end,q1,h1,q2', [
    (84034, 653, None, -83381, None, None),                      # TKLS Q1 FY2023
    (1799263, 208601, None, -1590662, None, None),               # ZIVO Q1 FY2023
    (21453, 1073, 584, -20380, -20869, -489),                    # TKLS 2024
    (274380, 138641, 2466, -135739, -271914, -136175),           # ZIVO 2024
])
def test_x274_tkls_zivo_an_fx_fact_that_is_a_cash_balance_is_no_fx(opening, q1_end, h1_end, q1, h1, q2):
    y, mar, apr, jun = date(2024, 1, 1), date(2024, 3, 31), date(2024, 4, 1), date(2024, 6, 30)
    facts = _col(y, mar, 1, [(_EXCL_R, q1), (_FX_R, q1_end)], opening, q1_end)
    assert _x274_of(facts, y, mar, q1, 'Q1') == (D(q1), None)    # no value doubled, no "excludes FX" badge
    if h1 is None:
        return
    facts += _col(y, jun, 2, [(_EXCL_R, h1), (_FX_R, h1_end)], opening, h1_end)
    facts += _col(apr, jun, 2, [(_EXCL_R, q2), (_FX_R, q2)], q1_end, h1_end)   # the quarter's own column
    assert _x274_of(facts, apr, jun, q2, 'Q2') == (D(q2), None)


@pytest.mark.parametrize('opening,short_end,full_end,short,full,quarter,full_tag', [
    (196512, 271484, 254442, 74972, 57930, -17042, _AC),                          # MYFW Q4 2023
    (849461, 1295385, 582753, 445924, -266708, -712632, _AC),                     # W Q4 2019
    (254530, 177043, 264093, -77487, 9563, 87050, _AC),                           # NBR Q4 2016
    (163439, 335253, 956486, 171814, 793047, 621233, _AC),                        # VIVC Q2 2023
    (71446, 54789, 51627, -16657, -19819, -3162, derived_vintage._TOTAL),         # VSAT Q2 FY2019
    (147832, 211649, 72410, 63817, -75422, -139239,
     derived_vintage._TOTAL + 'IncludingDisposalGroupAndDiscontinuedOperations'),  # AUBN Q3 2026
])
def test_x274_a_quarter_is_the_longer_less_the_shorter_column_of_one_basis(
        opening, short_end, full_end, short, full, quarter, full_tag):
    y, cut, start, end = date(2019, 1, 1), date(2019, 9, 30), date(2019, 10, 1), date(2019, 12, 31)
    short_tag = derived_vintage._TOTAL if full_tag.startswith(derived_vintage._TOTAL) and short_end != 54789 else _AC
    facts = _col(y, cut, 1, [(_INCL_R, short)], opening, short_end, short_tag)
    facts += _col(y, end, 2, [(_INCL_R, full)], opening, full_end, full_tag)
    assert _x274_of(facts, start, end, quarter + 7, 'Q4') == (D(quarter), _cite())
    # the longer column restated onto another opening (COIN Q4 2025): no one basis, held
    other = _col(y, cut, 1, [(_INCL_R, short)], opening, short_end, short_tag)
    other += _col(y, end, 2, [(_INCL_R, full)], opening + 1000, full_end + 1000, full_tag)
    assert _x274_of(other, start, end, quarter, 'Q4')[0] is None


def test_x274_nbr_the_pair_of_one_vintage_replaces_the_mixed_difference():
    """NBR Q4 2016: main served 86,986K (restated year less original nine months); the original pair gives 87,050K."""
    y, cut, start, end = date(2016, 1, 1), date(2016, 9, 30), date(2016, 10, 1), date(2016, 12, 31)
    facts = _col(y, cut, 1, [(_INCL_R, -77487)], 254530, 177043) + _col(y, end, 2, [(_INCL_R, 9563)], 254530, 264093)
    facts += _col(y, end, 3, [(_INCL_R, 9499)], 254530, 264029)
    assert _x274_of(facts, start, end, 86986, 'Q4') == (D(87050), _cite())


def test_x274_lkq_a_printed_total_that_opens_on_cash_with_the_discontinued_part():
    """LKQ Q1 2020: (196,794) = 338,063 less 534,857, the opening including 6,470 of discontinued cash."""
    y, end, o = date(2020, 1, 1), date(2020, 3, 31), date(2019, 12, 31)
    facts = [_row(_INCL_R, y, end, -196794), _row(_FX_R, y, end, -11746),
             _row(_AC + 'IncludingDiscontinuedOperations', o, o, 534857), _row('RestrictedCash', end, end, 5279),
             _row(derived_vintage._TOTAL, end, end, 338063),
             _row('DisposalGroupIncludingDiscontinuedOperationCashAndCashEquivalents', o, o, 6470)]
    assert _x274_of(facts, y, end, -185048, 'Q1') == (D(-196794), None)
    facts = facts[:-1] + [_row('RestrictedCash', o, o, 1000)]   # served by the reading stage, tied by its own balances
    assert _x274_of(facts, y, end, -185048, 'Q1') == (D(-196794), None)


def test_x274_crcw_the_original_print_ties_where_the_latest_balances_dropped_the_part_held_for_sale():
    y, end, o = date(2018, 1, 1), date(2018, 12, 31), date(2017, 12, 31)
    total = derived_vintage._TOTAL
    column = lambda f, ending: _col(y, end, f, [(_INCL_R, -7843594)], 8950244, ending, total)
    facts = column(1, 1106650) + [_row(_AC, end, end, 2448, 1)] + column(2, 2448)
    assert _x274_of(facts, y, end, -7843594) == (D(-7843594), derived_vintage.EARLIER_BADGE)
    # KAYS: a later filing stating MORE cash contradicts the older column: held
    facts = column(1, 1106650) + column(2, 2000000)
    assert _x274_of(facts, y, end, -7843594)[0] is None


@pytest.mark.parametrize('printed,fx,ending,want', [
    (-101, None, 900, (D(-101), None)),             # a total the filer printed, within one unit of its balances
    (-99, -2, 900, (None, 'cash_roll_tie_miss')),   # line plus FX is ours: exact or held
    (-95, -5, 899, (None, 'cash_roll_tie_miss')),
    (-95, -5, 900, (D(-100), None)),
])
def test_x274_only_a_printed_total_may_miss_by_one_unit(printed, fx, ending, want):
    y, end = date(2018, 1, 1), date(2018, 12, 31)
    flows = [(_INCL_R, printed)] if fx is None else [(_EXCL_R, printed), (_FX_R, fx)]
    facts = _col(y, end, 1, flows, 1000, ending)
    assert _x274_of(facts, y, end, printed) == want


def test_x274_a_figure_with_no_cash_to_tie_it_is_held():
    y, end = date(2018, 1, 1), date(2018, 12, 31)
    assert _x274_of([_row(_INCL_R, y, end, -100)], y, end, -100) == (None, 'cash_roll_tie_miss')


def test_x274_the_reason_is_registered():
    from scrooner_pipeline.fsn_store import select
    assert select.REASONS[derived_vintage.TIE_MISS_CODE] == ('period', 'period_engineer')
    assert 'X274' in select.REASON_TEXT[derived_vintage.TIE_MISS_CODE]


def test_x274_tkls_sections_only_column_gets_no_excludes_fx_badge_from_a_mis_tagged_balance():
    """TKLS Q1 FY2023: the 2024 10-Q tags the quarter-end cash 653 as the FX effect of the comparative."""
    y, mar = date(2023, 1, 1), date(2023, 3, 31)
    flows = [(TOT['cfo'], -83381), (TOT['cash_flow_investing'], 0), (TOT['cash_flow_financing'], 0)]
    facts = _col(y, mar, 1, flows, 84034, 653) + _col(y, mar, 2, flows + [(_FX_R, 653)])
    assert _x274_of(facts, y, mar, -83381, 'Q1') == (D(-83381), None)


@pytest.mark.parametrize('full_tag', [derived_vintage._TOTAL,
                                      derived_vintage._TOTAL + 'IncludingDisposalGroupAndDiscontinuedOperations'])
def test_x274_one_vintage_reads_a_second_name_of_the_total_and_plain_cash_with_no_restricted_cash(full_tag):
    y, cut, start, end = date(2019, 1, 1), date(2019, 9, 30), date(2019, 10, 1), date(2019, 12, 31)
    short_tag = _AC if full_tag == derived_vintage._TOTAL else derived_vintage._TOTAL
    short = _col(y, cut, 1, [(_INCL_R, -16657)], 71446, 54789, short_tag)
    facts = short + _col(y, end, 2, [(_INCL_R, -19819)], 71446, 51627, full_tag)
    facts += _col(y, end, 3, [(_INCL_R, -19000)], 71446, 52446, full_tag)     # restated later
    assert _x274_of(facts, start, end, -2343, 'Q4') == (D(-3162), _cite())
    if short_tag == _AC:      # the plain-cash column states restricted cash: another total, held or the later pair
        restricted = facts + [_row('RestrictedCash', cut, cut, 7169, 1)]
        assert _x274_of(restricted, start, end, -2343, 'Q4')[0] is None


@pytest.mark.parametrize('own,want', [
    (-139239, D(-139239)),   # the quarter's own printed line is the one-filing difference
    (4794, None),            # 1187 Q3 2025: the filer's own 3-month line says otherwise and does not tie: hold
])
def test_x274_a_stated_period_takes_the_difference_only_where_its_own_column_allows_it(own, want):
    y, cut, start, end = date(2019, 1, 1), date(2019, 6, 30), date(2019, 7, 1), date(2019, 9, 30)
    facts = _col(y, cut, 1, [(_INCL_R, 63817)], 147832, 211649) + _col(y, end, 2, [(_INCL_R, -75422)], 147832, 72410)
    facts += _col(start, end, 2, [(_INCL_R, own)])
    got = derived_vintage._x274(facts, start, end, D(own), None)
    assert got[0] == want
    assert want is not None or got[1] == 'cash_roll_tie_miss'


def test_x274_balances_stated_off_the_cash_flow_statement_tie_a_figure():
    y, end, o = date(2018, 1, 1), date(2018, 12, 31), date(2017, 12, 31)
    def balance(day, value, filing):
        return (_AC, day, day, D(value), filing, True, False, True, filing)
    facts = [_row(_INCL_R, y, end, 2329), balance(o, 11707, 2), balance(end, 14036, 3)]
    assert _x274_of(facts, y, end, 2329) == (D(2329), None)


def test_x274_a_stray_figure_in_the_quarter_column_does_not_block_the_difference():
    """W Q4 2019: the quarter column prints no total; its sections carry no FX, so they alone must not block the difference."""
    y, cut, start, end = date(2019, 1, 1), date(2019, 9, 30), date(2019, 10, 1), date(2019, 12, 31)
    facts = _col(y, cut, 1, [(_INCL_R, 445924)], 849461, 1295385) + _col(y, end, 2, [(_INCL_R, -266708)], 849461, 582753)
    facts += _col(start, end, 2, [(TOT['cfo'], -36477), (TOT['cash_flow_investing'], -675826), (TOT['cash_flow_financing'], -207)])
    got = derived_vintage._x274(facts, start, end, None, 'net_change_does_not_tie_cash_roll')
    assert got[0] == D(-712632)


# ---- verify 6: the statement's own cash lines, and Dhairya's ruling on derived quarters ----
def _months(rows):
    return {tag: {derived_vintage._month_end(day): {D(v)} for day, v in by_day} for tag, by_day in rows.items()}


@pytest.mark.parametrize('tag,opening,closing,change', [
    ('CashCashEquivalentsAndFederalFundsSold', 70760, 83107, 12347),   # FMNB Q1 2020: a bank's cash line
    ('gpmt_CashForTheStatement', 0, 56338, 56338),                      # GPMT FY2015: a company element
    ('CashEquivalentsAtCarryingValue', 2407, 151088, 148681),           # ATLX FY2019
])
def test_x274_the_statements_own_cash_lines_tie_whatever_element_they_carry(tag, opening, closing, change):
    y, end, o = date(2019, 1, 1), date(2019, 12, 31), date(2018, 12, 31)
    facts = [_row(_INCL_R, y, end, change)]
    lines = {1: _months({tag: [(o, opening), (end, closing)]})}
    rows = derived_vintage.statement_cash(facts, lines)
    assert {(r[2], r[3]) for r in rows} == {(end, D(closing)), (o, D(opening))}
    assert _x274_of(facts + rows, y, end, change) == (D(change), None)


@pytest.mark.parametrize('lines,change', [
    ([(date(2015, 3, 31), 100)], 100),     # DUKR Q1 2015: the opening is printed blank
    ([(date(2014, 12, 31), 592)], -592),   # WHEN Q4 2016 shape: the closing is printed as a dash
])
def test_x274_a_cash_balance_printed_blank_is_zero(lines, change):
    y, end = date(2015, 1, 1), date(2015, 3, 31)
    facts = [_row(_INCL_R, y, end, change)]
    rows = derived_vintage.statement_cash(facts, {1: _months({_AC: lines})})
    assert _x274_of(facts + rows, y, end, change, 'Q1') == (D(change), None)
    # a filing that states cash for that date leaves nothing to assume
    missing = end if change < 0 else date(2014, 12, 31)
    assert derived_vintage.statement_cash(facts + [_row(_AC, missing, missing, 7, 9)], {1: _months({_AC: lines})}) == []


def test_x274_statement_lines_add_nothing_where_the_known_elements_already_tie_or_nothing_ties():
    y, end, o = date(2019, 1, 1), date(2019, 12, 31), date(2018, 12, 31)
    facts = [_row(_INCL_R, y, end, 10), _row(_AC, o, o, 5), _row(_AC, end, end, 15)]
    assert derived_vintage.statement_cash(facts, {1: _months({_AC: [(o, 5), (end, 15)]})}) == []
    other = _months({'DeclaredDividendsPayable': [(o, 1), (end, 3)]})
    assert derived_vintage.statement_cash([_row(_INCL_R, y, end, 10)], {1: other}) == []


def test_x274_an_fx_figure_with_cents_beside_a_whole_unit_balance_is_that_balance():
    """NIHK FY2019: "Net Change in Cash 849.97" under the FX element, cash 850."""
    y, end = date(2019, 1, 1), date(2019, 12, 31)
    facts = [_row(_FX_R, y, end, '849.97'), _row(_AC, end, end, 850)]
    assert derived_vintage._without_cash_tagged_as_fx(facts) == [facts[1]]
    real = [_row(_FX_R, y, end, 849), _row(_AC, end, end, 850)]
    assert derived_vintage._without_cash_tagged_as_fx(real) == real


def test_x274_a_printed_quarter_total_mixed_from_two_vintages_does_not_block_the_one_vintage_quarter():
    """TKLS Q4 2023: the 10-K/A prints -59,513, its restated year less the original nine months."""
    y, cut, start, end = date(2023, 1, 1), date(2023, 9, 30), date(2023, 10, 1), date(2023, 12, 31)
    facts = _col(y, cut, 1, [(_INCL_R, -4839)], 84034, 79195) + _col(y, end, 2, [(_INCL_R, -62581)], 84034, 21453)
    facts += _col(y, end, 3, [(_INCL_R, -64352)], 85804, 21452) + _col(start, end, 3, [(_INCL_R, -59513)])
    got = derived_vintage._x274(facts, start, end, D(-59513), None)
    assert got[0] == D(-57742)


def test_x274_a_difference_from_a_superseded_fiscal_year_is_held():
    """ELOX Q2 2017: -208,752 is the predecessor's June year less nine months; a later filing states the calendar year."""
    start, end = date(2017, 4, 1), date(2017, 6, 30)
    old_year, new_year = date(2016, 7, 1), date(2017, 1, 1)
    facts = _col(old_year, date(2017, 3, 31), 1, [(_INCL_R, -568858)], 810808, 241950)
    facts += _col(old_year, end, 2, [(_INCL_R, -777610)], 810808, 33198)
    assert derived_vintage._x274(facts, start, end, D(-208752), None) == (D(-208752), None)   # SMTI shape: one year
    weeks = facts + _col(date(2016, 7, 3), end, 5, [(_INCL_R, -1)], 5, 4)   # a 52/53-week first day is no new calendar
    assert derived_vintage._x274(weeks, start, end, D(-208752), None) == (D(-208752), None)
    facts += _col(new_year, end, 5, [(_INCL_R, 11171000)], 2250000, 13421000)
    own = facts + _col(start, end, 5, [(_INCL_R, -208752)])   # the latest filing's own quarter column gives it
    assert derived_vintage._x274(own, start, end, D(-208752), None) == (D(-208752), None)
    assert derived_vintage._x274(facts, start, end, D(-208752), None) == (None, 'cash_roll_tie_miss')

    # VIVC: a change of fiscal year by the same company states the same cash at the period's end; nothing is held
    same_cash = facts[:-3] + _col(new_year, end, 5, [(_INCL_R, 1)], 33197, 33198)
    assert derived_vintage._x274(same_cash, start, end, D(-208752), None) == (D(-208752), None)


def test_x274_the_latest_columns_own_sections_serve_where_its_printed_line_is_not_the_change():
    """GLTK Q1 2022: the line is the change before FX; sections plus FX are exactly the change in cash."""
    y, end, o = date(2022, 1, 1), date(2022, 3, 31), date(2021, 12, 31)
    facts = [_row(_INCL_R, y, end, -5954964), _row(TOT['cfo'], y, end, -5482318), _row(TOT['cash_flow_investing'], y, end, -83459),
             _row(TOT['cash_flow_financing'], y, end, -389187), _row(_FX_R, y, end, 5991123),
             _row(_TOTAL_CASH, o, o, 3670590), _row(_TOTAL_CASH, end, end, 3706749)]
    assert derived_vintage._x274(facts, y, end, None, 'cash_roll_tie_miss') == (D(36159), None)


def _omqs():
    """OMQS 2025 in thousands: the year prints 2,720 before FX and FX (4,391); sections tie (1,670) exactly."""
    y, cut, end, o = date(2025, 1, 1), date(2025, 9, 30), date(2025, 12, 31), date(2024, 12, 31)
    sections = lambda s, e, f, cfo, cfi, cff, fx: [_row(t, s, e, v * 1000, f) for t, v in (
        (TOT['cfo'], cfo), (TOT['cash_flow_investing'], cfi), (TOT['cash_flow_financing'], cff), (_FX_R, fx))]
    facts = sections(y, end, 2, 7500, -3052, -1727, -4391) + [_row(_EXCL_R, y, end, 2720000, 2)]
    facts += [_row(_AC, o, o, 2349000, 2), _row(_AC, end, end, 679000, 2)]
    facts += sections(y, cut, 1, 5432, -2467, -2013, -2622) + [_row(_EXCL_R, y, cut, 952000, 1)]
    return facts + [_row(_AC, o, o, 2349000, 1), _row(_AC, cut, cut, 679000, 1)]


def test_x274_omqs_a_line_plus_fx_is_a_built_sum_so_the_year_takes_the_exact_section_build():
    y, start, end = date(2025, 1, 1), date(2025, 10, 1), date(2025, 12, 31)
    # 2,720 before FX less 4,391 is -1,671, one unit off 2,349 -> 679; the sections plus FX are -1,670 exactly
    assert derived_vintage._x274(_omqs(), y, end, D(-1671000), None) == (D(-1670000), None)
    assert derived_vintage._x274(_omqs(), y, end, None, 'cash_roll_tie_miss') == (D(-1670000), None)
    assert derived_vintage._x274(_omqs(), start, end, D(0), None) == (D(0), None)


def test_x274_statement_lines_pair_an_opening_and_a_closing_under_two_elements_and_sum_a_total_printed_in_parts():
    y, end, o = date(2015, 1, 1), date(2015, 3, 31), date(2014, 12, 31)
    # GHC Q1 2015: the opening row is cash including discontinued operations, the closing row plain cash
    facts = [_row(_INCL_R, y, end, -154619)]
    lines = {1: _months({'CashIncludingDiscontinuedOperations': [(o, 773986)], 'CashEquivalentsAtCarryingValue': [(end, 619367)]})}
    rows = derived_vintage.statement_cash(facts, lines)
    assert _x274_of(facts + rows, y, end, -154619, 'Q1') == (D(-154619), None)
    # CWCO: the statement's cash is two figures at each end
    facts = [_row(_INCL_R, y, end, -100)]
    lines = {1: {'CashLine': {o: {D(1000), D(50)}, end: {D(940), D(10)}}}}
    assert {r[3] for r in derived_vintage.statement_cash(facts, lines)} == {D(1050), D(950)}


def test_x274_a_statement_stated_under_a_dimension_is_read_at_the_dimension_that_ties():
    """ARES 2016: the parent's cash (121,483 to 342,861) beside the consolidated funds' (159,507 to 455,280)."""
    y, end, o = date(2016, 1, 1), date(2016, 12, 31), date(2015, 12, 31)
    facts = [_row(TOT['cfo'], y, end, -625655), _row(TOT['cash_flow_investing'], y, end, -11913)]
    name = 'CashAndCashEquivalentsPeriodIncreaseDecrease'
    rows = [(1, 205, name, end, 4, D(221378)), (1, 205, _AC, o, 0, D(121483)), (1, 205, _AC, end, 0, D(342861)),
            (1, 117872, _AC, o, 0, D(159507)), (1, 117872, _AC, end, 0, D(455280))]
    added = derived_vintage.dimensioned_face(facts, rows)
    assert {(r[0], int(r[3])) for r in added} == {('StatementCash', 121483), ('StatementCash', 342861), (name, 221378)}
    assert _x274_of(facts + added, y, end, -637568) == (D(221378), None)
    # no dimension's cash differs by the printed change: nothing is taken
    assert derived_vintage.dimensioned_face(facts, rows[:1] + rows[3:]) == []


def test_x274_an_fx_figure_that_is_the_columns_own_sections_is_its_net_change():
    y, end = date(2019, 1, 1), date(2019, 12, 31)
    facts = [_row(TOT['cfo'], y, end, -45017), _row(TOT['cash_flow_financing'], y, end, 45517), _row(_FX_R, y, end, 500)]
    assert derived_vintage._without_cash_tagged_as_fx(facts) == facts[:2]


def test_x274_an_earlier_filings_sections_serve_only_while_the_latest_is_a_unit_away():
    """GLTK: the latest balances are one unit from its sections plus FX; an earlier filing's are exact."""
    y, end, o = date(2022, 1, 1), date(2022, 3, 31), date(2021, 12, 31)
    def filing(f, fx, closing):
        return [_row(TOT['cfo'], y, end, -5482000, f), _row(TOT['cash_flow_investing'], y, end, -83000, f),
                _row(TOT['cash_flow_financing'], y, end, -389000, f), _row(_FX_R, y, end, fx, f),
                _row(_TOTAL_CASH, o, o, 3670000, f), _row(_TOTAL_CASH, end, end, closing, f)]
    assert derived_vintage._Cash(filing(1, 5991000, 3707000) + filing(2, 5991000, 3706000)).own_sections(y, end) == D(37000)
    assert derived_vintage._Cash(filing(1, 5991000, 3707000) + filing(2, 5991000, 3756000)).own_sections(y, end) is None


def test_x274_a_printed_quarter_line_short_of_exactly_the_quarters_fx_is_the_line_before_fx():
    """The quarter column prints 6.3; its cash moved 12.6, and the year-to-date FX differ by 6.3."""
    y, cut, start, end = date(2020, 1, 1), date(2020, 6, 30), date(2020, 7, 1), date(2020, 9, 30)
    facts = _col(y, cut, 1, [(_INCL_R, -49300), (_FX_R, -400)], 583800, 534100)
    facts += _col(y, end, 2, [(_INCL_R, -43000), (_FX_R, 5900)], 583800, 546700)
    quarter = _col(start, end, 2, [(_INCL_R, 6300)])
    assert derived_vintage._x274(facts + quarter, start, end, None, 'cash_roll_tie_miss') == (D(12600), None)
    other = _col(start, end, 2, [(_INCL_R, 6200)])
    assert derived_vintage._x274(facts + other, start, end, None, 'cash_roll_tie_miss') == (None, 'cash_roll_tie_miss')


def test_x274_statement_lines_only_rescue_a_held_cell_never_move_a_tied_one():
    """A second roll from the statement's lines that matches an unbacked printed line must not hold a tied sum."""
    y, end, o = date(2019, 1, 1), date(2019, 12, 31), date(2018, 12, 31)
    facts = [_row(TOT['cfo'], y, end, 10), _row(TOT['cash_flow_investing'], y, end, 0), _row(TOT['cash_flow_financing'], y, end, 0),
             (_INCL_R, y, end, D(17), 1, False, True, True, 1), _row(_AC, o, o, 5), _row(_AC, end, end, 15)]
    stated = [_row(derived_vintage.STATEMENT_CASH, day, day, v) for day, v in ((o, 500), (end, 517))]
    assert _x274_of(facts, y, end, 10) == (D(10), None)
    assert _x274_of(facts + stated, y, end, 10) == (D(10), None)


def test_x274_a_later_annual_filing_on_another_first_day_does_not_hold_the_quarterly_filings_own_calendar():
    """VIVC Q2 2023: the 10-Q that states the quarter counts from 1 January; a later 10-K counts from 1 July."""
    y, cut, start, end = date(2023, 1, 1), date(2023, 3, 31), date(2023, 4, 1), date(2023, 6, 30)
    facts = _col(y, cut, 1, [(_INCL_R, 171814)], 163439, 335253) + _col(y, end, 2, [(_INCL_R, 793047)], 163439, 956486)
    facts += _col(start, end, 2, [(TOT['cfo'], 1496630)]) + _col(date(2022, 7, 1), end, 5, [(_INCL_R, 836046)], 63521, 899567)
    assert derived_vintage._x274(facts, start, end, None, 'net_change_does_not_tie_cash_roll') == (D(621233), None)


def test_x274_an_fx_figure_beside_a_printed_net_change_line_is_left_alone():
    y, end = date(2019, 1, 1), date(2019, 12, 31)
    facts = [_row(TOT['cfo'], y, end, -39870), _row(TOT['cash_flow_financing'], y, end, 39532), _row(_FX_R, y, end, -338),
             _row(_INCL_R, y, end, 594)]
    assert derived_vintage._without_cash_tagged_as_fx(facts) == facts


def test_x274_a_rounded_latest_quarter_column_shields_the_figure_from_the_fiscal_year_guard():
    """2399 and 3606: the quarter's own column gives the figure (to its rounding); a later year-to-date calendar beside
    it does not hold it."""
    start, end = date(2016, 7, 1), date(2016, 9, 30)
    facts = _col(date(2016, 1, 1), end, 3, [(_INCL_R, 1823000)], 4350000, 6173000)
    facts += _col(date(2016, 4, 1), end, 2, [(_INCL_R, 3528627)], 2643937, 6172564)
    facts += _col(date(2016, 4, 1), date(2016, 6, 30), 2, [(_INCL_R, 5329500)], 2643937, 7973437)
    facts += _col(start, end, 4, [(_INCL_R, -1800000)]) + _col(start, end, 5, [(_FX_R, -172635)])
    assert derived_vintage._Cash(facts).superseded_calendar(D(-1800873), start, end) is False


# ---- verify-7: blank balances, the printed bridge line, a predecessor's closing cash, the citation of a derived quarter
_V7_DISC = 'NetCashProvidedByUsedInDiscontinuedOperations'
_V7_HFS = 'DisposalGroupIncludingDiscontinuedOperationCashAndCashEquivalents'


def test_x274_a_balance_printed_blank_is_zero_where_the_columns_own_flows_prove_it():
    y, end, o = date(2018, 1, 1), date(2018, 12, 31), date(2017, 12, 31)
    # OLB FY2018: the registrant's column opens blank; a later filing states another entity's 580 for that date
    olb = [_row(_INCL_R, y, end, 111586), _row(_AC, end, end, 111586), _row(_AC, o, o, 580, 2)]
    assert _x274_of(olb, y, end, 111586) == (D(111586), None)
    # HCIL FY2016: the column closes blank
    hcil = [_row(_INCL_R, y, end, -178187), _row(_AC, o, o, 178187)]
    assert _x274_of(hcil, y, end, -178187) == (D(-178187), None)
    # flows that are not the ending cash leave the blank unproven
    assert _x274_of([_row(_INCL_R, y, end, 111000)] + olb[1:], y, end, 111000)[0] is None


def test_x274_a_column_with_no_change_and_no_cash_anywhere_ties_at_zero():
    y, end = date(2023, 7, 1), date(2023, 9, 30)
    am = [_row(t, y, end, v) for t, v in ((TOT['cfo'], 202437), (TOT['cash_flow_investing'], -45297),
                                         (TOT['cash_flow_financing'], -157140))]
    assert _x274_of(am, y, end, 0, 'Q3') == (D(0), None)
    # cash stated for one of the dates by any filing: the blank is not zero
    before = y - timedelta(days=1)
    assert _x274_of(am + [_row(_AC, before, before, 500, 2)], y, end, 0, 'Q3')[0] is None


@pytest.mark.parametrize('full,nine,quarter,opening,closing,element,bridge,caption', [
    # CSL Q4 2023: 474.3 less the discontinued 5.6 is 576.7 less 108.0
    (2055, -2688, 4743, 1080, 5767, _V7_DISC, 56, 'Less: change in cash of discontinued operations'),
    # MCD Q4 2016: -869.3 with 174.0 set aside as held for sale is 1,223.4 less 2,266.7
    (-62881, -54188, -8693, 22667, 12234, _V7_HFS, -1740, 'Cash balance of businesses held for sale'),
])
def test_x274_the_discontinued_or_held_for_sale_line_the_statement_prints_is_part_of_the_roll(
        full, nine, quarter, opening, closing, element, bridge, caption):
    y, start, end, cut = date(2023, 1, 1), date(2023, 10, 1), date(2023, 12, 31), date(2023, 9, 30)
    facts = [_row(_INCL_R, y, end, full, 2), _row(_INCL_R, y, cut, nine, 1), _row(_INCL_R, start, end, quarter, 2),
             _row(_AC, cut, cut, opening, 1), _row(_AC, end, end, closing, 2)]
    facts.append(_row(element, start, end, bridge, 2) if element == _V7_DISC else _row(element, end, end, bridge, 2))
    printed = derived_vintage.CashFacts(facts)
    printed.captions = {(2, element): [(caption, 'R6.htm:40@0000000000-24-000058')]}
    badge = f'{derived_vintage.BRIDGE_BADGE}: "{caption}" R6.htm:40@0000000000-24-000058'
    assert _x274_of(printed, start, end, quarter, 'Q4') == (D(quarter), badge)
    # the line stands only in a note: no line on the statement, held
    note = derived_vintage.CashFacts(facts)
    assert _x274_of(note, start, end, quarter, 'Q4')[0] is None


def test_x274_a_predecessors_closing_cash_stated_under_a_dimension_ties_the_stub_quarter():
    """INV: 14,130 ends 2024-10-01; the predecessor's closing 16,211 is stated under a dimension beside 45."""
    y, mid, start, end, o = (date(2024, 1, 1), date(2024, 6, 30), date(2024, 7, 1), date(2024, 10, 1),
                             date(2023, 12, 31))
    facts = [_row(_INCL_R, y, end, 13636, 2), _row(_INCL_R, start, end, 14130, 2), _row(_INCL_R, y, mid, -494, 1),
             _row(_AC, o, o, 2575, 2), _row(_AC, end, end, 45, 2), _row(_AC, o, o, 2575, 1), _row(_AC, mid, mid, 2081, 1)]
    month = date(2024, 9, 30)
    lines = {2: {_AC: {o: {D(2575)}, month: {D(45)}}}, 1: {_AC: {o: {D(2575)}, mid: {D(2081)}}}}
    under = {2: {_AC: {month: {D(16211)}}}}
    rows = derived_vintage.statement_cash(facts, lines, under)
    assert _x274_of(facts + rows, start, end, 14130, 'Q3') == (D(14130), None)
    assert _x274_of(facts + derived_vintage.statement_cash(facts, lines), start, end, 14130, 'Q3')[0] is None


def test_x274_a_parent_statements_net_change_brings_its_fx_line():
    """ARES Q1 2016: the parent's cash (121,483 to 109,934), its -11,549 and its FX -884 beside the funds' cash."""
    y, end, o = date(2016, 1, 1), date(2016, 3, 31), date(2015, 12, 31)
    facts = [_row(TOT['cfo'], y, end, -25248), _row(TOT['cash_flow_investing'], y, end, -2799),
             _row(TOT['cash_flow_financing'], y, end, 17382)]
    fx = 'EffectOfExchangeRateOnCashAndCashEquivalentsContinuingOperations'
    rows = [(1, 205, derived_vintage.UNNAMED_TOTAL_TAG, end, 1, D(-11549)), (1, 205, fx, end, 1, D(-884)),
            (1, 205, _AC, o, 0, D(121483)), (1, 205, _AC, end, 0, D(109934)),
            (1, 117872, _AC, o, 0, D(159507)), (1, 117872, _AC, end, 0, D(123871))]
    added = derived_vintage.dimensioned_face(facts, rows)
    assert (fx, D(-884)) in {(r[0], r[3]) for r in added}
    assert _x274_of(facts + added, y, end, -10665, 'Q1')[0] == D(-11549)


@pytest.mark.parametrize('later,basis', [(False, 'original_basis'), (True, 'restated_basis')])
def test_x274_a_derived_quarter_cites_both_filings_and_the_vintage_it_used(later, basis):
    y, cut, start, end = date(2019, 1, 1), date(2019, 9, 30), date(2019, 10, 1), date(2019, 12, 31)
    facts = _col(y, end, 3, [(_INCL_R, 9563)], 254530, 264093)
    facts += _col(y, cut, 1, [(_INCL_R, -77487)], 254530, 177043)
    if later:   # PAG: the nine months restated a year later; the year is filed on the restated basis
        facts = _col(y, end, 3, [(_INCL_R, 9563)], 254000, 263563) + _col(y, cut, 1, [(_INCL_R, -77487)], 254530, 177043)
        facts += _col(y, cut, 4, [(_INCL_R, -70000)], 254000, 184000)
    out = derived_vintage.CashFacts(facts)
    out.accessions = {1: '0000000001-19-000001', 3: '0000000001-20-000003', 4: '0000000001-20-000004'}
    value, short = (D(79563), 4) if later else (D(87050), 1)
    cite = f'derived:fy-9m:{basis} (0000000001-20-000003 less {out.accessions[short]})'
    assert _x274_of(out, start, end, value, 'Q4') == (value, cite)


def test_x274_a_quarter_whose_own_column_states_other_flows_is_still_derived_when_served_as_a_difference():
    """ARES Q2 2016: the quarter's sections sum without the FX line; the figure served is six months less three."""
    y, mar, apr, jun = date(2016, 1, 1), date(2016, 3, 31), date(2016, 4, 1), date(2016, 6, 30)
    facts = _col(y, mar, 1, [(_INCL_R, -11549)], 121483, 109934) + _col(y, jun, 2, [(_INCL_R, 143105)], 121483, 264588)
    facts += [_row(TOT[k], apr, jun, v, 2) for k, v in (('cfo', 94273), ('cash_flow_investing', -2474),
                                                       ('cash_flow_financing', 68590))]
    assert _x274_of(facts, apr, jun, 160389, 'Q2') == (D(154654), _cite('6m-q1'))
