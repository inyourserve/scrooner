"""common/storage_cache: immutable Storage objects are downloaded once; mutable paths never; every failure falls back."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from scrooner_pipeline.common import fsn_read_cache as rc
from scrooner_pipeline.common import storage_cache as sc

P = "2024q1/2024q1_num.tsv.zst"
BODY = b"x" * 100


class Fake:
    """A Storage object: info() and download_to() with call counters."""

    def __init__(self, body=BODY, etag="e1"):
        self.body, self.etag = body, etag
        self.downloads = 0
        self.info_raises = False

    def info(self):
        if self.info_raises:
            raise RuntimeError("info down")
        return {"size": len(self.body), "etag": self.etag}

    def download_to(self, p: Path):
        self.downloads += 1
        p.write_bytes(self.body)


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("SCROONER_STORAGE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("SCROONER_STORAGE_CACHE", raising=False)
    monkeypatch.setattr(sc, "MIN_FREE_BYTES", 0)
    return tmp_path


def get(fake, dest, bucket="fsn-notes", path=P, **kw):
    return sc.ensure(
        bucket, path, dest, download_to=fake.download_to, info=fake.info, **kw
    )


def test_hit_makes_no_download(tmp_path):
    f = Fake()
    get(f, tmp_path / "a" / "x")
    get(f, tmp_path / "b" / "x")
    assert f.downloads == 1
    assert (tmp_path / "b" / "x").read_bytes() == BODY


def test_size_mismatch_refetches(tmp_path):
    f = Fake()
    get(f, tmp_path / "a")
    f.body = b"y" * 150  # the object was replaced in Storage
    get(f, tmp_path / "b")
    assert f.downloads == 2 and (tmp_path / "b").read_bytes() == f.body


def test_etag_mismatch_refetches(tmp_path):
    f = Fake()
    get(f, tmp_path / "a")
    f.etag = "e2"  # same size, new object
    get(f, tmp_path / "b")
    assert f.downloads == 2


def test_corrupt_cached_file_refetches(tmp_path):
    f = Fake()
    get(f, tmp_path / "a")
    (sc.cache_dir() / "fsn-notes" / P).write_bytes(b"z" * 10)
    get(f, tmp_path / "b")
    assert f.downloads == 2 and (tmp_path / "b").read_bytes() == BODY


def test_sha_mismatch_refetches_and_match_hits(tmp_path):
    f = Fake()
    good = hashlib.sha256(BODY).hexdigest()
    get(f, tmp_path / "a", expected_sha256=good)
    get(f, tmp_path / "b", expected_sha256=good)
    assert f.downloads == 1
    # a wrong expected hash is never a hit: refetched (cache fill rejected), then the plain download runs
    get(f, tmp_path / "c", expected_sha256="0" * 64)
    assert f.downloads == 3
    assert not (sc.cache_dir() / "fsn-notes" / (P + ".meta")).exists()


def test_disabled_downloads_every_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SCROONER_STORAGE_CACHE", "0")
    f = Fake()
    get(f, tmp_path / "a")
    get(f, tmp_path / "b")
    assert f.downloads == 2 and not (sc.cache_dir() / "fsn-notes").exists()


def test_info_error_falls_back_to_download(tmp_path):
    f = Fake()
    f.info_raises = True
    get(f, tmp_path / "a")
    assert f.downloads == 1 and (tmp_path / "a").read_bytes() == BODY


def test_unwritable_cache_falls_back(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    monkeypatch.setenv("SCROONER_STORAGE_CACHE_DIR", str(blocker / "sub"))
    f = Fake()
    get(f, tmp_path / "a")
    assert (tmp_path / "a").read_bytes() == BODY


def test_low_free_disk_skips_caching(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "MIN_FREE_BYTES", 10**18)
    f = Fake()
    get(f, tmp_path / "a")
    get(f, tmp_path / "b")
    assert f.downloads == 2 and not (sc.cache_dir() / "fsn-notes").exists()


@pytest.mark.parametrize(
    "bucket,path",
    [
        (
            "fsn-notes",
            "predecessors/2024q1/2024q1_num.tsv.zst",
        ),  # extract_sec re-uploads with x-upsert
        (
            "fsn-notes",
            "cells/capex/2026-11-04/cells.jsonl.gz",
        ),  # hand-uploaded, replaceable
        ("fsn-notes", "cells/2024q1/x"),
        ("repo-archive", "2024q1/x"),
        ("raw", "other/x"),
        ("raw", "sec/../other/x"),  # path escape
    ],
)
def test_mutable_paths_never_cached(tmp_path, bucket, path):
    assert not sc.cacheable(bucket, path)
    f = Fake()
    get(f, tmp_path / "a", bucket=bucket, path=path)
    get(f, tmp_path / "b", bucket=bucket, path=path)
    assert f.downloads == 2 and not sc.cache_dir().exists()


def test_immutable_paths_are_cacheable():
    assert sc.cacheable("fsn-notes", P)
    assert sc.cacheable("raw", "sec/companyfacts/0000320193/2026/x.json")


def test_read_bytes_hit_and_fallback():
    calls = []

    def dl():
        calls.append(1)
        return BODY

    info = lambda: {"size": len(BODY), "etag": "e"}  # noqa: E731
    path = "sec/companyfacts/1/x.json"
    assert sc.read_bytes("raw", path, download=dl, info=info) == BODY
    assert sc.read_bytes("raw", path, download=dl, info=info) == BODY
    assert len(calls) == 1
    # a mutable path always downloads
    sc.read_bytes("fsn-notes", "cells/a", download=dl, info=info)
    sc.read_bytes("fsn-notes", "cells/a", download=dl, info=info)
    assert len(calls) == 3

    def bad():
        raise RuntimeError

    assert sc.read_bytes("raw", "sec/y.json", download=dl, info=bad) == BODY


def test_shard_download_goes_through_the_cache(tmp_path, monkeypatch):
    from scrooner_pipeline.fsn_store import shard

    f = Fake()
    monkeypatch.setattr(sc, "http_fetchers", lambda b, p: (f.info, f.download_to))
    shard.download("2024q1", "num", tmp_path / "c1")
    shard.download("2024q1", "num", tmp_path / "c2")
    assert f.downloads == 1
    shard.download("2024q1", "num", tmp_path / "c3", "predecessors/")
    shard.download("2024q1", "num", tmp_path / "c4", "predecessors/")
    assert f.downloads == 3  # predecessors/ is never cached


def test_rows_by_key_refetches_when_fingerprint_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("SCROONER_FSN_CACHE_DIR", str(tmp_path / "rc"))
    seen = []

    def fetch(miss):
        seen.append(list(miss))
        return {k: [(k, 1)] for k in miss}

    rc.rows_by_key("t", "q", ["a", "b"], {"a": "s1", "b": "s1"}, fetch)
    got = rc.rows_by_key("t", "q", ["a", "b"], {"a": "s1", "b": "s2"}, fetch)
    assert seen == [["a", "b"], ["b"]] and got["a"] == [("a", 1)]
    rc.rows_by_key("t", "q", ["a"], {"a": None}, fetch)  # no fingerprint: never stored
    rc.rows_by_key("t", "q", ["a"], {"a": None}, fetch)
    assert seen[-2:] == [["a"], ["a"]]
