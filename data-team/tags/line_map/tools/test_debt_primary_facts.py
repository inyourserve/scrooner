"""The debt gate judges only the registrant's own consolidated facts (Dhairya ruling 2026-12-26). Fixtures are the filers' own
balance sheets with their instant facts in extract.sql's `facts` format (dimensioned records carry the segments)."""
import json, os, sys
from decimal import Decimal as D

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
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
def test_nbhc_shape_without_structural_proof_stays_held(old, new):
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
@pytest.mark.parametrize(('end', 'total'), [('2018-12-31', '414644000'), ('2017-12-31', '236611000')])
def test_repos_are_netted_only_when_the_note_parts_add_to_the_line(end, total):
    r = _columns('PEBO18')[end]
    assert D(r['value']) == D(total), (r['value'], r['flags'], r['parts'])


def test_repos_stay_held_when_the_parts_do_not_add_to_the_line(monkeypatch):
    monkeypatch.setattr(total_debt, 'PRINTED_SIGN', {})   # the XBRL sign alone gives 356,206 against the face 356,198
    r = _columns('PEBO18')['2018-12-31']
    assert r['value'] == '' and 'repos_inside_line_without_one_amount' in r['flags'], (r['value'], r['flags'])


# Banner prints 'Advances from FHLB 450,000' under a fair-value disclosure element: place and caption make it debt
def test_a_borrowing_line_is_claimed_whatever_its_element():
    r = _columns('BANR19')['2019-12-31']
    assert D(r['value']) == D('569304000'), (r['value'], r['flags'], r['parts'])
    assert 'FederalHomeLoanBankBorrowingsFairValueDisclosure=450000000' in r['parts']


@pytest.mark.parametrize(('lb', 'debt'), [
    ('Advances from FHLB', True), ('Federal Home Loan Bank (FHLB) advances and other borrowings', True), ('Long-term debt, net', True),
    ('Debt, net', True), ('Other borrowings', True), ('Interest on borrowings', False), ('Securities loaned and other borrowings', False),
    ('Deferred debt costs', False), ('Total borrowings', False),
])
def test_borrowing_captions(lb, debt):
    assert total_debt.structural_borrowing(dict(lb=lb, val=D(1), prole='terseLabel', tag='CustomElement')) is debt


# Dhairya: federal funds purchased are out of debt like repos (D05), and the badge says which was taken out
@pytest.mark.parametrize(('name', 'end', 'excluded'), [
    ('PEBO18', '2018-12-31', 'repurchase agreements and federal funds purchased'), ('PEBO18', '2017-12-31', 'repurchase agreements'),
])
def test_the_badge_names_what_was_taken_out(name, end, excluded):
    r = _columns(name)[end]
    badge = badge_for('total_debt', 'bank', {'decision': r['status'], 'flags': r['flags']})
    assert badge == f'derived:printed_debt_lines-repurchase_agreements (excludes {excluded})', badge


def test_federal_funds_alone_are_taken_out_and_named():
    f = dict(FX['PEBO18'])
    f['facts'] = '~'.join(x for x in f['facts'].split('~') if 'Repurchase' not in x or not x.startswith('ShortTermBorrowings|2018'))
    f['facts'] += '~ShortTermBorrowings|2018-12-31|||ShortTermDebtType=RepurchaseAgreements;|0'
    f['facts'] = f['facts'].replace('ShortTermDebtType=FederalHomeLoanBankAdvances;|305000000', 'ShortTermDebtType=FederalHomeLoanBankAdvances;|356202000')
    r = _row_of(f, '2018-12-31')   # 356,202 FHLB - 4 'Other' = 356,198, no repos
    assert r['flags'].startswith('derived:printed_debt_lines-repurchase_agreements (excludes federal funds purchased)'), (r['value'], r['flags'])


def _row_of(f, end):
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['period_end'] == end)

