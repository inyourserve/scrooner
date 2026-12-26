"""Ruling 2026-12-26: redeemable Class A shares the face prints on their own temporary-equity line are temporary equity outside
stockholders' equity, and are still shares outstanding of an economic class (registry: all economic classes).

Fixture, FILING-CHECKED 2026-12-26: Crown Reserve Acquisition Corp. I (CRAC, CIK 2070887) 10-K for 2025-12-31, accession
0001213900-26-035701. R3.htm (balance sheet): 'Class A ordinary shares subject to possible redemption, 17,250,000 shares at
redemption value of $10.00 per share | 173,403,838' between total liabilities and 'Shareholders' deficit'; 'Total shareholders'
deficit | (1,372,651)' excludes it. R4.htm (parenthetical): Class A shares subject to possible redemption 17,250,000; Class A
issued and outstanding 806,250; Class B 4,312,500."""
import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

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


def test_redeemable_preferred_and_noncontrolling_interest_are_never_added():
    # no blank-check signal is involved: the face structure alone decides
    for label, tag, member in (
            ('Redeemable convertible preferred stock, subject to possible redemption', 'TemporaryEquityCarryingAmountAttributableToParent', 'SeriesAPreferredStock'),
            ('Redeemable noncontrolling interests', 'RedeemableNoncontrollingInterestEquityCarryingAmount', 'NoncontrollingInterest'),
            ('Series A redeemable preferred stock', 'TemporaryEquityCarryingAmountAttributableToParent', None)):
        seg = f'ClassOfStock={member};' if member else ''
        f = dict(cik='1', cpv=f'3|9|TemporaryEquitySharesOutstanding|x|{seg}|900~3|12|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassA;|5000',
                 lines=f'BS|2|10|{tag}|0|0||{label}|1000')
        assert resolve_bs.shares(f, {}, {})['value'] == D('5000'), label
        assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('5000')}, {})['value'] == D('5000'), label


def test_an_undimensioned_count_beside_a_preferred_line_is_not_read_as_common():
    f = _filing(cpv=_cpv().replace(f'|{SEG % "A"}|17250000.0000', '||17250000.0000'))
    f['lines'] += '~BS|3|15|TemporaryEquityCarryingAmountAttributableToParent|0|0||Redeemable convertible preferred stock|5.0000'
    assert resolve_bs.shares(f, {}, {})['value'] == D('5118750')


def test_an_undimensioned_permanent_count_takes_the_redeemable_line_too():
    # FILING-CHECKED 2026-12-26: MMTX 10-K 0001493152-26-006447 R2/R3: 'Ordinary share subject to possible redemption ...
    # 6,900,000 shares issued and outstanding' above 'Ordinary Shares ... 1,928,100 issued and outstanding'; SIC 7371
    f = dict(cik='2077033', cpv='3|8|TemporaryEquitySharesOutstanding|Temporary stock, shares outstanding||6900000.0000',
             lines='BS|2|11|TemporaryEquityCarryingAmountAttributableToParent|0|0||Ordinary share subject to possible redemption, $0.0001 par value; 550,000,000 shares authorized; 6,900,000 shares issued and outstanding, at redemption value of $10.07|69471486.0000')
    r = resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('1928100')}, {})
    assert r['value'] == D('8828100')
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('8828100')}, {})['value'] == D('8828100')


def test_a_tagged_count_the_face_line_does_not_print_is_not_added():
    # 0001493152-23-010393: the line prints '1,893,113 and 11,500,000 shares'; the undimensioned fact says 5,733,920
    f = _filing(cpv=_cpv().replace('17250000.0000', '5733920.0000'))
    assert resolve_bs.shares(f, {}, {})['value'] == D('5118750')
    # a second member with a count of its own that the line does not print is left out; the printed one stays
    extra = _cpv() + '~4|20|TemporaryEquitySharesOutstanding|x|ClassOfStock=OrdinaryShares;|258933000.0000'
    assert resolve_bs.shares(_filing(cpv=extra), {}, {})['value'] == D('22368750')
    # issued and outstanding disagree in the same column (0001493152-23-010393: 1,893,113 issued, 5,733,920 outstanding)
    both = _cpv() + f'~4|19|TemporaryEquitySharesIssued|x|{SEG % "A"}|1893113.0000'
    assert resolve_bs.shares(_filing(cpv=both), {}, {})['value'] == D('5118750')


