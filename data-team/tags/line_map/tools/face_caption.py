"""Evidence for total_debt's face gate (rules/printed_caption.csv): the caption the 10-K's primary document PRINTS beside a
claimed balance sheet line. The XBRL element label (which the R viewer repeats) can differ from the printed face: DY's accrued
insurance claims are labelled 'Long-term debt' in XBRL. The balance sheet table is found by the filing's own figures (the table
that prints the most of them), so a note or average-balance table is not read. A row is recorded only when it prints the line's
own figure; rows that disagree on being a borrowing and none carrying the XBRL label record nothing. A line with no record holds.

Usage: SEC_USER_AGENT=... python3 face_caption.py held.json out.csv table_cache_dir
held.json: [{cik, a, values: [every balance sheet figure], lines: [{tag, lb, vals: [..]}]}]. sec.gov only, on the shared
machine-wide SEC budget (sec_pace.py). Only the parsed rows are cached, never the documents."""
import csv
import json
import os
import re
import sys
import time
import urllib.request
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_dash  # noqa: E402
import sec_pace  # noqa: E402
import total_debt  # noqa: E402

SCALES = total_debt.SCALES


def row_of(cells, header):
    """(caption, figures, header above the row, row text) of one row's cells."""
    # a row indented by cells prints 'Current liabilities | Short-term debt' (BAX): every leading word cell is the caption
    words = 1
    while words < len(cells) and re.search('[A-Za-z]{3}', cells[words]):
        words += 1
    figures = []
    for c in cells[words:]:
        token = c.replace('$', '').strip().rstrip(')').lstrip('(').strip()
        if face_dash.NUMBER.match(token):
            figures.append(D(token.replace(',', '')))
    return ' '.join(' '.join(cells[:words]).split()), figures, header, ' | '.join(cells)


def tables_of(html):
    """[[row_of(...), ...], ...], one list per table, in document order."""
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
                continue
            rows.append(row_of(cells, header))
        out.append(rows)
    return out


# a selected financial data table repeats balance sheet figures beside income statement ones (AMP, ED); the face prints neither
INCOME_ROWS = ('netincome', 'netearnings', 'totalrevenue', 'totalnetrevenue', 'netrevenue', 'operatingrevenue', 'totaloperatingrevenue')
PER_SHARE_ROWS = ('earningspershare', 'incomepershare', 'dividendspershare', 'dividendsdeclaredpershare', 'dividendspercommonshare')


def not_the_face(rows):
    names = [face_dash.norm(c) for c, _, _, _ in rows]
    return (any(n.startswith(INCOME_ROWS) or any(p in n for p in PER_SHARE_ROWS) for n in names)
            or any('balancesheetdata' in face_dash.norm(h) or face_dash.norm(h).startswith('selected') for _, _, h, _ in rows))


def balance_sheet(tables, values):
    """The table indexes that are the face: the one printing the most of the filing's balance sheet figures, and tables within
    three of it that print a third as many (assets and liabilities on separate pages: ED)."""
    wanted = {abs(D(v)) for v in values if D(v)}

    def score(rows):
        if not_the_face(rows):
            return 0
        printed = {f * s for _, figures, _, _ in rows for f in figures for s in SCALES}
        return len(wanted & printed)

    scores = [score(rows) for rows in tables]
    if not scores or max(scores) < min(3, len(wanted)):
        return []
    # the count decides (a split face may print no grand total); on a tie the table with a total of assets or liabilities
    face = {i for i, rows in enumerate(tables) if any(face_dash.norm(c).startswith(('totalliabilities', 'totalassets')) for c, _, _, _ in rows)}
    best = max(range(len(tables)), key=lambda i: (scores[i], i in face))
    # and any other statement that totals liabilities and prints as many (a prior year on its own statement)
    return [i for i in range(len(tables)) if not not_the_face(tables[i]) and (i == best or scores[i] >= max(3, scores[best] // 3) and (
        abs(i - best) <= 3 or any(face_dash.norm(c).startswith('totalliabilities') for c, _, _, _ in tables[i])))]


def printed_line(tables, chosen, line, taken=()):
    """(row id, caption, header, row text) of the face row that prints the line's figure, or None. `taken`: rows already given to
    another balance sheet line with the same label (current and non-current 'Finance lease liabilities' are two rows)."""
    hits = [(f'{i}:{j}', caption, header, text) for i in chosen for j, (caption, figures, header, text) in enumerate(tables[i])
            if f'{i}:{j}' not in taken and (any(total_debt.carries(figures, v) for v in line['vals']) if line['vals']
                                             else face_dash.norm(caption) == face_dash.norm(line['lb']))]   # no figure known: the caption alone
    # a subtotal is never the claimed line unless the line is one (LKFN prior-year 'Total borrowings'; IBRX total current liabilities)
    if not face_dash.norm(line['lb']).startswith('total'):
        hits = [h for h in hits if not face_dash.norm(h[1]).startswith('total') or total_debt.printed_borrowing(h[1])]
    # the row that carries the most of the line's figures (both columns) wins over a row sharing one by chance (LH 6.4 / 6.0)
    carried = {h[0]: sum(total_debt.carries(tables[i][j][1], v) for v in line['vals']) for h in hits for i, j in [map(int, h[0].split(':'))]}
    hits = [h for h in hits if carried[h[0]] == max(carried.values())]
    same = [h for h in hits if face_dash.norm(h[1]) == face_dash.norm(line['lb'])]
    if same:
        return same[0]
    if not line['vals'] and len(hits) > 1:
        return None
    verdicts = {total_debt.printed_borrowing(h[1], h[2]) for h in hits}
    return hits[0] if len(verdicts) == 1 else None


