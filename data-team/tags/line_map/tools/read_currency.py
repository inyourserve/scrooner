"""The currency a filing PRINTS on its statements, for usd_guard's `unit_tag_conflict` (X269 rule c): a fact tagged in a unit
the filing does not print is mis-tagged (NXT FY2021 20-F prints "Expressed in Canadian dollars" and tags much of it USD).
The unit majority of the tags is not used. Extends the X270 reader: face_caption's fetch (one request in 2 seconds inside the
shared machine-wide SEC budget) and read_captions' resumable, checkpointed shards.

Read from: the currency named beside a statement title or across its column headings, the basis-of-presentation sentence
("financial statements are stated in ...", "reporting currency is ..."), and a convenience translation (both are then printed:
Recon's RMB and US$ columns are a real mixed case, not a tag conflict). A "$" alone names no currency. Nothing named, a
basis sentence the headings contradict, or a heading seen once with no basis sentence behind it (a note's table): not
established, and the guard then does nothing.

Usage: SEC_USER_AGENT=... python3 read_currency.py worklist.json i/N out_dir [max_hours]     (shards are 1/N .. N/N)
       python3 read_currency.py --merge out_dir printed_currency.csv                        (no network)
worklist.json: [{cik, a, group, majority}] (pipeline/scripts/printed_currency_worklist.py). A stopped or repeated shard continues where it was.
The merged csv is what pipeline/src/scrooner_pipeline/common/printed_currency.csv holds; <out>.evidence.csv quotes each.
<out>.control.csv lists the control group's filings whose printed currency is not their unit majority: each one says the
read has to be widened."""
import collections
import csv
import html as htmllib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import face_caption  # noqa: E402
import read_captions  # noqa: E402

# printed wording -> ISO code. A bare "$" or "dollars" is not here: it names no currency.
_NAMES = (
    ('USD', r'U\.?\s?S\.?\s?dollars?|United States [Dd]ollars?|US\$|\bUSD\b'),
    ('CAD', r'Canadian [Dd]ollars?|CDN\$|Cdn\$|\bC\$|\bCAD\b|\bCDN\b'),
    ('CNY', r'\bRMB\b|[Rr]enminbi|Chinese [Yy]uan|\bCNY\b'),
    ('HKD', r'Hong Kong [Dd]ollars?|HK\$|\bHKD\b'),
    ('EUR', r'\b[Ee]uros?\b|€|\bEUR\b'),
    ('GBP', r'[Pp]ounds? [Ss]terling|British [Pp]ounds?|£|\bGBP\b'),
    ('JPY', r'Japanese [Yy]en|\bJPY\b'),
    ('ILS', r'New Israeli [Ss]hekels?|\bNIS\b|\bILS\b'),
    ('AUD', r'Australian [Dd]ollars?|\bA\$|AU\$|\bAUD\b'),
    ('NZD', r'New Zealand [Dd]ollars?|NZ\$|\bNZD\b'),
    ('SGD', r'Singapore [Dd]ollars?|\bS\$|\bSGD\b'),
    ('TWD', r'New Taiwan [Dd]ollars?|NT\$|\bTWD\b'),
    ('CHF', r'Swiss [Ff]rancs?|\bCHF\b'),
    ('KRW', r'Korean [Ww]on|\bKRW\b'),
    ('INR', r'Indian [Rr]upees?|\bINR\b'),
    ('BRL', r'Brazilian [Rr]eai?l?s?\b|R\$|\bBRL\b'),
    ('MXN', r'Mexican [Pp]esos?|\bMXN\b'),
    ('CLP', r'Chilean [Pp]esos?|\bCLP\b'),
    ('COP', r'Colombian [Pp]esos?|\bCOP\b'),
    ('ARS', r'Argentine [Pp]esos?|\bARS\b'),
    ('ZAR', r'South African [Rr]and|\bZAR\b'),
    ('DKK', r'Danish [Kk]ron[aer]+|\bDKK\b'),
    ('NOK', r'Norwegian [Kk]ron[aer]+|\bNOK\b'),
    ('SEK', r'Swedish [Kk]ron[aor]+|\bSEK\b'),
    ('MYR', r'Malaysian [Rr]inggits?|\bMYR\b'),
    ('THB', r'Thai [Bb]aht|\bTHB\b'),
    ('RUB', r'Russian [Rr]ubles?|\bRUB\b'),
    ('TRY', r'Turkish [Ll]ira\b'),
)
_CUR = '(?:' + '|'.join(p for _, p in _NAMES) + ')'
_TITLE = re.compile(r'(?i)\b(?:balance sheets?|statements? of (?:consolidated )?(?:financial (?:position|condition)|operations|'
                    r'income|loss|earnings|comprehensive|cash flows?))\b')
