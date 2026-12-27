"""The debt gate judges only the registrant's own consolidated facts (Dhairya ruling 2026-12-26). Fixtures are the filers' own
balance sheets with their instant facts in extract.sql's `facts` format (dimensioned records carry the segments)."""
import json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import face_caption  # noqa: E402
import total_debt
from scrooner_pipeline.metrics.registry import badge_for

FX = json.load(open(os.path.join(HERE, 'fixture_debt_primary_facts.json')))


def _own(f):
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == 'own')


@pytest.mark.parametrize(('name', 'total'), [
    ('CMCSA', '107383000000'),   # co-registrant-only NBCUniversal line; collateralized obligation 5,166 is IN
    ('ETR', '14030109000'),      # subsidiaries' short-term borrowings
    ('REG', '1642420000'),       # face figures tagged for ParentCompany and PartnershipInterest alike
    ('RE', '638364000'),         # senior notes tagged under two dimensions
    ('PPL', '14228000000'),      # zero and subsidiary facts
    ('LW', '2737400000'),        # zero two-dimension facts behind a printed dash
    ('AVAV', '161000'),          # dashed face lease caption, capital lease in the note
    ('WTRG_2024', '7697730000'),   # revolver 'Loans payable' below the capitalization captions
    ('WTRG_2019', '3074102000'),
    ('IVZ_2024', '7091500000'),  # debt 890.6 + the CIP debt part 6,200.9 of 6,853.1
    ('IVZ_2025', '9377800000'),  # debt 1,825.1 + the CIP debt part 7,552.7 of 8,967.6
])
def test_filing_total(name, total):
    r = _own(FX[name])
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_ivz_cip_debt_part_is_badged_and_the_combined_line_is_never_claimed():
    r = _own(FX['IVZ_2024'])
    assert 'perimeter:includes debt part of Debt and other liabilities of CIP' in r['flags']
    assert '6853100000' not in r['parts']


def test_ivz_cip_line_without_a_split_is_held():
    f = dict(FX['IVZ_2024'])
    f['facts'] = '~'.join(x for x in f['facts'].split('~') if 'ConsolidatedEntities=' not in x)
    r = _own(f)
    assert not r['value'] and 'cip_combined_line_unsplit' in r['flags']


def test_only_a_consolidated_single_member_figure_hides_a_line():
    raw = ('A|2020-12-31||Sub|LegalEntity=Sub;|5~B|2020-12-31|||DebtInstrument=X;|5~C|2020-12-31|||DebtInstrument=X;LongtermDebtType=Y;|0'
           '~E|2020-12-31|||DebtInstrument=X;LongtermDebtType=Y;|7~F|2020-12-31|||DebtInstrument=X;|0')
    hidden, values, taken, _ = total_debt.all_facts_of(raw)
    assert {t for t, _ in hidden} == {'B'} and not values and {t: v for (t, _), v in taken.items()} == {'E': D(7)}


def test_a_line_printed_by_segment_only_is_held_never_served_short():
    raw = ('D|2021-12-31|||BusinessSegments=CompanyExcludingFordCredit;ConsolidationItems=OperatingSegments;|3175'
           '~D|2021-12-31|||BusinessSegments=FordCredit;ConsolidationItems=OperatingSegments;|46517'
           '~V|2021-12-31|||ConsolidatedEntities=VariableInterestEntityPrimaryBeneficiary;|9'
           '~T|2021-12-31|||DebtInstrument=X;LongtermDebtType=Y;|1~T|2021-12-31|||DebtInstrument=Z;LongtermDebtType=Y;|2')
    hidden, _, taken, _ = total_debt.all_facts_of(raw)
    assert {t for t, _ in hidden} == {'D', 'V', 'T'} and not taken


def test_ford_segment_splits_are_summed_when_they_tie_to_a_printed_total_and_badged():
    r = _own(FX['F_2021'])   # 0000037996-22-000013: 3,175 + 46,517 (current) + 17,200 + 71,200 (long-term), millions
    assert D(r['value']) == D('138092000000'), (r['value'], r['flags'])
    assert 'perimeter:includes sum of segments of ' in r['flags']
    assert badge_for('total_debt', 'general', dict(decision='component_sum', flags=r['flags'])).startswith(
        'perimeter:includes sum of segments of ')


@pytest.mark.parametrize('name', [
    'F_2014',   # only one sector's figure stands for the line
])
def test_ford_segment_splits_that_do_not_tie_are_held(name):
    r = _own(FX[name])
    assert not r['value'] and 'debt_segment_split_untied' in r['flags'], (r['value'], r['flags'])


def test_segment_splits_with_no_printed_total_to_tie_to_are_held():
    r = _own(dict(FX['F_2021'], calc=''))
    assert not r['value'] and 'debt_segment_split_untied' in r['flags'], (r['value'], r['flags'])


def test_segment_lines_the_statement_presents_stand_as_printed():
    f = dict(FX['F_2021'], calc='')   # no total to tie to, but the statement itself presents the two segments (PACCAR, Lennar)
    members = ('CompanyExcludingFordCredit', 'FordCredit')
    f['lines'] += ''.join(f'~BS|6|{34 + i}|{m}Member|0|0|label|{m}|' for i, m in enumerate(members))
    f['dims'] = '~'.join(f'{x[0]}|{x[1]}|{x[5]}|BusinessSegments={m}' for m in members
                         for x in (s.split('|') for s in f['facts'].split('~'))
                         if len(x) == 6 and x[4] == f'BusinessSegments={m};ConsolidationItems=OperatingSegments;')
    r = _own(f)
    assert D(r['value']) == D('138092000000'), (r['value'], r['flags'])


def test_paccar_segment_lines_with_no_printed_total_are_derived_from_their_cited_parts():
    r = _own(FX['PCAR_2023'])   # 0000950170-24-017900: Financial Services 'Commercial paper and bank loans' and 'Term notes'
    assert r['status'] == 'component_sum' and D(r['value']) == D('14236900000'), (r['value'], r['flags'])
    for part in ('CommercialPaperAndBankLoans[BusinessSegments=FinancialServices]=5609900000',
                 'NotesPayable[BusinessSegments=FinancialServices]=8624600000', 'FinanceLeaseLiability=2400000'):
        assert part in r['parts']
    assert r['r_pages'].count('BS R') == 2 and 'sum of segments' not in r['flags']
    badge = badge_for('total_debt', 'general', dict(decision=r['status'], flags=r['flags']))
    assert badge == 'derived:sum(printed debt lines)+finance_leases'


def test_group_columns_are_summed_never_read_as_a_printed_dash():
    from scrooner_pipeline.metrics import registry
    r = _own(FX['TXT16'])   # Textron FY2016: Manufacturing group 2,777M + Finance group 903M, no consolidated debt figure
    assert r['value'] and D(r['value']) == D('3680000000'), (r['value'], r['flags'], r['parts'])
    assert r['status'] == 'component_sum'
    assert 'DebtAndCapitalLeaseObligations[LegalEntity=SegmentManufacturingGroup]=2777000000' in r['parts']
    assert 'DebtAndCapitalLeaseObligations[LegalEntity=SegmentFinanceGroup]=903000000' in r['parts']
    badge = registry.badge_for('total_debt', 'general', dict(decision=r['status'], flags=r['flags']))
    assert badge.startswith('derived:sum('), badge


def test_group_columns_that_do_not_add_up_to_total_liabilities_are_held_not_zero():
    f = dict(FX['TXT16'])
    f['facts'] = f['facts'].replace('LegalEntity=SegmentFinanceGroup;|1123000000', 'LegalEntity=SegmentFinanceGroup;|5000000000')
    r = _own(f)
    assert r['value'] == '' and r['flags'].endswith('debt_line_without_value'), (r['value'], r['flags'])


# Dhairya 2026-12-27: repos are never debt; 0 beside them is served only when the face liabilities are fully enumerated
# and no other line with a figure borrows (NBHC FY2020: deposits, repos 22,897, a blank FHLB line, other liabilities).
def _nbhc(old='', new=''):
    f = dict(FX['NBHC20'])
    assert old in f['lines']
    f['lines'] = f['lines'].replace(old, new)
    return _own(f)


