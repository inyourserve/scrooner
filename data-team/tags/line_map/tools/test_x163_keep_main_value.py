"""X163 regression (popdiff of 46387741c vs main f7b3e36c8): a take-over from a later 10-K's parts is allowed only when those parts tie to
the later column's printed total (GP - OI for operating expenses); otherwise the cell keeps the value main serves, exactly.
Fixture x163_keep_main_fixture.json: REAL cuts of the standard extracts (data/extract-2026-12-06-47631719505 APPF; -47562036268 EOG, MAR):
main's own-cell rows before the latest-print pass, the face lines of the own and later 10-K and the later company-facts column.
  APPF opex FY2021 227.3M / FY2022 352.4M (the later 10-K prints CostsAndExpenses and cost-of-revenue lines: a partial re-read gave 0)
  EOG opex FY2016 5.54B / FY2017 5.33B (partial re-read gave 8.9B / 10.3B), MAR opex FY2016 2.16B / FY2017 2.77B (gave 1.25B / 1.31B)
Mutation-checked: with resolve_all.py of 46387741c (no tie requirement) these fail."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

FX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x163_keep_main_fixture.json')))


def test_untied_later_parts_never_replace_the_main_value():
    for key, c in FX.items():
        rows = [dict(r, value=r['value'] or None) for r in c['rows']]
        out = resolve_all.apply_latest_print(rows, c['compfacts'], c['filings'])
        r = next(x for x in out if x['period_end'] == c['period'])
        assert D(str(r['value'])) == D(c['main_value']) and r['column'] == 'own', (key, r['value'], r['column'])
