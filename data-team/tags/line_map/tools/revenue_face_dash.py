"""Evidence for the revenue printed zero (common/revenue_face_dash.csv, read by mapper/print_gates.py): an income-statement
revenue line filed with no value serves 0 only when its face cell literally prints a dash. The page reader and the SEC fetch are
face_dash.py's (X265, total_debt); only the column is fixed differently, because an income statement has any number of columns:
rows of the same table that print the filing's own figures for the period (most of the face's lines, one of them a result line)
say which column is the period, and the revenue row must print a dash in it.

Usage: SEC_USER_AGENT=... python3 revenue_face_dash.py held.json out.csv cache_dir
held.json: [{cik, a, form, pe, q, lines: [{tag, lb}], anchors: [{lb, value, result}]}]. Appends to out.csv."""
import csv
import json
import os
import re
import sys
import time
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_dash  # noqa: E402

SCALES = (1, 1000, 1000000)
# the anchors are the face statement's own lines, so the face prints most of them; an MD&A or selected-data table prints few
FACE_SHARE = D('0.6')
HEADER = 'accession cik period_end quarters tag label face_row source'.split()


def tables(html):
    """[[(normalized label, value tokens, row text)]] of every table on the page."""
    p = face_dash.Tables()
    p.feed(html)
    out = []
    for t in p.tables:
        rows = []
        for r in t:
            r = [c.replace('\u200b', '').strip() for c in r]
            cells = [c for c in r if c and c not in ('$', ')', '(')]
            if cells:   # a header row ('Revenues:') has no value cell and bounds a block
                tokens = [c.replace('$', '').strip() for c in cells[1:]]
                rows.append((face_dash.norm(cells[0]), tokens, ' | '.join(cells)))
        out.append(rows)
    return out


def _number(token):
    bare = token.strip('()').strip()
    return D(bare.replace(',', '')) if face_dash.NUMBER.match(bare) else None


def _columns(rows, n, anchors):
    """The period's column(s) among n value columns, by the figures the table prints for the period; None when it does not say."""
    for scale in SCALES:
        columns, matched, result = set(range(n)), 0, False
        for a in anchors:
            value = abs(D(a['value']))
            hits = {
                i
                for lb, t, _ in rows
                if lb == face_dash.norm(a['lb']) and len(t) == n
                for i, x in enumerate(t)
                if (v := _number(x)) is not None and v * scale == value
            }
            if hits:
                columns &= hits
                matched += 1
                result = result or a['result']
        if matched >= max(2, FACE_SHARE * len(anchors)) and result and columns:
            return columns
    return None


def _dash_block(rows, at, anchors):
    """A total whose own cell for the period is left empty (NVNO 'Total Revenues'), over a block of rows that each print a
    dash there ('Royalty income $-'). The block runs up to its header row; the total's printed figures must be the block's
    sums in the other columns, which fixes the empty cell as the period's."""
    total = rows[at][1]
    block = []
    for _lb, tokens, text in reversed(rows[:at]):
        if not tokens:
            break
        block.append((tokens, text))
    if not block or len({len(t) for t, _ in block}) != 1:
        return None
    n = len(block[0][0])
    columns = _columns(rows, n, anchors)
    if columns is None or len(columns) != 1 or len(total) != n - 1:
        return None
    (period,) = columns
    if not all(face_dash.DASH.match(t[period]) for t, _ in block):
        return ''
    others = [i for i in range(n) if i != period]
    for i, shown in zip(others, total):
        parts = [D(0) if face_dash.DASH.match(t[i]) else _number(t[i]) for t, _ in block]
        figure = D(0) if face_dash.DASH.match(shown) else _number(shown)
        if figure is None or any(p is None for p in parts) or sum(parts) != figure:
            return None
    return ' / '.join(text for _, text in reversed(block))


def _dash_rows(rows, label, anchors):
    """The row text proving `label` prints a dash in the period's column of this table; '' when the table shows the column and
    the row does not print a dash there; None when the table does not say."""
    found = None
    # the first row of that caption: revenue stands at the top, a later 'Other income' is below the result (IOR)
    first = [at for at, (lb, tokens, _) in enumerate(rows) if lb == face_dash.norm(label) and tokens][:1]
    for at in first:
        _, tokens, text = rows[at]
        columns = _columns(rows, len(tokens), anchors)
        if columns is not None:
            if not all(face_dash.DASH.match(tokens[i]) for i in columns):
                return ''
            found = text
        elif (block := _dash_block(rows, at, anchors)) is not None:
            if not block:
                return ''
            found = block
    return found


def evidence(html, line, anchors):
    """The face row text proving the revenue line prints a dash, else None. Every table that shows the column must agree."""
    got = [x for rows in tables(html) if (x := _dash_rows(rows, line['lb'], anchors)) is not None]
    return got[0] if got and all(got) else None


def primary_document(cik, accession, form, agent, cache):
    """face_dash.primary_document for the annual forms; a 10-Q is the index row of its own form."""
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    index = face_dash._get(f'{base}/{accession}-index.htm', agent, cache)
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', index, re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(cells) >= 4 and re.sub(r'<[^>]+>', '', cells[3]).strip() == form:
            link = re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+\.htm)"', cells[2])
            if link:
                return 'https://www.sec.gov' + link.group(1)
    return None


def main(held, out, cache):
    agent = os.environ['SEC_USER_AGENT']
    shared = face_dash.sec_pace.wait
    face_dash.sec_pace.wait = lambda: (shared(), time.sleep(2.0))   # this run's share: 1 request every 2 seconds
    os.makedirs(cache, exist_ok=True)
    new = not os.path.exists(out)
    failed, n = [], 0
    with open(out, 'a', newline='') as fh:
        w = csv.writer(fh, lineterminator='\n')
        if new:
            w.writerow(HEADER)
        for i, c in enumerate(json.load(open(held))):
            try:
                url = primary_document(c['cik'], c['a'], c['form'], agent, cache)
                html = face_dash._get(url, agent, cache) if url else ''
            except Exception as e:
                failed.append((c['a'], type(e).__name__))
                continue
            for line in c['lines']:
                text = evidence(html, line, c['anchors'])
                if text:
                    w.writerow([c['a'], c['cik'], c['pe'], c['q'], line['tag'], line['lb'], text, url])
                    fh.flush()
                    n += 1
            if i % 50 == 0:
                print(i, n, len(failed), flush=True)
    print(f'DONE {n} dash lines recorded; {len(failed)} filings not fetched {failed[:5]}')


if __name__ == '__main__':
    main(*sys.argv[1:4])