def test_a_stale_printed_count_and_an_undimensioned_count_that_is_not_the_permanent_one_add_nothing():
    # 0001829126-26-002021 R2: prints 6,900,000 shares beside 23,827,149 at $11.22 (about 2.1 million)
    stale = _filing(face='Class A ordinary shares subject to possible redemption; 17,250,000 shares at redemption value of $11.22')
    stale['lines'] = stale['lines'].replace('173403838.0000', '23827149.0000')
    assert resolve_bs.shares(stale, {}, {})['value'] == D('5118750')
    # 0001410578-23-000698: the undimensioned 2,383,053 does not add up from the classes beside it
    notes = {'CommonStockSharesOutstanding': D('2383053')}
    assert resolve_bs.shares(_filing(), notes, {})['value'] == D('2383053')


def test_class_facts_under_the_common_stock_equity_column_are_read():
    # FILING-CHECKED 2026-12-26: AEXA 10-K 0001193125-26-130528 R3 (49,460,714 = 34,500,000 + 175,000 + 14,785,714): every
    # permanent class fact carries ClassOfStock AND EquityComponents=CommonStock
    seg = 'ClassOfStock=CommonClass%s;EquityComponents=CommonStock;'
    cpv = '~'.join([
        '3|13|TemporaryEquitySharesOutstanding|x|ClassOfStock=CommonClassA;|34500000.0000',
        '3|13|TemporaryEquitySharesOutstanding|x|EquityComponents=CommonStock;|34500000.0000',
        f'3|21|CommonStockSharesOutstanding|x|{seg % "A"}|175000.0000',
        f'3|21|CommonStockSharesOutstanding|x|{seg % "B"}|14785714.0000',
        f'3|21|CommonStockSharesOutstanding|x|{seg % "B"}|14785714.0000',
    ])
    f = dict(cik='2079173', cpv=cpv, lines='BS|2|25|TemporaryEquityAggregateAmountOfRedemptionRequirement|0|0||Class A ordinary shares '
             'subject to possible redemption, $0.0001 par value; 34,500,000 shares at redemption value of approximately $10.10 per share|348366162.0000')
    r = resolve_bs.shares(f, {}, {})
    assert (r['status'], r['value']) == ('component_sum', D('49460714'))


MKLY_A_INCLUDING = 'ClassOfStock=ClassAOrdinarySharesIncludingSubjectToPossibleRedemption;'


def _mkly(temp=True):
    # FILING-CHECKED 2026-12-26: MKLY 10-K 0001213900-26-021733 R4: 17,250,000 redeemable, 551,250 Class A, 6,543,103 Class B;
    # the filing also tags 17,801,250 (= Class A + redeemable) under an 'IncludingSubjectToPossibleRedemption' member
    cpv = [f'4|18|CommonStockSharesOutstanding|x|{SEG % "B"}|6543103.0000', f'4|18|CommonStockSharesOutstanding|x|{MKLY_A_INCLUDING}|17801250.0000',
           f'4|18|CommonStockSharesOutstanding|x|{SEG % "A"}|551250.0000']
    if temp:
        cpv.append(f'4|9|TemporaryEquitySharesOutstanding|x|{SEG % "A"}|17250000.0000')
    return dict(cik='2067592', cpv='~'.join(cpv), lines='BS|3|31|TemporaryEquityCarryingAmountAttributableToParent|0|0||'
                'Class A ordinary shares subject to possible redemption|175137749.0000')


