#!/usr/bin/env python3
"""Turn a finished caption read (read_captions.py) into rules/printed_caption_read.csv.gz, which total_debt loads beside the
reviewed rules/printed_caption.csv (a reviewed row always wins).

    python import_captions.py held.json[,held2.json] run_dir [run_dir ...] [--out FILE] [--write]

With --write the manifest (caption_store: Storage object, sha256, row count, read window) is written beside it; the rows
stay out of git. Offline and repeatable: the rows are re-read with the CURRENT face_caption rules from the parsed tables each run_dir caches, so
a reader started on older code does not fix the match. No network, no database. A reviewed (accession, tag) is left out; a
read that says something else is printed. Provenance per row: accession, tag, table:row, the printed caption, the whole face
row and the document URL. The output is sorted and byte-identical for the same input. Without --write nothing is changed."""
import collections
import csv
import datetime
import gzip
import io
import json
import os
import sys

import caption_store
import face_caption as fc

HEAD = 'accession cik tag printed_caption header row face_row source'.split()
RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules')
REVIEWED, READ = os.path.join(RULES, 'printed_caption.csv'), os.path.join(RULES, 'printed_caption_read.csv.gz')


def read_rows(held, run_dirs):
    """(rows, lines not read, filings read, filings not read yet). A filing is read when its run_dir has done/<accession>.json."""
    rows, unread, done, pending = [], [], 0, []
    for c in held:
        d = next((d for d in run_dirs if os.path.exists(os.path.join(d, 'done', c['a'] + '.json'))
                  and os.path.exists(os.path.join(d, 'tables', c['a'] + '.json'))), None)
        if d is None:
            pending.append(c['a'])
            continue
        done += 1
        docs = fc.read_filing(c, '', os.path.join(d, 'tables'))   # the cached tables exist, so nothing is fetched
        for line, found in fc.read_lines(docs, c['values'], c['lines']):
            rows += [[c['a'], c['cik'], line['tag'], h[1], h[2], h[0], h[3], url] for url, h in found]
            if not found:
                unread.append((c['a'], line['tag']))
    return rows, unread, done, pending


def merge(recorded, rows):
    """(rows to append, sorted; (accession, tag) whose recorded caption the read does not repeat)."""
    have = collections.defaultdict(set)
    for r in recorded:
        have[r['accession'], r['tag']].add(r['printed_caption'])
    new, differs = {}, set()
    for r in rows:
        key = r[0], r[2]
        if key in have:
            if r[3] not in have[key]:
                differs.add(key)
        else:
            new[tuple(str(x) for x in r)] = None
    return sorted(new, key=lambda r: (r[0], r[2], r[5], r[7])), sorted(differs)


def write_rows(path, rows):
    """Deterministic gzip (no time, no name in the header), so a re-run over the same reads changes nothing in git."""
    text = io.StringIO()
    w = csv.writer(text, lineterminator='\n')
    w.writerow(HEAD)
    w.writerows(rows)
    with open(path, 'wb') as fh, gzip.GzipFile(filename='', mode='wb', fileobj=fh, mtime=0) as z:
        z.write(text.getvalue().encode())


def read_csv(path):
    if not os.path.exists(path):
        return []
    with (gzip.open if path.endswith('.gz') else open)(path, 'rt', newline='') as fh:
        return list(csv.DictReader(fh))


def main(argv):
    write = '--write' in argv
    argv = [a for a in argv if a != '--write']
    out, reviewed, manifest = READ, REVIEWED, caption_store.MANIFEST
    if '--manifest' in argv:
        i = argv.index('--manifest')
        manifest = argv[i + 1]
        del argv[i:i + 2]
    for flag in ('--out', '--reviewed'):
        if flag in argv:
            i = argv.index(flag)
            value = argv[i + 1]
            del argv[i:i + 2]
            out, reviewed = (value, reviewed) if flag == '--out' else (out, value)
    held = []
    for path in argv[0].split(','):
        with open(path) as fh:
            held += json.load(fh)
    held = list({c['a']: c for c in held}.values())
    rows, unread, done, pending = read_rows(held, argv[1:])
    recorded = read_csv(reviewed)
    new, differs = merge(recorded, rows)
    # rows of an earlier import whose filing is not in these run directories are kept
    again = {r[0] for r in new}
    keys = {(r['accession'], r['tag']) for r in recorded}
    kept = [tuple(r[h] for h in HEAD) for r in read_csv(out) if r['accession'] not in again and (r['accession'], r['tag']) not in keys]
    merged = sorted(kept + new, key=lambda r: (r[0], r[2], r[5], r[7]))
    print(f'filings read {done} of {len(held)} (not read yet {len(pending)}); lines read {len(rows)}, not found on a page {len(unread)}')
    print(f'reviewed rows {len(recorded)}; machine-read rows {len(merged)}; reviewed captions the read does not repeat {len(differs)} {differs[:10]}')
    if write:
        write_rows(out, merged)
        print('written', out)
        read_at = sorted(os.path.getmtime(os.path.join(d, 'done', a)) for d in argv[1:] for a in os.listdir(os.path.join(d, 'done')))
        utc = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%MZ')
        window = dict(filings_held=len(held), filings_read=done, filings_not_read=sorted(pending), read_from=utc(read_at[0]), read_to=utc(read_at[-1]))
        caption_store.write_manifest(window, out, manifest)
    return new


if __name__ == '__main__':
    main(sys.argv[1:])
