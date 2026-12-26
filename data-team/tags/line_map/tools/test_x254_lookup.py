"""X254: the latest-print pass looks a year up in the next year's row. When that row has already moved to a later filing that
does not print the period, the row's own 10-K is read instead. It only adds a source: a filing the moved row found stays first."""
import os, sys
from decimal import Decimal as D

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

REV, GW = 'Revenues', 'Goodwill'


def _row(dp, tag, year, acc, value, flags=''):
    return dict(cik='1', ticker='X', data_point=dp, period_end=f'{year}-12-31', accession=acc, status='mapped', value=str(value),
                tags=tag, nodes=f'{tag}={value} [R4.htm:11]', column='own', flags=flags, why='')


def _face(stmt, tag, *accs):
    return [dict(a=a, lines=f'{stmt}|4|1|{tag}|0|0|role|label|1') for a in accs]


def _comp(tag, qtrs, **by_acc):
    return {a: '~'.join(f'{tag}|{qtrs}|{v}|{y}-12-31' for y, v in years.items()) for a, years in by_acc.items()}


def _revenue(y2024_from_fy25, own=100):
    """FY2025 takes the FY2026 10-K's print first; the FY2026 10-K of this filer prints no FY2024 column."""
    rows = [_row('revenue', REV, 2025, 'FY25', 200), _row('revenue', REV, 2024, 'FY24', own), _row('revenue', REV, 2026, 'FY26', 300)]
    comp = _comp(REV, 4, FY25={2024: y2024_from_fy25}, FY26={2025: 210})
    return resolve_all.apply_latest_print(rows, comp, _face('IS', REV, 'FY25', 'FY26'))


def test_a_year_is_read_from_the_next_years_own_10k_when_that_row_has_moved_on():
    out = _revenue(110)
    assert (out[0]['value'], out[0]['accession']) == (D(210), 'FY26')
    assert (out[1]['value'], out[1]['accession']) == (D(110), 'FY25') and 'latest_print' in out[1]['flags']


def test_a_zero_column_found_through_the_own_10k_is_refused():
    out = _revenue(0)
    assert (out[1]['value'], out[1]['accession']) == ('100', 'FY24')


def test_dbrg_goodwill_keeps_the_later_recast_the_moved_row_leads_to():
    """DBRG FY2015 goodwill: the FY2016 10-K (0001679688-17-000017) shows a dash; the FY2017 10-K (0001679688-18-000008), where the
    FY2016 row has moved, prints 678,267,000. Reading only the FY2016 10-K would serve 0."""
    rows = [_row('goodwill', GW, 2016, 'FY16', 1534561000), _row('goodwill', GW, 2015, 'FY15', 0, 'comparative_fill;printed_zero'),
            _row('goodwill', GW, 2017, 'FY17', 1534561000)]
    comp = _comp(GW, 0, FY16={2015: 0}, FY17={2016: 1852418000, 2015: 678267000})
    out = resolve_all.apply_latest_print(rows, comp, _face('BS', GW, 'FY16', 'FY17'))
    assert (out[1]['value'], out[1]['accession']) == (D(678267000), 'FY17')
