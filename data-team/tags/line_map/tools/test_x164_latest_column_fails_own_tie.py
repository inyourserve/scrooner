"""X164: the narrow exception to decision 12 (latest restated face print wins). AMD (cik 2488) FY2021 cash flow: the FY2023 10-K
0000002488-24-000012 prints investing +686M and financing +1,895M in its 2021 column, which fails its own cf_parts_eq_change (change 940M,
parts 6,102M). The FY2022 10-K 0000002488-23-000047 and the own FY2021 10-K 0000002488-22-000016 print -686M and -1,895M and add up.
Lines, values and check results are the fsn.line / fsn.value / fsn.filing_check rows read 2026-12-25."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as R

CFO, CFI, CFF = 'NetCashProvidedByUsedInOperatingActivities', 'NetCashProvidedByUsedInInvestingActivities', 'NetCashProvidedByUsedInFinancingActivities'
CHG = 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect'
OWN, MID, LATE = '0000002488-22-000016', '0000002488-23-000047', '0000002488-24-000012'   # FY2021, FY2022, FY2023 10-K
FY21 = '2021-12-31'
PRINTED = {OWN: (3521000000, -686000000, -1895000000), MID: (3521000000, -686000000, -1895000000), LATE: (3521000000, 686000000, 1895000000)}
LINE_NO = {OWN: (21, 28, 37, 38), MID: (21, 28, 36, 37), LATE: (21, 30, 38, 39)}


def _filing(a, tie):
    tags = (CFO, CFI, CFF, CHG)
    return dict(cik='0000002488', a=a, p=FY21, fd='', calc='', ties=f'CF|{FY21}|4|{tie}',
                lines='~'.join(f"CF|8|{n}|{t}|0|0||{t}|" for n, t in zip(LINE_NO[a], tags)))


def _row(a, pe, dp, tag, value, line):
    return dict(cik='0000002488', accession=a, period_end=pe, data_point=dp, status='mapped', tags=tag, value=value, flags='', why='',
                nodes=f'{tag}={value} [R8.htm:{line}]')


def _run(printed=PRINTED, ties=None):
    ties = ties or {OWN: 1, MID: 1, LATE: 0}
    rows, compfacts = [], {}
    for dp, tag, i in (('cash_flow_investing', CFI, 1), ('cash_flow_financing', CFF, 2)):
        rows.append(_row(OWN, FY21, dp, tag, printed[OWN][i], LINE_NO[OWN][i]))
        rows.append(_row(MID, '2022-12-31', dp, tag, 1999000000 if i == 1 else -3264000000, LINE_NO[MID][i]))
        rows.append(_row(LATE, '2023-12-31', dp, tag, -1423000000 if i == 1 else -1146000000, LINE_NO[LATE][i]))
    for a in (MID, LATE):
        compfacts[a] = '~'.join(f'{t}|4|{v}|{FY21}' for t, v in zip((CFO, CFI, CFF), printed[a]))
    R.apply_latest_print(rows, compfacts, [_filing(a, ties[a]) for a in (OWN, MID, LATE)])
    return {r['data_point']: r for r in rows if r['period_end'] == FY21}


def test_x164_amd_fy2021_latest_column_that_does_not_add_up_is_not_the_source():
    got = _run()
    for dp, want in (('cash_flow_investing', -686000000), ('cash_flow_financing', -1895000000)):
        r = got[dp]
        assert D(r['value']) == D(want) and r['accession'] != LATE
        assert 'latest_column_fails_own_tie' in r['flags'] and LATE in r['why']


def test_x164_takes_the_value_of_the_latest_passing_filing():
    # the own column prints another value: the source moves to the latest filing that passes, not to the failing one, not back to own
    printed = {**PRINTED, OWN: (3521000000, -700000000, -1895000000)}
    r = _run(printed)['cash_flow_investing']
    assert (D(r['value']), r['accession']) == (D(-686000000), MID) and 'latest_column_fails_own_tie' in r['flags']


def test_x164_does_not_fire_on_a_plain_restatement():
    # the latest column adds up and differs from the earlier filings: decision 12, the latest wins
    r = _run(ties={OWN: 1, MID: 1, LATE: 1})['cash_flow_investing']
    assert (D(r['value']), r['accession']) == (D(686000000), LATE) and 'latest_column_fails_own_tie' not in r['flags']


def test_x164_does_not_fire_when_no_earlier_column_passes():
    r = _run(ties={OWN: 0, MID: 0, LATE: 0})['cash_flow_investing']
    assert (D(r['value']), r['accession']) == (D(686000000), LATE) and 'latest_column_fails_own_tie' not in r['flags']