def test_nbhc_zero_beside_repos_is_derived_and_badged():
    r = _nbhc()
    assert (r['value'], r['status']) == ('0', 'mapped'), (r['value'], r['flags'])
    assert badge_for('total_debt', 'bank', {'decision': r['status'], 'flags': r['flags']}) \
        == 'derived:zero_balance:excludes repurchase agreements'


@pytest.mark.parametrize(('old', 'new'), [
    # a liability of the total is not on the face: the lines no longer tie to total liabilities
    ('BS|2|27|OtherLiabilities|0|0|terseLabel|Other liabilities|140130000.0000~', ''),
    # the lines tie but one more of them borrows
    ('|Other liabilities|', '|Other borrowings|'),
    # the repo line also holds borrowings
    ('|Securities sold under agreements to repurchase|', '|Securities sold under agreements to repurchase and other borrowings|'),
])
def test_nbhc_shape_without_structural_proof_stays_held(old, new, monkeypatch):
    if old == '|Other liabilities|':
        monkeypatch.setitem(total_debt.PRINTED_CAPTION, (FX['NBHC20']['a'], 'OtherLiabilities'), dict(row='9:9', printed_caption='Other borrowings', header=''))
    r = _nbhc(old, new)
    if 'borrowings|' in new and old == '|Other liabilities|':   # a line captioned 'Other borrowings' is itself debt now: never 0
        assert r['value'] == '140130000.0000', (r['value'], r['flags'])
    else:
        assert r['value'] == '' and r['flags'].endswith('debt_line_without_value'), (r['value'], r['flags'])


# X270: CIK 1848275 tags 'Payable to customers - a related party' NotesPayableCurrent; its own cash flow statement moves it as an
# operating payable. It is never debt (doc 02 l.235); the promissory notes beside it in FY2026 are.
def _columns(name):
    f = FX[name]
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return {r['period_end']: r for r in rows}


@pytest.mark.parametrize(('name', 'end'), [('TOP25', '2025-03-31'), ('TOP26', '2025-03-31'), ('TOP26', '2026-03-31')])
def test_a_customer_payable_tagged_as_notes_is_not_debt(name, end):
    r = _columns(name)[end]
    assert 'NotesPayableCurrent' not in r['tags'], r['parts']
    assert r['value'] in ('', '637755.0000'), r['value']
    if (name, end) == ('TOP26', '2026-03-31'): assert r['value'] == '637755.0000'


def test_the_same_line_without_the_operating_cash_flow_caption_is_claimed():
    f = dict(FX['TOP26'])
    f['lines'] = '~'.join(x for x in f['lines'].split('~') if 'IncreaseDecreaseInPayablesToCustomersRelatedParty' not in x)
    r = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    assert 'NotesPayableCurrent' in next(x for x in r if x['column'] == 'own')['tags']


# X270: MannKind prints 'Midcap credit facility' as two custom lines. The FY2022 column was short by the long-term one.
def test_a_custom_credit_facility_line_is_debt():
    r = _columns('MNKD23')['2022-12-31']
    assert D(r['value']) == D('377567000'), (r['value'], r['flags'], r['parts'])
    assert 'CreditFacilityNoncurrent=39264000' in r['parts']


@pytest.mark.parametrize('lb', ['Credit facility fees', 'Accrued interest on credit facility', 'Letters of credit under credit facility'])
def test_a_line_about_a_facility_is_not_a_drawn_balance(lb):
    assert not total_debt.custom_facility(dict(lb=lb, tag='CreditFacilityOther'))


# the facility line never stands alone beside other borrowing lines: FY2021 and FY2020 are the verifier's filing-checked totals
def test_borrowing_lines_beside_a_facility_are_claimed_with_it():
    cols = _columns('MNKD21')
    assert D(cols['2021-12-31']['value']) == D('381704000'), cols['2021-12-31']['parts']
    assert D(cols['2020-12-31']['value']) == D('122235000'), cols['2020-12-31']['parts']



# X270: printed consolidated totals that were held. Dominion FY2018 'Long-Term Debt' is blank beside co-registrant columns, its
# block's claimed total ties; Ameriprise FY2017 prints member columns that complete total liabilities exactly.
@pytest.mark.parametrize(('name', 'total'), [('D18', '35175000000'), ('AMP17', '5249000000'), ('MNKD19', '118899000')])
def test_the_printed_consolidated_total_is_served(name, total):
    r = _own(FX[name])
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_a_blank_line_stays_held_when_its_block_does_not_tie():
    f = dict(FX['D18'])
    f['lines'] = f['lines'].replace('|Junior subordinated notes|3430000000', '|Junior subordinated notes|3429000000')
    assert f['lines'] != FX['D18']['lines']
    assert _own(f)['value'] == ''


def test_member_columns_stay_held_when_they_do_not_complete_liabilities():
    f = dict(FX['AMP17'])
    key = 'Deposits|2017-12-31|||ConsolidatedEntities=ConsolidatedEntityExcludingVariableInterestEntitiesVIE;|10303000000'
    assert key in f['facts']
    f['facts'] = f['facts'].replace(key, key[:-11] + '10302000000')
    assert _own(f)['value'] == ''


# Ameriprise 'Short-term borrowings' holds $50M of repurchase agreements that only the debt note itemizes (R100 / R107): the line
# less the repos is served, derived and badged; FY2019 has none. Verifier's filing-checked values.
@pytest.mark.parametrize(('name', 'end', 'total', 'netted'), [
    ('AMP17', '2017-12-31', '5249000000', True), ('AMP17', '2016-12-31', '5386000000', True),
    ('AMP18', '2018-12-31', '4761000000', True), ('AMP18', '2017-12-31', '5247000000', True),
    ('AMP19', '2019-12-31', '4926000000', False), ('AMP19', '2018-12-31', '4761000000', True),
])
def test_repos_inside_a_face_borrowings_line_are_taken_out(name, end, total, netted):
    r = _columns(name)[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])
    badge = badge_for('total_debt', 'broker_am', {'decision': r['status'], 'flags': r['flags']})
    assert ('(excludes repurchase agreements)' in badge) is netted and 'consolidated variable interest entities' in badge, badge
    assert ('=-50000000' in r['parts']) is netted


@pytest.mark.parametrize('how', ['two_amounts', 'more_than_the_line'])
def test_repos_without_one_amount_hold_the_column(how):
    f = dict(FX['AMP17'])
    key = [x for x in f['facts'].split('~') if x.startswith('ShortTermBorrowings|2017-12-31') and 'Repurchase' in x][0]
    if how == 'two_amounts':
        f['facts'] += '~' + key.replace('50000000', '60000000')
    else:
        f['facts'] = f['facts'].replace(key, key.replace('50000000', '900000000'))
    r = _own(f)
    assert r['value'] == '' and 'repos_inside_line_without_one_amount' in r['flags'], (r['value'], r['flags'])


def test_the_netted_parts_load_as_a_signed_member_claim():
    from scrooner_pipeline.common.member_facts import split_member_part
    r = _columns('AMP17')['2017-12-31']
    netted = [split_member_part(t) for t in r['tags'].split('+') if 'SecuritiesSoldUnderAgreementsToRepurchase' in t]
    assert [(x.sign, x.base) for x in netted] == [(-1, 'ShortTermBorrowings')], r['tags']
    assert netted[0].segs == ('ConsolidatedEntities=ConsolidatedEntityExcludingVariableInterestEntitiesVIE;'
                              'ShortTermDebtType=SecuritiesSoldUnderAgreementsToRepurchase;')


# repos of another view (the parent company's own, a subsidiary legal entity) are not inside the consolidated line
@pytest.mark.parametrize('seg', ['ConsolidatedEntities=ParentCompany', 'LegalEntity=SomeBankSubsidiary'])
def test_repos_of_another_view_are_not_netted(seg):
    f = dict(FX['AMP19'])
    f['facts'] += f'~ShortTermBorrowings|2019-12-31|||{seg};ShortTermDebtType=SecuritiesSoldUnderAgreementsToRepurchase;|50000000.0000'
    assert D(_own(f)['value']) == D('4926000000'), _own(f)['parts']


