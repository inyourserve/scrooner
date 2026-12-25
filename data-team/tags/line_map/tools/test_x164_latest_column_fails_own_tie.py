"""X164 (narrowed 2026-12-25): a later cash-flow column whose sign error alone breaks its own printed totals is not the source.
Values are the printed section totals and cf_parts_eq_change rows of fsn.value / fsn.filing_check (FSN face copies, read 2026-12-25);
the whole path (parse_ties -> apply_latest_print) is the one the resolver runs."""
import os, sys
from decimal import Decimal as D
import pytest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as R

TAGS = {'cfo': 'NetCashProvidedByUsedInOperatingActivities', 'cash_flow_investing': 'NetCashProvidedByUsedInInvestingActivities',
        'cash_flow_financing': 'NetCashProvidedByUsedInFinancingActivities'}


FX, HL_CIK = 'EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents', '0000719413'


def _run(cik, pe, own, late):
    """own / late = (accession, {dp: value}, ok, lhs, rhs): the cell's own 10-K and the later 10-K's column for `pe`."""
    year = int(pe[:4])
    rows, filings, compfacts = [], [], {}
    for n, (acc, vals, ok, lhs, rhs) in enumerate((own, late)):
        a_year = f'{year + n}{pe[4:]}'
        terms = ';'.join([f'{TAGS[dp]}:1:{v}' for dp, v in vals.items()] + ([f'{FX}:1:-1107000'] if cik == HL_CIK else []))
        filings.append(dict(cik=cik, a=acc, p=a_year, fd='', calc='', ties=f'{pe}|4|{ok}|{lhs}|{rhs}|2000000|{terms}',
                            lines='~'.join(f'CF|8|{i + 1}|{TAGS[dp]}|0|0||x|' for i, dp in enumerate(TAGS))))
        for i, (dp, v) in enumerate(vals.items()):
            v = v if n == 0 else 1000000   # the later filing's own year: any other value
            rows.append(dict(cik=cik, accession=acc, period_end=a_year, data_point=dp, status='mapped', tags=TAGS[dp], value=v,
                             flags='', why='', nodes=f'{TAGS[dp]}={v} [R8.htm:{i + 1}]'))
    compfacts[late[0]] = '~'.join(f'{TAGS[dp]}|4|{v}|{pe}' for dp, v in late[1].items())
    R.apply_latest_print(rows, compfacts, filings)
    return {r['data_point']: r for r in rows if r['period_end'] == pe}


def _v(cfo, cfi, cff):
    return {'cfo': cfo * 1000, 'cash_flow_investing': cfi * 1000, 'cash_flow_financing': cff * 1000}


AMD = ('0000002488', '2021-12-31',
       ('0000002488-22-000016', _v(3521000, -686000, -1895000), 1, 940000000, 940000000),
       ('0000002488-24-000012', _v(3521000, 686000, 1895000), 0, 940000000, 6102000000))


def test_x164_amd_both_flipped_totals_go_back_to_the_passing_column():
    got = _run(*AMD)
    for dp, want in (('cash_flow_investing', -686000000), ('cash_flow_financing', -1895000000)):
        r = got[dp]
        assert D(r['value']) == D(want) and r['accession'] == '0000002488-22-000016'
        assert 'latest_column_fails_own_tie' in r['flags'] and '0000002488-24-000012' in r['why']
    assert 'latest_column_fails_own_tie' not in got['cfo']['flags']   # not sign-flipped: untouched


@pytest.mark.parametrize('dp,want,args', [
    ('cash_flow_financing', 150130000, ('0000031791', '2019-12-31',   # RVTY CFF
        ('0000031791-21-000003', _v(363469, -487573, 150130), 1, 25579000, 25579000),
        ('0000031791-22-000003', _v(363469, -487573, -150130), 0, 25579000, -274681000))),
    ('cash_flow_investing', -92901000, ('0000719413', '2020-12-31',   # HL CFI
        ('0001437749-22-004164', _v(180793, -92901, -19379), 1, 67406000, 67406000),
        ('0000950170-23-003174', _v(180793, 92901, -19379), 0, 67406000, 253208000))),
])
def test_x164_single_flipped_total_switches(dp, want, args):
    r = _run(*args)[dp]
    assert D(r['value']) == D(want) and 'latest_column_fails_own_tie' in r['flags']


