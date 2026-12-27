#!/usr/bin/env python3
"""The machine-read caption rows (rules/printed_caption_read.csv.gz) live in Supabase Storage, never in git. The committed
rules/printed_caption_read.manifest.json names the object (bucket, path), its sha256, row count and read window.

    python caption_store.py upload   # after import_captions --write; a new object path, never an overwrite
    python caption_store.py fetch    # download to rules/; fails when the sha256 is not the manifest's

The object path carries the sha256, beside the FSN extract objects in the same bucket (<prefix>/<set>/<file>)."""
import csv
import gzip
import hashlib
import json
import os
import sys

RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules')
READ = os.path.join(RULES, 'printed_caption_read.csv.gz')
MANIFEST = os.path.join(RULES, 'printed_caption_read.manifest.json')
BUCKET = 'fsn-notes'


class CaptionMismatch(RuntimeError):
    pass


def _sha256(path):
    with open(path, 'rb') as fh:
        return hashlib.file_digest(fh, 'sha256').hexdigest()


def read_manifest(manifest=MANIFEST):
    """The manifest, or None when no read has been published."""
    if not os.path.exists(manifest):
        return None
    with open(manifest) as fh:
        return json.load(fh)


def write_manifest(window, path=READ, manifest=MANIFEST):
    with gzip.open(path, 'rt', newline='') as fh:
        rows = sum(1 for _ in csv.DictReader(fh))
    digest = _sha256(path)
    m = dict(bucket=BUCKET, object=f'captions/{digest[:12]}/{os.path.basename(path)}', sha256=digest, rows=rows, read_window=window)
    with open(manifest, 'w') as fh:
        fh.write(json.dumps(m, indent=1, sort_keys=True) + '\n')
    return m


def verify(path, m):
    got = _sha256(path)
    if got != m['sha256']:
        raise CaptionMismatch(f"{path}: sha256 {got} is not the manifest's {m['sha256']} ({m['bucket']}/{m['object']}); run caption_store.py fetch")


def require(path=READ, manifest=MANIFEST):
    """A published read must be present and unchanged before values are produced: without it lines would be silently missed."""
    m = read_manifest(manifest)
    if m is None:
        return
    if not os.path.exists(path):
        raise CaptionMismatch(f'{path} is missing and the manifest names {m["bucket"]}/{m["object"]}; run caption_store.py fetch')
    verify(path, m)


def _download(m, dest):
    from scrooner_pipeline.common import storage_cache

    storage_cache.http_fetchers(m['bucket'], m['object'])[1](storage_cache.Path(dest))


def fetch(path=READ, manifest=MANIFEST, download=_download):
    """Download the manifest's object to `path`. Fails, leaving `path` as it was, when the bytes are not the manifest's."""
    m = read_manifest(manifest)
    if m is None:
        raise CaptionMismatch(f'{manifest}: no manifest, so there is nothing to fetch')
    part = path + '.part'
    try:
        download(m, part)
        verify(part, m)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def _post(m, body):
    import httpx

    base = os.environ['SUPABASE_URL'].rstrip('/') + '/storage/v1'
    key = os.environ['SUPABASE_SERVICE_ROLE_KEY']
    # no x-upsert: an existing object is never overwritten
    r = httpx.post(f"{base}/object/{m['bucket']}/{m['object']}", content=body, timeout=600,
                   headers={'Authorization': f'Bearer {key}', 'apikey': key, 'Content-Type': 'application/gzip'})
    r.raise_for_status()


def upload(path=READ, manifest=MANIFEST, post=_post, download=_download):
    """Upload the local rows the manifest describes, then download them again and check the sha256."""
    m = read_manifest(manifest)
    if m is None:
        raise CaptionMismatch(f'{manifest}: no manifest; run import_captions.py --write first')
    verify(path, m)
    with open(path, 'rb') as fh:
        post(m, fh.read())
    check = path + '.check'
    try:
        fetch(check, manifest, download)
    finally:
        if os.path.exists(check):
            os.remove(check)


if __name__ == '__main__':
    {'upload': upload, 'fetch': fetch}[sys.argv[1]]()