# verify-2: repos come out only when the note's parts, with their printed signs, add to the face line. Peoples FY2018 prints
# 'Other (4)' tagged +4,000; FY2017 ties with two kinds of repos.
@pytest.mark.parametrize(('end', 'total'), [('2017-12-31', '236611000')])
def test_repos_are_netted_only_when_the_note_parts_add_to_the_line(end, total):
    r = _columns('PEBO18')[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_repos_stay_held_when_the_parts_do_not_add_to_the_line(monkeypatch):
    monkeypatch.setattr(total_debt, 'PRINTED_SIGN', {})   # the XBRL sign alone gives 356,206 against the face 356,198
    r = _columns('PEBO18')['2018-12-31']
    assert r['value'] == '' and 'repos_inside_line_without_one_amount' in r['flags'], (r['value'], r['flags'])


# PEBO FY2018: Note 8's 'Other (4)' could hold federal funds or Discount Window advances; the MD&A itemizes the short-term borrowings
# with neither, so it is issuance cost alone (Dhairya 2026-12-27): 465,842 less repurchase agreements 51,202
def test_an_other_column_is_issuance_cost_where_the_excluded_components_are_not_outstanding():
    r = _columns('PEBO18')['2018-12-31']
    assert D(r['value']) == D('414640000'), (r['value'], r['flags'])
    _assert_badge(r, 'repurchase agreements')


def test_an_other_column_without_that_evidence_holds(monkeypatch):
    monkeypatch.setattr(total_debt, 'ABSENT_COMPONENTS', {})
    r = _columns('PEBO18')['2018-12-31']
    assert r['value'] == '' and 'repos_inside_line_without_one_amount' in r['flags'], (r['value'], r['flags'])


# Banner prints 'Advances from FHLB 450,000' under a fair-value disclosure element: place and caption make it debt
def test_a_borrowing_line_is_claimed_whatever_its_element():
    r = _columns('BANR19')['2019-12-31']
    assert D(r['value']) == D('569304000'), (r['value'], r['flags'], r['parts'])
    assert 'FederalHomeLoanBankBorrowingsFairValueDisclosure=450000000' in r['parts']


# DY and HALO label a non-debt line 'Long-term debt' in XBRL (the R viewer repeats it); the 10-K face prints what it is
@pytest.mark.parametrize(('name', 'end', 'tag', 'total'), [
    ('DY20', '2020-01-31', 'AccruedInsuranceNoncurrent', '866901000'), ('DY20', '2019-01-31', 'AccruedInsuranceNoncurrent', '873199000'),
    ('DY21', '2021-01-31', 'AccruedInsuranceNoncurrent', '583284000'), ('DY21', '2020-01-31', 'AccruedInsuranceNoncurrent', '866901000'),
    ('HALO22', '2022-12-31', 'OtherLiabilitiesNoncurrent', '1506100000'), ('HALO22', '2021-12-31', 'OtherLiabilitiesNoncurrent', '876674000'),
])
def test_an_xbrl_label_saying_debt_is_not_claimed_when_the_face_prints_something_else(name, end, tag, total):
    f = FX[name]
    assert any(x.split('|')[3] == tag and x.split('|')[7].startswith('Long-term debt') for x in f['lines'].split('~'))
    r = _columns(name)[end]
    assert tag not in r['tags'], r['parts']
    assert D(r['value']) == D(total), (r['value'], r['flags'])


def test_a_printed_borrowing_caption_on_a_non_debt_element_is_claimed():
    f = FX['BANR19']
    assert total_debt.PRINTED_CAPTION[(f['a'], 'FederalHomeLoanBankBorrowingsFairValueDisclosure')][0]['printed_caption'] == 'Advances from FHLB'
    r = _columns('BANR19')['2019-12-31']
    assert "FederalHomeLoanBankBorrowingsFairValueDisclosure=450000000" in r['parts'], r['parts']
    assert "captioned a borrowing, whatever its element ('Advances from FHLB')" in r['parts'], r['parts']


def test_a_line_whose_printed_caption_was_not_read_holds_the_column(monkeypatch):
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {})
    r = _columns('BANR19')['2019-12-31']
    assert r['value'] == '' and r['flags'] == 'face_caption_not_read', (r['value'], r['flags'])


def test_printed_captions_are_read_from_the_face_table_by_the_figure():
    note = ('<table><tr><td>Other funding</td><td>1,870</td></tr><tr><td>Total liabilities</td><td>9,999</td></tr></table>')
    face = ('<table><tr><td>Debt:</td></tr><tr><td>Advances from FHLB</td><td>$</td><td>170,000</td><td>90</td></tr>'
            '<tr><td>Total borrowings</td><td>200,000</td><td>170,000</td></tr>'
            '<tr><td>Notes payable</td><td>55</td></tr><tr><td>Other liabilities</td><td>55</td></tr>'
            '<tr><td>Other long-term funding</td><td>249</td></tr><tr><td>Deposits</td><td>800,000</td></tr>'
            '<tr><td>Total liabilities</td><td>999,000</td></tr></table>')
    tables = face_caption.tables_of(note + face)
    values = ['170000000', '55000', '800000000', '999000000']
    chosen = face_caption.balance_sheet(tables, values)
    assert chosen == [1]
    read = lambda lb, v: face_caption.printed_line(tables, chosen, dict(lb=lb, vals=[v]))
    assert read('Advances', '170000000')[1:3] == ('Advances from FHLB', 'Debt:')   # not the subtotal that repeats the figure
    assert read('Long-term debt', '55000') is None   # the rows carrying it disagree and none prints the label
    assert read('Notes payable', '55000')[1] == 'Notes payable'
    assert read('Other long-term funding', '1870000') is None   # the figure is in a note table, not on the face


@pytest.mark.parametrize(('lb', 'debt'), [
    ('Advances from FHLB', True), ('Federal Home Loan Bank (FHLB) advances and other borrowings', True), ('Long-term debt, net', True),
    ('Debt, net', True), ('Other borrowings', True), ('Interest on borrowings', False), ('Securities loaned and other borrowings', False),
    ('Deferred debt costs', False), ('Total borrowings', False), ('Long-term debt—less current maturities', True),
])
def test_borrowing_captions(lb, debt):
    assert total_debt.structural_borrowing(dict(lb=lb, val=D(1), prole='terseLabel', tag='CustomElement')) is debt


# Dhairya: overnight interbank borrowings (fed funds, AFX) are out of debt like repos (D05), and the badge says which was taken out
def test_the_badge_names_repos_alone():
    _assert_badge(_columns('PEBO18')['2017-12-31'], 'repurchase agreements')


def _assert_badge(r, excluded):
    badge = badge_for('total_debt', 'bank', {'decision': r['status'], 'flags': r['flags']})
    assert badge == f'derived:printed_debt_lines-repurchase_agreements (excludes {excluded})', badge


def _pebo_fed_funds_positive(fhlb, drop_repos, monkeypatch):
    """PEBO FY2018 with 'Other' as a 4,000 fed funds balance, the FHLB column adjusted so the parts add to the face 356,198."""
    monkeypatch.setattr(total_debt, 'PRINTED_SIGN', {})
    f = dict(FX['PEBO18'])
    if drop_repos:
        f['facts'] = '~'.join(x for x in f['facts'].split('~') if 'Repurchase' not in x or not x.startswith('ShortTermBorrowings|2018'))
        f['facts'] += '~ShortTermBorrowings|2018-12-31|||ShortTermDebtType=RepurchaseAgreements;|0'
    f['facts'] = f['facts'].replace('ShortTermDebtType=FederalHomeLoanBankAdvances;|305000000', f'ShortTermDebtType=FederalHomeLoanBankAdvances;|{fhlb}')
    return _row_of(f, '2018-12-31')