RECASTS = {   # the later column fails only through a checker gap; its values are real recasts: decision 12, the latest wins
    'WAB CFI FY16': ('0000943452', '2016-12-31',
        ('0001628280-18-002245', _v(450530, -775065, 522971), 1, 172293000, 172293000),
        ('0001628280-19-002095', _v(450530, -232966, 522971), 0, 714099000, 740535000)),
    'ET FY15, the year of the capex recast': ('0001276187', '2015-12-31',
        ('0001276187-17-000023', _v(3068000, -10094000, 6785000), 1, -241000000, -241000000),
        ('0001276187-18-000011', _v(2979000, -9735000, 6785000), 0, -254000000, 29000000)),
    'XPO FY19 all three totals revert': ('0001166003', '2019-12-31',
        ('0001166003-21-000023', _v(791000, -161000, -759000), 1, -127000000, -127000000),
        ('0001166003-22-000024', _v(629000, -67000, -201000), 0, -127000000, 363000000)),
}


@pytest.mark.parametrize('case', RECASTS)
def test_x164_a_recast_behind_a_failing_check_does_not_switch(case):
    args = RECASTS[case]
    late = args[3]
    got = _run(*args)
    for dp, r in got.items():
        assert 'latest_column_fails_own_tie' not in r['flags']
        assert D(r['value']) == D(late[1][dp])   # the latest print is served


def test_x164_et_capex_recast_is_not_switched():
    # ET FY15 capex 9,073 (recast, disc ops) against 9,386: not a section total of the check and no sign flip
    capex = 'PaymentsToAcquireProductiveAssets'
    filings = [dict(cik='0001276187', a=a, p=p, fd='', calc='', lines=f'CF|7|37|{capex}|0|0||x|', ties=f'2015-12-31|4|{ok}|{lhs}|{rhs}|2000000|'
                    + f'{TAGS["cash_flow_investing"]}:1:{v}') for a, p, ok, lhs, rhs, v in
               (('0001276187-17-000023', '2015-12-31', 1, -241000000, -241000000, -10094000000),
                ('0001276187-18-000011', '2016-12-31', 0, -254000000, 29000000, -9735000000))]
    rows = [dict(cik='0001276187', accession=a, period_end=p, data_point='capex', status='mapped', tags=capex, value=v, flags='', why='',
                 nodes=f'{capex}={v} [R7.htm:37]') for a, p, v in (('0001276187-17-000023', '2015-12-31', 9386000000),
                                                                   ('0001276187-18-000011', '2016-12-31', 8000000000))]
    R.apply_latest_print(rows, {'0001276187-18-000011': f'{capex}|4|9073000000|2015-12-31'}, filings)
    assert D(rows[0]['value']) == D(9073000000) and 'latest_column_fails_own_tie' not in rows[0]['flags']


def test_x164_a_sign_flip_that_does_not_repair_the_check_does_not_switch():
    cik, pe, own, late = AMD
    r = _run(cik, pe, own, late[:3] + (999000000, late[4]))['cash_flow_investing']
    assert D(r['value']) == D(686000000) and 'latest_column_fails_own_tie' not in r['flags']


def test_x164_a_column_that_ties_wins_even_with_flipped_signs():
    cik, pe, own, late = AMD
    r = _run(cik, pe, own, late[:2] + (1,) + late[3:])['cash_flow_investing']
    assert D(r['value']) == D(686000000) and 'latest_column_fails_own_tie' not in r['flags']


def test_x164_a_flipped_sign_with_a_changed_amount_does_not_switch():
    cik, pe, own, late = AMD   # the earlier column shows another amount: not the exact negative
    got = _run(cik, pe, (own[0], _v(3521000, -700000, -1895000)) + own[2:], late)
    assert D(got['cash_flow_investing']['value']) == D(686000000)
    assert all('latest_column_fails_own_tie' not in r['flags'] for r in got.values())
