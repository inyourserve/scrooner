"""face_caption.py's reader for CASH FLOW STATEMENT lines (X272/X275 capex): the caption the filing's primary document
prints beside a counted line, in the printed-caption store's columns. face_caption reads balance sheets only.

Usage: SEC_USER_AGENT=... python3 cashflow_caption.py held.json out.csv work_dir [max_hours]
held.json: [{cik, a, lines: [{tag, vals: [..]}]}] (vals: the line's figures in dollars). A read filing is checkpointed to
work_dir/done/<accession>.json and never fetched again; a failed one is listed and retried by the next run. A row is
recorded only when every investing-table row printing the line's figure has one caption; else the line stays unread.
sec.gov only, one request in 2 seconds, inside the shared machine-wide budget (sec_pace.py)."""
import csv
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_dash  # noqa: E402
import sec_pace  # noqa: E402

HEADER = 'accession cik tag printed_caption header row face_row source'.split()


SCALES = (1, 1_000, 1_000_000)
FORMS = ('10-K', '10-K/A', '10-KT', '10-Q', '10-Q/A', '10-QT', '20-F', '40-F')
_last = [0.0]


def tables_of(html):
    """[[(caption, figures, section header above the row, row text), ...], ...], one list per table."""
    p = face_dash.Tables()
    p.feed(html)
    out = []
    for t in p.tables:
        rows, header = [], ''
        for r in t:
            cells = [c for c in (c.replace('\u200b', '').strip() for c in r) if c and c not in ('$', ')', '(')]
            if not cells or not re.search('[A-Za-z]', cells[0]):
                continue
            if len(cells) == 1:
                header = ' '.join(cells[0].split())
                if 'activities' in face_dash.norm(header):   # a sub-heading below must not erase where the section starts
                    rows.append((header, [], header, header))
                continue
            figures = []
            for c in cells[1:]:
                token = c.replace('$', '').strip().rstrip(')').lstrip('(').strip()
                if face_dash.NUMBER.match(token):
                    figures.append(D(token.replace(',', '')))
            rows.append((' '.join(cells[0].split()), figures, header, ' | '.join(cells)))
        out.append(rows)
    return out


def _fetch(url, agent):
    time.sleep(max(0.0, _last[0] + 2 - time.monotonic()))
    sec_pace.wait()
    _last[0] = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': agent}), timeout=90) as r:
        return r.read().decode('utf-8', 'replace')


def documents(cik, accession, agent):
    """The primary report, then any exhibit 13 (banks print the statements in the annual report to shareholders)."""
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    primary, annual = [], []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', _fetch(f'{base}/{accession}-index.htm', agent), re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(cells) < 4:
            continue
        kind = re.sub(r'<[^>]+>', '', cells[3]).strip()
        link = re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+\.htm)"', cells[2])
        if link and kind in FORMS:
            primary.append('https://www.sec.gov' + link.group(1))
        elif link and kind.startswith('EX-13'):
            annual.append('https://www.sec.gov' + link.group(1))
    return primary[:1] + annual[:2]


def investing_tables(tables):
    """The table indexes that hold an investing section, by a row or a section header."""
    return [i for i, rows in enumerate(tables)
            if any(w in face_dash.norm(f'{c} {h}') for c, _, h, _ in rows for w in ('investingactivities', 'investmentactivities'))]


def section(rows):
    """Row indexes from the investing heading to the financing heading ([] when the table has no investing mark)."""
    marks = [face_dash.norm(f'{c} {h}') for c, _, h, _ in rows]
    start = next((j for j, m in enumerate(marks) if 'investingactivities' in m or 'investmentactivities' in m), None)
    if start is None:
        return []
    end = next((j for j in range(start + 1, len(rows)) if 'financingactivities' in face_dash.norm(rows[j][2])), len(rows))
    return range(start, end)