def test_federal_funds_alone_are_taken_out_and_named(monkeypatch):
    _assert_badge(_pebo_fed_funds_positive('356194000', True, monkeypatch), 'overnight interbank borrowings')


def test_repos_and_federal_funds_are_both_named(monkeypatch):
    _assert_badge(_pebo_fed_funds_positive('304992000', False, monkeypatch), 'repurchase agreements and overnight interbank borrowings')


def _row_of(f, end):
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['period_end'] == end)



# X270 pre-serve 2026-12-27: the debt-role-tag path never read the printed caption
def test_a_tag_claimed_line_printed_as_lease_and_other_liabilities_is_not_debt():
    r = _columns('CSGP20')['2020-12-31']   # OtherLongTermDebtNoncurrent 124,223 = 'Lease and other long-term liabilities'
    assert 'OtherLongTermDebtNoncurrent' not in r['tags'], r['parts']
    assert D(r['value']) == D('986715000'), (r['value'], r['flags'])


def test_asb_fy2020_is_the_three_printed_lines():
    assert D(_columns('ASB20')['2020-12-31']['value']) == D('2241534000')


@pytest.mark.parametrize('end', ['2021-12-31', '2020-12-31'])
def test_a_line_whose_figure_the_face_does_not_print_holds(end):
    # ASB FY2021 filing: OtherLongTermDebt carries 1,870,371 (FHLB advances + other long-term funding); the face prints 249,324
    r = _columns('ASB21')[end]
    assert r['value'] == '' and r['flags'] == 'caption_unread', (r['value'], r['flags'])


# Dhairya 2026-12-27: until a filing's captions are read the column serves as main does
def test_a_tag_claimed_line_whose_caption_was_not_read_counts_as_on_main(monkeypatch):
    key = (FX['CSGP20']['a'], 'DeferredGainOnSaleOfProperty')
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {key: total_debt.PRINTED_CAPTION[key]})
    r = _columns('CSGP20')['2020-12-31']
    assert D(r['value']) == D('1110938000'), (r['value'], r['flags'])


def test_a_read_caption_that_departs_holds_while_another_line_is_unread(monkeypatch):
    a = FX['ASB20']['a']
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {(a, 'OtherShortTermBorrowings'): dict(row='9:9', printed_caption='Deferred revenue', header='')})
    r = _columns('ASB20')['2020-12-31']
    assert r['value'] == '' and r['flags'] == 'caption_unread', (r['value'], r['flags'], r['parts'])


# DY with only the captions of the line main itself reads: dropping the accrued insurance line is what main does, not a departure
def test_a_line_main_does_not_claim_by_place_is_no_departure(monkeypatch):
    key = (FX['DY20']['a'], 'AccruedInsuranceNoncurrent')
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {key: total_debt.PRINTED_CAPTION[key]})
    r = _columns('DY20')['2020-01-31']
    assert D(r['value']) == D('866901000'), (r['value'], r['flags'], r['parts'])


# the re-read lost one caption main had read (LKFN FY2019 'Federal Home Loan Bank advances'); without it a served column blanks
def test_a_caption_read_before_is_still_recorded():
    assert ('0001104659-20-024065', 'FederalHomeLoanBankBorrowingsFairValueDisclosure') in total_debt.PRINTED_CAPTION


# Banner 'Advances from FHLB at fair value', tagged FederalHomeLoanBankBorrowingsFairValueDisclosure, was dropped without a word
@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('BANR14', '2013-12-31', '101178000'), ('BANR14', '2014-12-31', '110251000'), ('BANR15', '2015-12-31', '225861000'),
    ('BANR16', '2016-12-31', '149416000'), ('BANR17', '2017-12-31', '98909000'),
])
def test_a_line_the_face_prints_as_a_borrowing_is_counted_whatever_its_label(name, end, total):
    r = _columns(name)[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


@pytest.mark.parametrize(('caption', 'held'), [('Advances from FHLB and other term debt', False), ('Secured obligations', True)])
def test_a_printed_borrowing_line_no_rule_places_is_counted_or_holds_the_column(monkeypatch, caption, held):
    key = (FX['BANR14']['a'], 'FederalHomeLoanBankBorrowingsFairValueDisclosure')
    before = _columns('BANR14')['2014-12-31']['value']
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, key, dict(row='9:9', printed_caption=caption, header=''))
    r = _columns('BANR14')['2014-12-31']
    if held:
        assert r['value'] == '' and r['flags'].endswith('unclaimed_borrowing_caption: ' + caption), (r['value'], r['flags'])
    else:
        assert before and r['value'] == before, (before, r['value'], r['flags'])


def test_a_failed_sale_financing_liability_is_debt_and_named():
    r = _columns('VICI17')['2017-12-31']   # 'Debt, net' 4,785,756 + 'Deferred financing liability' 73,600 (failed sale of land)
    assert D(r['value']) == D('4859356000'), (r['value'], r['flags'])
    assert r['flags'] == 'perimeter:includes Deferred financing liability', r['flags']


@pytest.mark.parametrize(('lb', 'debt'), [
    ('Deferred financing liability', True), ('Financing liabilities', True), ('Deferred financing costs', False),
    ('Client financing liabilities', False), ('Securities financing liabilities', False), ('Operating and financing liabilities', False),
])
def test_which_financing_liabilities_are_a_sale_accounted_for_as_financing(lb, debt):
    assert total_debt.failed_sale_financing(lb) is debt


def test_selected_financial_data_is_never_the_balance_sheet():
    face = '<table><tr><td>Long-term debt</td><td>2,867</td></tr><tr><td>Total liabilities</td><td>9,000</td></tr><tr><td>Total assets</td><td>9,500</td></tr></table>'
    selected = ('<table><tr><td>Net income</td><td>2,098</td></tr><tr><td>Long-term debt (1)</td><td>2,867</td></tr>'
                '<tr><td>Total liabilities</td><td>9,000</td></tr><tr><td>Total assets</td><td>9,500</td></tr></table>')
    values = ['2867000000', '9000000000', '9500000000']
    assert face_caption.balance_sheet(face_caption.tables_of(selected + face), values) == [1]


# the face prints 'Finance lease liabilities' twice (current 31 | 122, non-current - | 31): each line takes its own row
@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('TRVI24', '2023-12-31', '153000'), ('TRVI24', '2024-12-31', '31000'), ('STAA24', '2023-12-31', '207000'),
    # Moderna's 2018 column prints a dash for finance leases (the 37,718 is the ASC 842 adoption figure) and 'Lease financing obligation'
    ('MRNA19', '2018-12-31', '33489000'), ('MRNA19', '2019-12-31', '38689000'),
    # Corebridge's debt total 12,392 includes the 1,938 of consolidated investment entities printed beside it
    ('CRBD24', '2024-12-31', '12392000000'), ('CRBD24', '2023-12-31', '11872000000'),
    # Watsco prints finance leases only inside lines that hold operating leases too: the lease note's finance total
    ('WSO25', '2025-12-31', '15912000'), ('WSO25', '2024-12-31', '21770000'),
])
def test_read_captions_serve_the_printed_debt(name, end, total):
    r = _columns(name)[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_mixed_lease_lines_without_a_stated_finance_total_stay_held():
    f = dict(FX['WSO25'])
    f['vals'] = '~'.join(x for x in f['vals'].split('~') if not x.startswith('FinanceLeaseLiability|'))
    r = _row_of(f, '2025-12-31')
    assert r['value'] == '' and r['flags'].startswith('face_caption_unclear'), (r['value'], r['flags'])


def test_two_lines_with_one_label_take_two_rows_only_where_the_face_prints_two():
    two = ('<table><tr><td>Finance lease liabilities</td><td>31</td><td>122</td></tr><tr><td>Term loan</td><td>7</td><td>9</td></tr>'
           '<tr><td>Finance lease liabilities</td><td>—</td><td>31</td></tr><tr><td>Total liabilities</td><td>999</td><td>888</td></tr></table>')
    lines = [dict(lb='Finance lease liabilities', vals=['31000', '122000']), dict(lb='Finance lease liabilities', vals=['31000'])]
    values = ['31000', '122000', '999000']
    rows = lambda html: [[hit[0] for _, hit in found] for _, found in face_caption.read_lines([('u', face_caption.tables_of(html), [])], values, lines)]
    assert rows(two) == [['0:0'], ['0:2']]
    one = '<table><tr><td>Finance lease liabilities</td><td>31</td><td>122</td></tr><tr><td>Total liabilities</td><td>999</td><td>888</td></tr></table>'
    assert rows(one) == [['0:0'], ['0:0']]


def test_one_printed_row_counts_once_whatever_claims_it(monkeypatch):
    row = dict(row='1:2', printed_caption='Other long-term funding', header='')
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {('a', 'OtherLongTermDebt'): row, ('a', 'LongTermDebt'): row})
    node = lambda t: (t, D(5), 'BS R2:30', 'why')
    kept, unread, _, _ = total_debt.face_gate([node('OtherLongTermDebt'), node('OtherLongTermDebt'), node('LongTermDebt')], 'a', {})
    assert [n[0] for n in kept] == ['OtherLongTermDebt'] and not unread


