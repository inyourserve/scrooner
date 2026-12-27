"""The sharded caption reader: shards cover the list once, and a checkpointed filing is not read again (no network)."""
import csv
import json

import pytest
import read_captions


def test_shards_cover_every_filing_once():
    filings = [dict(a=str(i)) for i in range(10)]
    got = [c['a'] for i in (1, 2, 3) for c in read_captions.shard(filings, f'{i}/3')]
    assert sorted(got) == sorted(c['a'] for c in filings)
    with pytest.raises(SystemExit):
        read_captions.shard(filings, '0/3')


def test_a_checkpointed_filing_is_not_read_again_and_a_failed_one_is(tmp_path, monkeypatch):
    held = tmp_path / 'held.json'
    held.write_text(json.dumps([dict(a='a1', cik='1'), dict(a='a2', cik='2')]))
    seen = []

    def read_one(c, agent, cache):
        seen.append(c['a'])
        if c['a'] == 'a2' and seen.count('a2') == 1:
            raise TimeoutError
        return dict(rows=[[c['a'], c['cik'], 'Tag', 'Caption', '', '1:1', 'Caption | 5', 'url']], unread=[], interbank=[])

    monkeypatch.setattr(read_captions, 'read_one', read_one)
    monkeypatch.setenv('SEC_USER_AGENT', 'test')
    out = tmp_path / 'out'
    read_captions.run(str(held), '1/1', str(out))
    read_captions.run(str(held), '1/1', str(out))
    assert seen == ['a1', 'a2', 'a2']
    read_captions.merge(str(out), str(tmp_path / 'c.csv'))
    with open(tmp_path / 'c.csv') as fh:
        assert [r['accession'] for r in csv.DictReader(fh)] == ['a1', 'a2']
