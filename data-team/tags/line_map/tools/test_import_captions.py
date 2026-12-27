"""import_captions: a finished read becomes printed_caption.csv rows, offline, without touching recorded rows."""
import csv
import gzip
import json

import import_captions as ic


def setup(tmp_path):
    run = tmp_path / 'run'
    (run / 'done').mkdir(parents=True)
    (run / 'tables').mkdir()
    rows = [['Current portion of debt', ['500'], 'Current liabilities:', 'Current portion of debt | 500'],
            ['Long-term debt', ['900'], 'Current liabilities:', 'Long-term debt | 900'],
            ['Total liabilities', ['1400'], '', 'Total liabilities | 1,400']]
    (run / 'tables' / 'A.json').write_text(json.dumps([['https://www.sec.gov/x.htm', [rows], []]]))
    (run / 'done' / 'A.json').write_text('{}')
    held = [{'cik': '1', 'a': a, 'values': ['500', '900', '1400'],
             'lines': [{'tag': 'DebtCurrent', 'lb': 'Debt', 'vals': ['500']}, {'tag': 'LongTermDebtNoncurrent', 'lb': 'Long-term debt', 'vals': ['900']},
                       {'tag': 'OtherLiabilities', 'lb': 'Other', 'vals': ['77']}]} for a in ('A', 'B')]
    (tmp_path / 'held.json').write_text(json.dumps(held))
    return str(tmp_path / 'held.json'), str(run), tmp_path / 'out.csv.gz'


def run_import(held, run, out, *extra):
    return ic.main([held, run, '--out', str(out), '--reviewed', str(out.parent / 'reviewed.csv'), *extra])


def test_read_becomes_rows_with_provenance_and_is_repeatable(tmp_path, capsys):
    held, run, out = setup(tmp_path)
    run_import(held, run, out)
    assert not out.exists()   # a dry run writes nothing
    run_import(held, run, out, '--write')
    got = list(csv.DictReader(gzip.open(out, 'rt')))
    assert [(r['accession'], r['tag'], r['printed_caption'], r['row'], r['source']) for r in got] == [
        ('A', 'DebtCurrent', 'Current portion of debt', '0:0', 'https://www.sec.gov/x.htm'),
        ('A', 'LongTermDebtNoncurrent', 'Long-term debt', '0:1', 'https://www.sec.gov/x.htm')]
    assert 'filings read 1 of 2' in capsys.readouterr().out   # B has no finished read: nothing is recorded for it
    before = out.read_bytes()
    run_import(held, run, out, '--write')
    assert out.read_bytes() == before


def test_a_reviewed_row_wins(tmp_path, capsys):
    held, run, out = setup(tmp_path)
    (tmp_path / 'reviewed.csv').write_text('accession,cik,tag,printed_caption,header,row,face_row,source\nA,1,DebtCurrent,Reviewed caption,,9:9,x,y\n')
    new = run_import(held, run, out, '--write')
    assert [r[2] for r in new] == ['LongTermDebtNoncurrent']
    assert [r['tag'] for r in csv.DictReader(gzip.open(out, 'rt'))] == ['LongTermDebtNoncurrent']
    assert "does not repeat 1 [('A', 'DebtCurrent')]" in capsys.readouterr().out