# DCOM FY2024 note: '$50.0 million of such borrowings outstanding through the AFX, which is included in other short-term borrowings'
def test_an_overnight_interbank_line_is_out_and_badged():
    r = _columns('DCOM24')['2024-12-31']
    assert D(r['value']) == D('880325000'), (r['value'], r['flags'], r['parts'])
    _assert_badge(r, 'overnight interbank borrowings')


@pytest.mark.parametrize(('caption', 'out'), [
    ('Federal funds purchased', True), ('American Financial Exchange (AFX) borrowings', True), ('Overnight interbank borrowings', True),
    ('Federal funds purchased and securities sold under agreements to repurchase', False), ('Short-term borrowings', False),
])
def test_an_interbank_caption_is_recognised_by_what_the_line_is(caption, out):
    assert bool(total_debt.INTERBANK_CAPTION.match(caption)) is out


@pytest.mark.parametrize(('caption', 'verdict'), [
    ('Tower obligations', 'debt'), ('Lease and other long-term liabilities', 'other'), ('Accrued insurance claims - non-current', 'other'),
    ('Payable to customers - a related party', 'other'), ('Current portion of lease liabilities', 'neither'), ('Sundry obligations', 'neither'),
])
def test_a_caption_is_borrowing_other_or_says_neither(caption, verdict):
    assert total_debt.printed_borrowing(caption) is (verdict == 'debt')
    assert total_debt.printed_other(caption) is (verdict == 'other')


def test_a_caption_that_says_neither_holds_the_column(monkeypatch):
    f = FX['CSGP20']
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, (f['a'], 'OtherLongTermDebtNoncurrent'), dict(row='9:9', printed_caption='Sundry obligations', header=''))
    r = _columns('CSGP20')['2020-12-31']
    assert r['value'] == '' and r['flags'] == 'face_caption_unclear: Sundry obligations', (r['value'], r['flags'])


def test_two_claims_on_one_printed_row_keep_the_figure_it_prints(monkeypatch):
    # EQIX FY2019 comparative: 'Current portion of finance lease liabilities 75,239 | 77,844'
    row = dict(row='1:2', printed_caption='Current portion of finance lease liabilities', header='',
               face_row='Current portion of finance lease liabilities | 75,239 | 77,844')
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {('a', 'Old'): row, ('a', 'New'): row})
    node = lambda t, v: (t, D(v), 'BS R2:14', 'why')
    kept, _, unclear, _ = total_debt.face_gate([node('New', 70795000), node('Old', 77844000)], 'a', {})
    assert [n[0] for n in kept] == ['Old'] and not unclear
    kept, _, unclear, _ = total_debt.face_gate([node('New', 70795000)], 'a', {})   # the row never prints this figure
    assert not kept and unclear


def test_two_different_figures_both_printed_on_one_row_hold(monkeypatch):
    row = dict(row='1:2', printed_caption='Finance lease liabilities', header='', face_row='Finance lease liabilities | 31 | 122')
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {('a', 'Current'): row, ('a', 'Noncurrent'): row})
    node = lambda t, v: (t, D(v), 'BS R2:14', 'why')
    kept, _, unclear, _ = total_debt.face_gate([node('Current', 122000), node('Noncurrent', 31000)], 'a', {})
    assert not kept and unclear


# Dhairya 2026-12-27: a loan the note itemizes inside a line that is not captioned as borrowing is debt
@pytest.mark.parametrize(('name', 'end', 'total'), [
    # 93 notes + 719 convertibles + 355 Dinar Zuz loan inside related parties' payables + 89 government loan inside other long term;
    # the 10 due to Next Communications in the same payables line has no loan wording and stays out
    ('CUEN20', '2020-12-31', '1256000'),
    ('FTFT14', '2014-12-31', '62978592'),
    ('CRBD25', '2025-12-31', '10906000000'), ('CRBD25', '2024-12-31', '12392000000'),
])
def test_a_loan_inside_a_payables_line_is_served_and_cited(name, end, total):
    r = _columns(name)[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])
    if name != 'CRBD25':
        assert 'includes related-party loan within payables' in badge_for('total_debt', 'general', {'decision': r['status'], 'flags': r['flags']}), r['flags']
        assert 'a loan inside' in r['parts'] and 'page F-' in r['parts'], r['parts']


def _cuen_reading(monkeypatch, verdict):
    key = (FX['CUEN20']['a'], '2020-12-31', 'DueToRelatedPartiesCurrent')
    if verdict is None:
        monkeypatch.delitem(total_debt.PAYABLES_LOANS, key)
    else:
        monkeypatch.setitem(total_debt.PAYABLES_LOANS, key, dict(total_debt.PAYABLES_LOANS[key], verdict=verdict, amount=''))
    return _columns('CUEN20')['2020-12-31']


def test_a_payable_that_is_not_a_loan_stays_out_without_a_hold(monkeypatch):
    r = _cuen_reading(monkeypatch, 'none')
    assert D(r['value']) == D('901000') and 'unsplit' not in r['flags'] and 'within payables' not in r['flags'], (r['value'], r['flags'])


def test_a_loan_named_without_an_amount_holds_the_column(monkeypatch):
    r = _cuen_reading(monkeypatch, 'unsplit')
    assert r['value'] == '' and 'borrowing_inside_nonborrowing_line_unsplit: Related parties payables' in r['flags'], (r['value'], r['flags'])


def test_a_payables_line_whose_note_is_not_read_serves_as_before_and_is_listed(monkeypatch):
    r = _cuen_reading(monkeypatch, None)
    assert D(r['value']) == D('901000') and 'nonborrowing_line_note_unread: Related parties payables' in r['flags'], (r['value'], r['flags'])


def test_an_unread_note_keeps_the_line_the_prior_path_claims(monkeypatch):
    f = FX['FTFT14']
    monkeypatch.delitem(total_debt.PAYABLES_LOANS, (f['a'], '2014-12-31', 'LongTermLoansPayable'))
    monkeypatch.delitem(total_debt.PAYABLES_LOANS, (f['a'], '2014-12-31', 'AccruedLiabilitiesCurrent'))
    r = _columns('FTFT14')['2014-12-31']
    assert D(r['value']) == D('62953622') and 'nonborrowing_line_note_unread' in r['flags'], (r['value'], r['flags'])


def test_a_read_loan_is_counted_once_when_the_caption_is_not_read(monkeypatch):
    f = FX['FTFT14']
    monkeypatch.setattr(total_debt, 'PRINTED_CAPTION', {k: v for k, v in total_debt.PRINTED_CAPTION.items() if k[0] != f['a']})
    r = _columns('FTFT14')['2014-12-31']
    assert D(r['value']) == D('62978592'), (r['value'], r['flags'], r['parts'])


# Advanced Oxygen: advances from the chief executive's company, non-interest bearing, payable on demand, never called a loan
@pytest.mark.parametrize(('end', 'total'), [('2017-06-30', '252398'), ('2016-06-30', '273496')])
def test_a_non_interest_bearing_related_party_advance_stays_out(end, total):
    r = _columns('AOXY17')[end]
    assert D(r['value']) == D(total) and 'note_unread' not in r['flags'] and 'unsplit' not in r['flags'], (r['value'], r['flags'])


