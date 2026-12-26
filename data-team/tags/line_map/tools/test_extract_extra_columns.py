"""The extract carries three additive columns, `dims`, `notes` and `facts` (facts for total_debt). The resolver on this code does not
read them: its output is the same with the columns present, and assemble carries them into filings.json without touching anything else."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import standard_run
import total_debt

LINES = '~'.join('|'.join(['BS', '2', str(n), tag, '0', '0', '', label, str(val)]) for n, tag, label, val in (
    (1, 'Assets', 'Total assets', 1000000), (10, 'LongTermDebtCurrent', 'Current portion of long-term debt', 100),
    (11, 'LongTermDebtNoncurrent', 'Long-term debt', 900), (20, 'Liabilities', 'Total liabilities', 500000),
    (30, 'StockholdersEquity', 'Total equity', 500000)))
VALS = 'LongTermDebtCurrent|0|2025-12-31|100~LongTermDebtNoncurrent|0|2025-12-31|900'
EXTRA = dict(dims='LongTermDebtNoncurrent|2025-12-31|5000|DebtInstrumentAxis=NotesMember',
             notes='LongTermDebtNoncurrent|2025-12-31|7000|DebtInstrumentAxis=NotesMember',
             facts='LongTermDebtNoncurrent|2025-12-31|8000')
ROW = dict(cik='1', a='0000000001-26-000001', p='2025-12-31', lines=LINES, calc='')


def _assemble(tmp_path, name, **extra):
    d = tmp_path / name
    d.mkdir()
    (d / 'lines.jsonl').write_text(json.dumps(dict(ROW, **extra)) + '\n')
    standard_run.assemble(str(d))
    return {p.name: json.loads(p.read_text()) for p in d.glob('*.json')}


def test_assemble_adds_only_the_new_keys(tmp_path):
    plain, extra = _assemble(tmp_path, 'plain'), _assemble(tmp_path, 'extra', **EXTRA)
    assert {k: extra['filings.json'][0].pop(k) for k in EXTRA} == EXTRA
    assert extra == plain


def test_total_debt_output_is_unchanged_with_the_extra_columns(tmp_path):
    def run(f):
        return total_debt.run([f], [dict(cik=f['cik'], a=f['a'], p=f['p'], vals=VALS)], {})
    plain = run(_assemble(tmp_path, 'plain')['filings.json'][0])
    extra = run(_assemble(tmp_path, 'extra', **EXTRA)['filings.json'][0])
    assert plain == extra
    assert [r['value'] for r in plain if r['column'] == 'own'] == ['1000']


def test_extract_sql_returns_the_new_columns_after_the_existing_ones():
    sql = open(os.path.join(HERE, 'extract.sql')).read()
    assert "k.check_id='cf_parts_eq_change') ties,\n" in sql and ' dims,\n' in sql and ' notes,\n' in sql and sql.rstrip().endswith(' facts\nfrom fl;')
