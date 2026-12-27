"""Does a printed balance-sheet total add up on the PRINTED page? Evidence for the footing hold (common/face_footing.csv, read by
mapper/print_gates.py): the XBRL lines of a filing leave lines out, swap columns and state other figures than the face, so their
failure to add up is only a screen; a total is held only when the face itself does not add up. The page reader and the SEC fetch
are face_dash.py's and revenue_face_dash.py's.

Usage: SEC_USER_AGENT=... python3 face_footing.py held.json out.csv cache_dir
held.json: [{cik, a, form, tag, pe, lb, total}]. Appends to out.csv one row a total, verdict foots | fails | unreadable."""
import csv
import json
import os
import sys
import time
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_dash  # noqa: E402
import revenue_face_dash as rfd  # noqa: E402

HEADER = 'accession cik tag period_end total verdict lines source'.split()
ROUNDING = 2   # printed units
SECTION = {'AssetsCurrent': 'currentassets', 'LiabilitiesCurrent': 'currentliabilities', 'Assets': 'assets', 'Liabilities': 'liabilities'}


def _cell(token):
    if face_dash.DASH.match(token):
        return D(0)
    v = rfd._number(token)
    return None if v is None else -v if token.startswith('(') else v


def _adds_up(above, total):
    """The values of the rows above the total, nearest first: does an unbroken run of two or more of them add to it? A row
    that equals the sum of the rows just above it may be their subtotal, so it is tried both counted and not."""
    states = {(D(0), 0): ()}   # (sum, lines counted, up to 2) -> the lines counted
    for i, v in enumerate(above):
        part, subtotal = D(0), False
        for k, w in enumerate(above[i + 1:], 1):
            part += w
            if v and k >= 2 and abs(part - v) <= ROUNDING:
                subtotal = True
                break
        grown = {(s + v, min(n + (v != 0), 2)): lines + (v,) for (s, n), lines in states.items()}
        states = {**states, **grown} if subtotal else grown
        for (s, n), lines in states.items():
            if n == 2 and abs(s - total) <= ROUNDING:
                return lines
    return None


def _table(rows, at, column, total, section):
    """(verdict, the lines that add up) of one total row of one table."""
    n = len(rows[at][1])
    above, readable, headed = [], True, False
    for label, tokens, _text in reversed(rows[:at]):
        if not tokens:
            headed = headed or label.startswith(section) or label == section
            continue
        value = _cell(tokens[column]) if len(tokens) == n else None
        if value is None:
            readable = readable and headed   # a row above the section header does not matter
            continue
        above.append(value)
    run = _adds_up(above, total)
    if run is not None:
        return 'foots', ' + '.join(str(v) for v in reversed(run))
    return ('fails', ' + '.join(str(v) for v in reversed(above[:12]))) if readable and headed else ('unreadable', '')


def verdict(html, tag, label, total):
    """foots when any table that prints this total adds up to it; fails when such a table is read cleanly and none does."""
    seen = []
    for rows in rfd.tables(html):
        for at, (lb, tokens, _text) in enumerate(rows):
            if lb != face_dash.norm(label):
                continue
            for column, token in enumerate(tokens):
                shown = _cell(token)
                if shown and any(shown * scale == D(total) for scale in rfd.SCALES):
                    seen.append(_table(rows, at, column, shown, SECTION[tag]))
                    break
    for want in ('foots', 'fails'):
        for v, lines in seen:
            if v == want:
                return v, lines
    return 'unreadable', ''


def main(held, out, cache):
    agent = os.environ['SEC_USER_AGENT']
    shared = face_dash.sec_pace.wait
    face_dash.sec_pace.wait = lambda: (shared(), time.sleep(2.0))   # this run's share: 1 request every 2 seconds
    os.makedirs(cache, exist_ok=True)
    new = not os.path.exists(out)
    with open(out, 'a', newline='') as fh:
        w = csv.writer(fh, lineterminator='\n')
        if new:
            w.writerow(HEADER)
        for c in json.load(open(held)):
            try:
                url = rfd.primary_document(c['cik'], c['a'], c['form'], agent, cache)
                got = verdict(face_dash._get(url, agent, cache), c['tag'], c['lb'], c['total']) if url else ('unreadable', '')
            except Exception as e:
                print('not fetched', c['a'], type(e).__name__, flush=True)
                continue
            w.writerow([c['a'], c['cik'], c['tag'], c['pe'], c['total'], *got, url or ''])
            fh.flush()


if __name__ == '__main__':
    main(*sys.argv[1:4])
