"""The ONE accessor for the generated file sets that jobs hand to each other (PIPELINE audit 2026-12-25 row 28):

    resolver     data-team/tags/line_map/resolver/<TICKER>.csv
    open-shown   data-team/strategy/open-shown/<TICKER>.csv

The bytes live in Supabase Storage as compressed, content-addressed objects (common/repo_archive.py). The manifest is one
small pointer file per company in git, data-team/strategy/handoff/<set>/<TICKER>.csv.json:
{"sha256": ..., "bytes": n, "rules_version": ...} or {"deleted": true}. A commit therefore still names the exact version
of every file, and two companies never conflict in a merge.

Readers keep using the files at their old paths, through this module:
  files(directory)  every file of a set (local files plus pointed ones, missing ones fetched); a plain sorted glob for
                    any other directory
  exists(path) / ensure(path)   one file
  read_at(root, rev, set, name) a file as of a git revision
  hydrate           make the working tree equal the manifest (a job's first step; `handoff.py hydrate`)
Dual read: a company with no pointer is read from the git file, counted and logged. A company with a pointer is read from
Storage (hydrate replaces a differing git file). A missing or damaged object raises: never an empty or partial set.
files/exists/ensure never overwrite a file that is present (it may be a writer's unpublished output); they warn when its
size differs from the pointer.

Stdlib only. CLI: python3 pipeline/src/scrooner_pipeline/common/handoff.py hydrate [set...]
"""

from __future__ import annotations

import fnmatch
import json
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in (None, ""):  # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scrooner_pipeline.common import repo_archive

ROOT = repo_archive.ROOT
SETS = {
    "resolver": "data-team/tags/line_map/resolver",
    "open-shown": "data-team/strategy/open-shown",
}
POINTERS = "data-team/strategy/handoff"
WORKERS = 8
_logged: set[tuple[str, int]] = set()


def locate(directory: Path) -> tuple[Path, str] | None:
    """(repo root, set name) when `directory` is one of the sets (in any checkout), else None."""
    parts = Path(directory).resolve().parts
    for name, rel in SETS.items():
        tail = tuple(rel.split("/"))
        if parts[-len(tail) :] == tail:
            return Path(*parts[: -len(tail)]), name
    return None


def pointer_path(root: Path, set_name: str, name: str) -> Path:
    return Path(root) / POINTERS / set_name / f"{name}.json"


def _parse(text: str, where: str) -> dict:
    p = json.loads(text)
    if not (p.get("deleted") is True or len(p.get("sha256", "")) == 64):
        raise RuntimeError(f"handoff: {where}: not a pointer: {text[:100]!r}")
    return p


def pointer(root: Path, set_name: str, name: str) -> dict | None:
    f = pointer_path(root, set_name, name)
    return _parse(f.read_text(), str(f)) if f.is_file() else None


def pointers(root: Path, set_name: str) -> dict[str, dict]:
    """file name -> pointer, for every company the manifest holds."""
    d = Path(root) / POINTERS / set_name
    if not d.is_dir():
        return {}
    return {f.name[:-5]: _parse(f.read_text(), str(f)) for f in d.glob("*.json")}


def _fetch(root: Path, items: list[tuple[Path, dict]]) -> None:
    """Write each (target, pointer) from the store. Every item is attempted; any failure raises."""

    def one(item: tuple[Path, dict]) -> None:
        target, ptr = item
        body = repo_archive.get_object(ptr["sha256"], root)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(body)
        tmp.replace(target)

    errors = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item, job in [(i, pool.submit(one, i)) for i in items]:
            try:
                job.result()
            except Exception as e:
                errors.append(f"{item[0].name}: {e}")
    if errors:
        raise RuntimeError(
            f"handoff: {len(errors)} of {len(items)} files could not be read; first: {errors[0]}"
        )


def _warn_if_differs(path: Path, ptr: dict) -> None:
    if "bytes" in ptr and path.stat().st_size != ptr["bytes"]:
        print(
            f"handoff: {path} differs from the manifest (size); run `handoff.py hydrate` if it is not your own output",
            file=sys.stderr,
        )