def test_a_member_that_already_includes_a_class_is_never_added_on_top_of_it():
    r = resolve_bs.shares(_mkly(), {}, {})
    assert r['value'] == D('24344353')   # 24,895,603 counted Class A's 551,250 twice
    assert resolve_bs.shares(_mkly(temp=False), {}, {})['value'] == D('24344353')


def _labelled(label, a, b, extra=(), line_tag='TemporaryEquityCarryingAmountAttributableToParent', value='414000000.0000'):
    cpv = [f'4|20|CommonStockSharesOutstanding|x|{SEG % "B"}|{b}', f'4|20|CommonStockSharesOutstanding|x|{SEG % "A"}|{a}', *extra]
    return dict(cik='2074973', cpv='~'.join(cpv), lines=f'BS|3|23|{line_tag}|0|0||{label}|{value}')


CCXI_LINE = 'Class A Ordinary Shares subject to possible redemption, 41,400,000 shares at redemption value of $10.00 per share'
# FILING-CHECKED (Data Verifier 2026-12-26): LWAC 10-K 0001213900-26-036692 R3 prints the count in the label; R4 mis-tags it
# as TemporaryEquitySharesAuthorized. 30,075,000 = 606,250 + 7,906,250 + 21,562,500
LWAC_LINE = 'Class A ordinary shares subject to possible redemption, 21,562,500 shares at redemption value of $10.21 per share'


def test_the_face_label_count_is_read_with_its_page_line_and_exact_label():
    # CCXI 0001213900-26-034863: TemporaryEquitySharesIssued 41,400,000 corroborates the label
    ccxi = _labelled(CCXI_LINE, '500000', '13800000', [f'4|8|TemporaryEquitySharesIssued|x|{SEG % "A"}|41400000.0000'])
    r = resolve_bs.shares(ccxi, {}, {})
    assert r['value'] == D('55700000')
    assert 'TemporaryEquitySharesFaceLabel=41400000 [R3.htm:23]' in r['nodes'] and f'face label R3 "{CCXI_LINE}"' in r['why']
    lwac = _labelled(LWAC_LINE, '606250', '7906250', ['4|9|TemporaryEquitySharesAuthorized|x||21562500.0000'], value='220153125.0000')
    # no other count of them anywhere in the filing: the label alone is not served (Ritwik 2026-12-26)
    assert resolve_bs.shares(lwac, {}, {})['value'] == D('8512500')
    # a count tagged in a note confirms it
    r = resolve_bs.shares(dict(lwac, shn=f'TemporaryEquitySharesOutstanding|{SEG % "A"}|21562500.0000'), {}, {})
    assert r['value'] == D('30075000')
    parts = [(n.split(' [')[0].rsplit('=', 1)[0], D(n.split(' [')[0].rsplit('=', 1)[1])) for n in r['nodes'].split('; ')]
    assert rc.sum_includes_redeemable(rc.Signal('face'), r['value'], parts)


def test_no_label_count_is_added_when_it_is_ambiguous_contradicted_or_not_a_count():
    for label, extra in (
            ('Class A Ordinary Shares subject to possible redemption', ()),
            ('Class A shares subject to possible redemption, 41,400,000 shares authorized', ()),
            ('Class A ordinary shares subject to possible redemption, 1,893,113 and 11,500,000 shares', ()),
            (CCXI_LINE, [f'4|8|TemporaryEquitySharesIssued|x|{SEG % "A"}|1893113.0000'])):
        assert resolve_bs.shares(_labelled(label, '500000', '13800000', extra), {}, {})['value'] == D('14300000'), label