def read_line(docs, line):
    """[caption, header, row id, row text, url] for one line, or [] (not found, or two captions print its figures).
    Of the investing rows that print one of the line's figures, those that print the most of them count; a total or a
    'net cash' row is never the line."""
    wanted = {abs(D(str(v))) for v in line['vals'] if D(str(v))}
    for url, tables in docs:
        hits = []
        for i in investing_tables(tables):
            for j, (caption, figures, header, text) in enumerate(tables[i]):
                carried = {v for v in wanted for f in figures for s in SCALES if abs(D(str(f))) * s == v}
                name = face_dash.norm(caption)
                elsewhere = any(w in face_dash.norm(header) for w in ('operatingactivities', 'financingactivities'))
                total = name.startswith(('total', 'netcash')) or 'investingactivities' in name
                if carried and not total and not elsewhere:
                    hits.append((len(carried), f'{i}:{j}', caption, header, text, j in section(tables[i])))
        hits = [h for h in hits if h[5]] or hits
        if hits:
            most = [h for h in hits if h[0] == max(x[0] for x in hits)]
            # one caption; a bare 'Purchases' also needs one heading (elsewhere a column title can stand above)
            names = {face_dash.norm(h[2]) for h in most}
            if len(names) != 1 or (names <= {'purchases', 'purchase'} and len({face_dash.norm(h[3]) for h in most}) != 1):
                return []
            _, row, caption, header, text, _ = most[0]
            return [caption, header, row, text, url]
    return []


def keep_tables(path, docs, lines):
    """The parsed tables that are investing tables or print one of the wanted figures; never the document."""
    wanted = {abs(D(str(v))) for x in lines for v in x['vals'] if D(str(v))}
    kept = []
    for url, tables in docs:
        inv = set(investing_tables(tables))
        keep = [t if i in inv or any(abs(f) * s in wanted for _, fs, _, _ in t for f in fs for s in SCALES) else []
                for i, t in enumerate(tables)]
        kept.append([url, [[[c, [str(f) for f in fs], h, x] for c, fs, h, x in t] for t in keep]])
    with gzip.open(path, 'wt') as fh:
        json.dump(kept, fh)


def cached_docs(path):
    with gzip.open(path, 'rt') as fh:
        return [(url, [[(c, [D(f) for f in fs], h, x) for c, fs, h, x in t] for t in tables]) for url, tables in json.load(fh)]


def lines_of(docs, c):
    rows, unread = [], []
    for line in c['lines']:
        found = read_line(docs, line)
        if found:
            rows.append([c['a'], c['cik'], line['tag']] + found)
        else:
            unread.append([c['a'], line['tag']])
    return dict(rows=rows, unread=unread)


def read_filing(c, agent, work):
    """One filing's rows; fetched once, then re-read offline from its cached tables."""
    table = os.path.join(work, 'tables', c['a'] + '.json.gz')
    if os.path.exists(table):
        return lines_of(cached_docs(table), c)
    docs = [(url, tables_of(_fetch(url, agent))) for url in documents(c['cik'], c['a'], agent)]
    keep_tables(table, docs, c['lines'])
    return lines_of(docs, c)


def main(held, out, work, max_hours=6.0):
    agent = os.environ['SEC_USER_AGENT']
    done = os.path.join(work, 'done')
    os.makedirs(done, exist_ok=True)
    os.makedirs(os.path.join(work, 'tables'), exist_ok=True)
    with open(held) as fh:
        filings = json.load(fh)
    end, failed = time.monotonic() + float(max_hours) * 3600, 0
    for c in filings:
        path = os.path.join(done, c['a'] + '.json')
        if os.path.exists(path):
            continue
        if time.monotonic() > end:
            print('wall-clock cap; run again to continue', flush=True)
            break
        try:
            result = read_filing(c, agent, work)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise SystemExit(f'SEC answered {e.code} on {c["a"]}; stopped') from e
            result, why = None, f'HTTP {e.code}'
        except Exception as e:  # one bad filing must not end the run; it stays unread and is listed
            result, why = None, type(e).__name__
        if result is None:
            failed += 1
            print('failed', c['a'], why, flush=True)
            if failed >= 10:
                raise SystemExit('10 failures in a row, stopped')
            continue
        failed = 0
        with open(path + '.tmp', 'w') as fh:
            json.dump(result, fh)
        os.replace(path + '.tmp', path)
    results = []
    for name in sorted(os.listdir(done)):
        if name.endswith('.json'):
            with open(os.path.join(done, name)) as fh:
                results.append(json.load(fh))
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows(row for r in results for row in r['rows'])
    print(f'{sum(len(r["rows"]) for r in results)} captions, {sum(len(r["unread"]) for r in results)} lines not read')


if __name__ == '__main__':
    main(*sys.argv[1:5])