def ensure(path: Path) -> Path:
    """`path`, fetched from the store first when it is missing and the manifest holds it."""
    path = Path(path)
    found = locate(path.parent)
    if not found:
        return path
    root, set_name = found
    ptr = pointer(root, set_name, path.name)
    if ptr is None or ptr.get("deleted"):
        return path
    if path.is_file():
        _warn_if_differs(path, ptr)
    else:
        _fetch(root, [(path, ptr)])
    return path


def exists(path: Path) -> bool:
    """Whether the file is part of its set, without fetching it."""
    path = Path(path)
    found = locate(path.parent)
    ptr = pointer(*found, path.name) if found else None
    if ptr is None:
        return path.is_file()
    return not ptr.get("deleted")


def files(directory: Path, pattern: str = "*.csv") -> list[Path]:
    """Sorted files of `directory` matching `pattern`; for a set, every pointed file is present on disk on return."""
    directory = Path(directory)
    local = {p.name: p for p in directory.glob(pattern)} if directory.is_dir() else {}
    found = locate(directory)
    held = pointers(*found) if found else {}
    if found is None or not held:
        return sorted(local.values())
    root, set_name = found
    missing = []
    for name, ptr in held.items():
        if not fnmatch.fnmatch(name, pattern):
            continue
        if ptr.get("deleted"):
            local.pop(name, None)
        elif name in local:
            _warn_if_differs(local[name], ptr)
        else:
            local[name] = directory / name
            missing.append((directory / name, ptr))
    _fetch(root, missing)
    fallback = sum(1 for name in local if name not in held)
    if fallback and (set_name, fallback) not in _logged:
        _logged.add((set_name, fallback))
        print(
            f"handoff: {set_name}: {fallback} files have no manifest entry, read from git",
            file=sys.stderr,
        )
    return sorted(local.values())


def hydrate(
    root: Path = ROOT, sets: Iterable[str] | None = None
) -> dict[str, dict[str, int]]:
    """Make each set's directory equal the manifest; files without a pointer are left as git has them."""
    out = {}
    for set_name in sets or SETS:
        directory = Path(root) / SETS[set_name]
        held = pointers(root, set_name)
        wanted, unchanged, removed = [], 0, 0
        for name, ptr in sorted(held.items()):
            target = directory / name
            if ptr.get("deleted"):
                if target.is_file():
                    target.unlink()
                    removed += 1
            elif target.is_file() and repo_archive.sha256(target) == ptr["sha256"]:
                unchanged += 1
            else:
                wanted.append((target, ptr))
        _fetch(Path(root), wanted)
        out[set_name] = {
            "from_store": len(wanted),
            "unchanged": unchanged,
            "removed": removed,
            "git_fallback": sum(
                1 for p in directory.glob("*.csv") if p.name not in held
            )
            if directory.is_dir()
            else 0,
        }
    return out


def read_at(root: Path, rev: str, set_name: str, name: str) -> str | None:
    """The file's text as of git revision `rev`: its pointer's object there, else the file git held; None if neither."""

    def show(path: str) -> bytes | None:
        r = subprocess.run(
            ["git", "show", f"{rev}:{path}"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        return r.stdout if r.returncode == 0 else None

    text = show(f"{POINTERS}/{set_name}/{name}.json")
    if text is not None:
        ptr = _parse(text.decode(), f"{rev}:{name}")
        if ptr.get("deleted"):
            return None
        return repo_archive.get_object(ptr["sha256"], Path(root)).decode("utf-8")
    body = show(f"{SETS[set_name]}/{name}")
    return None if body is None else body.decode("utf-8")


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "hydrate" or any(s not in SETS for s in argv[1:]):
        print(__doc__)
        return 2
    for set_name, c in hydrate(ROOT, argv[1:] or None).items():
        print(f"handoff: {set_name}: " + " ".join(f"{k}={v}" for k, v in c.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
