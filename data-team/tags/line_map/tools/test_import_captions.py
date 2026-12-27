"""import_captions: a finished read becomes printed_caption.csv rows, offline, without touching recorded rows."""
import csv
import gzip
import json
import pathlib

import pytest

import caption_store as cs
import import_captions as ic
import total_debt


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
    return ic.main([held, run, '--out', str(out), '--reviewed', str(out.parent / 'reviewed.csv'),
                    '--manifest', str(out.parent / 'manifest.json'), *extra])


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


def test_the_manifest_names_the_bytes_and_a_wrong_download_fails(tmp_path):
    held, run, out = setup(tmp_path)
    manifest, got = str(tmp_path / 'manifest.json'), str(tmp_path / 'got.csv.gz')
    run_import(held, run, out, '--write')
    m = cs.read_manifest(manifest)
    assert m['rows'] == 2 and m['read_window']['filings_read'] == 1 and m['read_window']['filings_held'] == 2
    assert m['read_window']['filings_not_read'] == ['B']
    assert m['object'] == f"captions/{m['sha256'][:12]}/out.csv.gz"
    good = out.read_bytes()

    def download(body):
        return lambda _, dest: pathlib.Path(dest).write_bytes(body)

    cs.fetch(got, manifest, download(good))
    assert pathlib.Path(got).read_bytes() == good
    with pytest.raises(cs.CaptionMismatch, match='sha256'):
        cs.fetch(got, manifest, download(good + b'x'))
    assert pathlib.Path(got).read_bytes() == good and not pathlib.Path(got + '.part').exists()   # the good copy is left
    cs.require(got, manifest)
    pathlib.Path(got).write_bytes(b'changed')
    with pytest.raises(cs.CaptionMismatch):
        cs.require(got, manifest)
    absent = str(tmp_path / 'absent.csv.gz')
    with pytest.MonkeyPatch.context() as env:
        env.delenv('SUPABASE_URL', raising=False)
        with pytest.raises(cs.CaptionMismatch, match='missing'):
            cs.require(absent, manifest)
    with pytest.raises(cs.CaptionMismatch, match='sha256'):
        cs.require(absent, manifest, download(b'other'))
    assert cs.require(absent, manifest, download(good)) is True and pathlib.Path(absent).read_bytes() == good
    cs.require(str(tmp_path / 'absent.csv.gz'), str(tmp_path / 'no-manifest.json'))   # nothing published: nothing required


def test_upload_sends_only_the_manifests_bytes_and_reads_them_back(tmp_path):
    held, run, out = setup(tmp_path)
    manifest, stored = str(tmp_path / 'manifest.json'), {}
    run_import(held, run, out, '--write')
    post = lambda m, body: stored.__setitem__(m['object'], body)
    cs.upload(str(out), manifest, post, lambda m, dest: pathlib.Path(dest).write_bytes(stored[m['object']]))
    assert list(stored.values()) == [out.read_bytes()]
    with pytest.raises(cs.CaptionMismatch):   # what Storage holds is not what was sent
        cs.upload(str(out), manifest, post, lambda m, dest: pathlib.Path(dest).write_bytes(b'other'))
    out.write_bytes(b'not the read')
    stored.clear()
    with pytest.raises(cs.CaptionMismatch):
        cs.upload(str(out), manifest, post, None)
    assert not stored


def test_a_filing_whose_read_failed_serves_nothing():
    rows = [dict(accession=a, value='5', status='mapped', r_pages='x', flags='') for a in ('A', 'B')]
    total_debt.hold_unread_filings(rows, {'read_window': {'filings_not_read': ['B']}})
    assert [(r['value'], r['flags']) for r in rows] == [('5', ''), ('', 'caption_unread')]