_PAREN = re.compile(r'(?i)\(([^()]{0,40}?(?:expressed|stated|presented|amounts?|in thousands|in millions|\bin\b)(?:[^()]|\([^()]*\)){0,120})\)'
                    r'|\b(?:expressed|stated|presented) in ([^.;|]{0,40})')
# two or more currency names side by side, years between them at most: a row of column headings, not a sentence
_GAP = r'[\s\u200b|,]*(?:(?:19|20)\d\d[\s\u200b|,]*)*'
_COLUMNS = re.compile(rf'{_CUR}(?:{_GAP}{_CUR})+(?![\s]?\d)')
_BASIS = re.compile(rf'(?:(?i:financial statements(?: of the company)? (?:are|is|have been|were) (?:presented|expressed|stated|prepared) '
                    rf'(?:in|using))|(?i:(?:the company[\'’]s|the group[\'’]s|\bour) (?:reporting|presentation) currency is)'
                    rf'|(?i:(?:reporting|presentation) currency of (?:the company|the group)(?: and its subsidiaries)? is))'
                    rf'(?: the)?(?: [“"(]?)?\s?({_CUR})')
_CONVENIENCE = re.compile(rf'(?i:translat\w+).{{0,200}}?(?i:into)(?: the)? ?({_CUR}).{{0,200}}?(?i:convenien)'
                          rf'|(?i:convenien\w+ translations?).{{0,120}}?({_CUR})')
_FIGURE = re.compile(r'\b\d{1,3}(?:,\d{3})+\b')


def codes(text):
    return {code for code, pattern in _NAMES if re.search(pattern, text)}


def text_of(document):
    return ' '.join(htmllib.unescape(re.sub(r'<[^>]+>', ' ', document)).split())


def scan(text):
    """What one document's text says: dict(statements, head {code: headings that name it}, basis, convenience, quotes)."""
    out = dict(statements=False, head=collections.Counter(), basis=set(), convenience=set(), quotes=[])

    def note(kind, found, quote):
        if found - set(out[kind]):
            out['quotes'].append(' '.join(quote.split())[:160])
        out[kind].update(found)

    for title in _TITLE.finditer(text):
        after = text[title.end():title.end() + 600]
        statement = len(_FIGURE.findall(text[title.end():title.end() + 1500])) >= 3
        if not statement:   # a title in a contents list or a sentence heads no figures
            continue
        out['statements'] = True
        found, quote = set(), ''
        for m in _PAREN.finditer(after[:160]):
            # the currency line of a heading follows its title: no sentence ends in between
            if m.start() <= 90 and '. ' not in after[:m.start()] and codes(m.group(1) or m.group(2)):
                found |= codes(m.group(1) or m.group(2))
                quote = quote or title.group(0) + ' ' + m.group(0)
        for m in _COLUMNS.finditer(after):
            found |= codes(m.group(0))
            quote = quote or title.group(0) + ' ... ' + m.group(0)
        if found:
            note('head', found, quote)
    for m in _BASIS.finditer(text):
        note('basis', codes(m.group(1)), m.group(0))
    for m in _CONVENIENCE.finditer(text):
        note('convenience', codes(m.group(1) or m.group(2)), m.group(0))
    return out


