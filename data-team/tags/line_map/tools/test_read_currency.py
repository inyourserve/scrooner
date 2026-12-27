"""The printed-currency reader on saved filing text (no network). Fixtures: NXT 20-F FY2021 (statements in EX-15.1, printed
CAD, much of it tagged USD) and Recon 20-F FY2021 (RMB statements with a US$ convenience column)."""
import csv
import json
from pathlib import Path

import pytest
import read_captions
import read_currency

FX = json.loads((Path(__file__).with_name('fixture_currency_text.json')).read_text())
NXT, RECON = FX['nxt_0001654954-22-005703'], FX['recon_0001104659-21-139057']


def read(*documents):
    return read_currency.decide([read_currency.scan(read_currency.text_of(d)) for d in documents])


def test_nxt_prints_canadian_dollars():
    assert read(NXT['primary'], NXT['ex15.1']) == ('established', {'CAD'})


def test_recon_prints_yuan_and_a_us_dollar_convenience_column():
    assert read(RECON['primary']) == ('established', {'CNY', 'USD'})


FIGURES = ' Assets 1,000,000 2,000,000 3,000,000'


@pytest.mark.parametrize('text,expected', [
    ('Consolidated Balance Sheets (in thousands, except share data)' + FIGURES, ('unestablished', set())),
    ('Balance sheet hedges (in euros)' + FIGURES, ('ambiguous', {'EUR'})),                          # one heading, a note
    ('The reporting currency of our Irish subsidiary is the Euro.', ('unestablished', set())),
    ('The functional currency of the Company is RMB.', ('unestablished', set())),
    ('Consolidated Balance Sheets (in U.S. dollars)' + FIGURES + ' Consolidated Statements of Operations (in U.S. dollars)'
     + FIGURES + ' The Company’s reporting currency is the U.S. dollar.', ('established', {'USD'})),
    ('Consolidated Balance Sheets (in Canadian dollars)' + FIGURES + ' Consolidated Statements of Cash Flows (in Canadian '
     'dollars)' + FIGURES + ' The consolidated financial statements are presented in U.S. dollars.',
     ('ambiguous', {'CAD', 'USD'})),
])
def test_what_is_and_is_not_established(text, expected):
    assert read(text) == expected


def test_a_basis_sentence_without_a_heading_reads_the_annex_too(monkeypatch):
    base = 'https://www.sec.gov/Archives/edgar/data/1009922/000165495422005703'
    row = '<tr><td>1</td><td>d</td><td><a href="/ix?doc=/Archives/{0}.htm">{0}</a></td><td>{1}</td></tr>'
    pages = {base + '/0001654954-22-005703-index.htm': row.format('f', '20-F') + row.format('x', 'EX-15.1'),
             'https://www.sec.gov/Archives/f.htm': NXT['primary'], 'https://www.sec.gov/Archives/x.htm': NXT['ex15.1']}
    fetched = []
    monkeypatch.setattr(read_currency.face_caption, '_fetch', lambda url, agent: fetched.append(url) or pages[url])
    got = read_currency.read_one(dict(cik='1009922', a='0001654954-22-005703'), 'test', None)
    assert (got['status'], got['printed'], len(fetched)) == ('established', ['CAD'], 3)


def test_run_checkpoints_and_merges_into_the_guard_file(tmp_path, monkeypatch):
    held = tmp_path / 'w.json'
    held.write_text(json.dumps([dict(a='a1', cik='1')]))
    seen = []

    def one(c, agent, cache):
        seen.append(c['a'])
        return dict(accession=c['a'], cik=c['cik'], status='established', printed=['CNY', 'USD'], quotes=['q'],
                    statements=True, url='u')

    monkeypatch.setattr(read_captions, 'read_one', one)
    monkeypatch.setenv('SEC_USER_AGENT', 'test')
    out = tmp_path / 'out'
    read_captions.run(str(held), '1/1', str(out))
    read_captions.run(str(held), '1/1', str(out))
    assert seen == ['a1']
    read_currency.merge(str(out), str(tmp_path / 'p.csv'))
    with open(tmp_path / 'p.csv') as fh:
        assert list(csv.DictReader(fh)) == [dict(accession='a1', cik='1', status='established', printed='CNY|USD')]
