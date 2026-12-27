"""A debt line the balance sheet tags only with a member is claimed by its line role (filing-checked sample 2026-12-26, X238, class B,
.runs/2026-12-26-allowlist-memberonly-sample.csv: 14 of 15 wrong). The members are the ones the statement itself presents, never a
list. SYF is the double-count guard: its printed 'Long-term Debt' already contains the member-only securitization line. Fixtures are
the balance sheets of the sampled filings, trimmed."""
import json, os, sys
from decimal import Decimal as D
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import total_debt, resolve_all, standard_run

FX = json.load(open(os.path.join(HERE, 'fixture_member_only_debt.json')))


def _col(t, date, **change):
    f = dict(FX[t], **change)
    rows = total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=f['vals'])], {})
    return next(r for r in rows if r['period_end'] == date)


def test_exc_nonrelated_party_long_term_debt_and_financing_trusts():
    r = _col('EXC', '2023-12-31')   # served 3,926M; filing 44,008M
    assert D(r['value']) == D('44008000000')
    assert 'LongTermDebtNoncurrent[RelatedPartyTransactionsByRelatedParty=NonrelatedParty]' in r['tags']


def test_ari_every_presented_debt_type_member_of_each_line():
    r = _col('ARI', '2022-12-31')   # served 389.7M; filing 6,951.63M (participations sold not counted)
    assert D(r['value']) == D('6951630000')


def test_syf_printed_subtotal_is_not_added_to_its_parts():
    r = _col('SYF', '2016-12-31')   # served 27,906M (senior notes twice); filing 20,147M
    assert D(r['value']) == D('20147000000') and r['tags'] == 'LongTermDebt'
    assert 'subtotal' in r['flags']


def test_only_members_the_statement_presents_are_taken():
    # drop EXC's 'Nonrelated Party' member row: its facts are then a note breakdown, not a face line
    lines = '~'.join(s for s in FX['EXC']['lines'].split('~') if 'NonrelatedPartyMember' not in s)
    r = _col('EXC', '2023-12-31', lines=lines)
    assert 'LongTermDebtNoncurrent' not in r['tags'] and 'LongTermDebtNoncurrent has no value' in r['flags']


def test_two_presented_axes_that_disagree_take_nothing():
    facts = {('SecuredDebt', 'd'): {'A': {'X': D(5)}, 'B': {'Y': D(6)}}}
    assert total_debt.member_parts(facts, {'X', 'Y'}, 'SecuredDebt', 'd') == []
    facts[('SecuredDebt', 'd')]['B']['Y'] = D(5)   # two views of one line: taken once
    assert total_debt.member_parts(facts, {'X', 'Y'}, 'SecuredDebt', 'd') == [('SecuredDebt[A=X]', D(5))]


def test_hov_net_of_debt_costs_is_not_a_debt_line():
    r = _col('HOV', '2017-10-31')
    assert 'LiabilitiesFromInventoryRealEstateNotOwned' not in r['tags']
    # X270: LongTermDebt is claimed at 1,609,509 and the face row prints 1,627,674: the figure is not printed, held
    assert r['value'] == '' and r['flags'].startswith('face_caption_unclear: Notes payable and term loan'), (r['value'], r['flags'])


def test_member_lines_above_total_liabilities_are_not_added():
    f = FX['ARI']
    lines = '~'.join(s.rsplit('|', 1)[0] + '|1000000' if s.split('|')[3] == 'Liabilities' else s for s in f['lines'].split('~'))
    r = _col('ARI', '2023-12-31', lines=lines)
    assert '[' not in r['tags'] and 'exceed total liabilities' in r['flags']


def test_member_parts_pass_the_node_grammar():
    r = _col('EXC', '2023-12-31')
    rows = [dict(ticker='EXC', period_end=r['period_end'], data_point='total_debt', status=r['status'], value=D(r['value']),
                 nodes=r['parts'], accession=r['accession'], column='own')]
    assert resolve_all.normalize_nodes(rows, [FX['EXC']]) == 0
    assert 'LongTermDebtNoncurrent[RelatedPartyTransactionsByRelatedParty=NonrelatedParty]=39692000000' in rows[0]['nodes']


def test_assemble_carries_the_dims_column(tmp_path):
    f = FX['EXC']
    (tmp_path / 'lines.jsonl').write_text(json.dumps(dict(cik=f['cik'], a=f['a'], p=f['p'], lines=f['lines'], calc='', dims=f['dims'], notes=None, facts=None)) + '\n')
    standard_run.assemble(str(tmp_path))
    assert json.load(open(tmp_path / 'filings.json'))[0]['dims'] == f['dims']
    assert json.load(open(tmp_path / 'filings.json'))[0]['notes'] == ''
    sql = open(os.path.join(HERE, 'extract.sql')).read()
    assert ' dims,\n' in sql and ' notes,\n' in sql and ' facts\nfrom fl;' in sql
