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

Writers (rule handoff.storage@1, default off; common/rule_flags.py): publish() uploads every object first and only then
writes the pointers, so a failed upload leaves the manifest unchanged; write() is the one call that adds or removes a
company's file in either mode. With the rule off and pointers present a writer is refused: git files it committed would
be ignored by every reader.

Stdlib only. CLI (python3 pipeline/src/scrooner_pipeline/common/handoff.py ...):
  hydrate [set...]
  mode SET                        "storage" or "git"
  publish SET (--dirty | --all)   upload and point; prints the pointer files to commit
  write SET NAME (--from FILE | --delete)   prints the paths to `git add` (none: nothing changed)
  exists SET NAME                 exit 0 when the file is part of the set
"""

from __future__ import annotations

import csv
import fnmatch
import io
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in (None, ""):  # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scrooner_pipeline.common import repo_archive, rule_flags

ROOT = repo_archive.ROOT
SETS = {
    "resolver": "data-team/tags/line_map/resolver",
    "open-shown": "data-team/strategy/open-shown",
}
POINTERS = "data-team/strategy/handoff"
RULE = "handoff.storage@1"
WORKERS = 8  # uploads
FETCH_WORKERS = 32  # downloads, each on a kept-alive connection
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
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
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


def dirty(root: Path, set_name: str) -> list[str]:
    """Names of the files on disk that the manifest does not describe: a pointed file with other bytes, or an unpointed
    file git does not hold as it is (modified, new, or ignored once the directory has left git)."""
    directory = Path(root) / SETS[set_name]
    if not directory.is_dir():
        return []
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--ignored", "--"]
        + [SETS[set_name]],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    changed = {Path(line[3:].strip('"')).name for line in status.splitlines()}
    held = pointers(root, set_name)
    out = []
    for p in sorted(directory.glob("*.csv")):
        ptr = held.get(p.name)
        if ptr is None:
            if p.name in changed:
                out.append(p.name)
        elif ptr.get("deleted") or repo_archive.sha256(p) != ptr["sha256"]:
            out.append(p.name)
    return out


def _write_pointer(root: Path, set_name: str, name: str, ptr: dict) -> str:
    f = pointer_path(root, set_name, name)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".part")
    tmp.write_text(json.dumps(ptr, sort_keys=True) + "\n")
    tmp.replace(f)
    return f.relative_to(root).as_posix()


def _rules_version(body: bytes) -> str | None:
    first = next(csv.DictReader(io.StringIO(body.decode("utf-8"))), None)
    return (first or {}).get("resolver_version") or None


def publish(root: Path, set_name: str, names: Iterable[str]) -> list[str]:
    """Upload these files of the set and point the manifest at them; returns the pointer files that changed."""
    root = Path(root)
    wanted = []
    for name in sorted(set(names)):
        body = (root / SETS[set_name] / name).read_bytes()
        ptr = {
            "sha256": repo_archive.hashlib.sha256(body).hexdigest(),
            "bytes": len(body),
        }
        if version := _rules_version(body):
            ptr["rules_version"] = version
        if pointer(root, set_name, name) != ptr:
            wanted.append((name, ptr, body))
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(lambda w: repo_archive.put_object(w[2]), wanted))
    return [_write_pointer(root, set_name, name, ptr) for name, ptr, _ in wanted]


def writer_mode(
    root: Path, set_name: str, environ: Mapping[str, str] | None = None
) -> str:
    """ "storage" when the rule is on, else "git". Raises when the rule is off but the manifest already holds files."""
    if rule_flags.rule_enabled(RULE, os.environ if environ is None else environ):
        return "storage"
    if pointers(root, set_name):
        raise RuntimeError(
            f"handoff: {set_name} has manifest entries but {RULE} is off for this writer: files it commits to git would "
            "be ignored by every reader. Switch the rule on for this workflow."
        )
    return "git"


def write(
    root: Path,
    set_name: str,
    name: str,
    source: Path | None,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    """Add or replace (source) or remove (None) one file of a set; returns the repo paths to `git add`."""
    root = Path(root)
    rel = f"{SETS[set_name]}/{name}"
    target = root / rel
    mode = writer_mode(root, set_name, environ)
    if source is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(source).read_bytes())
        return [rel] if mode == "git" else publish(root, set_name, [name])
    if mode == "git":
        if not target.is_file():
            return []
        target.unlink()
        return [rel]
    paths = []
    if pointer(root, set_name, name) != {"deleted": True}:
        paths.append(_write_pointer(root, set_name, name, {"deleted": True}))
    target.unlink(missing_ok=True)
    tracked = subprocess.run(
        ["git", "ls-files", "--", rel],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return paths + ([rel] if tracked else [])


def main(argv: list[str], root: Path = ROOT) -> int:
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "hydrate" and all(s in SETS for s in args):
        for set_name, c in hydrate(root, args or None).items():
            print(f"handoff: {set_name}: " + " ".join(f"{k}={v}" for k, v in c.items()))
    elif cmd == "mode" and len(args) == 1 and args[0] in SETS:
        print(writer_mode(root, args[0]))
    elif (
        cmd == "publish"
        and len(args) == 2
        and args[0] in SETS
        and args[1] in ("--dirty", "--all")
    ):
        directory = root / SETS[args[0]]
        names = (
            dirty(root, args[0])
            if args[1] == "--dirty"
            else [p.name for p in directory.glob("*.csv")]
        )
        print("\n".join(publish(root, args[0], names)))
    elif (
        cmd == "write"
        and len(args) in (3, 4)
        and args[0] in SETS
        and args[2:]
        and (
            args[2] == "--delete"
            and len(args) == 3
            or args[2] == "--from"
            and len(args) == 4
        )
    ):
        source = Path(args[3]) if args[2] == "--from" else None
        print("\n".join(write(root, args[0], args[1], source)))
    elif cmd == "exists" and len(args) == 2 and args[0] in SETS:
        return 0 if exists(root / SETS[args[0]] / args[1]) else 1
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
