#!/usr/bin/env python3
"""Split the standard extract's large JSON files for the data/extract-* branch, and put them back (stdlib only).

GitHub refuses files over 100 MB (run 51986916414: filings.json was 99.8 MB, so no data branch was written). `split` replaces a
file over --max-bytes by <name>.partNNN.json, each a VALID JSON list (or object) of whole items, and records the parts in the
directory's manifest.json under "chunks". Anyone reading a data branch runs `join <dir>` first (or calls read_bytes): it restores
the exact original bytes, checks every hash, and does nothing to a file that was never split. The run's artifact is never split.

  extract_chunks.py split DIR [--max-bytes N]
  extract_chunks.py join DIR
"""
import argparse
import hashlib
import json
import os
import pathlib

MAX_BYTES = 90_000_000


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _items(value):
    """The encoded items of a list or object, exactly as json.dump (standard_run.assemble) writes them."""
    if isinstance(value, list):
        return '[]', [json.dumps(v).encode() for v in value]
    if isinstance(value, dict):
        return '{}', [f'{json.dumps(k)}: {json.dumps(v)}'.encode() for k, v in value.items()]
    raise SystemExit(f'cannot split a JSON {type(value).__name__}')


def _wrap(ends, items):
    return ends[0].encode() + b', '.join(items) + ends[1].encode()


def split_file(path, max_bytes=MAX_BYTES):
    """Replace `path` by parts; returns its "chunks" entry."""
    data = path.read_bytes()
    ends, items = _items(json.loads(data))
    if _wrap(ends, items) != data:
        raise SystemExit(f'{path.name}: not written by json.dump with default settings, parts could not restore it')
    groups, size = [[]], 2
    for item in items:
        if len(item) + 2 > max_bytes:
            raise SystemExit(f'{path.name}: one item of {len(item)} bytes is over the {max_bytes} byte limit')
        if groups[-1] and size + len(item) + 2 > max_bytes:
            groups.append([])
            size = 2
        size += len(item) + (2 if groups[-1] else 0)
        groups[-1].append(item)
    parts = []
    for n, group in enumerate(groups, 1):
        name, piece = f'{path.stem}.part{n:03d}{path.suffix}', _wrap(ends, group)
        (path.parent / name).write_bytes(piece)
        parts.append(dict(name=name, rows=len(group), bytes=len(piece), sha256=_sha(piece)))
    path.unlink()
    return dict(sha256=_sha(data), bytes=len(data), parts=parts)


def _manifest(directory):
    path = pathlib.Path(directory) / 'manifest.json'
    return path, json.loads(path.read_text())


def split_dir(directory, max_bytes=MAX_BYTES):
    """Check every listed .json file against the manifest, then split the ones over the limit."""
    path, manifest = _manifest(directory)
    chunks = {}
    for name, want in manifest['files'].items():
        f = path.parent / name
        if not name.endswith('.json') or not f.is_file():
            continue
        if _sha(f.read_bytes()) != want['sha256']:
            raise SystemExit(f'{name}: sha256 differs from the manifest')
        if f.stat().st_size > max_bytes:
            chunks[name] = split_file(f, max_bytes)
    if chunks:
        manifest['chunks'] = chunks
        path.write_text(json.dumps(manifest, indent=1))
    return chunks


def read_bytes(directory, name):
    """The whole file `name`, split or not. Raises SystemExit on a missing part or any hash mismatch."""
    path, manifest = _manifest(directory)
    entry = manifest.get('chunks', {}).get(name)
    if not entry:
        return (path.parent / name).read_bytes()
    pieces = []
    for part in entry['parts']:
        f = path.parent / part['name']
        if not f.is_file():
            raise SystemExit(f'{name}: part {part["name"]} is missing')
        piece = f.read_bytes()
        if _sha(piece) != part['sha256']:
            raise SystemExit(f'{name}: part {part["name"]} has the wrong sha256')
        pieces.append(piece)
    data = pieces[0][:1] + b', '.join(p[1:-1] for p in pieces) + pieces[0][-1:]
    if _sha(data) != entry['sha256']:
        raise SystemExit(f'{name}: reassembled sha256 differs from the manifest')
    return data


def join_dir(directory):
    """Write every split file back under its own name; returns the names restored."""
    _, manifest = _manifest(directory)
    names = list(manifest.get('chunks', {}))
    for name in names:
        data = read_bytes(directory, name)
        tmp = pathlib.Path(directory) / (name + '.tmp')
        tmp.write_bytes(data)
        os.replace(tmp, pathlib.Path(directory) / name)
    return names


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['split', 'join'])
    ap.add_argument('dir')
    ap.add_argument('--max-bytes', type=int, default=MAX_BYTES)
    a = ap.parse_args(argv)
    if a.cmd == 'split':
        for name, e in split_dir(a.dir, a.max_bytes).items():
            print(f'split {name} ({e["bytes"]} bytes) into {len(e["parts"])} parts')
    else:
        print('restored: ' + (', '.join(join_dir(a.dir)) or 'nothing was split'))


if __name__ == '__main__':
    main()
