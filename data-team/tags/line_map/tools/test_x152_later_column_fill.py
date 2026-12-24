"""X152: a year with no 10-K of its own is filled from the earliest later filing that prints its column, and the column dates follow
the filing's own columns, not a 365-day grid (HUT fiscal-year change; GEHC year printed only by a later 10-K)."""
import standard_inputs as si

ROW = dict(ticker='X', cik='0000000009', data_point='revenue', column='own')


def _facts(dd, n=3, q=4):
    return '~'.join(f'T{i}|{q}|{i + 1}|{dd}' for i in range(n))


def test_a_transition_10k_columns_off_the_365_day_grid_get_rows():
    # HUT: fiscal year June -> December; the 2023-12-31 transition 10-K prints FY2023-06-30 (184 days) and FY2022-06-30 (549 days)
    filings = [dict(cik='9', a='T23', p='2023-12-31')]
    comp = {'T23': _facts('2023-06-30') + '~' + _facts('2022-06-30')}
    out = si.before_first_10k_rows([ROW], filings, comp, start='2014-01-01')
    got = {(r['period_end'], r['why'].split("FY-")[1][0]) for r in out}
    assert got == {('2023-06-30', '1'), ('2022-06-30', '2')}
    # one stray annual fact is no column
    assert si.before_first_10k_rows([ROW], filings, {'T23': _facts('2022-06-30', n=2)}, start='2014-01-01') == []


def test_a_year_only_a_later_10k_prints_gets_a_row_naming_that_10k():
    # GEHC: the first 10-K in the inputs does not print FY2021 as a column; the next one does (FY-2)
    filings = [dict(cik='9', a='A22', p='2022-12-31'), dict(cik='9', a='A23', p='2023-12-31')]
    comp = {'A22': '', 'A23': _facts('2021-12-31')}
    out = si.before_first_10k_rows([ROW], filings, comp, start='2014-01-01')
    assert [(r['period_end'], r['accession']) for r in out] == [('2021-12-31', 'BEFORE:0000000009:2021-12-31')]
    assert '(A23)' in out[0]['why'] and "FY-2 column" in out[0]['why']


def _rows(*later):
    own = dict(cik='9', data_point='revenue', period_end='2022-06-30', accession='BEFORE:9:2022-06-30', status='not_presented', tags='', nodes='', value=None, flags='before_first_10k')
    return [own] + [dict(cik='9', data_point='revenue', period_end=p, accession=a, status='mapped', tags='Revenues', nodes='Revenues=5 [R4.htm:2]', value='5') for a, p in later]


def test_a_later_filing_off_the_grid_fills_the_year_and_the_earliest_wins():
    rows = _rows(('T23', '2023-12-31'), ('A24', '2024-06-30'))   # A24 sits in the FY-2 window, T23 off the grid but earlier
    comp = {'T23': 'Revenues|4|100|2022-06-30', 'A24': 'Revenues|4|999|2022-06-30'}
    out = si.comparative_fill(rows, comp, set())
    assert out[('BEFORE:9:2022-06-30', 'revenue')]['value'] == '100' and out[('BEFORE:9:2022-06-30', 'revenue')]['window'] == 'later'
    # the earliest printing filing is skipped when it does not print the line: the next later one fills
    out = si.comparative_fill(rows, {'A24': 'Revenues|4|999|2022-06-30'}, set())
    assert out[('BEFORE:9:2022-06-30', 'revenue')]['accession'] == 'A24'
    # a filing beyond the oldest column a 10-K prints never fills
    assert si.comparative_fill(_rows(('B25', '2024-12-31')), {'B25': 'Revenues|4|5|2022-06-30'}, set()) == {}


def test_a_balance_sheet_year_fills_only_from_the_next_later_filing():
    rows = _rows(('T23', '2023-12-31'), ('A24', '2024-06-30'))   # A24's balance sheet has no 2022-06-30 column
    for r in rows: r['data_point'] = 'inventory'
    assert si.comparative_fill(rows, {'A24': 'Revenues|0|999|2022-06-30'}, {'inventory'}) == {}
    out = si.comparative_fill(rows, {'T23': 'Revenues|0|7|2022-06-30'}, {'inventory'})
    assert out[('BEFORE:9:2022-06-30', 'inventory')]['value'] == '7'
