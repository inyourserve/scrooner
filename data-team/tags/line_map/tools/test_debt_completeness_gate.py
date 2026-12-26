"""The completeness gate (release review 2026-12-26): a total_debt column is never served short. Synthetic balance sheets in the extract
format; the labels are the ones the review found."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resolve_all
import total_debt

SALE = ('LiabilityRelatedToSaleOfFutureRoyaltiesNoncurrent', 'Liability related to sale of future royalties', 500)
NOTE = ('LongTermDebtNoncurrent', 'Long-term debt', 900)


def _col(*extra, debt=(NOTE, SALE), dims='', hidden=()):
    """`hidden`: tags of valueless lines that have only dimensioned facts at the date; a valueless line not named here is a printed dash."""
    body = [('Assets', 'Total assets', 100000)] + list(debt) + list(extra) + [('Liabilities', 'Total liabilities', 50000),
                                                                             ('StockholdersEquity', 'Total equity', 50000)]
    lines = '~'.join('|'.join(['BS', '2', str(n), tag, '1' if tag.startswith('Custom') else '0', '0', '', lb, str(v if v is not None else '')])
                     for n, (tag, lb, v) in enumerate(body, 1))
    vals = '~'.join(f'{tag}|0|2025-12-31|{v}' for tag, _, v in body if v is not None)
    facts = '~'.join([f'{tag}|2025-12-31|{v}' for tag, _, v in body if v is not None] + [f'{tag}|2025-12-31|' for tag in hidden])
    f = dict(cik='0000000001', a='0000000001-26-000001', p='2025-12-31', lines=lines, calc='', dims=dims, notes='', facts=facts)
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=vals)], {})
    return next(r for r in rows if r['column'] == 'own')


def test_complete_column_is_served():
    r = _col()
    assert D(r['value']) == D('1400') and r['status'] == 'component_sum'


def test_a_royalty_named_line_with_no_liability_word_holds_the_column():
    r = _col(('CustomSaleOfRoyalties', 'Sale of future royalties, net', 700), debt=(NOTE,))
    assert r['value'] == '' and 'royalty_named_line_not_claimed: Sale of future royalties, net' in r['flags']


def test_deferred_royalty_revenue_accrued_royalties_and_payables_do_not_hold():
    for lb in ('Deferred revenue from sale of future royalties', 'Deferred gain on sale of royalty', 'Accrued royalties', 'Royalties payable'):
        assert D(_col(('CustomRoyaltyLine', lb, 700), debt=(NOTE,))['value']) == D('900'), lb


def test_secured_notes_and_combined_debt_and_operating_lease_hold_beside_a_royalty_liability():
    for lb in ('Secured notes', 'Debt and operating lease liabilities', 'Term facility, net of current portion, and loans (Note 7)'):
        r = _col(('CustomLine', lb, 700))
        assert r['value'] == '' and lb in r['flags'], lb


def test_lines_that_only_mention_a_debt_word_do_not_hold():
    for lb in ('Interest payable on notes', 'Operating lease liabilities', 'Other liabilities (Note 9)', 'Warrant liabilities', 'Deferred income taxes'):
        assert D(_col(('CustomLine', lb, 700))['value']) == D('1400'), lb


def test_a_claimed_line_whose_value_only_sits_on_members_holds_with_the_dims_extract_too():
    r = _col(('ConvertibleNotesPayableCurrent', 'Convertible notes, current', None), hidden=('ConvertibleNotesPayableCurrent',))
    assert r['value'] == '' and r['flags'].endswith('debt_line_without_value')


def test_a_printed_dash_is_zero_not_a_hold():
    r = _col(('ConvertibleNotesPayableCurrent', 'Convertible notes, current', None))
    assert D(r['value']) == D('1400') and r['flags'].startswith('perimeter:includes')


def test_an_absent_fact_is_not_a_printed_dash():
    # Dhairya 2026-12-27: zero is served only from a zero fact; no fact at all is blank with a reason
    r = _col(debt=(('LongTermDebtNoncurrent', 'Long-term debt', None),))
    assert r['value'] == '' and r['flags'].endswith('debt_line_without_value')


def test_a_zero_fact_serves_zero():
    r = _col(debt=(('LongTermDebtNoncurrent', 'Long-term debt', 0),))
    assert D(r['value']) == 0 and r['status'] == 'mapped'


def test_an_unclaimed_member_only_debt_line_holds_in_any_column():
    line = ('CustomLine', 'Secured notes', None)
    r = _col(line, debt=(NOTE,), hidden=('CustomLine',))
    assert r['value'] == '' and 'unclaimed_debt_line_without_face_value: Secured notes' in r['flags']
    assert D(_col(line, debt=(NOTE,))['value']) == D('900')


def test_royalties_payable_and_accrued_royalties_are_out_not_held():
    for lb in ('Royalties', 'Royalties payable', 'Accrued royalties', 'Royalty obligations to licensors, accrued'):
        assert D(_col(('CustomRoyaltyLine', lb, 700), debt=(NOTE,))['value']) == D('900'), lb


def test_the_note_total_part_passes_the_served_node_grammar():
    fx = json.load(open(os.path.join(HERE, 'fixture_royalty_sale_debt.json')))['QURE']
    r = next(r for r in total_debt.run([fx], [dict(cik=fx['cik'], a=fx['a'], p=fx['p'], vals=fx['vals'])], {}) if r['column'] == 'own')
    rows = [dict(ticker='QURE', period_end=r['period_end'], data_point='total_debt', status=r['status'], value=D(r['value']),
                 nodes=r['parts'], accession=r['accession'], column='own')]
    assert resolve_all.normalize_nodes(rows, [fx]) == 0
    assert 'OtherAccountsPayableAndAccruedLiabilities=5523000.0000 [NOTE]' in rows[0]['nodes']


def test_a_line_printed_only_in_group_columns_is_never_dropped_from_a_sum():
    body = [('MfgMember', 'Manufacturing group', None), ('FinMember', 'Finance group', None), ('Assets', 'Total assets', 100000),
            ('LongTermDebtNoncurrent', 'Long-term debt', 900), ('NotesPayableCurrent', 'Notes payable', None),
            ('Liabilities', 'Total liabilities', 50000), ('StockholdersEquity', 'Total equity', 50000)]
    lines = '~'.join('|'.join(['BS', '2', str(n), tag, '0', '0', '', lb, str(v if v is not None else '')]) for n, (tag, lb, v) in enumerate(body, 1))
    facts = [f'{tag}|2025-12-31|{v}' for tag, _, v in body if v is not None]
    facts += [f'{t}|2025-12-31||{m}|LegalEntity={m};|{v}' for t, m, v in (('Liabilities', 'Mfg', 30000), ('Liabilities', 'Fin', 20000), ('NotesPayableCurrent', 'Fin', 400))]
    f = dict(cik='1', a='x', p='2025-12-31', lines=lines, calc='', dims='', notes='', facts='~'.join(facts))
    vals = '~'.join(f'{tag}|0|2025-12-31|{v}' for tag, _, v in body if v is not None)
    r = next(r for r in total_debt.run([f], [dict(cik='1', a='x', p=f['p'], vals=vals)], {}) if r['column'] == 'own')
    assert r['value'] == '' and r['flags'].endswith('debt_line_without_value'), (r['value'], r['flags'])