# Dhairya 2026-12-27, three edge cases
def _reading(monkeypatch, name, end, tag, **change):
    key = (FX[name]['a'], end, tag)
    monkeypatch.setitem(total_debt.PAYABLES_LOANS, key, dict(total_debt.PAYABLES_LOANS[key], **change))
    return _columns(name)[end]


# 1: what a note calls a loan is in, interest-bearing or not (FTFT's 24,970 non-interest loan, due on demand)
def test_a_non_interest_loan_the_note_calls_a_loan_is_in():
    r = _columns('FTFT14')['2014-12-31']
    assert D(r['value']) == D('62978592') and 'AccruedLiabilitiesCurrent=24970' in r['parts'], (r['value'], r['parts'])


# 2: the cash flow statement may classify, the amount is a period-end balance
def test_a_cash_flow_amount_is_never_the_balance(monkeypatch):
    r = _reading(monkeypatch, 'CUEN20', '2020-12-31', 'OtherLongTermDebtNoncurrent', amount_source='cash_flow')
    assert r['value'] == '' and 'borrowing_inside_nonborrowing_line_unsplit: Other long term' in r['flags'], (r['value'], r['flags'])


def test_an_amount_cited_to_the_face_is_the_printed_balance(monkeypatch):
    r = _reading(monkeypatch, 'CUEN20', '2020-12-31', 'OtherLongTermDebtNoncurrent', amount='88000')
    assert r['value'] == '' and 'borrowing_inside_nonborrowing_line_unsplit' in r['flags'], (r['value'], r['flags'])


# 3: 'payable on demand' is a repayment term only with loan wording or a rate
@pytest.mark.parametrize(('basis', 'total'), [
    ('on_demand', '252398'), ('loan_wording+on_demand', '349123'), ('rate+on_demand', '349123'), ('term', '349123'),
])
def test_payable_on_demand_alone_is_not_a_loan(monkeypatch, basis, total):
    r = _reading(monkeypatch, 'AOXY17', '2017-06-30', 'DueToRelatedPartiesCurrent', verdict='loan', amount='96725', amount_source='face', basis=basis)
    assert D(r['value']) == D(total), (r['value'], r['flags'])


# verify-4 (2026-12-27): a loan inside ANY non-borrowing caption; note-stated finance leases; overnight funds inside a line;
# a premium-finance loan; an operating lease element labelled as a finance lease
@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('TGLS18', '2018-12-31', '251415000'),   # 6% seller note inside 'Long Term Payable associated to GM&P acquisition'
    ('TGLS18', '2017-12-31', '224258000'),   # the 29,000 is unpaid purchase price: no note, no rate
    ('TGLS19', '2019-12-31', '268933000'), ('TGLS19', '2020-12-31', '224486000'),
    ('CLF17', '2017-12-31', '2352000000'),   # 47.8 million of capital leases the note places in other liabilities
    ('BSRR24', '2023-12-31', '315464000'),   # 130.0 million of overnight fed funds inside 'Other borrowings'
    ('TGL25', '2024-06-30', '47452'),        # 'Insurance loan' 38,371
    ('QLYS19', '2019-06-30', '858000'),      # operating element labelled finance: the note's finance total
])
def test_verify_4_cells(name, end, total):
    r = _columns(name)[end]
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_capital_leases_with_no_stated_total_hold_the_earlier_year():
    r = _columns('CLF17')['2016-12-31']
    assert r['value'] == '' and 'finance_lease_total_not_stated' in r['flags'], (r['value'], r['flags'])


def test_an_overnight_part_is_badged():
    r = _columns('BSRR24')['2023-12-31']
    assert r['flags'] == 'derived:printed_debt_lines-repurchase_agreements (excludes overnight interbank borrowings)', r['flags']


def _op(lb, value, facts, extra=()):
    line = lambda n, tag, label, v: dict(ln=n, tag=tag, lb=label, val=D(v), custom=False)
    region = [line(1, 'OperatingLeaseLiabilityCurrent', lb, value), *[line(*x) for x in extra]]
    vals = dict(vals='~'.join(f'{t}|0|2020-12-31|{v}' for t, v in facts.items()))
    return total_debt.operating_element_lines(region, vals, '2020-12-31')


@pytest.mark.parametrize(('lb', 'value', 'facts', 'want'), [
    ('Finance lease liability, current', 6826, {'FinanceLeaseLiability': 858}, {1: 'operating'}),
    ('Capital lease obligations, current', 358, {'OperatingLeaseRightOfUseAsset': 360}, {1: 'operating'}),
    ('Finance lease liability, current', 741, {'FinanceLeaseLiability': 741}, {}),   # the element is the mistake
    ('Current capital lease obligation', 36, {}, {1: 'unknown'}),
    ('Operating lease liabilities', 36, {}, {}),
])
def test_the_filings_facts_decide_an_operating_element_labelled_finance(lb, value, facts, want):
    assert _op(lb, value, facts) == want


def test_an_unproven_operating_element_line_holds():
    f = dict(FX['QLYS19'])
    f['vals'] = '~'.join(x for x in f['vals'].split('~') if not x.startswith(('FinanceLeaseLiability', 'OperatingLeaseRightOfUseAsset')))
    r = _row_of(f, '2019-06-30')
    assert r['value'] == '' and 'operating_lease_element_labelled_finance' in r['flags'], (r['value'], r['flags'], r['parts'])


@pytest.mark.parametrize(('caption', 'yes'), [
    ('Long Term Payable associated to GM&P acquisition', True), ('Other long-term liabilities', True), ('Accrued liabilities', True),
    ('Due to related parties', True), ('Notes payable', False), ('Lease and other long-term liabilities', False),
    ('Advances from Federal Home Loan Bank', False), ('FHLBNY advances', False), ('Long-term debt', False),
])
def test_which_captions_are_not_borrowing_captions(caption, yes):
    line = dict(tag='X', lb=caption)
    assert total_debt.nonborrowing_caption('none', line, D(1)) is yes


def test_an_unread_non_borrowing_caption_serves_the_prior_claim_and_is_listed(monkeypatch):
    f = FX['TGLS18']
    monkeypatch.delitem(total_debt.PAYABLES_LOANS, (f['a'], '2018-12-31', 'NotesPayableRelatedPartiesNoncurrent'))
    r = _columns('TGLS18')['2018-12-31']
    assert D(r['value']) == D('251415000') and 'nonborrowing_line_note_unread: Long Term Payable' in r['flags'], (r['value'], r['flags'])


def test_an_unread_payable_outside_the_related_and_acquisition_captions_is_kept_too(monkeypatch):
    f = FX['CLF17']
    monkeypatch.delitem(total_debt.PAYABLES_LOANS, (f['a'], '2017-12-31', 'ShortTermNonBankLoansAndNotesPayable'))
    r = _columns('CLF17')['2017-12-31']
    assert D(r['value']) == D('2396200000') and 'nonborrowing_line_note_unread: Partnership distribution payable' in r['flags'], (r['value'], r['flags'])


