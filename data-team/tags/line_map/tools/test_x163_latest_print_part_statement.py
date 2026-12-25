"""X163 (D25, resolver .106; doc 02 decision 12: restated history shows the latest restated value). Every part of a re-read total
comes from ONE filing's column: a multi-part cell whose own part sits on a statement the later 10-K does not print the element on is
not re-read from the own parts mixed with the later face; the later filing's own parts take over (or, with none, the own print stays).
A single-part cell follows the latest print only when the later filing prints the element on a statement the own filing printed it on.
Fixture x163_real_extract_fixture.json: REAL inputs cut from the standard extracts data/extract-2026-12-06-47631719505 (ALV, ZWS, AWI,
PNR) and data/extract-2026-12-06-47617071832 (GEN, NRG): the own-cell rows as the resolver builds them before the latest-print pass, the
face lines of the two filings and the later filing's company-facts column, trimmed to the elements of the cells.
Expected (value; FILING-CHECKED rows in .runs/2026-12-25-x163-filing-verify.md):
  ALV opex FY2017 820.1M (FY2018 10-K restated; the old 1,054.3M added the own CF goodwill impairment 234.2M to the restated parts)
  NRG opex FY2023 1,956M (the old 2,207M added the own credit-loss line 251M to a FY2025 face that folds it into SG&A)
  ZWS opex FY2017 423.2M (the later filing's own parts; the old 420.6M took a part from R8; DATA-INFERRED)
  PNR opex FY2015 982.7M and NRG D&A FY2016 756M UNCHANGED (latest restated figures); GEN amortization FY2016 86M (own CF R8:6; no later
  10-K prints a CF line, the IS 57M is another line); AWI opex FY2016 111.1M (the FY2018 10-K prints SG&A 184.2 - JV equity earnings 73.1 = GP 307.0 - OI 195.9; its own cell is combined, the parts that tie are taken).
  CTAS other income FY2015 21.739M (FY2017 10-K R2: the Shredding gain moved to discontinued ops; the one printed gain line ties to pretax 640.556M - OI 683.639M - interest net -64.822M; own print 26.691M, the old re-read 17.888M)
Controls: ALV FY2016 797M, NRG opex FY2022 2,082M, GEN net income FY2023 1,334M.
Mutation-checked: with resolve_all.py as of 3bc480cb6 (no X163) the changed cells fail."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

FX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x163_real_extract_fixture.json')))
EXPECT = {'ALV_operating_expenses_2017-12-31': 820100000, 'NRG_operating_expenses_2023-12-31': 1956000000,
          'ZWS_operating_expenses_2017-03-31': 423200000, 'GEN_amortization_of_intangibles_2016-03-31': 86000000,
          'AWI_operating_expenses_2016-12-31': 111100000,
          'PNR_operating_expenses_2015-12-31': 982700000, 'CTAS_other_income_expense_net_2015-05-31': 21739000, 'NRG_depreciation_and_amortization_2016-12-31': 756000000,
          'ALV_operating_expenses_2016-12-31': 797000000, 'NRG_operating_expenses_2022-12-31': 2082000000,
          'GEN_net_income_2023-03-31': 1334000000}


def _run(key):
    c = FX[key]
    rows = [dict(r, value=r['value'] or None) for r in c['rows']]
    out = resolve_all.apply_latest_print(rows, c['compfacts'], c['filings'])
    return c, next(r for r in out if r['period_end'] == c['period'])


def test_every_part_of_a_re_read_total_comes_from_one_filing():
    for key, want in EXPECT.items():
        c, r = _run(key)
        assert D(str(r['value'])) == D(want), (key, r['value'])


def test_mixed_cells_are_resolved_from_the_later_filings_own_parts_or_keep_the_own_print():
    assert 'GoodwillImpairmentLoss' not in _run('ALV_operating_expenses_2017-12-31')[1]['nodes']
    assert 'ProvisionForDoubtfulAccounts' not in _run('NRG_operating_expenses_2023-12-31')[1]['nodes']
    key = 'GEN_amortization_of_intangibles_2016-03-31'
    assert _run(key)[1]['column'] == 'own' and 'latest_print' not in (_run(key)[1].get('flags') or ''), key
    awi = _run('AWI_operating_expenses_2016-12-31')[1]   # the later 10-K's own cell is combined; its printed parts tie to GP 307.0 - OI 195.9
    assert awi['value'] == D(111100000) and 'Restructuring' not in awi['nodes'] and awi['status'] == 'component_sum'
    for key in ('PNR_operating_expenses_2015-12-31', 'NRG_depreciation_and_amortization_2016-12-31'):
        assert 'latest_print' in _run(key)[1]['flags'], key