def decide(scans):
    """(status, printed currencies) of a filing from the scans of its documents."""
    head = sum((s['head'] for s in scans), collections.Counter())
    basis, convenience = (set().union(*(s[k] for s in scans)) for k in ('basis', 'convenience'))
    if head:
        printed = set(head) | convenience
        backed = any(n >= 2 or code in basis for code, n in head.items())
        return ('established' if backed and not basis - printed else 'ambiguous'), printed | basis
    if len(basis) == 1:
        return 'established', basis | convenience
    return ('ambiguous' if basis else 'unestablished'), basis


def documents(cik, accession, agent):
    """The primary report, then the exhibits that carry statements: 13 (banks), 15 (20-F annexes: NXT), 99 (40-F, 6-K)."""
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    primary, annexes = [], []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', face_caption._fetch(f'{base}/{accession}-index.htm', agent), re.S):
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if len(cells) < 4:
            continue
        kind = re.sub(r'<[^>]+>', '', cells[3]).strip()
        link = re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+\.htm)"', cells[2])
        if link and kind.startswith(('10-K', '10-Q', '20-F', '40-F', '6-K')):
            primary.append('https://www.sec.gov' + link.group(1))
        elif link and kind.startswith(('EX-13', 'EX-15', 'EX-99')):
            annexes.append('https://www.sec.gov' + link.group(1))
    return primary[:1] + annexes[:4]


def read_one(c, agent, cache):
    """One filing. It stops at the first document that prints a statement and leaves the currency established or plain."""
    scans, url = [], ''
    for url in documents(c['cik'], c['a'], agent):
        scans.append(scan(text_of(face_caption._fetch(url, agent))))
        if scans[-1]['head'] or (scans[-1]['statements'] and not scans[-1]['basis']):
            break   # a basis sentence with no headed statement yet: the statements may be in an annex (NXT)
    status, printed = decide(scans)
    quotes = [q for s in scans for q in s['quotes']][:6]
    return dict(accession=c['a'], cik=c['cik'], group=c.get('group'), majority=c.get('majority'), status=status, printed=sorted(printed), quotes=quotes, url=url,
                statements=any(s['statements'] for s in scans))


def merge(out_dir, out):
    done = os.path.join(out_dir, 'done')
    rows = []
    for name in sorted(os.listdir(done)):
        if name.endswith('.json'):
            with open(os.path.join(done, name)) as fh:
                rows.append(json.load(fh))
    with open(out, 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['accession', 'cik', 'status', 'printed'])
        w.writerows([r['accession'], r['cik'], r['status'], '|'.join(r['printed'])] for r in rows)
    with open(out + '.evidence.csv', 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['accession', 'url', 'statements_found', 'quote'])
        w.writerows([r['accession'], r['url'], r['statements'], q] for r in rows for q in r['quotes'] or [''])
    control = [r for r in rows if r.get('group') == 'control']
    differs = [r for r in control if r['status'] == 'established' and r['majority'] not in r['printed']]
    with open(out + '.control.csv', 'w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['cik', 'accession', 'unit_majority', 'printed', 'url'])
        w.writerows([r['cik'], r['accession'], r['majority'], '|'.join(r['printed']), r['url']] for r in differs)
    unread = sum(r['status'] != 'established' for r in control)
    print(f"{len(rows)} filings, {sum(r['status'] == 'established' for r in rows)} established")
    print(f"control: {len(control)} filings, {len(differs)} print another currency than their unit majority "
          f"(CIKs {sorted(r['cik'] for r in differs)}), {unread} not established")


if __name__ == '__main__':
    if sys.argv[1] == '--merge':
        merge(*sys.argv[2:4])
    else:
        read_captions.read_one = read_one   # its run(): shards, checkpoints, wall-clock cap, stop on 403/429
        read_captions.run(*sys.argv[1:4], *[float(x) for x in sys.argv[4:5]])
