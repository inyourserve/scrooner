"""One local download cache for Supabase Storage objects that never change (egress fix, founder 2026-11-28/29).

Storage "cached egress" was 996 GB on the Nov 2026 invoice for 103 GB held: every job and shard downloaded the same FSN
quarter files again. Every Storage download in the pipeline now goes through `ensure()` / `read_bytes()` here.

What is cached (see `cacheable`):
  - bucket `fsn-notes`, objects `<period>/<file>` where the period starts with four digits (the FSN quarter files);
  - bucket `raw`, objects `sec/...` (the Collector writes a new fetched_at path per fetch; same-path re-uploads are
    byte-identical, see collector/storage.py upload()).
NEVER cached (an allow-list: anything not matched above): `fsn-notes/predecessors/...` (extract_sec uploads with x-upsert and a re-run with more CIKs replaces the
object), `fsn-notes/cells/...` (cell files are uploaded by hand and can be replaced), every other bucket or path.

Each entry is stored at <cache>/<bucket>/<object path> with a <name>.meta JSON sidecar (size, etag). A hit is used only when
the Storage object info (a metadata request, no object bytes) reports the same size and etag, and, when the caller knows the
object's SHA-256, the file hashes to it. Any mismatch refetches. SCROONER_STORAGE_CACHE=0 turns the cache off,
SCROONER_STORAGE_CACHE_DIR moves it (default pipeline/.cache/storage, gitignored); with under 10 GB free on the cache disk
nothing new is cached. Any cache problem falls back to a plain download.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

_DEFAULT_DIR = Path(__file__).resolve().parents[3] / ".cache" / "storage"
MIN_FREE_BYTES = 10 * 10**9

_IMMUTABLE = {
    "fsn-notes": re.compile(r"^\d{4}[^/]*/[^/]+$"),
    "raw": re.compile(r"^sec/.+"),
}


def enabled() -> bool:
    return os.environ.get("SCROONER_STORAGE_CACHE", "1") != "0"


def cache_dir() -> Path:
    return Path(os.environ.get("SCROONER_STORAGE_CACHE_DIR") or _DEFAULT_DIR)


def cacheable(bucket: str, object_path: str) -> bool:
    if ".." in object_path.split("/"):
        return False
    pat = _IMMUTABLE.get(bucket)
    return bool(pat and pat.match(object_path))


def _entry(bucket: str, object_path: str) -> Path:
    return cache_dir() / bucket / object_path


def _meta(p: Path) -> Path:
    return p.with_name(p.name + ".meta")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_valid(entry: Path, info: dict, expected_sha256: str | None) -> bool:
    try:
        meta = json.loads(_meta(entry).read_text())
        size = entry.stat().st_size
        if size != meta["size"] or size != info.get("size"):
            return False
        if (meta.get("etag") or info.get("etag")) and meta.get("etag") != info.get(
            "etag"
        ):
            return False
        return expected_sha256 is None or _sha256(entry) == expected_sha256
    except Exception:
        return False


def _free_ok(where: Path) -> bool:
    try:
        probe = where
        while not probe.exists():
            probe = probe.parent
        return shutil.disk_usage(probe).free >= MIN_FREE_BYTES
    except Exception:
        return False


def _link_or_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:
        shutil.copyfile(src, tmp)
    os.replace(tmp, dest)


def _fill(
    entry: Path,
    info: dict,
    download_to: Callable[[Path], None],
    expected_sha256: str | None,
) -> bool:
    """Download into the cache entry; False (and nothing kept) when it does not verify."""
    entry.parent.mkdir(parents=True, exist_ok=True)
    fd, tmpname = tempfile.mkstemp(dir=entry.parent, suffix=".tmp")
    os.close(fd)
    tmp = Path(tmpname)
    try:
        download_to(tmp)
        if tmp.stat().st_size != info.get("size"):
            raise ValueError("downloaded size differs from the Storage object info")
        if expected_sha256 is not None and _sha256(tmp) != expected_sha256:
            raise ValueError("downloaded bytes do not match the expected sha256")
        _meta(entry).unlink(missing_ok=True)
        os.replace(tmp, entry)
        _meta(entry).write_text(
            json.dumps({"size": info.get("size"), "etag": info.get("etag")})
        )
        return True
    except Exception:
        tmp.unlink(missing_ok=True)
        _meta(entry).unlink(missing_ok=True)
        return False


def ensure(
    bucket: str,
    object_path: str,
    dest: Path,
    *,
    download_to: Callable[[Path], None],
    info: Callable[[], dict | None],
    expected_sha256: str | None = None,
) -> Path:
    """Put the object's bytes at `dest` (hard link into the cache when it can, else a copy).

    download_to(path) must write the object to `path` and raise on failure; info() returns the Storage object info
    ({"size": int, "etag": str}) or None. Cached objects are served without calling download_to when the info matches;
    otherwise (not cacheable, cache off, any cache error) download_to is called, raising exactly as before."""
    dest = Path(dest)
    entry = None
    try:
        if enabled() and cacheable(bucket, object_path):
            entry = _entry(bucket, object_path)
            meta = info()
            if meta and meta.get("size") is not None:
                if entry.exists() and _is_valid(entry, meta, expected_sha256):
                    _link_or_copy(entry, dest)
                    return dest
                if _free_ok(cache_dir()) and _fill(
                    entry, meta, download_to, expected_sha256
                ):
                    _link_or_copy(entry, dest)
                    return dest
    except Exception:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    download_to(tmp)
    os.replace(tmp, dest)
    return dest


def read_bytes(
    bucket: str,
    object_path: str,
    *,
    download: Callable[[], bytes],
    info: Callable[[], dict | None],
    expected_sha256: str | None = None,
) -> bytes:
    """Bytes of a Storage object through the cache (same rules as ensure)."""
    if not (enabled() and cacheable(bucket, object_path)):
        return download()
    try:
        entry = _entry(bucket, object_path)
        meta = info()
        if meta and meta.get("size") is not None:
            if entry.exists() and _is_valid(entry, meta, expected_sha256):
                return entry.read_bytes()
            if _free_ok(cache_dir()):
                got: list[bytes] = []

                def dl(p: Path) -> None:
                    got.append(download())
                    p.write_bytes(got[0])

                if _fill(entry, meta, dl, expected_sha256):
                    return got[0]
                if got:
                    return got[0]
    except Exception:
        pass
    return download()


def http_fetchers(
    bucket: str, object_path: str
) -> tuple[Callable[[], dict | None], Callable[[Path], None]]:
    """(info, download_to) for one object over the Storage HTTP API (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY).
    info() is the metadata endpoint (no object bytes); download_to streams the object; a non-200 raises
    FileNotFoundError the way the old callers did."""
    import httpx

    base = os.environ["SUPABASE_URL"].rstrip("/") + "/storage/v1"
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    headers = {"Authorization": f"Bearer {key}", "apikey": key}

    def info() -> dict | None:
        r = httpx.get(
            f"{base}/object/info/authenticated/{bucket}/{object_path}",
            headers=headers,
            timeout=60,
        )
        if r.status_code != 200:
            return None
        j = r.json()
        return {"size": j.get("size"), "etag": j.get("etag")}

    def download_to(p: Path) -> None:
        with httpx.stream(
            "GET", f"{base}/object/{bucket}/{object_path}", headers=headers, timeout=900
        ) as resp:
            if resp.status_code != 200:
                raise FileNotFoundError(
                    f"{bucket}/{object_path}: HTTP {resp.status_code}"
                )
            with p.open("wb") as fh:
                for chunk in resp.iter_bytes():
                    fh.write(chunk)

    return info, download_to


def fetch_to(bucket: str, object_path: str, dest: Path) -> Path:
    """Download one Storage object to dest through the cache (the one call for HTTP-API readers)."""
    info, download_to = http_fetchers(bucket, object_path)
    return ensure(bucket, object_path, dest, download_to=download_to, info=info)


if __name__ == "__main__":  # CLI: BUCKET OBJECT_PATH DEST
    import sys

    fetch_to(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
