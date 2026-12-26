"""Note labels and calc trees for the X243 D&A check (read-only; sec.gov only). The FSN store keeps neither for note facts, so they
are read from the filing's own linkbases: the labels the filer prints for the D&A element wherever it presents it, and the elements
its calculation trees put under it. One JSON line per accession, appended; accessions already in the file are skipped.
  python3 da_note_evidence.py fetch filings.json ACCESSION[,ACCESSION...] [OUT.jsonl]     (env SEC_USER_AGENT)
  python3 da_note_evidence.py impairments ACCESSION[,ACCESSION...]                      (env DATABASE_URL, read-only)
resolve_all reads rules/cf_line_impairment.jsonl too (the tagged zero that releases a D&A line naming impairment).
resolve_all reads rules/da_note_evidence.jsonl (apply_da_note_check); a cell whose filing is not in it is not proven."""
import json, os, re, sys, time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import instance_evidence

PATH = os.path.join(HERE, '..', 'rules', 'da_note_evidence.jsonl')
DDA = 'DepreciationDepletionAndAmortization'
XL = '{http://www.w3.org/1999/xlink}'
IMPAIRMENT_PATH = os.path.join(HERE, '..', 'rules', 'cf_line_impairment.jsonl')
# annual impairment / write-down facts of a filing, every dimension; D&A elements that name impairment are not impairment amounts
IMPAIRMENT_SQL = """select t.tag, v.ddate, v.value, v.dim_id from fsn.filing f join fsn.value v on v.filing_id = f.id join fsn.tag t on t.id = v.tag_id
  where f.accession = %s and v.qtrs = 4 and v.value is not null
    and t.tag ~* 'impair|write.?down|write.?off' and t.tag !~* 'depreci|amorti|deplet' order by 1, 2, 3, 4"""


def _concept(href):
    return re.sub(r'^.*?#(?:[A-Za-z0-9\-]+_)?', '', href)


def read_linkbases(docs):
    """(labels of the D&A element where the filer presents it, elements under it in any calculation tree) from linkbase XML texts
    (the _pre/_cal/_lab files, or a schema that embeds them). Pure."""
    preferred, texts, under = set(), {}, set()
    for doc in docs:
        for link in ET.fromstring(doc.encode()).iter():
            kind = link.tag.rsplit('}', 1)[-1]
            if kind not in ('presentationLink', 'calculationLink', 'labelLink'): continue
            loc, res, arcs = {}, {}, []
            for e in link:
                t = e.tag.rsplit('}', 1)[-1]
                if t == 'loc': loc[e.get(XL + 'label')] = _concept(e.get(XL + 'href', ''))
                elif t == 'label': res.setdefault(e.get(XL + 'label'), []).append((e.get(XL + 'role'), (e.text or '').strip()))
                elif t.endswith('Arc'): arcs.append((e.get(XL + 'from'), e.get(XL + 'to'), e.get('preferredLabel')))
            if kind == 'presentationLink':
                preferred |= {p or 'http://www.xbrl.org/2003/role/label' for _, to, p in arcs if loc.get(to) == DDA}
            elif kind == 'calculationLink':
                kids = {}
                for fr, to, _ in arcs: kids.setdefault(loc.get(fr), set()).add(loc.get(to))
                todo = [DDA]
                while todo:
                    for c in kids.get(todo.pop(), ()):
                        if c not in under: under.add(c); todo.append(c)
            else:
                for fr, to, _ in arcs:
                    if loc.get(fr) == DDA:
                        for role, text in res.get(to, ()): texts.setdefault(role, set()).add(text)
    labels = sorted({t for role in preferred for t in texts.get(role, ())})   # a standard label the filer did not override is not in its file
    return labels, sorted(x for x in under if x)


def fetch(filings, accessions, out=PATH):
    have = set(load(out))   # an accession that failed is fetched again, and its error line is replaced
    if os.path.exists(out):
        keep = [l for l in open(out) if json.loads(l)['acc'] in have]
        open(out, 'w').writelines(keep)
    F = {f['a']: f for f in filings}
    n = 0
    for a in accessions:
        if a in have or a not in F: continue
        rec = dict(acc=a)
        try:
            base = f"https://www.sec.gov/Archives/edgar/data/{int(F[a].get('fcik') or F[a]['cik'])}/{a.replace('-', '')}/"
            def get(name):
                time.sleep(2.1)   # one agent's share of the SEC budget, on top of sec_pace
                return instance_evidence._get(base + name)
            names = [i['name'] for i in json.loads(get('index.json'))['directory']['item']]
            files = [x for x in names if x.endswith(('_pre.xml', '_cal.xml', '_lab.xml'))]
            if not any(x.endswith('_lab.xml') for x in files): files = [x for x in names if x.endswith('.xsd')]
            if not files: raise ValueError('no linkbase')
            rec['dda_labels'], rec['dda_calc'] = read_linkbases([get(x) for x in files])
        except Exception as e:
            rec['error'] = repr(e)[:200]
        with open(out, 'a') as o: o.write(json.dumps(rec) + '\n')
        print(a, rec.get('error') or (rec['dda_labels'], len(rec['dda_calc'])), flush=True)
        n += 1
    return n


def fetch_impairments(conn, accessions, out=IMPAIRMENT_PATH):
    """Append one line per accession with its impairment facts (from the FSN store, read-only); known accessions are skipped."""
    have = set(load_impairments(out))
    for a in accessions:
        if a in have: continue
        facts = [[t, str(d), str(v), int(m)] for t, d, v, m in conn.execute(IMPAIRMENT_SQL, (a,)).fetchall()]
        with open(out, 'a') as o: o.write(json.dumps(dict(acc=a, facts=facts)) + '\n')
        print(a, len(facts), flush=True)


def load_impairments(path=IMPAIRMENT_PATH):
    """{accession: [[tag, end, value, dim_id]]}; an accession that was never fetched is absent (nothing shown)."""
    if not os.path.exists(path): return {}
    return {r['acc']: r['facts'] for r in map(json.loads, open(path))}


def load(path=PATH):
    """{accession: record} (errors skipped)."""
    if not os.path.exists(path): return {}
    return {r['acc']: r for r in map(json.loads, open(path)) if not r.get('error')}


if __name__ == '__main__':
    if sys.argv[1] == 'fetch':
        print(fetch(json.load(open(sys.argv[2])), sys.argv[3].split(','), *sys.argv[4:5]), 'fetched')
    elif sys.argv[1] == 'impairments':   # impairments ACCESSION[,ACCESSION...]   (env DATABASE_URL)
        import psycopg
        with psycopg.connect(os.environ['DATABASE_URL'], autocommit=True, prepare_threshold=None) as c:
            c.execute('set default_transaction_read_only = on'); c.execute("set statement_timeout = '110s'")
            fetch_impairments(c, sys.argv[2].split(','))
