"""The resolver's standard inputs from one extract (tools/extract_notefacts.sql), no side files.

build_sql(ciks, tags)   fill the two placeholders of extract_notefacts.sql (sql_path=FACE_SQL_PATH: the companion extract_facelines.sql) (CIK batch, element regex from rules/roles.csv + extra tags).
merge_rows(rows, face)  append the companion query's statement-line / custom facts to vals and cvals.
split_rows(rows)        extract rows (accession, vals, mvals, cvals) -> notefacts, memberfacts, compfacts (accession -> raw string).
member_facts(...)       own-period single-member face facts -> rows of the former _member-face-facts file.
related_splits(...)     RelatedPartyTransactionsByRelatedParty Nonrelated + RelatedParty pair of one tag -> rows of _ap/_ar-related-split.
comparative_fill(...)   not_presented rows filled from the FY-1 / FY-2 column of a later 10-K that resolves the data point to one element
                        -> rows of the former _comparative-fill file.
printed_zero(...)       not_presented rows whose role element is printed on the own face with no own-period fact in any dimension (zlines)
                        -> rows of the former _printed-zero file (ruling 2026-11-14: printed dash = 0).
amortization_location_total(...)  AmortizationOfIntangibleAssets reported by income-statement location: the total -> the former
                        _amortization-location-total file.
debt_vals(...)          own + comparative undimensioned facts in the debtvals.json shape total_debt.run reads.
Side files stay a fallback in resolve_all.py / resolve_is.py until parity is shown (tools/test_standard_inputs.py)."""
import collections, csv, os, re
from datetime import date
from decimal import Decimal as D

HERE = os.path.dirname(os.path.abspath(__file__))
ROLES_CSV = os.path.join(HERE, '..', 'rules', 'roles.csv')
SQL_PATH = os.path.join(HERE, 'extract_notefacts.sql')
FACE_SQL_PATH = os.path.join(HERE, 'extract_facelines.sql')   # companion query: statement-line and custom family elements
MEMBER_AXES = ('EquityComponents', 'RelatedPartyTransactionsByRelatedParty', 'Scenario')
INSTANT_Q = 0


def roles_tags(roles_csv=ROLES_CSV):
    out = set()
    for r in csv.DictReader(open(roles_csv)):
        for col in ('alternatives', 'combined_if', 'parent'):
            for x in re.split(r'[|+]', r.get(col) or ''):
                if x: out.add(x)
    return out


FAMILIES_TXT = os.path.join(HERE, '..', 'rules', 'extract_families.txt')


def families(path=FAMILIES_TXT):
    """Element-family regex fragments (rules/extract_families.txt): the tags the family modules read beyond roles.csv."""
    out = []
    for line in open(path):
        line = line.strip()
        if line and not line.startswith('#'):
            assert re.fullmatch(r'[A-Za-z]+(\\w\*[A-Za-z]*)*', line), line
            out.append(line)
    return out


def build_sql(ciks, extra_tags=(), roles_csv=ROLES_CSV, sql_path=SQL_PATH, families_path=FAMILIES_TXT):
    sql = open(sql_path).read()
    tags = sorted(roles_tags(roles_csv) | set(extra_tags))
    assert all(re.fullmatch(r'\w+', t) for t in tags)
    fam = families(families_path) if families_path and os.path.exists(families_path) else []
    tags = [t for t in tags if not any(re.fullmatch(f.replace('\\w', r'\w'), t) for f in fam)] + fam   # an exact tag a family covers is dropped
    assert all(re.fullmatch(r'\d+', str(c)) for c in ciks)
    sql = sql.replace('/* element families from rules/roles.csv */', '|'.join(tags))
    return sql.replace('/* CIKs */', ','.join(str(int(c)) for c in ciks))


def split_rows(rows):
    """rows: iterable of (accession, vals, mvals, cvals[, zlines]); returns three dicts accession -> string (absent when empty).
    The zlines column is read by zero_lines()."""
    nf, mf, cf = {}, {}, {}
    for a, vals, mvals, cvals, *_ in rows:
        if vals: nf[a] = vals
        if mvals: mf[a] = mvals
        if cvals: cf[a] = cvals
    return nf, mf, cf


def merge_rows(rows, face_rows):
    """Append the companion query's rows (accession, vals, cvals[, clines]; extract_facelines.sql) to the main extract's vals / cvals."""
    face = {a: (v, c) for a, v, c, *_ in face_rows}
    out = []
    for r in rows:
        a, vals, mvals, cvals, *rest = r
        v, c = face.pop(a, (None, None))
        out.append((a, '~'.join(x for x in (vals, v) if x) or None, mvals, '~'.join(x for x in (cvals, c) if x) or None, *rest))
    out += [(a, v, None, c) for a, (v, c) in face.items()]
    return out


def face_clines(face_rows):
    """The companion query's clines column -> {accession: string} (read by ci_face_lines)."""
    return {r[0]: r[3] for r in face_rows if len(r) > 3 and r[3]}


def zero_lines(rows):
    """rows as split_rows; the fifth column (zlines) -> {accession: string}."""
    return {r[0]: r[4] for r in rows if len(r) > 4 and r[4]}


def _facts(raw, n):
    for s in (raw or '').split('~'):
        x = s.split('|')
        if len(x) == n: yield x


def _undim(notefacts, a):
    from resolve import note_facts   # one order-independent pick for duplicate facts
    return note_facts(notefacts.get(a))


COMPONENT_COLUMN = re.compile(r'EquityComponents=(AccumulatedOtherComprehensiveIncome|TreasuryStock|NoncontrollingInterest|AdditionalPaidInCapital|Parent)\w*;')


def _rounded_equal(v, ref):
    """v printed in rounded units (trailing zeros) equals ref at that precision: 441,000,000 vs 440,668,112."""
    z = len(str(int(v))) - len(str(int(v)).rstrip('0'))
    return z > 0 and (ref / D(10) ** z).quantize(D(1)) * D(10) ** z == v


