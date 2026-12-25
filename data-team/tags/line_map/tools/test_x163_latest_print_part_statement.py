"""X163 (D21, resolver .105): a latest-print (later 10-K comparative column) re-read never takes a part from another face statement
than the own cell's part sits on, and a re-read cites the later filing's line on that statement.
Fixture x163_real_extract_fixture.json: REAL inputs cut from the standard extracts data/extract-2026-12-06-47631719505 (ALV, ZWS, AWI,
PNR) and data/extract-2026-12-06-47617071832 (GEN, NRG): the own-cell rows as the resolver builds them before the latest-print pass,
the face lines (statement|report|line|element|...) of the two filings and the later filing's company-facts column, trimmed to the
elements of the cells. Cells (own value / the old latest print):
  ALV opex FY2017 1,543.7M / 1,054.3M (GoodwillImpairmentLoss printed on the later 10-K's cash flow only, R6:7)
  ZWS opex FY2017 484.3M / 420.6M, NRG opex FY2023 1,913M / 2,207M, NRG D&A FY2016 1,367M / 756M (the later income statement's
  narrower D&A line is not the cash-flow line), GEN amortization FY2016 86M / 57M (own cash flow R8:6 'Amortization of intangibles' 86M;
  the later 10-K prints amortization on its income statement only, a narrower line).
Controls that still take the later print: ALV opex FY2016 797M, NRG opex FY2022 2,082M, GEN net income FY2023 1,334M (now cited on the
income statement R5:17, was the first face line of any statement).
Mutation-checked: with resolve_all.py as of the parent commit (no statement guard) the block cases fail."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

FX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x163_real_extract_fixture.json')))
BLOCK = ['ALV_operating_expenses_2017-12-31', 'ZWS_operating_expenses_2017-03-31', 'GEN_amortization_of_intangibles_2016-03-31',
         'NRG_depreciation_and_amortization_2016-12-31', 'NRG_operating_expenses_2023-12-31']
KEEP = ['ALV_operating_expenses_2016-12-31', 'NRG_operating_expenses_2022-12-31', 'GEN_net_income_2023-03-31']


def _run(key):
    c = FX[key]
    rows = [dict(r, value=r['value'] or None) for r in c['rows']]
    out = resolve_all.apply_latest_print(rows, c['compfacts'], c['filings'])
    return c, next(r for r in out if r['period_end'] == c['period'])


def test_part_on_another_statement_of_the_later_filing_is_not_re_read():
    for key in BLOCK:
        c, r = _run(key)
        assert D(str(r['value'])) == D(c['own_value']), key
        assert r['column'] == 'own' and 'latest_print' not in (r.get('flags') or ''), key


def test_same_statement_re_read_still_takes_the_later_print_and_cites_the_income_statement_line():
    for key in KEEP:
        c, r = _run(key)
        assert D(str(r['value'])) == D(c['before_value']) and 'latest_print' in r['flags'], key
    _, ni = _run('GEN_net_income_2023-03-31')
    assert '[R5.htm:17@' in ni['nodes']   # the IS line of NetIncomeLoss; the first face line of any statement was the equity page R9:2