# verify-5: a lease amount is counted once, repos itemized in a line come out, equity and fee lines are no debt, and the lease
# note's class of a line beats its element. Each figure was read in the filing.
@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('GOLF19', '2019-12-31', '402332000'),   # non-current lease inside the note's debt total, the current 8 is not
    ('GOLF21', '2021-12-31', '315247000'),
    ('AMP25', '2024-12-31', '5472000000'),   # the 9 of finance leases is inside long-term debt 2,842
    ('APA21', '2021-03-31', '8715000000'),
    ('GABC20', '2020-12-31', '141624000'),   # 52,905 of repurchase agreements and the 3,224 lease are inside 194,529
    ('GABC20', '2019-12-31', '305950000'),
    ('NDRA24', '2023-12-31', '28484'),       # 'Stock payable' sits in stockholders' equity
    ('NDRA24', '2024-12-31', '0'),           # 'Warrant Liability' under a 'Long Term Debt' header
    ('BLTH23', '2022-12-31', '393262'),      # Note 5 calls the line a capital lease
    ('BLTH24', '2024-12-31', '5585781'),
    ('STE24', '2024-03-31', '3206100000'),   # finance leases are in other liabilities: the two lines are operating
    ('DMAC22', '2021-12-31', '7000'),        # the elements are swapped: the face's finance lines are 4 + 3
    ('NINE18', '2018-12-31', '427973000'),
    ('NINE19', '2019-12-31', '395255000'),
    ('VNRX21', '2021-12-31', '3628666'),     # the current 48,958 once
])
def test_verify_5_cells(name, end, total):
    r = _columns(name)[end]
    assert r['value'] != '' and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_an_operating_lease_captioned_financing_obligation_is_not_debt():
    for r in _columns('BCRX21').values():
        assert 'OperatingLeaseLiability' not in r['tags'], r['parts']


def test_a_payable_claimed_only_by_its_element_and_an_operating_lease_are_not_debt():
    r = _columns('ELVG20')['2020-12-31']
    assert 'OtherNotesPayable' not in r['tags'] and 'FinanceLease' not in r['tags'], (r['value'], r['parts'])


def test_a_fee_owed_on_a_note_is_not_the_note():
    r = _columns('ASBP25')['2025-12-31']
    assert 'PromissoryNoteFee' not in r['tags'] and r['value'] == '', (r['value'], r['flags'], r['parts'])   # held: subscription loans unread


TGLS_622 = ('0001493152-21-005578', '2019-12-31', 'LongTermLiabilitiesFromRelatedParties')


def test_loan_wording_carries_over_from_the_adjacent_earlier_filing():
    r = _columns('TGLS19')['2019-12-31']
    assert D(r['value']) == D('268933000'), (r['value'], r['flags'], r['parts'])
    assert '0001493152-19-003046' in r['parts'] and '0001493152-20-003520' in r['parts']


@pytest.mark.parametrize('change', [
    {'contradicted_by': 'trade payable'},                 # this filing calls it something else
    {'counterparty': 'another party'},
    {'prior_balance_as_restated': '500000'},              # not the same line's balance
    {'prior_period_end': '2017-12-31'},                   # not the adjacent year
    {'prior_basis': ''},                                  # the earlier filing gave no loan wording
])
def test_no_carry_over_unless_all_conditions_hold(monkeypatch, change):
    monkeypatch.setitem(total_debt.PAYABLES_LOANS, TGLS_622, dict(total_debt.PAYABLES_LOANS[TGLS_622], **change))
    r = _columns('TGLS19')['2019-12-31']
    assert D(r['value']) == D('268311000'), (r['value'], r['flags'])


def test_an_equity_line_is_never_debt_even_when_its_label_names_debt():
    f = dict(FX['NDRA24'])
    f['lines'] = f['lines'].replace('Stock payable', 'Debt conversion reserve')
    r = next(x for x in total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {}) if x['period_end'] == '2023-12-31')
    assert D(r['value']) == D('28484'), (r['value'], r['flags'], r['parts'])


@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('MERC24', '2024-12-31', '1522200000'),   # only the current lease sits under the non-current note total: the lease is owed
    ('HXL20', '2020-12-31', '926400000'),     # the current lease is inside the claimed current debt line: nothing added
    ('BBY21', '2021-01-31', '1377000000'),    # LongTermDebt's calculation includes the finance lease
])
def test_verify_5_lease_controls(name, end, total):
    r = _columns(name)[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


# Machine-read captions (printed_caption_read.csv.gz): a caption is a borrowing only on its own borrowing words; anything else is
# unread and never claims, drops or holds. Each of these blanked or cut a served value in the first import trial.
@pytest.mark.parametrize('caption', [
    'Advance billings', 'Advance billings on contracts ($361,701 and $263,393 related to VIEs)', 'Advance ticket sales',
    'Unearned and advance premiums', 'Advance payments and unearned income', 'Advance on sale of investment', 'Contract advances',
    'Contract advances and progress billings', 'Advance payments on long-term contracts, less costs incurred of $49,779',
    'Advance payments and amounts in excess of costs incurred', 'Rent received in advance', 'Deferred revenue', 'Customer deposits',
    'Other long-term obligations', 'Pension and postretirement benefit obligations', 'Asset retirement obligations Note I',
    'Current asset retirement obligations 1 Note G', 'Performance bonds and guaranty fund contributions', 'Capital in excess of par value',
    'Retained earnings', 'Accumulated other comprehensive loss', 'Nonrecourse Financial Liabilities of Special Purpose Entities (Note 12)',
    'Deferred tax liabilities', 'Reserve for lending-related commitments', 'Fuel card obligation', 'Amounts due banks', 'Current maturities',
    'New market tax credit obligation (a)', 'Collateralized financings', 'Debt restructuring fees', 'Deferred financing costs',
])
def test_a_machine_caption_without_borrowing_words_is_unread(caption):
    assert not total_debt.machine_usable(caption)


@pytest.mark.parametrize('caption', [
    'Long-term debt', 'Rate Reduction Bonds', 'Surplus note', 'Lines of credit - related party', 'Finance leases', 'FHLB and other borrowed funds',
    'Finance short-term lease liabilities', 'Financing arrangement obligation', 'EQUIPMENT INSTALLMENT PLAN FINANCING FACILITY',
    'Convertible notes, net', 'Junior and other subordinated debentures, at amortized cost', 'Long-term obligations, less current portion',
    'Current portion of lease liabilities', 'Asset-specific financings', 'Secured credit facility',
])
def test_a_machine_caption_with_borrowing_words_is_read(caption):
    assert total_debt.machine_usable(caption)


def _with_machine_row(monkeypatch, name, tag, caption, figure):
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, (FX[name]['a'], tag),
                        [dict(printed_caption=caption, header='', row='0:0', face_row=f'{caption} | {figure}', machine=True)])
    return _columns(name)['2016-12-31']


def test_a_machine_caption_never_drops_a_claimed_line(monkeypatch):
    r = _with_machine_row(monkeypatch, 'IP15', 'OtherLongTermDebtNoncurrent', 'Nonrecourse Financial Liabilities of Special Purpose Entities (Note 12)', '6,284')
    assert D(r['value']) == D('17598000000'), (r['value'], r['flags'], r['parts'])


@pytest.mark.parametrize(('caption', 'figure'), [('Advance billings', '449'), ('Rate Reduction Bonds', '999')])
def test_an_unknown_caption_or_another_rows_figure_holds_nothing(monkeypatch, caption, figure):
    r = _with_machine_row(monkeypatch, 'IP15', 'OtherLiabilitiesNoncurrent', caption, figure)
    assert D(r['value']) == D('17598000000'), (r['value'], r['flags'])


def test_a_machine_borrowing_caption_on_an_unclaimed_line_claims_it(monkeypatch):
    r = _with_machine_row(monkeypatch, 'IP15', 'OtherLiabilitiesNoncurrent', 'Rate Reduction Bonds', '449')
    assert D(r['value']) == D('18047000000'), (r['value'], r['flags'])


def test_a_borrowing_line_with_a_loose_caption_holds(monkeypatch):
    r = _with_machine_row(monkeypatch, 'IP15', 'OtherLiabilitiesNoncurrent', 'Long-term obligations', '449')
    assert r['value'] == '' and 'unclaimed_borrowing_caption: Long-term obligations' in r['flags'], (r['value'], r['flags'])


def test_a_line_already_counted_from_the_note_is_not_unclaimed(monkeypatch):
    end = FX['BJ20']['p']
    before = _columns('BJ20')[end]
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, (FX['BJ20']['a'], 'LongTermDebtCurrent'),
                        [dict(printed_caption='Current portion of long-term debt', header='', row='0:0',
                              face_row='Current portion of long-term debt | 343,377 | 254,377', machine=True)])
    r = _columns('BJ20')[end]
    assert before['value'] and r['value'] == before['value'], (before['value'], r['value'], r['flags'])


