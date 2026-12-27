"""face_caption.py's reader in resumable shards, for a long list of filings.

Usage: SEC_USER_AGENT=... python3 read_captions.py held.json i/N out_dir [max_hours]     (shards are 1/N .. N/N)
       python3 read_captions.py --merge out_dir out.csv                                  (no network)
held.json is face_caption.py's input. Each filing is checkpointed to out_dir/done/<accession>.json when it has been read, so a
stopped or repeated shard continues where it was; a filing that failed has no checkpoint and is retried by the next run.
sec.gov only; face_caption takes at most one request in 2 seconds per process, inside the shared machine-wide budget."""
import csv
import json
import os
import sys
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_caption  # noqa: E402

HEADER = 'accession cik tag printed_caption header row face_row source'.split()


def shard(filings, spec):
    i, n = map(int, spec.split('/'))
    if not 1 <= i <= n:
        raise SystemExit(f'shard {spec}: i runs from 1 to N')
    return filings[i - 1::n]   # the list's own order, so the filings listed first are read first in every shard


def read_one(c, agent, cache):
    docs = face_caption.read_filing(c, agent, cache)
    rows, unread = [], []
    for line in c['lines']:
        found = face_caption.printed_lines(docs, c['values'], line)
        rows += [[c['a'], c['cik'], line['tag'], h[1], h[2], h[0], h[3], url] for url, h in found]
        if not found:
            unread.append([c['a'], line['tag']])
    return dict(rows=rows, unread=unread, interbank=[[c['a'], x] for _, _, said in docs for x in said])


def run(held, spec, out_dir, max_hours=6.0):
    agent = os.environ['SEC_USER_AGENT']
    done, cache = os.path.join(out_dir, 'done'), os.path.join(out_dir, 'tables')
    os.makedirs(done, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    with open(held) as fh:
        mine = shard(json.load(fh), spec)
    todo = [c for c in mine if not os.path.exists(os.path.join(done, c['a'] + '.json'))]
    print(f'shard {spec}: {len(mine)} filings, {len(todo)} to read', flush=True)
    end, failed_in_a_row = time.monotonic() + max_hours * 3600, 0
    for n, c in enumerate(todo, 1):
        if time.monotonic() > end:
            raise SystemExit(f'shard {spec}: wall-clock cap, {len(todo) - n + 1} filings left; run again to continue')
        try:
            result = read_one(c, agent, cache)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise SystemExit(f'shard {spec}: SEC answered {e.code} on {c["a"]}; stopped') from e
            result, why = None, f'HTTP {e.code}'
        except Exception as e:  # one bad filing must not end the shard; it stays unread and is listed
            result, why = None, type(e).__name__
        if result is None:
            failed_in_a_row += 1
            table = os.path.join(cache, c['a'] + '.json')
            if os.path.exists(table):
                os.remove(table)   # a half-written cache file would fail every later run
            print('failed', c['a'], why, flush=True)
            if failed_in_a_row >= 10:
                raise SystemExit(f'shard {spec}: 10 failures in a row, stopped')
            continue
        failed_in_a_row = 0
        path = os.path.join(done, c['a'] + '.json')
        with open(path + '.tmp', 'w') as fh:
            json.dump(result, fh)
        os.replace(path + '.tmp', path)
        if n % 50 == 0:
            print(f'shard {spec}: {n}/{len(todo)}', flush=True)
    print(f'shard {spec}: finished', flush=True)


def merge(out_dir, out):
    done = os.path.join(out_dir, 'done')
    rows, unread, said = [], [], []
    for name in sorted(os.listdir(done)):
        if name.endswith('.json'):
            with open(os.path.join(done, name)) as fh:
                r = json.load(fh)
            rows += r['rows']
            unread += r['unread']
            said += r['interbank']
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows(rows)
    for suffix, data in (('.unread.json', unread), ('.interbank.json', said)):
        with open(out + suffix, 'w') as fh:
            json.dump(data, fh)
    print(f'{len(rows)} captions, {len(unread)} lines not found, from {len(os.listdir(done))} filings')


if __name__ == '__main__':
    if sys.argv[1] == '--merge':
        merge(*sys.argv[2:4])
    else:
        run(*sys.argv[1:4], *[float(x) for x in sys.argv[4:5]])
