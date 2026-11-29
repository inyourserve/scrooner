"""A quarter the fsn-notes bucket lacks closes only the file path of StructureCache: a filing the store holds in
fsn.* is still read from the database (CIK 1754301 and 1666700, 14 cells UNCHECKED "2026m11 not in bucket", 2026-11-29)."""

from pathlib import Path

from scrooner_pipeline.proof import runner
from scrooner_pipeline.proof.runner import StructureCache


def test_missing_quarter_still_reads_stored_filings_from_the_database(monkeypatch):
    stored = {"B": object()}
    calls = {"files": 0}

    def fake_db(conn, need, with_dims=False):
        return {a: stored[a] for a in need if a in stored}

    def fake_files(root, q, need, with_dims=False):
        calls["files"] += 1
        raise FileNotFoundError(q)

    monkeypatch.setattr(runner, "load_filings", fake_db)
    monkeypatch.setattr(runner, "load_quarter", fake_files)
    cache = StructureCache(Path("."), object(), "db")  # conn is only handed to load_filings
    # company 1: its 2026m11 filing is not stored and the bucket has no such month: the quarter closes
    assert cache.get_many({"2026m11": {"A"}}) == {}
    assert "2026m11" in cache.missing_quarters
    # company 2: its 2026m11 filing IS stored; it must still be found, with no second bucket request
    got = cache.get_many({"2026m11": {"B"}})
    assert got == {"B": stored["B"]}
    assert calls["files"] == 1