def class_share_filings(filings):
    """Accessions whose balance-sheet parenthetical prints CommonStockSharesOutstanding by ClassOfStock: the class sum is the count."""
    return {f['a'] for f in filings if re.search(r'\|CommonStockSharesOutstanding\|[^~]*ClassOfStock=', f.get('cpv') or '')}


REV_ROW = re.compile(r'^(Revenues|RevenueFromContractWithCustomer\w*|SalesRevenueNet)$')


def member_facts(notefacts, memberfacts, class_shares=()):
    """A tag whose own-period column has no undimensioned fact and exactly ONE single-member fact on a statement line: that fact is the
    consolidated value (the former _member-face-facts file). Not the consolidated value, so rejected:
    - a fact in a component column of the equity statement (AOCI holds OCI only: ADP, QCOM comprehensive income; treasury: ACN shares);
    - a share count equal to shares issued; with treasury stock on the face also at the count's rounded precision (VZ, C, TMO, T, BKNG
      print issued in the equity column; TJX retires repurchased shares, so its rounded count is outstanding).
    - a share count of a filing whose parenthetical prints the count by class (class_shares: META, V; the class sum wins)."""
    out = []
    for a, raw in memberfacts.items():
        und = _undim(notefacts, a)
        by = {}
        for t, q, v, seg in _facts(raw, 4):
            by.setdefault((t, int(q)), []).append((seg, D(v)))
        for (t, q), fs in sorted(by.items()):
            if (t, q) in und or len(fs) != 1: continue
            seg, v = fs[0]
            if COMPONENT_COLUMN.match(seg): continue
            if seg.startswith('ProductOrService=') and REV_ROW.match(t): continue
            if seg.startswith('AwardType='): continue   # one award type is never the total (VZ RSU+PSU 872M; a note fact, not a face line)
            if seg.startswith('ClassOfStock='): continue   # one class is never the total (DELL FY2020 class V 0; classes A-D repurchased 8)   # a revenue-table row, never the consolidated revenue
            if t == 'CommonStockSharesOutstanding' and a in class_shares: continue
            iss = und.get(('CommonStockSharesIssued', q))
            treasury = any(re.fullmatch(r'TreasuryStock\w*(Value|Shares)', k) and x != 0 for (k, _), x in und.items())
            if t == 'CommonStockSharesOutstanding' and iss is not None and (iss == v or (treasury and _rounded_equal(v, iss))): continue
            out.append(dict(accession=a, tag=t, qtrs=str(q), member=seg.rstrip(';'), value=str(v.to_integral_value() if v == v.to_integral_value() else v)))
    return out


def related_splits(memberfacts, tag_re):
    """One tag printed on two face lines by RelatedPartyTransactionsByRelatedParty (NonrelatedParty and RelatedParty members), instant column:
    {accession: dict(tag, nonrelated, related)} (the former _ap-related-split / _ar-related-split files)."""
    out = {}
    for a, raw in memberfacts.items():
        by = {}
        for t, q, v, seg in _facts(raw, 4):
            m = re.fullmatch(r'RelatedPartyTransactionsByRelatedParty=(\w+);', seg)
            if m and int(q) == INSTANT_Q and re.fullmatch(tag_re, t): by.setdefault(t, {})[m.group(1)] = D(v)
        for t, d in sorted(by.items()):
            # WDC FY2023: EquityMethodInvestee (Kioxia) is a subtype of RelatedParty with the same value, not a third part
            if 'EquityMethodInvestee' in d and d.get('RelatedParty') == d['EquityMethodInvestee']: d = {k: v for k, v in d.items() if k != 'EquityMethodInvestee'}
            if set(d) == {'NonrelatedParty', 'RelatedParty'}:
                out[a] = dict(accession=a, tag=t, nonrelated=str(d['NonrelatedParty']), related=str(d['RelatedParty']))
    return out


NOTE_FILL_OK = {'dividends_per_share', 'basic_eps', 'diluted_eps', 'weighted_basic_shares', 'weighted_diluted_shares',   # per-share / share counts sit in notes
                'amortization_of_intangibles', 'sbc', 'cash_paid_for_income_taxes', 'cash_paid_for_interest', 'interest_income',
                'comprehensive_income'}   # the CI statement's parent figure reaches the extract as a note fact (Dhairya Group C 6, 2026-11-17: check later 10-K comparatives before combined-only; CRWD FY2021, LLY FY2020-21)   # note facts by nature: a later 10-K's note comparative fills the year (TSLA amortization FY2017-18; Dhairya ruling 2026-11-16: never hide a year a later filing prints)
FACE_NODE = re.compile(r'\[(R\d|BS parenthetical|BSP)')


def _one_element(r):
    """The ONE element a resolver row resolves to: its tags, else its single node (family rows carry the element in nodes only:
    'Goodwill=154000000 [R6.htm:11]'); a combination or a class member is not one element."""
    if r.get('tags'): return None if '+' in r['tags'] else r['tags']
    m = re.fullmatch(r'(\w+)=[^;\[]*\[[^\]]*\]', (r.get('nodes') or '').split(' | ')[0].strip())
    return m.group(1) if m else None


WC_PURE = {'cf_ar_change': ('IncreaseDecreaseInAccountsReceivable', 'IncreaseDecreaseInReceivables', 'IncreaseDecreaseInAccountsAndOtherReceivables', 'IncreaseDecreaseInAccountsAndNotesReceivable'),
           'cf_inventory_change': ('IncreaseDecreaseInInventories', 'IncreaseDecreaseInRetailRelatedInventories'),
           'cf_ap_change': ('IncreaseDecreaseInAccountsPayable', 'IncreaseDecreaseInAccountsPayableTrade')}


