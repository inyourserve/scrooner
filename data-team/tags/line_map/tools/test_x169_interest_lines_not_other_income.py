"""X169 (D26, resolver .108; population audit 2026-12-25, FILING-CHECKED by a verifier): interest and discontinued-operations lines printed on the
income-statement face between operating income and pretax are never other income, whatever the element and whatever the label order.
Fixture x169_real_extract_fixture.json: the REAL income-statement face lines (and calc arcs) of three filings cut from the standard extracts
(FSLR data/extract-2026-12-06-47617071832; EBF and CUEN run 51749416419):
  FSLR FY2017 0001274494-18-000011 R4: 'Interest income' InvestmentIncomeInterest 35,704 sits above 'Interest expense, net' 25,765 (net of
    capitalized interest, not of interest income): other income = FX -9,640 + other 23,965 = 14,325 (was 50,029)
  EBF FY2024 0000950170-24-057691 R4: 'Interest income (expense)' tagged InterestExpense -3,973 is net interest INCOME 3,973: other = -1,309 (was 6,637)
  CUEN FY2017 0001213900-18-007172 R4: 'Loss from discontinued operations' -327,800 and the after-tax 'Loss from continuing operations' subtotal sit
    between OI and pretax: other = the non-interest lines 1,131,280 (was 803,480 via X134 and -680,458 via the band)
Controls that must not move (found in the 7-extract diff of the first draft): EOG FY2021 0000821189-22-000017 (a subtotal 'Income before interest expense and income taxes' above a net interest line; other income stays 9,000,000) and CCI FY2025 0001051470-26-000016 (per-share discontinued lines and lines printed after the income-tax line are not band lines; other stays 3,000,000).
Mutation-checked: on origin/main (6bdecf07d, no X169) every expectation below fails."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all, resolve_is

FX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x169_real_extract_fixture.json')))
EXPECT = {'FSLR': 14325000, 'EBF': -1309000, 'CUEN': 1131280, 'EOG': 9000000, 'CCI': 3000000}


def _served(t):
    f = FX[t]['filing']
    L, arcs = resolve_all.parse(f)
    band = resolve_is.resolve_band(L, arcs, {}, f['a'])
    r = band['other_income_expense_net']
    oi, pt, _, _ = resolve_is.band(L, arcs)
    node = lambda l: f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]"
    base = dict(cik=f['cik'], accession=f['a'], column='own', source='own', flags='')
    rows = [dict(base, data_point='other_income_expense_net', status=r['status'], value=r['value'], nodes=r['nodes'], why=r['why'], flags=r.get('flags', '')),
            dict(base, data_point='operating_income', status='mapped', value=oi['val'], nodes=node(oi)),
            dict(base, data_point='income_before_tax', status='mapped', value=pt['val'], nodes=node(pt))]
    out = resolve_all.apply_other_income_band(rows, [f])
    return next(x for x in out if x['data_point'] == 'other_income_expense_net'), r


def test_interest_income_above_a_net_of_capitalized_interest_line_is_not_other_income():
    assert D(str(_served('FSLR')[0]['value'])) == D(EXPECT['FSLR'])


def test_combined_net_interest_line_takes_its_signed_value_through_the_element_polarity():
    assert D(str(_served('EBF')[0]['value'])) == D(EXPECT['EBF'])


def test_discontinued_operations_line_in_the_band_is_never_other_income():
    served, band_row = _served('CUEN')
    assert D(str(served['value'])) == D(EXPECT['CUEN'])
    assert D(str(band_row['value'])) == D(EXPECT['CUEN'])   # the band step alone, before X134
    assert 'Discontinued' not in band_row['nodes'] and 'identity_break' not in band_row['flags']


def test_subtotals_and_lines_below_the_tax_line_do_not_move_other_income():
    for t in ('EOG', 'CCI'):
        assert D(str(_served(t)[0]['value'])) == D(EXPECT[t]), t


def test_latest_print_of_an_interest_split_cell_takes_the_same_interest_out():
    """APH FY2017 (0001558370-18-000871 own 10-K: 'Other income, net' 17.1M holds interest income 20.2M, other = -3.1M; the FY2019 10-K
    prints the line at the same 17.1M). Fixture x169_aph_latest_print_fixture.json: the 12 APH other-income rows as the resolver builds them
    before the latest-print pass (extract run 47562036268), the later filings' company-facts for the cell's elements and their face lines.
    The take-over recomputes from the later filing's line elements only: without the interest parts it served 17,100,000 (mutation)."""
    fx = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x169_aph_latest_print_fixture.json')))
    rows = [dict(r, value=r['value'] or None) for r in fx['rows']]
    out = resolve_all.apply_latest_print(rows, fx['compfacts'], fx['filings'])
    r = next(x for x in out if x['period_end'] == '2017-12-31')
    assert D(str(r['value'])) == D(-3100000), r['value']
    assert 'InvestmentIncomeInterest' in r['nodes']