def test_a_total_member_stands_and_both_its_parts_are_left_out():
    # 0001104659-26-037936: NotSubject 5,749,998 + redeemable 3,076,094 = CommonClassA 8,826,092, beside 2 class B shares
    seg = 'ClassOfStock=%s;'
    cpv = '~'.join([
        f'9|9|TemporaryEquitySharesOutstanding|x|{seg % "ClassOrdinarySharesSubjectToPossibleRedemption"}|3076094',
        f'9|18|CommonStockSharesOutstanding|x|{seg % "ClassOrdinarySharesNotSubjectToPossibleRedemption"}|5749998',
        f'9|18|CommonStockSharesOutstanding|x|{seg % "CommonClassA"}|8826092',
        f'9|18|CommonStockSharesOutstanding|x|{seg % "CommonClassB"}|2'])
    f = dict(cik='1', cpv=cpv, lines='BS|2|9|TemporaryEquityCarryingAmountAttributableToParent|0|0||Class A ordinary shares subject to possible redemption|3.0')
    assert resolve_bs.shares(f, {}, {})['value'] == D('8826094')


def test_the_equity_column_axis_is_read_only_when_there_is_no_plain_class_count():
    # PTON 0001639825-26-000038: the column fact is a rounded total of the two plain classes
    cpv = '~'.join([
        '9|10|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassA;|422802650',
        '9|10|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassAAndCommonClassB;EquityComponents=CommonStock;|438600000',
        '9|10|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassB;|15836724'])
    assert resolve_bs.shares(dict(cik='1639825', cpv=cpv, lines=''), {}, {})['value'] == D('438639374')


# the filer's own face labels, read from the fsn copy 2026-12-26 (population diff): repurchase or put features of non-SPACs
NOT_SPACS = [('CMRF', 'TemporaryEquityCarryingAmountAttributableToParent', '436908325'),
             ('KBSR', 'TemporaryEquityCarryingAmountAttributableToParent', '148516246'),
             ('MAA', 'TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests', '116878077'),
             ('SMA', 'TemporaryEquityCarryingAmountAttributableToParent', '55359250'),
             ('STSR', 'TemporaryEquityCarryingAmountAttributableToParent', '13090919')]


@pytest.mark.parametrize('ticker, tag, own', NOT_SPACS)
def test_a_redeemable_label_alone_adds_nothing_and_holds_nothing(ticker, tag, own):
    face = [(tag, 'Redeemable common stock')]
    cpv = f'3|9|TemporaryEquitySharesOutstanding|x|ClassOfStock=CommonClassA;|1000~3|12|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassA;|{own}'
    f = dict(cik='1', cpv=cpv, lines=f'BS|2|10|{tag}|0|0||Redeemable common stock|5000.0')
    assert resolve_bs.shares(f, {}, {})['value'] == D(own), ticker
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D(own)}, {})['value'] == D(own), ticker
    d = date(2025, 12, 31)
    assert rc.redeemable_face_lines(face) == []
    assert rc.face_signals([('a', d, *face[0])], []) == {}
    # tagged count and printed total agree that the company's own count already holds them: nothing is held
    facts = [('a', d, rc.SHARES_TAG, '', D('1000')), ('a', d, 'CommonStockSharesOutstanding', '', D(own))]
    signal = rc.face_signals([('a', d, *face[0])], facts)[('a', d)]
    assert not rc.is_short(signal, D(own), [('CommonStockSharesOutstanding', D(own))])


@pytest.mark.parametrize('ticker, own, amount', [('CMRF', '436908325', '160488000'), ('STSR', '13090919', '5350610'),
                                                 ('KBSR', '148516246', '0'), ('SMA', '55359250', '0.0000')])
def test_a_dollar_only_or_zero_redeemable_line_serves_the_companys_own_count(ticker, own, amount):
    # no share count anywhere for the line: nothing is added and nothing is held
    tag = 'TemporaryEquityCarryingAmountAttributableToParent'
    f = dict(cik='1', cpv=f'3|12|CommonStockSharesOutstanding|x||{own}', lines=f'BS|2|10|{tag}|0|0||Redeemable common stock|{amount}')
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D(own)}, {})['value'] == D(own), ticker
    d = date(2025, 12, 31)
    facts = [('a', d, 'CommonStockSharesOutstanding', '', D(own))]
    assert rc.face_signals([('a', d, tag, 'Redeemable common stock')], facts) == {}