WIDER_THAN_INTEREST = {'InvestmentIncomeInterestAndDividend'}
COMBINED_YIELDS_TO = dict(WC_PURE, comprehensive_income=('ComprehensiveIncomeNetOfTax',), other_income_expense_net=('OtherNonoperatingIncomeExpense',))   # MO FY2014: the FY2015 10-K prints 'Other income, net' 0 for 2014
NO_ROLE_YIELDS_TO = dict(net_income=('NetIncomeLoss',))   # Dhairya Group B 2026-11-17 (CRWD FY2021): the own filing tags its only net-income line ProfitLoss; the later 10-K's parent figure
DERIVED_YIELDS_TO = dict(comprehensive_income=('ComprehensiveIncomeNetOfTax',), shares_outstanding=('CommonStockSharesOutstanding',))   # a printed figure (a later 10-K's column) beats the own derivation


def _profit_loss_only(raw):
    """The filing's own-column facts (notefacts 'tag|qtrs|value') hold ProfitLoss and no NetIncomeLoss."""
    t = {x[0] for x in _facts(raw, 3) if x[1] == '4'}
    return 'ProfitLoss' in t and 'NetIncomeLoss' not in t


INTEREST_INCOME_EL = re.compile(r'^(InvestmentIncomeInterest|InterestIncomeOperating|InterestIncomeNonOperating|InterestAndOtherIncome|InterestIncomeOther|InvestmentIncomeInterestAndDividend)$')


def _interest_inside(by, r, later_raw):
    """The own year's interest income sits inside the own other-income line (interest_income combined), and the later 10-K prints no
    interest-income figure for that year: its relabelled 'Other income (expense), net' for the year still holds interest income (NOW
    FY2019-20: 58M and -16M in the FY2021 10-K hold interest income 55.4M and 39.5M per the FY2020 MD&A). Never a comparative fill."""
    ii = next((x for x in by.get((r['cik'], 'interest_income'), []) if x['accession'] == r['accession']), None)
    if ii is None or ii['status'] != 'combined': return False
    return not any(INTEREST_INCOME_EL.match(t) and dd == str(r['period_end']) and q == '4' for t, q, v, dd in _facts(later_raw, 4))


LATER_COLUMN_DAYS = 800   # X152: the oldest annual column a later 10-K prints (FY-2 of a 53-week year, or the years before a transition period)


def comparative_fill(rows, compfacts, instant_dps, notefacts=None):
    """rows: resolver rows (run + family replacement). For every own row 'not_presented', the later 10-Ks of the same company (next = FY-1, then FY-2) are
    looked at in order (instants: FY-1 only; the later filing must resolve the data point on its face, R page or BS parenthetical, except
    per-share and share counts), the first that resolves the data point to ONE element (status mapped, a single tag) and holds ONE undimensioned fact of that element
    at the own period_end in its own earlier column gives the value (the former _comparative-fill file: 'the next filing resolves the data point to this element').
    Returns {(own_accession, data_point): dict(accession, tag, value, window)}."""
    by = {}
    for r in rows:
        by.setdefault((r['cik'], r['data_point']), []).append(r)
    out = {}
    for lst in by.values():
        lst.sort(key=lambda r: r['period_end'])
        for r in lst:
            if r['status'] != 'not_presented' and not (r['status'] == 'combined' and r['data_point'] in COMBINED_YIELDS_TO) \
                    and not (r['status'] == 'derived' and r['data_point'] in DERIVED_YIELDS_TO) \
                    and not (r['status'] == 'no_role' and r['data_point'] in NO_ROLE_YIELDS_TO and _profit_loss_only((notefacts or {}).get(r['accession']))):
                continue   # a combined working-capital line yields to the later 10-K's pure element for the year (TSLA FY2015-16 inventories)
            q = 0 if r['data_point'] in instant_dps else 4
            pe = date.fromisoformat(str(r['period_end']))
            cands = []
            for k, w in ((1, 'FY-1'), (2, 'FY-2'))[:1 if q == 0 else 2]:   # a balance sheet prints two columns: instants fill from FY-1 only
                b = next((x for x in lst if abs((date.fromisoformat(str(x['period_end'])) - pe).days - 365 * k) <= 45), None)   # a missing year is not FY-1
                if b is not None and all(b is not c for c, _ in cands): cands.append((b, w))
            # X152: any LATER annual filing that prints the period's column can fill it, the earliest first (with the FY-1 / FY-2
            # windows): a fiscal-year change moves the next 10-K off the 365-day grid (HUT FY2022-06-30 is printed by the 2023-12-31
            # transition 10-K). A 10-K prints its own year and two earlier ones (800 days); a balance sheet only the year before its own.
            later = sorted((x for x in lst if 0 < (date.fromisoformat(str(x['period_end'])) - pe).days <= LATER_COLUMN_DAYS), key=lambda x: x['period_end'])
            for x in (later[:1] if q == 0 else later):
                if all(x is not c for c, _ in cands): cands.append((x, 'later'))
            cands.sort(key=lambda c: c[0]['period_end'])   # the earliest printing filing first
            for b, w in cands:
                tag = _one_element(b)
                if b['status'] != 'mapped' or not tag: continue
                if r['status'] == 'derived' and tag not in DERIVED_YIELDS_TO[r['data_point']]: continue
                if r['status'] == 'no_role' and tag not in NO_ROLE_YIELDS_TO[r['data_point']]: continue   # a printed figure beats an own derivation (SPGI FY2014 272M; BA CI FY2018-19)
                if r['status'] == 'combined' and tag not in COMBINED_YIELDS_TO[r['data_point']]: continue   # only the pure element a later 10-K prints (CI: the parent figure; the own filing printed only CI including NCI: AVGO/BLK/DIS/LIN predecessor years)
                if r['data_point'] == 'interest_income' and tag in WIDER_THAN_INTEREST: continue
                if r['data_point'] == 'other_income_expense_net' and _interest_inside(by, r, compfacts.get(b['accession'])): continue   # X59 guard (Dhairya wave 2B 11, NOW FY2019-20)   # interest AND dividends: wider than the data point (label_beyond; DELL, BLK)
                if r['data_point'] not in NOTE_FILL_OK and not FACE_NODE.search(b.get('nodes') or ''): continue   # PM SG&A 162M: a note figure is not the face line
                vals = {D(v) for t, qq, v, dd in _facts(compfacts.get(b['accession']), 4) if t == tag and int(qq) == q and dd == str(r['period_end'])}
                if len(vals) == 1:
                    v = vals.pop()
                    m = re.match(re.escape(tag) + r'=(-?[\d.]+)', b.get('nodes') or '')
                    if m and b.get('value') not in (None, '') and D(b['value']) == -D(m.group(1)) != 0: v = -v   # the later cell is the fact signed by its calc weight (MDT OTTI, weight -1 toward pretax)
                    out[(r['accession'], r['data_point'])] = dict(accession=b['accession'], tag=tag, value=str(v), window=w)
                    break
            if (r['accession'], r['data_point']) not in out and q == 0 and r['data_point'] in FY2_INSTANT and 'before_first_10k' in (r.get('flags') or ''):
                b = next((x for x in lst if abs((date.fromisoformat(str(x['period_end'])) - date.fromisoformat(str(r['period_end']))).days - 730) <= 45), None)
                c = _fy2_instant(r, b, compfacts, notefacts or {}) if b is not None and b['status'] == 'mapped' and b.get('value') not in (None, '') else None
                if c: out[(r['accession'], r['data_point'])] = c
    return out