def read_lines(docs, values, lines):
    """[(line, [(url, hit)])] in the balance sheet's order. Two lines with one label take two rows where the face prints the caption
    twice (current and non-current 'Finance lease liabilities'); where it prints it once they share it (the old and the new element
    of one balance)."""
    out, taken = [], {}
    for line in lines:
        rows = taken.setdefault(face_dash.norm(line['lb']), {})
        found = printed_lines(docs, values, line)
        shared = {rows[url, hit[0]] for url, hit in found if (url, hit[0]) in rows}
        if shared:
            other = printed_lines(docs, values, line, rows)
            if other and all(face_dash.norm(hit[1]) in shared for _, hit in other):
                found = other
        rows.update({(url, hit[0]): face_dash.norm(hit[1]) for url, hit in found})
        out.append((line, found))
    return out


def printed_lines(docs, values, line, taken=()):
    """[(url, hit)]: the face row of the line, then one for each figure that row does not print (EFC 2019 prints 2018 on its
    own statement)."""
    out, left = [], list(line['vals'])
    for wanted in [line] + [dict(line, vals=[v]) for v in line['vals']]:
        if wanted is not line and (not left or wanted['vals'][0] not in left):
            continue
        for url, tables, _ in docs:
            chosen = balance_sheet(tables, values)
            used = {row for u, row in taken if u == url}
            # not on the face: a prior year on its own statement (EFC), any table that totals liabilities
            found = printed_line(tables, chosen, wanted, used) or printed_line(tables, [i for i, rows in enumerate(tables) if i not in chosen and not not_the_face(rows) and any(
                face_dash.norm(c).startswith('totalliabilities') for c, _, _, _ in rows)], wanted, used)
            if found:
                figures = total_debt.row_figures(found[3])
                out.append((url, found))
                left = [v for v in left if not total_debt.carries(figures, v)]
                break
    return out


_last = [0.0]


def _fetch(url, agent):
    # one tool takes at most one request in 2 seconds, inside the shared machine-wide budget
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
        if link and kind in ('10-K', '10-K/A', '10-KT', '10-Q', '10-Q/A', '10-QT', '20-F', '40-F'):
            primary.append('https://www.sec.gov' + link.group(1))
        elif link and kind.startswith(('EX-13', 'EX-99')):
            annual.append('https://www.sec.gov' + link.group(1))
    return primary[:1] + annual[:3]


def read_filing(c, agent, cache):
    """[(url, tables that print any balance sheet figure, interbank sentences)] of the filing, cached as parsed rows."""
    path = os.path.join(cache, c['a'] + '.json')
    if os.path.exists(path):
        with open(path) as fh:
            return [(u, [[row_of(r[3].split(' | '), r[2]) for r in t] for t in ts], s) for u, ts, s in json.load(fh)]
    out = []
    for url in documents(c['cik'], c['a'], agent):
        html = _fetch(url, agent)
        text = ' '.join(re.sub(r'<[^>]+>|&#160;|&nbsp;', ' ', html).split())
        said = [text[max(0, m.start() - 200):m.end() + 200] for m in re.finditer(r'American Financial Exchange|\bAFX\b', text)][:6]
        tables = tables_of(html)
        wanted = {abs(D(v)) for v in c['values'] + [v for x in c['lines'] for v in x['vals']] if D(v)}
        keep = [t if len(wanted & {f * s for _, fs, _, _ in t for f in fs for s in SCALES}) >= 2 else [] for t in tables]
        out.append((url, keep, said))
        if balance_sheet(keep, c['values']) and all(printed_line(keep, balance_sheet(keep, c['values']), x) for x in c['lines']):
            break
    with open(path, 'w') as fh:
        json.dump([[u, [[[r[0], [str(x) for x in r[1]], r[2], r[3]] for r in t] for t in ts], s] for u, ts, s in out], fh)
    return out


def main(held, out, cache):
    agent = os.environ['SEC_USER_AGENT']
    os.makedirs(cache, exist_ok=True)
    rows, unread, said = [], [], []
    for n, c in enumerate(json.load(open(held))):
        try:
            docs = read_filing(c, agent, cache)
        except Exception as e:
            unread.append((c['a'], type(e).__name__))
            continue
        for line, found in read_lines(docs, c['values'], c['lines']):
            rows += [[c['a'], c['cik'], line['tag'], h[1], h[2], h[0], h[3], url] for url, h in found]
            if not found:
                unread.append((c['a'], line['tag']))
        said += [(c['a'], x) for _, _, s in docs for x in s]
        if n % 50 == 0:
            print(n, 'filings,', len(rows), 'read,', len(unread), 'unread', flush=True)
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow('accession cik tag printed_caption header row face_row source'.split())
        w.writerows(rows)
    with open(out + '.interbank.json', 'w') as fh:
        json.dump(said, fh)
    print(f'{len(rows)} printed captions recorded; {len(unread)} lines not read {unread[:20]}')
    with open(out + '.unread.json', 'w') as fh:
        json.dump(unread, fh)


if __name__ == '__main__':
    main(*sys.argv[1:4])
