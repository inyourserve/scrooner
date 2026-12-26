"""Ruling 2026-12-26: redeemable Class A shares the face prints on their own temporary-equity line are temporary equity outside
stockholders' equity, and are still shares outstanding of an economic class (registry: all economic classes).

Fixture, FILING-CHECKED 2026-12-26: Crown Reserve Acquisition Corp. I (CRAC, CIK 2070887) 10-K for 2025-12-31, accession
0001213900-26-035701. R3.htm (balance sheet): 'Class A ordinary shares subject to possible redemption, 17,250,000 shares at
redemption value of $10.00 per share | 173,403,838' between total liabilities and 'Shareholders' deficit'; 'Total shareholders'
deficit | (1,372,651)' excludes it. R4.htm (parenthetical): Class A shares subject to possible redemption 17,250,000; Class A
issued and outstanding 806,250; Class B 4,312,500."""
import sys
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resolve_bs

from scrooner_pipeline.common import redeemable_common as rc

FACE = ('Class A ordinary shares subject to possible redemption, 17,250,000 shares at redemption value of $10.00 per share')
SEG = 'ClassOfStock=CommonClass%s;'


def _cpv(a_outstanding='806250'):
    return '~'.join([
        f'4|20|TemporaryEquitySharesOutstanding|Ordinary shares, shares subject to possible redemption|{SEG % "A"}|17250000.0000',
        f'4|23|CommonStockSharesOutstanding|Ordinary shares, shares outstanding|{SEG % "A"}|{a_outstanding}',
        f'4|23|CommonStockSharesOutstanding|Ordinary shares, shares outstanding|{SEG % "B"}|4312500',
    ])


def _filing(face=FACE, cpv=None):
    return dict(cik='2070887', cpv=cpv or _cpv(),
                lines=f'BS|3|14|TemporaryEquityCarryingAmountAttributableToParent|0|0||{face}|173403838.0000')


def test_the_redeemable_line_counts_and_the_hold_releases():
    r = resolve_bs.shares(_filing(), {}, {})
    assert r['value'] == D('22368750')   # 806,250 + 4,312,500 + 17,250,000
    assert 'TemporaryEquitySharesOutstanding[ClassOfStock=CommonClassA]=17250000.0000' in r['nodes']
    sig = rc.signal_at([(__import__('datetime').date(2025, 12, 31), rc.SHARES_TAG, SEG % 'A', D('17250000'))], '6770',
                       __import__('datetime').date(2025, 12, 31))
    parts = [(n.split(' [')[0].rsplit('=', 1)[0], D(n.split(' [')[0].rsplit('=', 1)[1])) for n in r['nodes'].split('; ')]
    assert rc.sum_includes_redeemable(sig, r['value'], parts)
    # the permanent classes alone stay held
    assert not rc.sum_includes_redeemable(sig, D('5118750'), parts[:2])


def test_nothing_is_added_when_the_face_combines_or_the_class_already_holds_them():
    combined = "Class A ordinary shares subject to possible redemption and shareholders' deficit"
    assert resolve_bs.shares(_filing(face=combined), {}, {})['value'] == D('5118750')
    assert resolve_bs.shares(_filing(face='Deferred underwriting fee payable'), {}, {})['value'] == D('5118750')
    assert resolve_bs.shares(_filing(cpv=_cpv('18056250')), {}, {})['value'] == D('22368750')


def test_one_count_under_two_members_is_one_count_and_a_semicolon_face_label_is_a_line_of_its_own():
    # HVMC 0001185185-26-001102 R4: 23,000,000 filed under CommonClassA and a second member; VNME 0001140361-26-010592 label form
    label = 'Class A ordinary shares, $0.0001 par value; 17,250,000 shares subject to possible redemption at $10.00 per share'
    twice = _cpv() + '~4|20|TemporaryEquitySharesOutstanding|x|ClassOfStock=OrdinarySharesSubjectToPossibleRedemptionShares;|17250000.0000'
    r = resolve_bs.shares(_filing(face=label, cpv=twice), {}, {})
    assert r['value'] == D('22368750')
    d = __import__('datetime').date(2025, 12, 31)
    sig = rc.signal_at([(d, rc.SHARES_TAG, SEG % 'A', D('17250000')),
                        (d, rc.SHARES_TAG, 'ClassOfStock=OrdinarySharesSubjectToPossibleRedemptionShares;', D('17250000'))], '6770', d)
    assert sig.shares == D('17250000')

    undimensioned = _cpv().replace(f'|{SEG % "A"}|17250000.0000', '||17250000.0000')
    assert resolve_bs.shares(_filing(cpv=undimensioned), {}, {})['value'] == D('22368750')
    # a permanent class that already holds them under another member gets nothing added (0001829126-26-012403)
    whole = _cpv('22000000')
    assert resolve_bs.shares(_filing(cpv=whole.replace(SEG % 'A', 'ClassOfStock=OrdinaryShares;', 2).replace(
        'ClassOfStock=OrdinaryShares;|17250000', (SEG % 'A') + '|17250000')), {}, {})['value'] == D('26312500')
