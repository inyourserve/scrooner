"""Resolver .95 rules (Stage 3 Resolve / M1). X142: weighted share counts filed before a stock split are re-based to the post-split
basis as derived values (Dhairya GOOG ruling: the pre-2022 class sums x 20; EPS never scaled), the split taken from the filings
only (a latest-print share-count pair, a StockholdersEquityNoteStockSplitConversionRatio1 fact, or rules/stock_splits.csv citing
the accession). Oracle: a read listed in rules/filing_read_skips.csv is a reviewed skip, never BAD.
Run: python3 -m pytest data-team/tags/line_map/tools/test_r95_rules.py. Mutation-checked when added: with apply_split_basis
returning rows unchanged, with the pair evidence limited to EPS again, or with the oracle's skips ignored, these fail."""
import csv, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all
import data_refresh as dr

G = '0001652044'
FIL = [dict(cik=G, a='G19', p='2019-12-31', fd='2020-02-04'), dict(cik=G, a='G21', p='2021-12-31', fd='2022-02-02'),
       dict(cik=G, a='G22', p='2022-12-31', fd='2023-02-03'), dict(cik=G, a='G23', p='2023-12-31', fd='2024-02-01')]
SPLIT_TABLE = [dict(ticker='GOOG', cik=G, ratio='20', effective_date='2022-07-15', accession='0001652044-23-000016', source='FY2022 10-K')]


def _row(dp, pe, acc, value, status='component_sum', flags='class_sum', why=''):
    return dict(ticker='GOOG', cik=G, data_point=dp, period_end=pe, accession=acc, status=status, value=value, flags=flags, why=why, column='own')


def test_x142_pre_split_share_counts_are_rebased_as_derived_and_eps_is_never_scaled():
    # GOOG FY2019 basic class sum (own FY2019 10-K, filed before the July 2022 20-for-1 split): 299,402 + 46,527 + 346,667 thousand
    rows = [_row('weighted_basic_shares', '2019-12-31', 'G19', D(692596000)),
            _row('weighted_diluted_shares', '2019-12-31', 'G19', D(698556000), flags='class_sum;converted_class_excluded'),
            _row('basic_eps', '2019-12-31', 'G19', D('49.59'), status='mapped', flags='roles'),
            _row('weighted_basic_shares', '2022-12-31', 'G22', D(13063000000), status='mapped', flags='roles'),
            _row('weighted_diluted_shares', '2020-12-31', 'G22', D(13741000000), status='mapped', flags='filing_read')]  # a post-split print
    ev = resolve_all.split_events(rows, FIL, {}, {}, SPLIT_TABLE)
    assert [(e['factor'], e['lo'], e['hi']) for e in ev[G]] == [(D(20), '2022-07-14', '2022-07-15')]
    b, d, eps, post, read = resolve_all.apply_split_basis(rows, FIL, ev)
    assert b['status'] == 'derived' and b['value'] == D(13851920000) and 'split_basis_derived' in b['flags']
    assert d['value'] == D(13971120000) and 'x 20' in d['why']
    assert eps['value'] == D('49.59') and eps['status'] == 'mapped'            # EPS is never scaled
    assert post['value'] == D(13063000000) and post['status'] == 'mapped'      # filed after the split: already on its basis
    assert read['value'] == D(13741000000)


