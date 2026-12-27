"""Evidence for total_debt's printed zero (rules/face_dash.csv). The SEC R viewer renders an untagged dash on the 10-K face as an
empty cell, so the extract cannot tell a printed '—' from nothing printed. This reads the filing's primary document from sec.gov
and records a line ONLY when the face balance sheet row literally prints a dash in the column: a table that also prints total
liabilities, a row with the line's own label and exactly two value cells, one a dash and the other equal to the filing's own figure
for the other column (that fixes which column is which), or both dashes when the other column has no figure.

Usage: SEC_USER_AGENT=... python3 face_dash.py held.json out.csv cache_dir
held.json: [{cik, a, col, pe, lines: [{tag, lb, other: [value]}]}]. sec.gov only, on the shared machine-wide SEC budget (sec_pace.py)."""
import csv
import json
import os
import re
import sys
import urllib.request
from decimal import Decimal as D
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sec_pace  # noqa: E402

# every printed nil form: a figure-dash, en, em, bar, minus or hyphen, with or without its '$', or the word 'nil'
DASH = re.compile(r'^(\$\s*)?([\u2012\u2013\u2014\u2015\u2212-]{1,3}|nil)$', re.I)
NUMBER = re.compile(r'^\(?\d{1,3}(,\d{3})*(\.\d+)?\)?$|^\(?\d+(\.\d+)?\)?$')


class Tables(HTMLParser):
    """[[row, ...], ...] with each row a list of cell texts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.stack, self.cell = [], [], None

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.stack.append([])
        elif tag == 'tr' and self.stack:
            self.stack[-1].append([])
        elif tag in ('td', 'th') and self.stack and self.stack[-1]:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None and self.stack and self.stack[-1]:
            self.stack[-1][-1].append(' '.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'table' and self.stack:
            self.tables.append(self.stack.pop())

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def norm(label):
    return re.sub(r'[^a-z0-9]', '', re.sub(r'\([^)]*\)', '', label.lower()))


def face_rows(html):
    """[(normalized label, value tokens, row text)] of every table that prints total liabilities."""
    p = Tables()
    p.feed(html)
    out = []
    for t in p.tables:
        if not any(r and norm(next((c for c in r if c), '')).startswith('totalliabilities') for r in t):
            continue
        for r in t:
            r = [c.replace('\u200b', '').strip() for c in r]   # filers pad empty cells with zero-width spaces (RGLD)
            cells = [c for c in r if c and c not in ('$', ')')]
            if len(cells) < 2:
                continue
            tokens = [c.replace('$', '').strip() for c in cells[1:]]
            out.append((norm(cells[0]), tokens, ' | '.join(cells)))
    return out


def dash_in_column(tokens, other):
    """True when the row prints a dash in the column that is not the other column's (`other`: the filing's figures for it)."""
    if len(tokens) != 2 or not all(DASH.match(t) or NUMBER.match(t) for t in tokens):
        return False
    figures = [D(x) for x in other]
    dashes = [bool(DASH.match(t)) for t in tokens]
    if all(dashes):
        return not any(figures)
    if not any(dashes):
        return False
    shown = D(tokens[dashes.index(False)].strip('()').replace(',', ''))
    return any(shown * scale == abs(f) for f in figures if f for scale in (1, 1000, 1000000))


def evidence(html, line):
    """The face row text proving `line` prints a dash, else None. Every row of that label that reads clearly must agree."""
    want = norm(line['lb'])
    rows = [(tokens, text) for label, tokens, text in face_rows(html) if label == want]
    good = [text for tokens, text in rows if dash_in_column(tokens, line['other'])]
    return good[0] if good else None


def _get(url, agent, cache):
    path = os.path.join(cache, re.sub(r'[^A-Za-z0-9.-]', '_', url.split('/data/')[1]))
    if not os.path.exists(path):
        sec_pace.wait()
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': agent}), timeout=60) as r:
            body = r.read()
        with open(path, 'wb') as fh:
            fh.write(body)
    with open(path, 'rb') as fh:
        return fh.read().decode('utf-8', 'replace')


def primary_document(cik, accession, agent, cache):
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', _get(f'{base}/{accession}-index.htm', agent, cache), re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(cells) >= 4 and re.sub(r'<[^>]+>', '', cells[3]).strip() in ('10-K', '10-K/A', '20-F', '40-F'):
            link = re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+\.htm)"', cells[2])
            if link:
                return 'https://www.sec.gov' + link.group(1)
    return None


def main(held, out, cache):
    agent = os.environ['SEC_USER_AGENT']
    os.makedirs(cache, exist_ok=True)
    rows, failed = [], []
    for c in json.load(open(held)):
        try:
            url = primary_document(c['cik'], c['a'], agent, cache)
            html = _get(url, agent, cache) if url else ''
        except Exception as e:
            failed.append((c['a'], type(e).__name__))
            continue
        for line in c['lines']:
            text = evidence(html, line)
            if text:
                rows.append([c['a'], c['cik'], c['col'], c['pe'], line['tag'], line['lb'], text, url])
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow('accession cik column period_end tag label face_row source'.split())
        w.writerows(rows)
    print(f'{len(rows)} dash lines recorded; {len(failed)} filings not fetched {failed[:5]}')


if __name__ == '__main__':
    main(*sys.argv[1:4])