@pytest.mark.parametrize('zero', ['0', '0.0000'])
def test_a_zero_line_adds_nothing_even_under_the_spac_label_and_a_tagged_count(zero):
    f = _filing()
    f['lines'] = f['lines'].replace('173403838.0000', zero)
    assert resolve_bs.shares(f, {}, {})['value'] == D('5118750')
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('5118750')}, {})['value'] == D('5118750')
    # the same line with an amount is the SPAC case and still adds
    assert resolve_bs.shares(_filing(), {}, {})['value'] == D('22368750')


def test_the_structure_that_shows_exclusion_still_adds_and_holds():
    d = date(2025, 12, 31)
    bare = 'Class A ordinary shares, 17,250,000 shares at redemption value of $10.00 per share'
    says = 'Class A ordinary shares, 806,250 shares issued (excluding 17,250,000 shares subject to possible redemption)'
    tag = 'TemporaryEquityCarryingAmountAttributableToParent'
    # the equity line says the count excludes them (no 'subject to' on the temporary-equity line itself)
    assert rc.redeemable_face_lines([(tag, bare), ('CommonStockValue', says)]) == [0]
    assert rc.redeemable_face_lines([(tag, bare)]) == []
    assert rc.redeemable_face_lines([(tag, FACE)], ['806,250 shares issued, including 17,250,000 shares subject to possible redemption']) == []
    # a printed count equal to shown + redeemable proves the shown one short
    facts = [('a', d, rc.SHARES_TAG, '', D('17250000')), ('a', d, 'CommonStockSharesOutstanding', '', D('22368750'))]
    signal = rc.face_signals([('a', d, tag, bare)], facts)[('a', d)]
    assert rc.is_short(signal, D('5118750'), [('CommonStockSharesOutstanding', D('5118750'))])
    assert not rc.is_short(signal, D('22368750'), [('CommonStockSharesOutstanding', D('22368750'))])


# FILING-CHECKED (Data Verifier 2026-12-26): RMNI 2015 (GP Investments Acquisition) 10-K 0001144204-16-090669. R2 temporary
# equity label prints 16,250,688; the equity line's "excluding", CommonStockOtherSharesOutstanding, the note and the cover
# print 16,242,250; 21,562,500 = 5,320,250 + 16,242,250
RMNI_TEMP = 'Ordinary shares subject to possible redemption, 16,250,688 shares at redemption value'
RMNI_EQUITY = ('Ordinary shares, $0.0001 par value; 400,000,000 shares authorized; 5,320,250 shares issued and outstanding '
               '(excluding 16,242,250 shares subject to possible redemption)')


def _rmni(equity=RMNI_EQUITY, shn='TemporaryEquitySharesOutstanding||16242250.0000~CommonStockOtherSharesOutstanding||16242250.0000'):
    return dict(cik='1644406', shn=shn,
                lines=f'BS|2|15|TemporaryEquityCarryingAmountAttributableToParent|0|0||{RMNI_TEMP}|162496183.0000'
                      f'~BS|2|18|CommonStockValue|0|0||{equity}|532.0000')


def test_a_contradicted_label_count_is_never_served_and_two_sources_give_the_count():
    r = resolve_bs.shares(_rmni(), {'CommonStockSharesOutstanding': D('5320250')}, {})
    assert r['value'] == D('21562500')
    assert 'TemporaryEquitySharesFaceLabel=16242250 [R2.htm:18]' in r['nodes']   # cites the equity line that prints it