def test_x142_split_from_a_latest_print_pair_or_a_ratio_fact_and_never_from_eps_alone():
    # the FY2023 10-K re-presents FY2021 shares outstanding x 20 (X92 split_adjusted): a share-count pair proves the event
    pair = _row('shares_outstanding', '2021-12-31', 'G23', D(13000000000), status='mapped', flags='latest_print;split_adjusted',
                why='latest print: the FY+2 10-K G23 re-presents the year as 13000000000 (own filing 650000000), recomputed')
    ev = resolve_all.split_events([pair], FIL, {}, {}, [])[G]
    assert [(e['factor'], e['lo'], e['hi']) for e in ev] == [(D(20), '2022-02-02', '2024-02-01')]
    eps = dict(pair, data_point='basic_eps', value=D('2.96'), why='latest print: ... (own filing 59.15), recomputed')
    assert resolve_all.split_events([eps], FIL, {}, {}, []).get(G, []) == []   # CAT FY2015-16 EPS recast at 1.5x: no split
    # a ratio fact in the first post-split 10-K: lo = the previous annual filing, hi = that filing
    nf = {'G22': 'StockholdersEquityNoteStockSplitConversionRatio1|4|20.0000', 'G23': 'StockholdersEquityNoteStockSplitConversionRatio1|4|20.0000'}
    ev = resolve_all.split_events([], FIL, nf, {}, [])[G]
    assert [(e['factor'], e['lo'], e['hi']) for e in ev] == [(D(20), '2022-02-02', '2023-02-03')]   # the repeat in G23 is the same event
    # a row filed inside an open window stays as printed
    inside = dict(cik=G, a='GX', p='2022-06-30', fd='2022-08-01')
    r = _row('weighted_basic_shares', '2022-06-30', 'GX', D(5))
    out = resolve_all.apply_split_basis([r], FIL + [inside], {G: [dict(factor=D(20), lo='2022-02-02', hi='2023-02-03', evidence={'x'})]})[0]
    assert out['value'] == D(5) and 'split_basis_open' in out['flags']
    # a reverse split (GE 1-for-8) divides
    rev = resolve_all.apply_split_basis([_row('weighted_basic_shares', '2019-12-31', 'G19', D(8000))], FIL,
                                        {G: [dict(factor=D(1) / 8, lo='2021-01-01', hi='2022-01-01', evidence={'x'})]})[0]
    assert rev['value'] == D(1000) and rev['status'] == 'derived'


def test_committed_split_table_cites_an_accession_and_a_clean_ratio():
    for t in csv.DictReader(open(resolve_all.SPLITS_CSV)):
        assert t['accession'].count('-') == 2 and resolve_all._clean_factor(D(t['ratio'])) == D(t['ratio'])


def test_oracle_counts_a_reviewed_skip_apart_from_bad(tmp_path):
    d = tmp_path / 'r'; d.mkdir()
    keys = ['cik', 'ticker', 'data_point', 'period_end', 'grain', 'decision', 'nodes', 'value', 'accession', 'column', 'calc_check', 'flags',
            'quote', 'locator', 'quote_period', 'resolver_version']
    with open(d / 'CRM.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=keys); w.writeheader()
        for pe in ('2018-01-31', '2019-01-31'):
            w.writerow(dict(cik='1108524', ticker='CRM', data_point='interest_expense', period_end=pe, grain='FY', decision='mapped', value='154000000',
                            accession='a', column='own'))
    reads = [dict(ticker='CRM', data_point='interest_expense', fiscal_year='2019', outcome='VALUE', value='130000000'),
             dict(ticker='CRM', data_point='interest_expense', fiscal_year='2018', outcome='VALUE', value='1')]
    skips = {('CRM', 'interest_expense', '2019'): 'Dhairya ruling 2026-11-21'}
    o = dr.oracle(d, reads, skips)
    assert (o['bad'], o['reviewed']) == (1, 1) and o['bad_cells'][0].startswith('CRM|interest_expense|2018')
    # the committed skips hold the ruled cells of the .94 oracle: CRM, CVX, DE, MU
    got = dr.reviewed_skips()
    for k in [('CRM', 'interest_expense', '2018'), ('CRM', 'interest_expense', '2019'), ('CVX', 'accounts_receivable', '2020'),
              ('CVX', 'accounts_receivable', '2022'), ('DE', 'accounts_receivable', '2016'), ('DE', 'accounts_receivable', '2021'),
              ('DE', 'total_debt', '2020'), ('MU', 'cf_ar_change', '2023'), ('MU', 'cf_inventory_change', '2023')]:
        assert k in got
    assert ('SHOP', 'total_debt', '2021') not in got   # an input gap, not a ruling: stays BAD


def test_x221_a_units_error_is_not_a_split():
    # WRB: one copy of a diluted count in thousands, beside a real 3-for-2: 1/667 was read as a reverse split
    for q in (D('0.0015'), D('0.001'), D(1000), D(667)):
        assert resolve_all._clean_factor(q) is None
    assert resolve_all._clean_factor(D('1.5')) == D('1.5')
    assert resolve_all._clean_factor(D(50)) == D(50)
    assert resolve_all._clean_factor(D('0.125')) == D('0.125')
