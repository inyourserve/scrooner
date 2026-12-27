"""A printed '—' on the 10-K face is a zero the extract cannot see (the R viewer renders it blank): face_dash.py reads it, total_debt
serves it only with no member figure, no repo line and no unclaimed borrowing line beside it. Dhairya ruling 2026-12-27."""
import json, os, sys
from decimal import Decimal as D
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import face_dash
import total_debt

FX = json.load(open(os.path.join(HERE, 'fixture_debt_primary_facts.json')))


def _row(f, column='own'):
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == column)


def _page(row, total='Total liabilities'):
    return f'<table><tr>{row}</tr><tr><td>{total}</td><td>500</td><td>400</td></tr></table>'


def _cells(*cells):
    return ''.join(f'<td>{c}</td>' for c in cells)


def test_a_dash_is_read_only_when_the_other_column_matches_the_filing():
    line = dict(tag='LongTermLineOfCredit', lb='Debt, net', other=['27000000'])
    assert face_dash.evidence(_page(_cells('Debt, net', '\u200b', '$', '—', '', '27,000')), line)
    assert not face_dash.evidence(_page(_cells('Debt, net', '—', '99,999')), line)        # not this filing's other column
    assert not face_dash.evidence(_page(_cells('Debt, net', '', '27,000')), line)          # nothing printed
    assert not face_dash.evidence(_page(_cells('Debt, net', '27,000', '27,000')), line)    # no dash
    assert not face_dash.evidence(_page(_cells('Debt, net', '6', '—', '27,000')), line)    # a note column: not two value cells
    assert not face_dash.evidence(_page(_cells('Debt, net', '—', '27,000'), 'Total equity'), line)   # not a balance sheet table
    assert not face_dash.evidence(_page(_cells('Debt, net', '—', '—')), line)              # the other column has a figure


def test_a_recorded_face_dash_serves_zero_and_without_it_the_cell_is_held(monkeypatch):
    r = _row(FX['TTD18'])   # 0001564590-19-003906: 'Debt, net — / 27,000'
    assert r['value'] and D(r['value']) == 0 and 'printed dash on the 10-K face' in r['parts'], (r['value'], r['flags'])
    monkeypatch.setattr(total_debt, 'PRINTED_DASH', frozenset())
    r = _row(FX['TTD18'])
    assert r['value'] == '' and r['flags'].endswith('debt_line_without_value')


def test_a_member_figure_on_the_line_beats_the_dash():
    f = dict(FX['TTD18'])
    f['facts'] += '~LongTermLineOfCredit|2018-12-31||SubCo|LegalEntity=SubCo;|5000000'   # a co-registrant figure: not evidence of a value, but no dash-zero either
    assert _row(f)['value'] == ''


def test_a_dash_beside_an_unclaimed_borrowing_line_stays_held():
    f = dict(FX['TTD18'])   # the same balance sheet with every line number doubled, and a borrowing line between two of them
    rows = [x.split('|') for x in f['lines'].split('~')]
    for x in rows: x[2] = str(int(x[2]) * 2)
    n = next(int(x[2]) for x in rows if x[3] == 'LongTermLineOfCredit')
    rows.append(['BS', '2', str(n + 1), 'CustomMidcap', '1', '0', 'terseLabel', 'Midcap loan', '39264000'])
    f['lines'] = '~'.join('|'.join(x) for x in rows)
    assert _row(f)['value'] == ''


# Dhairya 2026-12-27: a payable to note holders follows the filer's own classification, never its label. CIK 1848275 has no
# debt note or borrowings caption and the holders bear the portfolio losses: 6,139,179 at 2024-03-31 is held.
def test_holders_of_notes_outside_borrowings_is_held():
    r = _row(FX['NOTES24'], 'comparative')
    assert r['value'] == '' and 'structured_note_unclassified: Payable to holders of structured notes' in r['flags'], (r['value'], r['flags'])
    assert 'PayableToHoldersOfStructureNotes' not in r['tags']


@pytest.mark.parametrize('how', ['debt_calculation', 'debt_total', 'borrowings_caption'])
def test_holders_of_notes_the_filer_classifies_as_debt_is_served(how, monkeypatch):
    f = dict(FX['NOTES24'])
    if how == 'debt_calculation':
        f['calc'] += '~3|DebtAndCapitalLeaseObligations|PayableToHoldersOfStructureNotes|1'
    elif how == 'debt_total':
        f['vals'] += '~LongTermDebt|0|2024-03-31|6139179.0000'
    else:
        f['lines'] = f['lines'].replace('BS|3|31|', 'BS|3|30|BorrowingsAbstract|0|0|terseLabel|Borrowings|~BS|3|31|')
    # the face caption of the line, as CIK 1848275 prints it
    monkeypatch.setitem(total_debt.PRINTED_CAPTION, (f['a'], 'PayableToHoldersOfStructureNotes'),
                        dict(row='1:1', printed_caption='Payable to holders of structured notes', header=''))
    r = _row(f, 'comparative')
    assert r['value'] and D(r['value']) == D('6139179'), (r['value'], r['flags'], r['parts'])


def _with_liability_line(tag, label):
    """TTD FY2018 (a recorded printed dash on 'Debt, net') with every line number doubled and one more liability line with a figure."""
    f = dict(FX['TTD18'])
    rows = [x.split('|') for x in f['lines'].split('~')]
    for x in rows: x[2] = str(int(x[2]) * 2)
    n = next(int(x[2]) for x in rows if x[3] == 'LongTermLineOfCredit')
    rows.append(['BS', '2', str(n + 1), tag, '1', '0', 'terseLabel', label, '39264000'])
    f['lines'] = '~'.join('|'.join(x) for x in rows)
    return f


# DASH_BLOCKING_WORD_LB is wider than the overdraft pattern BORROWING_WORD_LB: one name defined twice had silently narrowed it
@pytest.mark.parametrize('label', ['Installment bonds', 'Advances from members', 'Debentures held by trust'])
def test_a_dash_beside_bonds_debentures_or_advances_stays_held(label):
    assert _row(_with_liability_line('CustomThing', label))['value'] == ''


def test_a_note_reference_in_a_caption_does_not_read_as_a_borrowing():
    r = _row(_with_liability_line('CustomLeaseThing', 'Deferred compensation liabilities (Note 14)'))
    assert r['value'] and D(r['value']) == 0, (r['value'], r['flags'])
