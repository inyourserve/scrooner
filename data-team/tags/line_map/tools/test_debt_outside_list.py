"""A balance-sheet liability line the filer labels a borrowing is debt even when its us-gaap element is outside the DEBT list
(filing-checked sample 2026-12-26, X239, class A, .runs/2026-12-26-allowlist-memberonly-sample.csv: 10 of 15 wrong). The five sampled
cells that were right (two capitalization totals, three related-party lines already served) must not move. Fixtures are the
balance sheets of the sampled filings, trimmed."""
import json, os, sys
from decimal import Decimal as D
import pytest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt

FX = json.load(open(os.path.join(HERE, 'fixture_outside_list_debt.json')))


def _own(t):
    f = FX[t]
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['column'] == ('comparative' if t in ('OGS', 'HYEX', 'CCB') else 'own'))   # the sampled column


@pytest.mark.parametrize('ticker,filed,tag', [
    ('SM', '1575334000', 'SeniorLongTermNotes'),            # served 0
    ('KO', '45492000000', 'NotesAndLoansPayable'),          # served 43,941M
    ('GPMT', '732848000', 'BeneficialInterest'),            # served 17.5M: securitized debt obligations + secured credit facility
    ('TNL', '5313000000', 'NonRecourseDebt'),               # served 3,379M
    ('CCB', '33529000', 'JuniorSubordinatedNotes')])        # served 29.95M, 2017 column
def test_labelled_borrowing_outside_the_list_is_claimed(ticker, filed, tag):
    r = _own(ticker)
    assert D(r['value']) == D(filed) and tag in r['tags'].split('+')


@pytest.mark.parametrize('ticker,filed', [
    ('HTO', '1655903000'), ('OGS', '1204167000'),           # capitalization totals are not borrowings
    ('HYEX', '2639159'), ('GBCS', '37979184'), ('MUX', '55745000')])   # related-party debt already served, once
def test_right_cells_do_not_move(ticker, filed):
    assert D(_own(ticker)['value']) == D(filed)


@pytest.mark.parametrize('ticker,value', [('EXC', '3926000000'), ('ARI', '389655000')])
def test_member_only_lines_are_not_claimed_by_this_rule(ticker, value):
    # EXC / ARI miss member-only lines (class B, its own rule on work/de/total-debt-member-only); the label rule needs a printed value
    r = _own(ticker)
    assert not any(x in r['tags'] for x in ('LongTermDebtNoncurrent', 'SecuredDebt'))


@pytest.mark.parametrize('label', [
    'Capitalization, long-term debt and equity', 'Total long-term debt', 'Accrued interest on debt', 'Derivative on convertible debt',
    'Deferred debt issuance costs', 'Debt securities sold, not yet purchased', 'Bad debt reserve', 'Operating lease debt'])
def test_labels_that_are_not_borrowings(label):
    assert not total_debt.face_borrowing(dict(custom=False, tag='OtherNotBorrowing', lb=label))


@pytest.mark.parametrize('label', [
    'Senior Notes, net', 'Term loans, net', 'Junior subordinated debt securities', 'Loans and notes payable',
    'Debt (less unamortized debt issuance costs of $35)', 'Long-term debt, net of current portion and issuance costs'])
def test_labels_that_are_borrowings(label):
    assert total_debt.face_borrowing(dict(custom=False, tag='SeniorLongTermNotes', lb=label))


def _made(lines, vals=''):
    f = dict(cik='1', a='0000000001-23-000001', p='2022-12-31', fd='2023-03-01', calc='',
             lines='~'.join(f"BS|2|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, lb, v) in enumerate(lines)))
    rows = total_debt.run([f], [dict(cik='1', a=f['a'], p=f['p'], vals=vals)], {})
    return next(r for r in rows if r['column'] == 'own')


def test_current_portion_claimed_by_label_is_not_added_again_from_the_note():
    # 0001437749-23-008062: 'Current maturities of long-term debt' is NotesAndLoansPayableCurrent; the note also tags LongTermDebtCurrent
    r = _made([('Assets', 'Total assets', 900), ('NotesAndLoansPayableCurrent', 'Current maturities of long-term debt', 77),
               ('LongTermDebtNoncurrent', 'Long-term debt, net of current portion', 349)],
              'LongTermDebtCurrent|0|2022-12-31|77')
    assert D(r['value']) == D(426)


def test_an_equity_line_labelled_debt_securities_is_not_claimed():
    # SYF FY2022: AccumulatedOtherComprehensiveIncome... labelled 'Debt securities' -93M
    r = _made([('Assets', 'Total assets', 900), ('LongTermDebt', 'Total borrowings', 141),
               ('AccumulatedOtherComprehensiveIncomeLossAvailableForSaleSecuritiesAdjustmentNetOfTax', 'Debt securities', -9)])
    assert D(r['value']) == D(141)


@pytest.mark.parametrize('key,value', [('CACC2017', '3070800000'), ('CACC2023Q3', '4940800000')])   # served 2,528.0 and 4,144.8 (R68, R63)
def test_cacc_senior_notes_are_claimed_from_the_face_line_not_from_the_list(key, value):
    assert not total_debt.DEBT.match('SeniorLongTermNotes')   # the statement's own line decides (X239), never a list entry
    r = _own(key)
    assert D(r['value']) == D(value) and 'SeniorLongTermNotes' in r['tags'].split('+')
    assert 'face liability line the filing labels a borrowing' in r['parts']
