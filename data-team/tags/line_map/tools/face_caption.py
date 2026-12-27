"""Evidence for total_debt's caption claim (rules/printed_caption.csv): the caption the 10-K's primary document PRINTS beside a
balance sheet line. The XBRL element label (which the R viewer repeats) can differ from the printed face: DY's accrued insurance
claims and HALO's other long-term liabilities are labelled 'Long-term debt' in XBRL. A row is recorded only when a table that
prints total liabilities has a row carrying the line's own figure, and every such row agrees on whether its caption is a
borrowing caption. A line with no record holds the column; it is never claimed.

Usage: SEC_USER_AGENT=... python3 face_caption.py held.json out.csv cache_dir
held.json: [{cik, a, lines: [{tag, val}]}]. sec.gov only, on the shared machine-wide SEC budget (sec_pace.py)."""
import csv
import json
import os
import re
import sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_dash  # noqa: E402
import total_debt  # noqa: E402


def printed_rows(html):
    """[(caption as printed, the row's figures, row text)] of every table that prints total liabilities."""
    p = face_dash.Tables()
    p.feed(html)
    out = []
    for t in p.tables:
        if not any(r and face_dash.norm(next((c for c in r if c), '')).startswith('totalliabilities') for r in t):
            continue
        for r in t:
            cells = [c for c in (c.replace('\u200b', '').strip() for c in r) if c and c not in ('$', ')')]
            # a subtotal is never a claimed line: LKFN's prior-year 'Total borrowings' equals this year's FHLB advances
            if len(cells) < 2 or not re.search('[A-Za-z]', cells[0]) or face_dash.norm(cells[0]).startswith('total'):
                continue
            figures = []
            for c in cells[1:]:
                token = c.replace('$', '').strip()
                if face_dash.NUMBER.match(token):
                    figures.append(D(token.strip('()').replace(',', '')))
            out.append((' '.join(cells[0].split()), figures, ' | '.join(cells)))
    return out


def printed_caption(rows, value):
    """(caption, row text) of the line carrying `value`, or None when no row carries it or the rows that do disagree."""
    want = abs(D(value))
    hits = [(caption, text) for caption, figures, text in rows
            if want and any(f * scale == want for f in figures for scale in (1, 1000, 1000000))]
    verdicts = {total_debt.borrowing_caption(caption) for caption, _ in hits}
    return hits[0] if len(verdicts) == 1 else None


def main(held, out, cache):
    agent = os.environ['SEC_USER_AGENT']
    os.makedirs(cache, exist_ok=True)
    rows, unread = [], []
    for c in json.load(open(held)):
        try:
            url = face_dash.primary_document(c['cik'], c['a'], agent, cache)
            html = face_dash._get(url, agent, cache) if url else ''
        except Exception as e:
            unread.append((c['a'], type(e).__name__))
            continue
        table = printed_rows(html)
        for line in c['lines']:
            found = printed_caption(table, line['val'])
            if found:
                rows.append([c['a'], c['cik'], line['tag'], found[0], found[1], url])
            else:
                unread.append((c['a'], line['tag']))
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow('accession cik tag printed_caption face_row source'.split())
        w.writerows(rows)
    print(f'{len(rows)} printed captions recorded; {len(unread)} lines not read {unread}')


if __name__ == '__main__':
    main(*sys.argv[1:4])
