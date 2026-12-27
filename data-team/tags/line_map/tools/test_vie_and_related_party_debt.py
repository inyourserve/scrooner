"""X238: consolidated VIE and securitization non-recourse debt is IN total_debt, with a badge naming the line (doc 02, Dhairya ruling
2026-12-26). X239: a custom 'note payable' line to a related party is a borrowing. Fixtures are the balance sheets of the filings,
trimmed: NREF 0001437749-22-004658 (VIE bonds tagged only with a member), 0000721748-17-000095 (notes to affiliates; the filing's
debt note totals 1,800,928), InnSuites 0001493152-26-029173 (member-only related-party line), TRN 2019 (printed total of recourse
and member-only non-recourse debt)."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt, resolve_all
from scrooner_pipeline.metrics import registry as reg

FX = json.load(open(os.path.join(HERE, 'fixture_vie_related.json')))


def _col(t, date, **change):
    f = dict(FX[t], **change)
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['period_end'] == date)


def test_nref_vie_bonds_are_debt_and_badged():
    r = _col('NREF', '2021-12-31')   # 786,226 + 168,325 + 32,176 + VIE bonds 6,726,272 thousand; repo borrowings excluded
    assert D(r['value']) == D('7712999000')
    assert 'BondsPayableFairValueDisclosure[ConsolidatedEntities=VariableInterestEntityPrimaryBeneficiary]' in r['tags']
    assert r['flags'] == 'perimeter:includes Bonds payable held in variable interest entities%2C at fair value'


def test_the_badge_reaches_the_cell():
    r = _col('NREF', '2021-12-31')
    row = dict(decision=r['status'], flags=r['flags'], nodes=r['parts'])
    for sector in ('general', 'equity_reit', 'bdc'):
        assert reg.badge_for('total_debt', sector, row) == 'perimeter:includes Bonds payable held in variable interest entities, at fair value'
    assert reg.badge_for('total_debt', 'general', dict(row, flags='')).startswith('derived:sum(')
    assert reg.badge_for('total_debt', 'general', dict(row, flags='perimeter:a reader note')).startswith('derived:sum(')


def test_the_badge_follows_the_column_the_value_comes_from(monkeypatch):
    monkeypatch.setattr(resolve_all, 'EXT', {})
    row = dict(accession='own', data_point='total_debt', ticker='T', period_end='d', status='not_presented', flags='', value='')
    nxt = dict(ticker='T', period_end='d', status='mapped', value='5', tags='X', accession='next', parts='X=5', flags='x; perimeter:includes X')
    out = resolve_all.fill_printed_zero_and_comparative([row], {('next', 'comparative'): nxt})
    assert out[0]['flags'] == 'comparative_fill;perimeter:includes X'


def test_vie_labels_that_are_not_borrowings():
    for lb in ('Liabilities of consolidated variable interest entities', 'Other current liabilities of consolidated VIEs',
               'Regulatory liabilities of VIEs', 'Liabilities of Consolidated Funds - Payable for securities purchased',
               'Nonrecourse mortgages secured by inventory, net of debt issuance costs', 'Long-term debt (includes VIE debt of $5)',
               'Deferred revenue of securitization notes', 'Accrued interest on securitization debt'):
        assert not total_debt.vie_debt(lb), lb
    for lb in ('CLO loan obligations, at fair value', 'Securitization facility', 'Non-recourse debt'):
        assert total_debt.vie_debt(lb), lb


def test_notes_to_affiliates_tie_to_the_filings_total_debt():
    r = _col('NOTE721748', '2015-04-30')   # served 634,068
    assert D(r['value']) == D('1800928')
    assert 'SecuredNotePayableToRelatedPartyNonCurrent' in r['tags'] and 'LongtermUnsecuredRelatedPartyNotePayable' in r['tags']


def test_innsuites_member_only_related_party_note():
    assert D(_col('INN', '2025-01-31')['value']) == D('10665671')


def test_trn_printed_total_is_not_added_to_recourse_and_non_recourse():
    r = _col('TRN', '2019-12-31')   # 5,404.7M counted recourse debt twice
    assert D(r['value']) == D('4881900000') and r['tags'] == 'RecourseAndNonRecourseDebtAndCapitalLeaseObligations'


def test_member_only_vie_line_whose_label_names_no_plain_debt_word():
    r = _col('CLO', '2023-12-31')   # 'Collateralized loan obligations notes, at fair value ...' 1,332M, only under the VIE member
    assert 'CollateralizedFinancingsConsolidatedInvestmentEntities[ConsolidatedEntities=VariableInterestEntityPrimaryBeneficiary]=1332000000' in r['parts']
    assert D(r['value']) == D('3430000000') and r['flags'].startswith('perimeter:includes Collateralized loan obligations notes')


def test_ilmn_build_to_suit_lease_liability_is_debt_and_badged():
    r = _col('ILMN', '2016-12-31')   # 1,250 + 1,047,805 + build-to-suit 222,734 (thousands); served without the 222,734
    assert D(r['value']) == D('1271789000') and 'BuildToSuitLeaseLiability' in r['tags']
    assert r['flags'] == 'perimeter:includes Build-to-suit lease liability'


def test_the_same_line_labelled_a_plain_lease_liability_stays_out(monkeypatch):
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {})   # the face prints the edited label too
    lines = FX['ILMN']['lines'].replace('Build-to-suit lease liability', 'Lease liability')
    r = _col('ILMN', '2016-12-31', lines=lines)
    assert D(r['value']) == D('1049055000') and 'perimeter' not in r['flags']


def test_operating_or_deferred_build_to_suit_lines_are_not_debt():
    for lb in ('Operating lease liabilities, including build-to-suit', 'Deferred rent on build-to-suit leases', 'Operating lease liability'):
        assert not total_debt.bts_slb_debt(lb), lb


def test_gix_sponsor_loan_under_a_custom_element_is_debt_and_badged():
    r = _col('GIX', '2025-12-31')   # 0% sponsor promissory note, face 'Related party loan', gix_RelatedPartyLoan
    assert D(r['value']) == D('100000') and r['tags'] == 'RelatedPartyLoan'
    assert r['flags'] == 'perimeter:includes Related party loan'
    row = dict(decision=r['status'], flags=r['flags'], nodes=r['parts'])
    assert reg.badge_for('total_debt', 'general', row) == 'perimeter:includes Related party loan'


def test_hcic_member_only_sponsor_note_is_debt_and_badged():
    r = _col('HCIC', '2025-12-31')   # NotesPayableCurrent only under the Related Party member
    assert D(r['value']) == D('16000') and r['flags'] == 'perimeter:includes Promissory note - related party'


def test_an_interest_free_label_does_not_drop_a_related_party_note():
    lines = FX['GIX']['lines'].replace('Related party loan', 'Non-interest bearing loan from sponsor')
    assert D(_col('GIX', '2025-12-31', lines=lines)['value']) == D('100000')


def test_related_party_lines_without_a_note_or_loan_stay_out():
    for lb in ('Due to related party', 'Advances from related party', 'Accounts payable - related party', 'Accrued expenses - related party',
               'Accrued interest on related party loan', 'Interest payable - sponsor notes', 'Due to affiliate (Note 5)',
               'Due to related party - see Note 4', 'Loan from non-related party', 'Notes receivable - related party'):
        assert not total_debt.related_note(dict(lb=lb, tag='X')), lb
    for lb in ('Promissory note \u2013 Sponsor', 'Working capital loan - related party', 'Loans from director', 'Note payable (related party)'):
        assert total_debt.related_note(dict(lb=lb, tag='X')), lb


def test_member_only_sponsor_note_under_an_element_outside_the_debt_list():
    f = FX['HCIC']
    r = _col('HCIC', '2025-12-31', lines=f['lines'].replace('NotesPayableCurrent', 'SponsorPromissoryNote'),
             dims=f['dims'].replace('NotesPayableCurrent', 'SponsorPromissoryNote'))
    assert D(r['value']) == D('16000') and r['flags'] == 'perimeter:includes Promissory note - related party'


def _amp(loc, date='2021-12-31'):
    f = FX['AMP']
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {f['a']: loc})
    return next(r for r in rows if r['period_end'] == date)


def test_amp_member_only_long_term_debt_with_consolidated_vie_debt():
    r = _amp('in')   # served 240. 200 + 2,832 + 2,164 (millions); finance lease 40 inside Long-term debt (ExtensibleList)
    assert D(r['value']) == D('5196000000') and r['accession'] == '0000820027-22-000016'
    assert [p.split('=')[-1].split(' ')[0] for p in r['parts'].split('; ')] == ['200000000.0000', '2832000000.0000', '2164000000.0000']
    assert r['flags'].split('; ')[-1] == 'perimeter:includes Long-term debt of consolidated variable interest entities'
    row = dict(decision=r['status'], flags=r['flags'], nodes=r['parts'])
    assert reg.badge_for('total_debt', 'broker_am', row) == 'perimeter:includes Long-term debt of consolidated variable interest entities'
    # the comparative column of the same filing is summed from its own values only
    assert D(_amp('in', '2020-12-31')['value']) == D('4944000000')   # 200 + 2,831 + 1,913


def test_the_part_excluding_vies_is_not_badged_as_vie_debt():
    assert total_debt.badge_name('Long-term debt', 'LongTermDebt[ConsolidatedEntities=ConsolidatedEntityExcludingVariableInterestEntitiesVIE]') is None