@pytest.mark.parametrize(('row', 'total'), [('0:5', '17598000000'), ('0:9', '23882000000')])
def test_a_second_element_on_a_counted_row_is_not_counted_again(monkeypatch, row, total):
    # the same figure on the claimed line's own printed row is counted already; on another row it is another balance
    f = dict(FX['IP15'])
    f['lines'] = f['lines'].replace('OtherLiabilitiesNoncurrent|0|0|verboseLabel|Other Liabilities|449000000.0000',
                                    'OtherLiabilitiesNoncurrent|0|0|verboseLabel|Other Liabilities|6284000000.0000')
    for tag, at in (('OtherLongTermDebtNoncurrent', '0:5'), ('OtherLiabilitiesNoncurrent', row)):
        monkeypatch.setitem(total_debt.PRINTED_CAPTION, (f['a'], tag),
                            [dict(printed_caption='Long-term debentures', header='', row=at, face_row='Long-term debentures | 6,284', machine=True)])
    r = next(x for x in total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {}) if x['period_end'] == '2016-12-31')
    assert D(r['value']) == D(total), (r['value'], r['flags'])


# The borrowing lines no rule claimed, taken by their printed caption (FILING-CHECKED: the face rows stored with each fixture).
def _read(monkeypatch, name):
    for tag, rows in FX[name]['captions'].items():
        key = (FX[name]['a'], tag)
        if key not in total_debt.PRINTED_CAPTION or total_debt.PRINTED_CAPTION[key][0].get('machine'):
            monkeypatch.setitem(total_debt.PRINTED_CAPTION, key, [dict(r, machine=True) for r in rows])
    return _columns(name)


@pytest.mark.parametrize(('name', 'end', 'total', 'line'), [
    ('HOMB23', '2023-12-31', '1741134000', 'AdvancesFromFederalHomeLoanBanksAndOtherBorrowings=1301300000'),
    ('ES25', '2025-12-31', '30196598000', 'RateReductionBonds=280862000'),
    ('SSB19', '2019-12-31', '815936000', 'CorporateAndSubordinatedDebentures=115833000'),
    ('HL24', '2024-12-31', '550713000', 'FinanceAndOperatingLeaseLiabilityCurrent=8169000'),
])
def test_an_unclaimed_borrowing_line_is_counted(monkeypatch, name, end, total, line):
    r = _read(monkeypatch, name)[end]
    assert D(r['value']) == D(total) and line in r['parts'], (r['value'], r['flags'], r['parts'])


def test_one_printed_row_under_two_elements_is_counted_once(monkeypatch):
    # SSB 2020 prints one row 'Corporate and subordinated debentures 390,179' tagged with two elements
    r = _read(monkeypatch, 'SSB19')['2020-12-31']
    assert D(r['value']) == D('390179000'), (r['value'], r['flags'], r['parts'])


def test_an_insurers_surplus_note_on_the_balance_sheet_is_in_with_its_badge(monkeypatch):
    r = _read(monkeypatch, 'PRI25')['2025-12-31']
    assert D(r['value']) == D('1771435000') and 'perimeter:includes surplus notes' in r['flags'], (r['value'], r['flags'], r['parts'])


def test_long_term_obligations_read_as_leases_and_other_is_left_out(monkeypatch):
    r = _read(monkeypatch, 'IONS21')
    assert D(r['2021-12-31']['value']) == D('1221146000') and D(r['2020-12-31']['value']) == D('908929000'), {k: (v['value'], v['flags']) for k, v in r.items()}


def test_long_term_obligations_holding_a_note_stay_held(monkeypatch):
    # FY2018 current portion 13,749 includes the USD 12.5 million Morgan Stanley note, which the face does not show
    r = _read(monkeypatch, 'IONS18')['2018-12-31']
    assert r['value'] == '' and 'unclaimed_borrowing_caption' in r['flags'], (r['value'], r['flags'])


def test_a_financing_arrangement_obligation_is_in_and_named(monkeypatch):
    r = _read(monkeypatch, 'MAC20')['2020-12-31']
    assert 'FinancingArrangementObligation=134379000' in r['parts'] and 'Financing arrangement obligation' in r['flags'], (r['value'], r['flags'], r['parts'])


@pytest.mark.parametrize(('caption', 'tag', 'claimed'), [
    ('Senior subordinated notes', 'X', True), ('Borrowed funds', 'X', True), ('Advances from FHLB', 'X', True),
    ('Commercial paper', 'X', True), ('Revolving credit facility', 'X', True),
    ('Long-term obligations', 'LongtermDebtExcludingRelatedParty', True), ('Long-term obligations', 'LongTermObligationsNoncurrent', False),
    ('Financing arrangement obligation', 'X', True), ('Policy loans', 'X', False), ('Total notes and bonds', 'X', False),
    ('Long-term obligations', 'LongTermObligationsExcludingConvertibleDebtNoncurrent', False),
])
def test_only_a_borrowing_word_claims_a_line(caption, tag, claimed):
    line = dict(tag=tag, ln=1)
    got, held = total_debt.claim_borrowing_lines([(line, caption, '')], lambda l: D(5), [])
    assert (bool(got), bool(held)) == (claimed, not claimed)


def test_a_figure_that_adds_the_other_lines_is_not_claimed_and_noted_leases_are_not_counted_twice():
    nodes = [('A', D(3), 'BS R2:1', ''), ('B', D(4), 'BS R2:2', '')]
    assert total_debt.claim_borrowing_lines([(dict(tag='X', ln=3), 'Notes payable', '')], lambda l: D(7), nodes) == ([], ['Notes payable'])
    noted = [('FinanceLeaseLiability', D(2), 'NOTE', '')]
    assert total_debt.claim_borrowing_lines([(dict(tag='X', ln=3), 'Finance leases', '')], lambda l: D(1), noted) == ([], [])


# Dhairya 2026-12-27: crypto asset borrowings are returned in kind (COIN's note: "not accounted for as a debt instrument"), so the
# face line "Crypto asset borrowings" is out of total_debt with no hold. FILING-CHECKED for FY2020-FY2024.
COIN = json.load(open(os.path.join(HERE, 'fixture_debt_in_kind.json')))


@pytest.mark.parametrize(('name', 'end', 'total'), [
    ('COIN21', '2020-12-31', '0'), ('COIN22', '2022-12-31', '3413967000'),
    ('COIN23', '2023-12-31', '2979957000'), ('COIN24', '2024-12-31', '4234081000'),
])
def test_crypto_borrowed_in_kind_is_not_debt_and_holds_nothing(monkeypatch, name, end, total):
    monkeypatch.setitem(FX, name, COIN[name])
    r = _read(monkeypatch, name)[end]
    assert r['value'] and D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])
    assert 'crypto' not in (r['parts'] + r['flags']).lower(), (r['parts'], r['flags'])


def test_coin_fy2021_names_a_short_term_borrowing_and_states_no_balance_so_it_holds(monkeypatch):
    # 10-K FY2021: the $20.0 million short-term borrowing is in MD&A proceeds; its accrued expenses table lists no balance. The
    # FY2022 10-K lists 20,060 for that date (the FY2022 column above counts it)
    monkeypatch.setitem(FX, 'COIN21', COIN['COIN21'])
    r = _read(monkeypatch, 'COIN21')['2021-12-31']
    assert r['value'] == '' and r['flags'].endswith('borrowing_inside_nonborrowing_line_unsplit: Accrued expenses'), (r['value'], r['flags'])



@pytest.mark.parametrize(('caption', 'found'), [('Crypto asset borrowings', False), ('Digital asset borrowings', False), ('Bitcoin-backed loan', True)])
def test_only_borrowing_in_kind_is_left_out(monkeypatch, caption, found):
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, ('a', 'T'), [dict(printed_caption=caption, header='', row='0:0', face_row=f'{caption} | 5', machine=True)])
    line = dict(tag='T', lb=caption, prole='terseLabel', ln=1)
    assert bool(total_debt.unclaimed_borrowing_captions([line], lambda l: D(5), 'a')) is found