@pytest.mark.parametrize('equity, shn', [
    (RMNI_EQUITY, ''),                                                                  # the equity line alone
    ('Ordinary shares, 5,320,250 shares issued and outstanding', 'CommonStockOtherSharesOutstanding||16242250.0000'),
])
def test_a_one_source_disagreement_holds(equity, shn):
    f = _rmni(equity, shn)
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('5320250')}, {})['value'] == D('5320250')
    d = date(2015, 12, 31)
    face = [('a', d, x.split('|')[3], x.split('|')[7], 2) for x in f['lines'].split('~')]
    facts = [('a', d, *(s.split('|')[0], s.split('|')[1], D(s.split('|')[2]))) for s in shn.split('~') if s]
    signal = rc.face_signals(face, facts, [('a', equity)] if 'excluding' in equity else [])[('a', d)]
    assert signal.disagrees
    assert rc.is_short(signal, D('5320250'), [('CommonStockSharesOutstanding', D('5320250'))])


def test_a_source_that_prints_the_total_of_all_shares_supports_the_label_count():
    # 0001213900-22-015818: CommonStockOtherSharesOutstanding tags 21,562,500 = 4,312,500 permanent + 17,250,000 redeemable
    f = _rmni(shn='CommonStockOtherSharesOutstanding||21562500')
    f['lines'] = f['lines'].replace('16,250,688', '16,242,250')
    r = resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('5320250')}, {})
    assert r['value'] == D('21562500') and 'TemporaryEquitySharesFaceLabel=16242250 [R2.htm:15]' in r['nodes']


# Each FILING-CHECKED 2026-12-26 on R2/R3: the label count, the equity line says it, and one unrelated number beside it
@pytest.mark.parametrize('label_count, permanent, other', [
    ('18,975,000', '5193750', 'TemporaryEquitySharesIssued||450000'),      # PFSA 0001213900-22-013308
    ('4,600,000', '1511000', 'TemporaryEquitySharesIssued||4145444'),      # DFNS 0001213900-21-052513
    ('8,625,000', '3006250', 'CommonStockOtherSharesOutstanding||2000000'),  # EONR 0001213900-23-025590
])
def test_one_agreeing_source_serves_the_label_beside_a_lone_other_number(label_count, permanent, other):
    f = _rmni(f'Common stock, {int(permanent):,} shares issued and outstanding (excluding {label_count} shares subject to possible redemption)', other)
    f['lines'] = f['lines'].replace('16,250,688', label_count).replace('162496183.0000', '10.0')
    total = D(permanent) + D(label_count.replace(',', ''))
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D(permanent)}, {})['value'] == total


def test_two_sources_on_another_count_still_beat_one_on_the_label():
    # CTOR 0001493152-24-014850: the equity line still says 6,600,000; two tags say 2,341,000 are left
    f = _rmni('Common stock (excluding 6,600,000 shares subject to possible redemption)',
              'TemporaryEquitySharesIssued||2341000~TemporaryEquitySharesOutstanding||2341000')
    f['lines'] = f['lines'].replace('16,250,688', '6,600,000')
    assert resolve_bs.shares(f, {'CommonStockSharesOutstanding': D('2341000')}, {})['value'] == D('2341000')


def test_nothing_is_added_beside_a_permanent_member_named_redeemable():
    # COCH 0001104659-22-041094 R3: class B 10,625,000; an extra 'CommonStockSubjectToRedemption' 7,187,500 member
    cpv = ('3|9|CommonStockSharesOutstanding|x|ClassOfStock=CommonClassB;|10625000~'
           '3|9|CommonStockSharesOutstanding|x|ClassOfStock=CommonStockSubjectToRedemption;|7187500')
    f = dict(cik='1', cpv=cpv, shn='TemporaryEquitySharesOutstanding||42500000',
             lines='BS|2|9|TemporaryEquityCarryingAmountAttributableToParent|0|0||Class A common stock, 42,500,000 shares '
                   'subject to possible redemption|425000000')
    assert resolve_bs.shares(f, {}, {})['value'] == D('17812500')   # short of the tagged 42,500,000, so the display hold stands