# Dhairya Group B/C rulings 2026-11-17: a pre-filing year-end that the first 10-K prints only as a FY-2 instant of a periodic report
# (cash-flow beginning balance, equity-statement opening balance, roll-forward opening balance) is a printed instant, not pre-filing.
# Each alternative carries the proof that it is the data point: the element equals the data point's own-column value in that 10-K.
FY2_INSTANT = {'cash_and_equivalents': ('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents',),   # CRWD FY2018 63,179K: no restricted cash
               'stockholders_equity': ('StockholdersEquity', 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'),   # CRWD FY2018: NCI column 0
               'goodwill': ('Goodwill',)}   # UBER FY2017 39M: the goodwill roll-forward opening balance


def _fy2_instant(r, b, compfacts, notefacts):
    own = {}
    for t, qq, v in _facts(notefacts.get(b['accession']), 3):
        if qq == '0': own.setdefault(t, set()).add(D(v))
    for tag in FY2_INSTANT[r['data_point']]:
        vals = {D(v) for t, qq, v, dd in _facts(compfacts.get(b['accession']), 4) if t == tag and qq == '0' and dd == str(r['period_end'])}
        if len(vals) != 1: continue
        if tag != _one_element(b) and own.get(tag) != {D(b['value'])}: continue   # the same concept: the element equals the data point in the 10-K's own column
        return dict(accession=b['accession'], tag=tag, value=str(vals.pop()), window='FY-2', loc='NOTE')   # CF / equity statement / roll-forward: no BS line
    return None


def printed_zero(rows, zlines, roles):
    """A not_presented row whose data point's role element (rules/roles.csv alternatives) is a line of its own statement on the own face, with
    no own-period fact in any dimension and values in other columns (the extract's zlines): the face prints a dash or zero for the period.
    Returns {(accession, data_point): dict(tag, stmt, r_line, label)}; the first role element in roles order wins."""
    out = {}
    for r in rows:
        if r['status'] != 'not_presented' or r['data_point'] not in roles: continue
        stmt, alts = roles[r['data_point']]
        z = {}
        for s in (zlines.get(r['accession']) or '').split('~'):
            x = s.split('|')
            # a NOTE-stmt per-share dividend role is printed on the equity statement (BA FY2020-21 'Cash dividends declared, per share'
            # 2019 8.22, 2020 -, Ritwik draw 2026-11-16): an EQ dash line counts for it
            if len(x) == 5 and (x[1] == stmt or (stmt == 'NOTE' and x[1] == 'EQ' and x[0].startswith('CommonStockDividendsPerShare'))): z.setdefault(x[0], x)
        t = next((t for t in alts if t in z), None)
        if t:
            x = z[t]
            out[(r['accession'], r['data_point'])] = dict(tag=t, stmt=x[1], r_line=f"R{x[2]}:{x[3]}", label=x[4])
    return out


PZ_INFER = {'dividends_paid', 'share_buybacks'}   # cash-flow payment lines only: other elements carry member-only facts the extract does not hold (GOOG EPS by class, PSX PP&E)


def printed_zero_inferred(rows, filings, compfacts, memberfacts, roles):
    """The zlines test read from the standard extract itself (zlines is sparse: 99 filings): a not_presented own row whose role element is a
    line of its own statement on the own face with NO value, no own-period member fact of the element, and an undimensioned fact of the
    element in an earlier column of the SAME filing (compfacts): the face prints a dash for the period (BA FY2022 'Dividends paid':
    2022 -, 2021 -, 2020 1,158). Same return shape as printed_zero."""
    F = {f['a']: f for f in filings}
    out = {}
    for r in rows:
        if r['data_point'] not in PZ_INFER or r['status'] != 'not_presented' or r['data_point'] not in roles or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        stmt, alts = roles[r['data_point']]
        f = F[r['accession']]
        L = {}
        for x in (f.get('lines') or '').split('~'):
            p = x.split('|')
            if len(p) > 8 and p[0] == stmt and p[8] == '': L.setdefault(p[3], p)
        own_mem = {x.split('|')[0] for x in (memberfacts.get(r['accession']) or '').split('~') if x}
        earlier = {x.split('|')[0] for x in (compfacts.get(r['accession']) or '').split('~') if x.count('|') == 3 and x.split('|')[3] < str(f['p'])}
        t = next((t for t in alts if t in L and t not in own_mem and t in earlier), None)
        if t:
            p = L[t]
            out[(r['accession'], r['data_point'])] = dict(tag=t, stmt=stmt, r_line=f"R{p[1]}:{p[2]}", label=p[7])
    return out

CUSTOM_AMORT = re.compile(r'(?i)^AmortizationOf\w*Intangible\w*$')   # a filer's own amortization-of-intangibles element (Dhairya 2026-11-16, CRM)
LOCATION_AXES = ('IncomeStatementLocation', 'StatementOfIncomeLocationBalance', 'FiniteLivedIntangibleAssetsByMajorClass')   # CSCO 2014-16, 2022 put the location members on the class axis
LOCATION_NAME = re.compile(r'(?i)cost|expense|sales|revenue|charges|operating')   # on the class axis every member must name a location (WFC: asset classes)


def amortization_location_total(notefacts, memberfacts):
    """AmortizationOfIntangibleAssets by income-statement location, own period: the total is the undimensioned fact when two or more location
    members sum to it, else the one member that equals the sum of the others (two or more). {accession: dict(value, parts)}; the resolver
    serves it when the face line it mapped is smaller (CSCO prints the operating-expense part only)."""
    out = {}
    for a, raw in memberfacts.items():
        by, cust = {}, {}
        for t, q, v, seg in _facts(raw, 4):
            m = re.fullmatch(r'(\w+)=(?:[\w-]+:)?(\w+);', seg)
            if (t == 'AmortizationOfIntangibleAssets' or CUSTOM_AMORT.match(t)) and int(q) == 4 and m and m.group(1) in LOCATION_AXES:
                if t != 'AmortizationOfIntangibleAssets':
                    if m.group(1) != 'IncomeStatementLocation': continue
                    cust.setdefault(t, {})[m.group(2)] = D(v); continue
                if m.group(1) == 'FiniteLivedIntangibleAssetsByMajorClass' and not LOCATION_NAME.search(m.group(2)):
                    by.setdefault(m.group(1), {})['__class__'] = None; continue
                by.setdefault(m.group(1), {})[m.group(2)] = D(v)
        und = _undim(notefacts, a).get(('AmortizationOfIntangibleAssets', 4))
        for ax, d in sorted(by.items()):
            if '__class__' in d: continue
            if und is not None and len(d) >= 2 and sum(d.values()) == und:
                out[a] = dict(value=und, parts=d, total_member=None, axis=ax); break
            tot = [k for k, v in d.items() if len(d) >= 3 and v == sum(d.values()) - v]
            if len(tot) == 1:
                out[a] = dict(value=d[tot[0]], parts={k: v for k, v in d.items() if k != tot[0]}, total_member=tot[0], axis=ax); break
            if und is None and not tot and len(d) >= 2 and ax != 'FiniteLivedIntangibleAssetsByMajorClass':
                s_ = sum(d.values())
                if s_ in {D(v) for t, q, v, seg in _facts(raw, 4) if t == 'AmortizationOfIntangibleAssets' and int(q) == 4}:
                    out[a] = dict(value=s_, parts=d, total_member=None, axis=ax, corroborated=True); break   # PM FY2022: the class-axis 159 = 58 + 101
        if a not in out and und is None and not by and len(cust) == 1:
            t, d = next(iter(cust.items()))
            if len(d) >= 2:   # CRM FY2018+: crm:AmortizationOfPurchasedIntangiblesFromBusinessCombinations by IncomeStatementLocation only (440 + 352)
                out[a] = dict(value=sum(d.values()), parts=d, total_member=None, axis='IncomeStatementLocation', tag=t)
    return out


def one_filing_per_period(filings):
    """(kept, dropped): one 10-K per filer and fiscal period. A filer that files a second full 10-K for a period it already
    filed (CRM 0001108524-22-000008, filed 2022-02-24 for the year ended 2021-01-31, same lines as 0001108524-21-000014)
    would otherwise get two resolver rows per key. The latest filed (same day: latest accepted) one wins (it supersedes the earlier one and is the
    one the readers cite); the earlier accession is dropped and listed. Rule X110."""
    best = {}
    for f in filings:
        k = (f['cik'], f['p'])
        if k not in best or (f['fd'], f.get('acc') or '', f['a']) > (best[k]['fd'], best[k].get('acc') or '', best[k]['a']): best[k] = f
    keep = {id(f) for f in best.values()}
    return [f for f in filings if id(f) in keep], [f for f in filings if id(f) not in keep]


def debt_vals(filings, notefacts, compfacts):
    """[{cik, a, p, vals: 'tag|qtrs|ddate|value~...'}]: the own-period and earlier-column undimensioned facts of each filing, the shape
    total_debt.run reads (formerly a separate debtvals extract)."""
    out = []
    for f in filings:
        a, p = f['a'], f['p']
        v = [f"{t}|{q}|{p}|{x}" for t, q, x in _facts(notefacts.get(a), 3)] + [f"{t}|{q}|{d}|{x}" for t, q, x, d in _facts(compfacts.get(a), 4)]
        out.append(dict(cik=f['cik'], a=a, p=p, vals='~'.join(v)))
    return out


def _plain(v):
    return str(v.to_integral_value() if v == v.to_integral_value() else v.normalize())


PRODUCT = re.compile(r'Product\w*')
SERVICE = re.compile(r'Service\w*')


def product_service_cor(notefacts, memberfacts):
    """Cost of revenue printed as a product line and a service line that carry only ProductOrServiceAxis member facts (GE, MMM, TMUS, DIS):
    one CostOf* element with no undimensioned own-period fact, members only Product* (Product / ProductEquipment) and Service*, one distinct
    value per side. {accession: dict(tag, product, service)} (the former _cor-member-split file)."""
    out = {}
    for a, raw in memberfacts.items():
        und = _undim(notefacts, a)
        by = {}
        for t, q, v, seg in _facts(raw, 4):
            m = re.fullmatch(r'ProductOrService=(\w+);', seg)
            if m and int(q) == 4 and t.startswith('CostOf') and (t, 4) not in und: by.setdefault(t, []).append((m.group(1), D(v)))
        if len(by) != 1: continue
        (t, fs), = by.items()
        p = {v for k, v in fs if PRODUCT.fullmatch(k)}; s = {v for k, v in fs if SERVICE.fullmatch(k)}
        if len(p) == 1 and len(s) == 1 and all(PRODUCT.fullmatch(k) or SERVICE.fullmatch(k) for k, _ in fs):
            spec = lambda rx, gen: sorted({k for k, _ in fs if rx.fullmatch(k)}, key=lambda k: (k == gen, k))[0]   # TMUS FY2019 tags Product and ProductEquipment alike: the filer's specific member is the face line's
            pm, sm = spec(PRODUCT, 'Product'), spec(SERVICE, 'Service')
            out[a] = dict(tag=t, product=_plain(p.pop()), service=_plain(s.pop()), product_member=pm, service_member=sm)   # the filing's own member names (TMUS: ProductEquipment)
    return out


def gross_profit_facts(notefacts):
    """{accession: GrossProfit} undimensioned own-period fact (the corroboration of a derived gross profit; the former _gp-corroboration file)."""
    out = {}
    for a, raw in notefacts.items():
        v = _undim(notefacts, a).get(('GrossProfit', 4))
        if v is not None: out[a] = D(_plain(v))
    return out


CI_INCL = 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest'


def ci_face_lines(clines):
    """{accession: dict(report, line, label)}: the first line (report, line) of the comprehensive-income statement that carries the CI figure
    including NCI (extract_facelines.sql clines; the former _ci-face-lines file)."""
    out = {}
    for a, raw in clines.items():
        ls = sorted((x for x in _facts(raw, 4) if x[0] == CI_INCL), key=lambda x: (int(x[1]), int(x[2])))
        if ls: out[a] = dict(report=ls[0][1], line=ls[0][2], label=ls[0][3])
    return out


def cost_member_sums(notefacts, memberfacts):
    """A CostOf* line with no undimensioned own-period fact whose own-period facts are ProductOrService column members (MAR prints its
    income statement as a matrix: Reimbursements, Owned/leased): {accession: dict(tag, members {member: value}, total)}. The resolver
    serves the total only when it ties to the costs-and-expenses total with the other cost lines (ruling 2026-11-14)."""
    out = {}
    for a, raw in memberfacts.items():
        und = _undim(notefacts, a)
        by = {}
        for t, q, v, seg in _facts(raw, 4):
            m = re.fullmatch(r'ProductOrService=(\w+);', seg)
            if m and int(q) == 4 and t.startswith('CostOf') and (t, 4) not in und: by.setdefault(t, {}).setdefault(m.group(1), set()).add(D(v))
        if len(by) != 1: continue
        (t, ms), = by.items()
        if len(ms) < 2 or any(len(v) != 1 for v in ms.values()): continue
        mem = {k: ms[k].pop() for k in sorted(ms)}
        out[a] = dict(tag=t, members={k: _plain(v) for k, v in mem.items()}, total=_plain(sum(mem.values())))
    return out


def no_face_value(filings):
    """Accessions whose BS/IS/CF face carries no undimensioned own-period value (extract_legalentity.sql runs for these)."""
    out = []
    for f in filings:
        ls = [l.split('|') for l in (f.get('lines') or '').split('~')]
        if not any(len(x) > 8 and x[0] in ('BS', 'IS', 'CF') and x[8] for x in ls): out.append(f['a'])
    return out


def legal_entity_faces(lentity):
    """{accession: dict(member, coregistrant, facts {(tag, qtrs): value})} from extract_legalentity.sql; None for an accession whose face
    values carry more than one LegalEntity member (ambiguous)."""
    out = {}
    for a, raw in lentity.items():
        fs = list(_facts(raw, 5))
        mem = {(m, c) for _, _, _, m, c in fs}
        if len(mem) != 1: out[a] = None; continue
        (m, c), = mem
        out[a] = dict(member=m, coregistrant=c, facts={(t, int(q)): D(v) for t, q, v, _, _ in fs})
    return out


def fill_face_values(f, facts):
    """The filing's face lines with the filer member's own-period values (BS: qtrs 0, IS/CF: qtrs 4) where the line has none."""
    out = []
    for s in (f.get('lines') or '').split('~'):
        x = s.split('|')
        if len(x) > 8 and x[0] in ('BS', 'IS', 'CF') and not x[8]:
            v = facts.get((x[3], 0 if x[0] == 'BS' else 4))
            if v is not None: x[8] = str(v)
        out.append('|'.join(x))
    return dict(f, lines='~'.join(out))


EXTRACT_FROM = '2014-06-01'   # the extract's period window (extract_notefacts.sql: period>='2014-06-01')


def before_first_10k_rows(rows, filings, compfacts, start=EXTRACT_FROM):
    """Years with no 10-K of their own that a 10-K prints in its comparative columns (GEV FY2022-23, CRWD FY2018, SNDK FY2023-24, MRVL
    FY2021): one not_presented row per data point and year (flag before_first_10k), so comparative_fill serves what a later filing prints
    (instants FY-1 only, flows FY-1 and FY-2) and the rest keeps the reason. The year's date is a 10-K's own earlier column: the most frequent
    fact date 330-400 days (FY-1, any fact) or 695-765 days (FY-2, annual flows) before its period, or (X152) a 20-day cluster of annual-flow
    dates up to LATER_COLUMN_DAYS back with at least 3 facts: a fiscal-year change moves the columns off the 365-day grid (HUT FY2022-06-30
    in the 2023-12-31 transition 10-K), and a later 10-K can print years the first one in the inputs does not (GEHC). Every 10-K is read,
    the earliest first; a year an own 10-K covers (within 20 days) gets no row. The `why` keeps the wording FY_W and the loader parse
    (the 10-K named is the earliest one printing the column)."""
    own = collections.defaultdict(list)
    for f in filings: own[f['cik'].zfill(10)].append(date.fromisoformat(f['p']))
    seen = set()
    tmpl = {}
    for r in rows:
        if (r.get('column') or 'own') == 'own' and r.get('cik'): tmpl.setdefault(r['cik'].zfill(10), (r['ticker'], set()))[1].add(r['data_point'])
    out = []
    for f in sorted(filings, key=lambda f: (f['p'], f['a'])):
        per = date.fromisoformat(f['p']); key = f['cik'].zfill(10)
        if key not in tmpl: continue
        cnt, win = collections.Counter(), {}
        for t, q, v, dd in _facts(compfacts.get(f['a']), 4):
            try: d = date.fromisoformat(dd)
            except ValueError: continue
            k = (per - d).days
            g = 1 if 330 <= k <= 400 else 2 if 695 <= k <= 765 and int(q) == 4 else None
            if g: win.setdefault(g, collections.Counter())[d] += 1
            elif 150 <= k <= LATER_COLUMN_DAYS and int(q) == 4: cnt[d] += 1
        cols = [(list(c), g) for g, c in win.items()]   # the FY-1 / FY-2 windows: one column each (their most frequent date)
        off = []
        for d in sorted(cnt):   # X152: annual-flow dates off the grid, in 20-day clusters
            if off and (d - off[-1][-1]).days <= 20: off[-1].append(d)
            else: off.append([d])
        cols += [(cl, None) for cl in off if sum(cnt[d] for d in cl) >= 3 and not any(abs((d - x).days) <= 20 for d in cl for c, _ in cols for x in c)]   # 3 annual facts
        for c in win.values(): cnt.update(c)
        cols.sort(key=lambda c: max(c[0]))
        ticker, dps = tmpl[key]
        for n, (cl, g) in enumerate(reversed(cols), 1):
            w = g or n   # the filing's FY-w column: the grid window, else counted back from its own (a balance sheet prints FY-1 only)
            dd = max(cl, key=lambda x: (cnt[x], x)).isoformat()
            if dd < start: continue   # before the extract window: a 10-K outside the window covers it
            if any(abs((date.fromisoformat(dd) - d).days) <= 20 for d in own[key]) or (key, dd) in seen: continue   # an own 10-K covers it
            seen.add((key, dd))
            for dp in sorted(dps):
                out.append(dict(ticker=ticker, cik=key, accession=f'BEFORE:{key}:{dd}', period_end=dd, data_point=dp, status='not_presented', tags='', value=None, r_page='',
                                nodes='', why=f"no 10-K covers this year: it is before the company's first 10-K ({f['a']}), and that 10-K's FY-{w} column does not print the line",
                                source='before_first_10k', calc_check='', flags='before_first_10k'))
    return out


def fsn_dropped_facts(path, memberfacts, notefacts):
    """rules/fsn_dropped_facts.csv: filing-checked facts the FSN set does not store (PM FY2022 R60 amortization by location). Added to
    the member facts (a segment) or the note facts (no segment) of the accession; returns the number added."""
    n = 0
    if not path: return n
    if not os.path.exists(path):   # a wrong FSN_DROPPED_FACTS path silently dropped PM FY2022 amortization (2026-11-16): fail loudly
        raise FileNotFoundError(f'fsn_dropped_facts file not found: {path}')
    for r in csv.DictReader(open(path)):
        if r['segment']:
            memberfacts[r['accession']] = '~'.join(x for x in (memberfacts.get(r['accession']), f"{r['tag']}|{r['qtrs']}|{r['value']}|{r['segment']}") if x)
        else:
            notefacts[r['accession']] = '~'.join(x for x in (notefacts.get(r['accession']), f"{r['tag']}|{r['qtrs']}|{r['value']}") if x)
        n += 1
    return n


def filer_xbrl_errors(path):
    """rules/filer_xbrl_errors.csv: facts whose XBRL value differs from the value the filing prints (Dhairya ruling 2026-11-14:
    serve the printed value with evidence). {(accession, tag, qtrs, xbrl_value): dict(xbrl, printed, evidence)}; one row per stored value."""
    out = {}
    if not path or not os.path.exists(path): return out
    for r in csv.DictReader(open(path)):
        out[(r['accession'], r['tag'], int(r['qtrs']), r['xbrl_value'])] = dict(xbrl=D(r['xbrl_value']) if r['xbrl_value'] != '' else None, printed=D(r['printed_value']), evidence=r['evidence'])
    return out


def apply_filer_errors(filings, notefacts, errs):
    """Replace the XBRL value by the printed one in the filing's own face lines and own-column note facts; returns the
    accessions touched. A fact whose stored value is not the listed XBRL value is left alone (the list is evidence, not a patch)."""
    hit = set()
    for k, e in errs.items():
        a, tag, q = k[:3]
        for f in filings:
            if f['a'] != a: continue
            parts = (f['lines'] or '').split('~')
            for i, s_ in enumerate(parts):
                x = s_.split('|')
                if len(x) >= 9 and x[3] == tag and ((e['xbrl'] is None and x[8] in ('', None)) or (e['xbrl'] is not None and x[8] not in ('', None) and D(x[8]) == e['xbrl'])):   # RTX FY2019: printed, no fact
                    x[8] = str(e['printed']); parts[i] = '|'.join(x); hit.add(a)
            f['lines'] = '~'.join(parts)
        nf = notefacts.get(a)
        if isinstance(nf, str):
            parts = nf.split('~')
            for i, s_ in enumerate(parts):
                x = s_.split('|')
                if len(x) == 3 and x[0] == tag and int(x[1]) == q and e['xbrl'] is not None and D(x[2]) == e['xbrl']:
                    x[2] = str(e['printed']); parts[i] = '|'.join(x); hit.add(a)
            notefacts[a] = '~'.join(parts)
    return hit


def quarterly_dps(notefacts, compfacts, filings):
    """Dhairya 2026-11-16 (C, SYK; the 11-04 Q4 decision): annual dividends per share = the sum of the four quarterly DPS facts (qtrs 1) the
    SAME filing reports for its fiscal year, when all four are present and the filing has no annual fact. {accession: dict(tag, value, parts)}."""
    out = {}
    for f in filings:
        a = f['a']; per = date.fromisoformat(f['p'])
        q = {}
        inst = {}  # ACN FY2026 (2026-11-30): the four payments are tagged as instants (qtrs 0) at the payment month-ends
        for raw in (notefacts.get(a), compfacts.get(a)):
            for x in (raw or '').split('~'):
                p = x.split('|')
                if len(p) >= 4 and p[0].startswith('CommonStockDividendsPerShare') and p[1] == '0':
                    dd = date.fromisoformat(p[3])
                    if 0 <= (per - dd).days < 360: inst.setdefault(p[0], {})[dd] = D(p[2])
                if len(p) >= 3 and p[0].startswith('CommonStockDividendsPerShare') and p[1] == '1':
                    dd = date.fromisoformat(p[3]) if len(p) > 3 else per
                    if 0 <= (per - dd).days < 360: q.setdefault(p[0], {})[dd] = D(p[2])
        annual = {x.split('|')[0] for x in (notefacts.get(a) or '').split('~') if x.startswith('CommonStockDividendsPerShare') and x.split('|')[1:2] == ['4']}
        if annual: continue
        for t in ('CommonStockDividendsPerShareDeclared', 'CommonStockDividendsPerShareCashPaid'):
            d = q.get(t, {})
            if len(d) == 4 and per in d:
                out[a] = dict(tag=t, value=sum(d.values()), parts={k.isoformat(): v for k, v in sorted(d.items())}); break
        else:
            # instant-dated payments: exactly four distinct dates inside the fiscal year, the last within 62 days of its end
            for t in ('CommonStockDividendsPerShareDeclared', 'CommonStockDividendsPerShareCashPaid'):
                d = inst.get(t, {})
                if len(d) == 4 and (per - max(d)).days <= 62:
                    out[a] = dict(tag=t, value=sum(d.values()), parts={k.isoformat(): v for k, v in sorted(d.items())}); break
    return out


PER_SHARE = re.compile(r'^(EarningsPerShare\w*|IncomeLossFromContinuingOperationsPerShare\w*|IncomeLossFromDiscontinuedOperationsNetOfTaxPerShare\w*|CommonStockDividendsPerShare\w*)$')


def per_share_scale_errors(filings, notefacts, compfacts):
    """Ritwik draw 2026-11-16 (STX FY2024 10-K stores DPS 2,800,000 / 2,770,000 for the printed $2.80 / $2.77): a per-share fact that is
    10^3 or 10^6 times the same filer's value of that element in its other years is a filer scale error. Divides it in place in the own
    face lines, the own note facts and the comparative facts; returns {(accession, tag, ddate): (xbrl, fixed)}. The reference is the median
    of the filer's values of the element; a value within 2% of 10^3x or 10^6x of it is scaled, anything else is left alone."""
    import statistics
    cik_of = {f['a']: f['cik'].lstrip('0') for f in filings}
    per = {f['a']: f['p'] for f in filings}
    vals = collections.defaultdict(list)
    for a, raw in list(notefacts.items()) + list(compfacts.items()):
        for x in (raw or '').split('~'):
            y = x.split('|')
            if len(y) >= 3 and PER_SHARE.match(y[0]) and a in cik_of:
                try: v = abs(D(y[2]))
                except Exception: continue
                if v: vals[(cik_of[a], y[0])].append(v)
    ref = {k: statistics.median(v) for k, v in vals.items() if len(v) >= 3}
    def fix(a, tag, v):
        r = ref.get((cik_of.get(a), tag))
        if not r or not v: return None
        for k in (D(10) ** 6, D(10) ** 3):
            if abs(abs(v) / r / k - 1) <= D('0.02') and abs(v) / k < 1000: return v / k
        return None
    out = {}
    for name, store in (('note', notefacts), ('cmp', compfacts)):
        for a, raw in list(store.items()):
            parts = (raw or '').split('~'); ch = False
            for i, x in enumerate(parts):
                y = x.split('|')
                if len(y) >= 3 and PER_SHARE.match(y[0]):
                    try: v = D(y[2])
                    except Exception: continue
                    nv = fix(a, y[0], v)
                    if nv is not None:
                        y[2] = str(nv.normalize()); parts[i] = '|'.join(y); ch = True
                        out[(a, y[0], y[3] if name == 'cmp' and len(y) > 3 else per.get(a))] = (v, nv)
            if ch: store[a] = '~'.join(parts)
    for f in filings:
        parts = (f.get('lines') or '').split('~'); ch = False
        for i, x in enumerate(parts):
            y = x.split('|')
            if len(y) >= 9 and PER_SHARE.match(y[3]) and y[8] not in ('', None):
                nv = fix(f['a'], y[3], D(y[8]))
                if nv is not None:
                    out[(f['a'], y[3], f['p'])] = (D(y[8]), nv); y[8] = str(nv.normalize()); parts[i] = '|'.join(y); ch = True
        if ch: f['lines'] = '~'.join(parts)
    return out
