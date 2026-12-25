"""Structural resolver (read-only): structure -> role -> node, per 10-K, from FSN face lines + the filer's calc arcs.
Design: data-team/tags/STRUCTURAL-MAPPING.md. Input: filings.json rows {cik, a, p, fd, lines, calc} (see extract.sql).
A tag is only a hint that ranks nodes already holding a role; position on the face and the calc tree decide."""
import json, os, re, sys, csv, collections
from decimal import Decimal as D

def parse(f):
    L = []
    for s in (f['lines'] or '').split('~'):
        x = s.split('|')
        if len(x) < 9: continue
        st, rep, ln, tag, cus, neg, prole, lb, val = x[:9]
        L.append(dict(st=st, rep=int(rep), ln=int(ln), tag=tag, custom=cus == '1', neg=neg == '1', prole=prole, lb=lb,
                      val=D(val) if val not in ('', None) else None))
    arcs = collections.defaultdict(lambda: collections.defaultdict(list))  # parent -> grp -> [(child, w)]
    for s in (f['calc'] or '').split('~'):
        x = s.split('|')
        if len(x) == 4: arcs[x[1]][x[0]].append((x[2], D(x[3])))
    return L, arcs

def face(L, st):
    reps = collections.Counter(l['rep'] for l in L if l['st'] == st and l['val'] is not None)
    if not reps: return []
    r = reps.most_common(1)[0][0]
    return [l for l in L if l['st'] == st and l['rep'] == r]

def children(arcs, parent, onface):
    """The calc group of `parent` that is the face statement's own tree: its children tie to the parent's printed value
    on the face, then the most children on the face. `onface` maps tag -> face line (with value).
    X149: a child with no value on the face is a printed dash (0) for the tie, as finalize_calc already rules (2026-11-14):
    EVRG FY2023 L&SE = current + noncurrent liabilities + equity incl. NCI + CommitmentsAndContingencies (a caption with no
    value). Requiring every child to carry a value made the face's own tree lose to another calc network (parent equity only),
    the identity FAILed and the structural loader quarantined the whole filing (every cell of the year era_unmapped)."""
    g = arcs.get(parent)
    if not g: return None
    pv = onface[parent]['val'] if isinstance(onface, dict) and parent in onface else None
    def ties(ch):
        got = [c for c, _ in ch if c in onface]
        if pv is None or not got: return False
        s = sum(onface[c]['val'] * w for c, w in ch if c in onface)
        return abs(s - pv) <= tol(pv, *[onface[c]['val'] for c in got])
    # a tree whose every child carries a value still wins over one that ties only with a dash (CZR FY2017 NetIncomeLoss: pretax - tax)
    return max(g.values(), key=lambda ch: (ties(ch) and all(c in onface for c, _ in ch), ties(ch), sum(c in onface for c, _ in ch), -len(ch)))

def unit(v):
    v = abs(v); k = 0
    while k < 9 and v != 0 and v % (10 ** (k + 1)) == 0: k += 1
    return D(10) ** k

def note_facts(raw):
    """{(tag, qtrs): value} from 'tag|qtrs|value~...'. Several facts of one tag and period (a rounded text figure beside the table figure:
    CVS amortization 2,400 / 2,436, JPM taxes paid 5,300 / 5,309): an order-independent pick (the extract's order is not defined):
    the most precise value (normalised exponent), then the most frequent, then the larger (a tie of two precise values: CB DPS 2.56 / 2.66)."""
    by = {}
    for s in (raw or '').split('~'):
        x = s.split('|')
        if len(x) == 3:
            try: by.setdefault((x[0], int(x[1])), []).append(D(x[2]))
            except Exception: continue
    def key(v, vs):
        e = v.normalize().as_tuple().exponent if v != 0 else 99
        return (e, -vs.count(v), -abs(v))
    return {k: min(vs, key=lambda v: key(v, vs)) for k, vs in by.items()}

def tol(*vs): return sum((unit(v) / 2 for v in vs if v is not None), D(0)) or D(1)


# X150: the identity is judged on what the filing PRINTS. When the filer's calc network does not foot (a linkbase that omits the fx
# line (CNA FY2015), lists financing twice (TT FY2018), leaves temporary equity out (SUI, WTW, D) or ties L&SE to parent equity
# (EQT)), the printed face decides: a FAIL is kept only when neither the calc tree nor the face's own totals add up.
MEZZ_LINE = re.compile(r'^(TemporaryEquity\w*|RedeemableNoncontrollingInterest\w*(CarryingAmount|Value)\w*)$')
CF_SECTION = ('Operating', 'Investing', 'Financing')


def _foots(total, parts):
    return bool(parts) and abs(sum(parts) - total) <= tol(total, *parts)


def face_identity_bs(by, lse):
    """L&SE = printed total liabilities + printed temporary equity / redeemable NCI lines + printed total equity (incl. NCI when printed,
    else parent equity + NCI). Each printed mezzanine line alone, all of them, or none (a subtotal and its parts are never both added)."""
    liab, lsev = by.get('Liabilities'), lse['val']
    eq = ([by['StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest']] if 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest' in by
          else [by[t] for t in ('StockholdersEquity', 'MinorityInterest') if t in by])
    if liab is None or not eq: return False
    mez = [l for t, l in by.items() if MEZZ_LINE.match(t)]
    base = [liab['val']] + [l['val'] for l in eq]
    return any(_foots(lsev, base + extra) for extra in ([], [l['val'] for l in mez], *[[l['val']] for l in mez]))


def face_identity_cf(cby, root):
    """root change = the printed section totals (the total element, else its ContinuingOperations element) + every printed exchange-rate
    effect line, with or without the printed discontinued-operations change lines (a total that already includes them is not added twice)."""
    secs = []
    for w in CF_SECTION:
        t = next((t for t in (f'NetCashProvidedByUsedIn{w}Activities', f'NetCashProvidedByUsedIn{w}ActivitiesContinuingOperations') if t in cby), None)
        if t is None: return False
        secs.append(cby[t]['val'])
    fx = [l['val'] for t, l in cby.items() if t.startswith('EffectOfExchangeRate')]
    disc = [l['val'] for t, l in cby.items() if 'Discontinued' in t and t != root and ('PeriodIncreaseDecrease' in t or t == 'NetCashProvidedByUsedInDiscontinuedOperations')]
    rv = cby[root]['val']
    return _foots(rv, secs + fx) or (bool(disc) and _foots(rv, secs + fx + disc))

def cor_top(cn, iby, kids_fn, onis):
    """If the cost-of-revenue nodes found are the children of one printed cost-of-revenue subtotal, use the subtotal."""
    for p in onis:
        if COR_HINT.search(p) and p not in cn:
            ks = {c for c, w in kids_fn(p)}
            if ks and set(cn) <= ks: return [p]
    return cn

def node(l, why): return dict(tag=l['tag'], val=l['val'], ln=l['ln'], rep=l['rep'], lb=l['lb'], why=why)

GROSS_LINE = re.compile(r'(?i)GrossProfit|GrossMargin|gross (profit|margin)')
REV_HINT = re.compile(r'Revenue|Sales')
COR_HINT = re.compile(r'^CostOf|CostOfRevenue|CostOfGoods|CostOfServices|CostDirect')
COS_LABEL = re.compile(r'(?i)^(total )?costs? of(?!.*(business combination|merger|acquisition|integration|restructur))|^food (and|&) paper')  # 'Cost of MetroPCS business combination' (TMUS) is not cost of sales
# X223: a plain depreciation / amortization line is never cost of revenue by its tag alone (CEG, EXC print 'Depreciation and amortization' under
# CostOfGoodsAndServicesSoldDepreciationAndAmortization); 'Excluding...' elements are the cost itself and stay.
DA_COST_TAG = re.compile(r'^CostOf\w*(Depreciation|Amortization|Depletion)(?!\w*Excluding)')
DA_LABEL = re.compile(r'(?i)^(depreciation|amortization|depletion)')
def _reit_ciks():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'sector_group_ciks.csv')
    return {r['cik'] for r in csv.DictReader(open(p)) if r['group'] == 'equity_reit'} if os.path.exists(p) else set()


def _reit_out():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.mapper.sector_templates import GROUP_OUT
    return set(GROUP_OUT.get('equity_reit', ()))


REIT_CIKS, REIT_OUT_DPS = _reit_ciks(), _reit_out()
COR_ROLE_TAGS = ('CostOfRevenue', 'CostOfGoodsAndServicesSold', 'CostOfGoodsSold', 'CostOfServices', 'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization',
                 'CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization')
EQUITY_INCOME = re.compile(r'IncomeLossFromEquityMethodInvestments|EquityMethodInvestments\w*Income|IncomeLossFromEquityMethod')
def da_cost(tag, lb): return bool(DA_COST_TAG.search(tag) and 'Excluding' not in tag and DA_LABEL.search(lb or ''))
def cos_nature(tag, lb): return bool((COR_HINT.search(tag) and not da_cost(tag, lb)) or COS_LABEL.search(lb or ''))
# X221 (.next): a line whose label NAMES cost of services / revenue after a prefix ('Rent-cost of services' PNTG; the dash is blanked in the extract, so it
# reads 'Rentcost of services') is a cost-of-sales line when it sits in the cost block under the costs parent (no gross-profit line printed).
# Never an 'excluding' / 'net of' phrase, never a selling / general / administrative / depreciation / amortization line, never a total.
COS_LABEL_INNER = re.compile(r'(?i)costs? of (services?|revenues?|sales|goods sold)\b')
COS_INNER_NOT = re.compile(r'(?i)\b(excluding|exclusive|excludes|net of|less|before|other than)\b|^total\b|^(selling|general|depreciation|amortization)')
COS_INNER_NOT_TAG = re.compile(r'SellingGeneralAndAdministrative|GeneralAndAdministrative|SellingAndMarketing|Depreciation|Amortization')
# X221 v2: a non-cost-of-sales line inside the leading block that is a gain / loss / exit / divestiture / disposal / impairment / restructuring item is
# an other operating item, never cost of revenue (ENSG 'Losses related to divestitures' BusinessExitCosts1, 'Gain related to divestitures').
COS_ITEM_TAG = re.compile(r'BusinessExitCosts|GainLoss|Gains?On|LossOn|Gain|Loss|Impairment|Restructuring|Disposal|Divestiture|ExitCost|Litigation')
COS_ITEM_LB = re.compile(r'(?i)\b(gains?|loss(es)?|divestitures?|disposals?|impairments?|restructuring|exit|litigation|class action|settlement)\b')
def cos_item(tag, lb): return bool(COS_ITEM_TAG.search(tag) or COS_ITEM_LB.search(lb or ''))
def cos_nature_inner(tag, lb):
    lb = lb or ''
    return bool(COS_LABEL_INNER.search(lb) and not COS_INNER_NOT.search(lb) and not COS_INNER_NOT_TAG.search(tag))

EXPENSE_TAG = re.compile(r'(Expense|Expenses|Costs?|CostsAndExpenses|Loss|Losses)$')
EXPENSE_LB = re.compile(r'(?i)\b(expenses?|costs?)\b')
REVENUE_LB = re.compile(r'(?i)\b(revenues?|sales|income)\b')


def not_revenue_line(l, parent_weights):
    """X148: a printed line is never the revenue top line when the filer's calc subtracts it from a parent (weight < 0), or its
    element names an expense or cost, or its label names an expense or cost without naming revenue, sales or income."""
    if any(w < 0 for _, w in parent_weights): return True
    if EXPENSE_TAG.search(l['tag']) and not re.search(r'Revenue|Sales', l['tag']): return True
    lb = l.get('lb') or ''
    return bool(EXPENSE_LB.search(lb) and not REVENUE_LB.search(lb))


def resolve(f):
    L, arcs = parse(f)
    fcik = str(f.get('cik', '')).zfill(10)
    out = {}
    def put(dp, status, nodes, value, path, note=''):
        # every node with its own value and position; a leading '-' marks a node that enters the sum with a negative weight
        nv = '; '.join(f"{'-' if n.get('neg') else ''}{n['tag']}={n['val']} [R{n['rep']}:{n['ln']}]" for n in nodes)
        out[dp] = dict(status=status, tags='+'.join(n['tag'] for n in nodes), value=value, path=path,
                       stmt=nodes[0].get('st', '') if nodes else '', line=';'.join(f"R{n['rep']}:{n['ln']}" for n in nodes), note=note, nodes=nv)
    # ---------------- balance sheet
    bs = face(L, 'BS'); by = {l['tag']: l for l in bs if l['val'] is not None}
    onbs = by
    lse = by.get('LiabilitiesAndStockholdersEquity')
    if lse is None:  # structural: the last total on the face whose calc children include an equity node
        tots = [l for l in bs if l['val'] is not None and 'total' in (l['prole'] or '').lower()]
        lse = next((l for l in bs if l['val'] is not None and re.match(r'^LiabilitiesAnd\w*(Equity|Capital)\w*$', l['tag'])), None) or (tots[-1] if tots else None)   # PLD: LiabilitiesAndPartnersCapital..., the LP part follows
    checks = []
    if lse:
        lsev = lse['val']
        # total assets: the asset-side root = the face total before the liabilities section that equals L&SE
        cand = [l for l in bs if l['val'] is not None and l['ln'] < lse['ln'] and abs(l['val'] - lsev) <= tol(l['val'], lsev) and l is not lse]
        cand.sort(key=lambda l: (l['tag'] != 'Assets', l['ln']))
        if cand:
            a = cand[0]; put('total_assets', 'mapped', [dict(node(a, 'asset root'), st='BS')], a['val'], f"BS R{a['rep']} line {a['ln']} = L&SE root {lse['tag']} {lsev}")
        else: checks.append('no asset root equal to L&SE')
        ch = children(arcs, lse['tag'], onbs) or []
        chf = [(c, w) for c, w in ch if c in by]
        liab = [c for c, w in chf if c == 'Liabilities'] or [c for c, w in chf if c in arcs and 'LiabilitiesCurrent' in {x for x, _ in (children(arcs, c, onbs) or [])}]
        eq_incl = 'StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest'
        eqhdr = next((l['ln'] for l in bs if l['ln'] < lse['ln'] and l['val'] is None and re.search(r'(?i)equity|capital|deficit', l['lb'] + l['tag']) and not re.search(r'(?i)liabilit', l['lb'])), None)
        EQC = re.compile(r'^(CommonStock|AdditionalPaidInCapital|RetainedEarnings|AccumulatedOtherComprehensive|TreasuryStock|PreferredStockValue|StockholdersEquity|MinorityInterest|PartnersCapital|MembersEquity|LimitedLiabilityCompany)')
        def is_eq(c): return bool(EQC.match(c)) or (eqhdr is not None and c in by and by[c]['ln'] > eqhdr)
        def subtotal(c): return c in arcs and len(children(arcs, c, onbs) or []) >= 2
        def before_tsy(c, tsy_sibling): return 'BeforeTreasury' in c or (tsy_sibling and not any(x.startswith('TreasuryStock') for x, _ in (children(arcs, c, onbs) or [])))
        # parent equity = the equity subtotal node (has its own calc children), never a component line
        eqp = None
        eq_combined = False
        if 'StockholdersEquity' in by: eqp = 'StockholdersEquity'
        elif eq_incl in by:
            sub = children(arcs, eq_incl, onbs) or []
            # X173 (MRSH FY2014): a subtotal that sits before treasury stock (its element says so, or treasury stock is its sibling under the
            # total) is not parent equity: parent equity is then total equity - NCI, or the printed parent line
            _pre_tsy = any(c.startswith('TreasuryStock') for c, w in sub)
            def eqtotal(c): return c in by and subtotal(c) and not re.match(r'^(AccumulatedOther|RetainedEarnings|CommonStock|AdditionalPaid|Treasury|Preferred)', c) and 'Noncontrolling' not in c and c != 'MinorityInterest' and not before_tsy(c, _pre_tsy)
            eqp = next((c for c, w in sub if eqtotal(c)), None)
            if eqp is None:
                nci = [c for c in by if re.search(r'Noncontrolling|MinorityInterest', c) and c != eq_incl and by[c]['val']]
                if nci: eq_combined = True   # parent equity not printed apart from NCI
                else: eqp = eq_incl          # no NCI on the face: the printed equity total is the parent equity
        if eqp is None and not eq_combined:
            eqc = [c for c, w in chf if is_eq(c) and subtotal(c) and c != eq_incl and not before_tsy(c, any(x.startswith('TreasuryStock') for x, _ in chf))]
            eqp = eqc[0] if eqc else None
        if eq_combined:
            ncis = [c for c in by if re.search(r'Noncontrolling|MinorityInterest', c) and c != eq_incl and by[c]['val'] and 'Redeemable' not in c and 'Temporary' not in c and by[c]['ln'] < by[eq_incl]['ln']]
            if ncis:
                v = by[eq_incl]['val'] - sum(by[c]['val'] for c in ncis)
                put('stockholders_equity', 'derived', [dict(node(by[eq_incl], ''), st='BS')] + [dict(node(by[c], ''), st='BS', neg=True) for c in ncis], v,
                    f"parent equity not printed: {eq_incl} {by[eq_incl]['val']} - {'+'.join(ncis)} (same filing; Dhairya ruling 2026-11-13: parent equity excludes NCI)", 'DERIVED;equity_parent_derived')
            else:
                put('stockholders_equity', 'combined', [], None, f"parent equity not printed: only {eq_incl} (includes NCI) on the face")
        # X173: the filer tags its TOTAL equity line StockholdersEquity and hangs the NCI under it in the calc tree (STLD 'Total equity' =
        # 'Total Steel Dynamics equity' + NCI; AR, WCC, RDNT, FRHC). A node with a valued NCI calc child is a total including NCI: parent equity
        # is the printed sibling that ties to node - NCI, else node - NCI (derived, same filing). Never when a printed total above it ties to
        # node + NCI (then the node is the parent line and the calc arc is the filer's error, WPC/XPO).
        if eqp and eqp in by and eqp != eq_incl:
            _kids = [(c, w) for c, w in (children(arcs, eqp, onbs) or []) if c in by and by[c]['val'] is not None]
            _nci = [c for c, w in _kids if w > 0 and re.search(r'Noncontrolling|MinorityInterest', c) and not c.startswith('StockholdersEquityIncluding') and by[c]['val']
                    and not re.search(r'Redeemable|Temporary', c)]
            if _nci:
                _tot, _ns = by[eqp]['val'], sum(by[c]['val'] for c in _nci)
                _above = any(l['val'] is not None and l['tag'] != eqp and l['tag'].startswith('StockholdersEquityIncluding') and abs(l['val'] - (_tot + _ns)) <= tol(l['val'], _tot + _ns) for l in bs)
                if not _above:
                    _par = [c for c, w in _kids if c not in _nci and w > 0 and abs(by[c]['val'] - (_tot - _ns)) <= tol(by[c]['val'], _tot - _ns)]
                    if _par:
                        e = by[_par[0]]; put('stockholders_equity', 'mapped', [dict(node(e, 'parent equity'), st='BS')], e['val'],
                            f"BS R{e['rep']} line {e['ln']}: the filer's {eqp} line is total equity (it carries NCI {'+'.join(_nci)} as a calc child); parent equity is the sibling that ties to it - NCI (X173)", 'equity_total_tag_misuse')
                    else:
                        put('stockholders_equity', 'derived', [dict(node(by[eqp], ''), st='BS')] + [dict(node(by[c], ''), st='BS', neg=True) for c in _nci], _tot - _ns,
                            f"parent equity not printed: {eqp} {_tot} carries NCI {'+'.join(_nci)} as a calc child, so it is total equity: {_tot} - {_ns} (same filing; X173, ruling 2026-11-13)", 'DERIVED;equity_parent_derived;equity_total_tag_misuse')
                    eqp = None
        if eqp:
            e = by[eqp]; put('stockholders_equity', 'mapped', [dict(node(e, 'parent equity'), st='BS')], e['val'], f"BS R{e['rep']} line {e['ln']}: parent-equity node{' under ' + eq_incl if eq_incl in by else ' under ' + lse['tag']}")
        if liab:
            l_ = by[liab[0]]; put('total_liabilities', 'mapped', [dict(node(l_, 'liabilities subtotal'), st='BS')], l_['val'], f"BS R{l_['rep']} line {l_['ln']}: calc child of {lse['tag']}")
        elif chf:
            # not printed: DERIVED = L&SE - equity-side children (equity incl NCI, or parent equity + NCI + mezzanine), only from this tree
            MZ = r'Temporary|Redeemable|Noncontrolling'
            def mezz_side(c):
                # PR #6 bs_derive (Verifier, KMB 2024-03-31), ported 2026-11-15: a Redeemable/Temporary line after the last liability is
                # temporary equity; 'mandatorily redeemable' (ASC 480) is a liability wherever printed, and so is a redeemable line
                # printed AMONG the liabilities (another liability line after it)
                if not re.search(MZ, c) or re.search(r'(?i)mandatorily', c + ' ' + (by[c]['lb'] or '')): return False
                if 'Noncontrolling' in c: return True
                return not any(d != c and by[d]['ln'] > by[c]['ln'] and not is_eq(d) and not re.search(MZ, d) and d != 'CommitmentsAndContingencies' for d, _ in chf)
            eqside = [c for c, w in chf if (is_eq(c) or mezz_side(c)) and c != 'CommitmentsAndContingencies']
            liabside = [c for c, w in chf if c not in eqside and c != 'CommitmentsAndContingencies']
            if eqside and liabside:
                v = lsev - sum(by[c]['val'] * w for c, w in chf if c in eqside)
                put('total_liabilities', 'derived', [dict(node(by[c], 'liability child'), st='BS') for c in liabside], v,
                    f"not printed: {lse['tag']} {lsev} - ({' + '.join(eqside)}) per the filer's calc tree", 'DERIVED')
        # mezzanine / NCI role: every other calc child of L&SE (or of the equity-incl-NCI node) that is not L, E, commitments
        mez = [c for c, w in chf if c not in set(liab) | {eqp, eq_incl, 'CommitmentsAndContingencies'} and c in by and liab and subtotal(c) is not None]
        mez = [c for c in mez if not (EQC.match(c) and not c.startswith(('MinorityInterest', 'StockholdersEquity')))]
        if eq_incl in by:
            mez += [c for c, w in (children(arcs, eq_incl, onbs) or []) if c in by and c != eqp and eqp != eq_incl and (re.search(r'Noncontrolling|MinorityInterest', c) or subtotal(c))]
        if mez:
            put('mezzanine_and_nci', 'component_sum', [dict(node(by[c], 'equity-side child'), st='BS') for c in mez], sum(by[c]['val'] for c in mez),
                f"other calc children of {lse['tag']}" + (f" / {eq_incl}" if eq_incl in by else ''))
        # the filer's own identity on its own numbers
        miss = [c for c, w in ch if c not in by]
        if chf:   # children without a value this column are named; resolve_all.finalize_calc decides whether the group is incomplete
            s = sum(by[c]['val'] * w for c, w in chf)
            if abs(s - lsev) <= tol(lsev, *[by[c]['val'] for c, _ in chf]): checks.append(f"calc {lse['tag']}: ok" + (f" [no value: {'+'.join(miss)}]" if miss else ''))
            elif face_identity_bs(by, lse): checks.append(f"calc {lse['tag']}: ok (printed face)")   # X150
            else: checks.append(f"calc {lse['tag']}: FAIL" + (f" [no value: {'+'.join(miss)}]" if miss else ''))
        # current subtotals: calc children of the asset root / liabilities node
        for dp, parent, hint in (('current_assets', out.get('total_assets', {}).get('tags'), 'AssetsCurrent'), ('current_liabilities', (liab or [None])[0], 'LiabilitiesCurrent')):
            if parent and hint in by and any(c == hint for c, _ in (children(arcs, parent, onbs) or [])):
                x = by[hint]; put(dp, 'mapped', [dict(node(x, ''), st='BS')], x['val'], f"BS line {x['ln']}: calc child of {parent}")
            elif hint in by:
                x = by[hint]; put(dp, 'mapped', [dict(node(x, ''), st='BS')], x['val'], f"BS line {x['ln']} (no calc arc to {parent}; tag hint)", 'hint_only')
    # ---------------- income statement
    is_ = face(L, 'IS'); iby = {}
    for l in is_:
        if l['val'] is not None: iby.setdefault(l['tag'], l)
    onis = iby
    isall = {l['tag'] for l in is_}
    def kids(p): return [(c, w) for c, w in (children(arcs, p, onis) or []) if c in iby]
    def novalue(p): return [c for c, w in (children(arcs, p, onis) or []) if c in isall and c not in iby]
    parents = collections.defaultdict(list)
    for p in onis:
        for c, w in kids(p): parents[c].append((p, w))
    gp = iby.get('GrossProfit')
    if gp is None:  # structural GP: a node whose children are one +1 revenue-like and -1 cost lines and which is itself a +1 child
        for p in onis:
            k = kids(p)
            if len(k) >= 2 and sum(w > 0 for _, w in k) == 1 and all(w < 0 for c, w in k if w <= 0) and 'Gross' in iby[p]['lb']:
                gp = iby[p]; break
    rev = None
    if gp is not None:
        k = kids(gp['tag']); plus = [c for c, w in k if w > 0]; minus = [c for c, w in k if w < 0]
        if len(plus) == 1: rev = iby[plus[0]]
        tax = [c for c in minus if re.search(r'(?i)excise|salestax|taxes', c + ' ' + iby[c]['lb'])]
        if tax and rev is not None:
            net = rev['val'] - sum(iby[c]['val'] for c in tax)
            nl = next((l for l in is_ if l['val'] is not None and abs(l['val'] - net) <= tol(net, l['val']) and l['ln'] > rev['ln']), None)
            if nl:  # a net-revenue line is printed after the tax: the tax is a revenue deduction (PM); else it sits in the COR span (MO)
                rev = nl; minus = [c for c in minus if c not in tax]
        # the filer's calc adds a line the printed gross profit does not subtract: when revenue - the -1 children misses GP and exactly
        # one -1 child ties it, that child is the cost total and the other line sits inside it (LMT FY2021: 'Total cost of sales' 57,983 with
        # 'Severance and restructuring charges' 36 as a sibling; 67,044 - 57,983 = 9,061 printed GP; Dhairya wave 3A cos_block_child_not_added)
        if rev is not None and len(minus) > 1 and abs(rev['val'] - sum(iby[c]['val'] for c in minus) - gp['val']) > tol(gp['val'], rev['val']):
            tie = [c for c in minus if abs(rev['val'] - iby[c]['val'] - gp['val']) <= tol(gp['val'], rev['val'])]
            if len(tie) == 1: minus = tie
        if minus:
            cn = [iby[c] for c in minus]
            put('cost_of_revenue', 'mapped' if len(cn) == 1 else 'component_sum', [dict(node(n, ''), st='IS') for n in cn], sum(n['val'] for n in cn),
                f"IS: the -1 child(ren) of {gp['tag']} line {gp['ln']}")
        put('gross_profit', 'mapped', [dict(node(gp, ''), st='IS')], gp['val'], f"IS line {gp['ln']}: calc parent of revenue (+1) and cost (-1)")
    # operating income: the node that adds the top line (GP or revenue) and subtracts operating costs; never a pretax node
    oi = iby.get('OperatingIncomeLoss')
    if oi is None:
        cand = [p for p in onis if any(w > 0 for _, w in kids(p)) and any(w < 0 for _, w in kids(p)) and (gp is None or p != gp['tag'])
                and re.search(r'(?i)operating (income|profit|loss|earnings)|income from operations|earnings from operations|profit from operations', iby[p]['lb']) and not re.search(r'BeforeIncomeTax|PreTax|ExpenseAndIncomeOther|IncomeLossFromContinuingOperations', p)]
        oi = iby[cand[0]] if cand else None
    # revenue: GP's +1 child, else OI's +1 child (one), else the bank shape, else the top line climbed to its revenue total
    if rev is None and oi is not None:
        plus = [c for c, w in kids(oi['tag']) if w > 0]
        # a gross profit line is never the top line (FTNT FY2014-18: OI's one +1 child is GrossProfit = product GP + services GP;
        # revenue then climbs from the first printed line to 'Total revenue' 1,494,930K FY2017, not gross profit 1,109,646K)
        if len(plus) == 1 and not GROSS_LINE.search(plus[0] + ' ' + iby[plus[0]]['lb']): rev = iby[plus[0]]
    if rev is None:
        for p in onis:
            k = kids(p)
            if len(k) >= 2 and all(w > 0 for _, w in k) and any(re.search(r'(?i)noninterest', c + iby[c]['lb']) for c, _ in k) and any(any(w2 < 0 for _, w2 in kids(c)) and re.search(r'(?i)interest', c) for c, _ in k):
                rev = iby[p]; break
    bank_parts = None
    if rev is None:
        nii = next((p for p in onis if any(w > 0 and re.search(r'(?i)interest', c) for c, w in kids(p)) and any(w < 0 and re.search(r'(?i)interestexpense', c) for c, w in kids(p))), None)
        nonint = next((p for p in onis if re.match(r'(?i)^NoninterestIncome$', p) or re.match(r'(?i)^total non-?interest income', iby[p]['lb'])), None)
        if nii and nonint: bank_parts = [iby[nii], iby[nonint]]   # used only when no revenue total is found below
    if rev is None and oi is None:
        ptn = next((t for t in onis if re.search(r'BeforeIncomeTax', t) and kids(t)), None)
        if ptn:
            plus = sorted([iby[c] for c, w in kids(ptn) if w > 0 and not re.search(r'(?i)equity method|other income|nonoperating|gain', c + iby[c]['lb'])], key=lambda l: l['ln'])
            if plus and any(w < 0 for _, w in kids(ptn)) and (len(plus) == 1 or bank_parts is None): rev = plus[0]
    if rev is None and bank_parts is None:
        first = next((l for l in is_ if l['val'] is not None and not re.search(r'PerShare|Shares', l['tag'])), None)
        # X148 (approver FAIL LKSP FY2025, b742be713): a SPAC's first printed line is 'General and administrative expenses'
        # (GeneralAndAdministrativeExpense, a -1 child of OperatingIncomeLoss), served as revenue. The top-line fallback never takes
        # a line the filer's calc subtracts or whose element or label names an expense or cost: such a statement prints no revenue
        if first is not None and not_revenue_line(first, parents.get(first['tag'], [])): first = None
        rev = first; seen = set()
        while rev is not None and rev['tag'] not in seen:
            seen.add(rev['tag'])
            up = [(p, w) for p, w in parents.get(rev['tag'], []) if w > 0 and iby[p]['ln'] > rev['ln'] and not any(w2 < 0 and re.search(r'(?i)cost|expense', c2 + iby[c2]['lb']) for c2, w2 in kids(p))]
            if not up: break
            rev = iby[up[0][0]]
    # filing without a calc arc for the top line: the first printed total that equals the sum of the lines above it
    if rev is not None and not parents.get(rev['tag']) and not kids(rev['tag']):
        acc = D(0); seen_lines = [l for l in is_ if l['val'] is not None and l['ln'] >= rev['ln']]
        for l in seen_lines:
            if 'total' in (l['prole'] or '').lower() and l['ln'] > rev['ln'] and abs(l['val'] - acc) <= tol(l['val'], acc):
                rev = l; break
            acc += l['val']
    # label demotes, never promotes: a 'revenues and other income' total is not revenue; take its sales child
    if rev is not None and re.search(r'(?i)and other income', rev['lb']):
        sub = [iby[c] for c, w in kids(rev['tag']) if w > 0 and not re.search(r'(?i)equity|other income|interest income|dividend|gain|investment|EquityMethod|OtherIncome|Nonoperating', c + ' ' + iby[c]['lb'])]
        if len(sub) == 1: rev = sub[0]
    # revenue after provisions is not revenue: descend to its +1 child (AXP)
    if rev is not None and any(w < 0 and re.search(r'(?i)provision|creditloss', c + iby[c]['lb']) for c, w in kids(rev['tag'])):
        pl = [iby[c] for c, w in kids(rev['tag']) if w > 0]
        if len(pl) == 1: rev = pl[0]
    # a revenue line that is a +1 child of a printed all-additive revenue total climbs to it (ORCL)
    if rev is not None:
        seen = set()
        while rev['tag'] not in seen:
            seen.add(rev['tag'])
            up = [p for p, w in parents.get(rev['tag'], []) if w > 0 and all(ww > 0 for _, ww in kids(p)) and REV_HINT.search(p + iby[p]['lb']) and not re.search(r'(?i)and other income', iby[p]['lb']) and p not in ((gp or {}).get('tag'), (oi or {}).get('tag'))]
            if not up: break
            rev = iby[up[0]]
    # X158 (population audit 2026-12-21, WAFD FY2023 690,234 = net interest income alone beside 'Total other income' 52,201): the bank
    # revenue definition (registry revenue/bank, doc 02 B7) is net interest income + noninterest income as printed. A top line that is the
    # net interest income element (InterestIncomeExpenseNet labelled 'Net interest income') while the same statement prints a
    # NoninterestIncome total below it is not the revenue: both lines are summed (component_sum, derived badge). Never when the revenue
    # is a printed total (its element is not the net interest line) or no noninterest total is printed.
    if rev is not None and rev['tag'] == 'InterestIncomeExpenseNet' and re.match(r'(?i)^(total )?net interest income\s*$', rev['lb'] or ''):
        ni = next((l for l in is_ if l['val'] is not None and l['tag'] == 'NoninterestIncome' and l['ln'] > rev['ln']), None)
        if ni is not None and not any(c == 'NoninterestIncome' for c, _ in kids(rev['tag'])):
            bank_parts, rev = [rev, ni], None
    # X209 (population audit 2026-12-21, CIM FY2017: 'Net interest income' 606,010 served as revenue under 'Interest income'
    # 1,138,758): a non-bank statement (no noninterest line) whose top line would be net interest income after a printed gross
    # interest income has no decided revenue (net or gross), so none is served: combined (open), with the reason
    if (rev is not None and rev['tag'] == 'InterestIncomeExpenseNet' and not any(re.search(r'(?i)non-?interest', l['tag'] + ' ' + l['lb']) for l in is_)
            and any(l['val'] is not None and l['ln'] < rev['ln'] and re.match(r'(?i)^(total )?interest (and dividend )?income\s*$', (l['lb'] or '').strip()) and l['val'] > rev['val'] for l in is_)):
        put('revenue', 'combined', [], None, f"the top line is '{rev['lb']}', net of interest expense, and the statement prints gross interest income above it with no noninterest income: whether revenue is the net or the gross figure is not decided")
        rev = None
    if rev is None and bank_parts:
        put('revenue', 'component_sum', [dict(node(n, ''), st='IS') for n in bank_parts], sum(n['val'] for n in bank_parts), 'bank IS without a revenue total: net interest income + noninterest income')
    if rev is not None:
        put('revenue', 'mapped', [dict(node(rev, ''), st='IS')], rev['val'], f"IS line {rev['ln']}: top line" + next((f", +1 child of {p['tag']}" for p in (gp, oi) if p is not None and (rev['tag'], 1) in [(c, 1) for c, w in kids(p['tag']) if w > 0]), ''))
    if oi is not None:
        put('operating_income', 'mapped', [dict(node(oi, ''), st='IS')], oi['val'], f"IS line {oi['ln']}")
        k = kids(oi['tag']); top = {gp['tag']} if gp is not None else ({rev['tag']} if rev is not None else set())
        cor_tags = set(out.get('cost_of_revenue', {}).get('tags', '').split('+')) - {''}
        rest = [(c, w) for c, w in k if c not in top and c not in cor_tags]
        holder = oi['tag']; opened = []
        if gp is None and not cor_tags:
            cn = [c for c, w in rest if w < 0 and cos_nature(c, iby[c]['lb']) and kids(c) and all(cos_nature(x, iby[x]['lb']) or True for x, _ in kids(c)) and COS_LABEL.search(iby[c]['lb'] or '')]
            if len(cn) == 1:
                put('cost_of_revenue', 'mapped', [dict(node(iby[cn[0]], ''), st='IS')], iby[cn[0]]['val'], f"IS line {iby[cn[0]]['ln']}: the cost-of-sales subtotal in the band", 'hint_ranked')
                cor_tags = set(cn); rest = [(c, w) for c, w in rest if c not in cor_tags]
        for c, w in list(rest):
            inner = kids(c)
            if w < 0 and inner and (cor_tags & {x for x, _ in inner} or (gp is None and not cor_tags and any(cos_nature(x, iby[x]['lb']) for x, _ in inner)) or any(COR_HINT.search(x) for x in novalue(c))):
                if gp is None and not cor_tags:
                    # BKNG test (Dhairya 2026-11-13): the cost-of-sales lines are every band line up to the last one that is cost of sales by nature
                    order = sorted(inner, key=lambda xw: iby[xw[0]]['ln'])
                    idx = []
                    for i, (x, ww) in enumerate(order):
                        lbx = (iby[x]['lb'] or '').lower()
                        # X223: 'Purchased power and fuel from affiliates' repeats the label of the cost-of-sales line printed before it (CEG)
                        aff = any(len(iby[order[j][0]]['lb'] or '') >= 8 and (iby[order[j][0]]['lb'] or '').lower() in lbx for j in idx)
                        if cos_nature(x, iby[x]['lb']) or cos_nature_inner(x, iby[x]['lb']) or aff: idx.append(i)   # X221
                    if idx and idx[0] == 0:   # cost-of-sales lines lead the band: the block up to the last one is cost of sales
                        cn = [x for x, ww in order[:idx[-1] + 1] if ww > 0 and (cos_nature(x, iby[x]['lb']) or cos_nature_inner(x, iby[x]['lb']) or not cos_item(x, iby[x]['lb']))]   # X221 v2
                    else:                     # scattered (UNH): only the lines that are cost of sales by nature
                        cn = [order[i][0] for i in idx if order[i][1] > 0]
                        # interleaved: another cost line sits between two cost-of-sales lines (ORCL prints its cloud and
                        # hardware costs on custom lines between support and services costs): no cost-of-revenue total exists
                        if idx and (len(idx) > 1 and any(i not in idx for i in range(idx[0], idx[-1] + 1))) or idx and any(i not in idx and iby[order[i][0]].get('custom') for i in range(0, idx[-1])):
                            put('cost_of_revenue', 'not_presented', [], None, f"IS: the cost lines under {c} interleave cost-of-sales lines with the filer's own cost lines (custom elements before the last cost-of-sales line): no cost-of-revenue total is printed", 'cor_indeterminate')
                            cor_tags |= set(cn); cn = []
                    cn = cor_top(cn, iby, kids, onis) if cn else cn
                    cn = cor_top(cn, iby, kids, onis) if cn else cn
                    if cn and not any(COR_HINT.search(x) for x in cn):
                        cor_tags |= set(cn); cn = []   # cost of sales by label only (MCD food & paper): shapes the opex band, no COR value
                    if cn:
                        put('cost_of_revenue', 'mapped' if len(cn) == 1 else 'component_sum', [dict(node(iby[x], ''), st='IS') for x in cn], sum(iby[x]['val'] for x in cn), f"IS: cost-of-revenue child(ren) of {c} (role: costs under OI; tag ranks)", 'hint_ranked')
                        cor_tags |= set(cn)
                rest.remove((c, w)); rest += [(x, -ww) for x, ww in inner if x not in cor_tags]; opened.append(c)
        if gp is None and not cor_tags:
            cn = [c for c, w in rest if w < 0 and COR_HINT.search(c) and not da_cost(c, iby[c]['lb'])]
            cn = cor_top(cn, iby, kids, onis) if cn else cn
            if cn:
                rest = [(c, w) for c, w in rest if c not in set(cn) | {x for p in cn for x, _ in kids(p)}]
                put('cost_of_revenue', 'mapped' if len(cn) == 1 else 'component_sum', [dict(node(iby[c], ''), st='IS') for c in cn], sum(iby[c]['val'] for c in cn), f"IS: cost-of-revenue -1 child(ren) of {oi['tag']} (role: costs under OI; tag ranks)", 'hint_ranked')
                cor_tags = set(cn); rest = [(c, w) for c, w in rest if c not in cor_tags]
        if top & {c for c, _ in k} and rest:
            miss = [c for h in [oi['tag']] + opened for c in novalue(h) if c not in cor_tags and not COR_HINT.search(c) and c not in opened]
            neg = [c for c, w in rest if w < 0]
            if miss:
                put('operating_expenses', 'combined', [], None, f"a line between the top line and OI has no consolidated value ({'+'.join(miss)}): no component sum")
            elif not neg:
                put('operating_expenses', 'not_presented', [], None, f"no expense line between {'/'.join(top)} and OI: the lines there ({'+'.join(c for c, _ in rest)}) add to operating income (other income / gains); the filer reports its costs in cost of sales (LMT)")
            elif len(neg) == 1 and not opened:
                x = iby[neg[0]]; put('operating_expenses', 'mapped', [dict(node(x, ''), st='IS')], x['val'], f"IS line {x['ln']}: the expense node between {'/'.join(top)} and OI" + (' (other lines there are gains/income)' if len(rest) > 1 else ''))
            else:
                # X222: lines printed BELOW the opened opex total and above operating income (MUSA 'Loss on sale of assets') are other operating
                # items, not opex: opex = the printed total - cost of revenue.
                below = [(c, w) for c, w in rest if opened and any(iby[o]['ln'] < iby[c]['ln'] < oi['ln'] and iby[c]['rep'] == iby[o]['rep'] == oi['rep'] and c not in {x for x, _ in kids(o)} for o in opened if o in iby)]
                other_op = []
                eq = [(c, w) for c, w in rest if EQUITY_INCOME.search(c)]   # X223: equity-method income is never opex, wherever printed
                if eq and len(eq) < len(rest): rest = [x for x in rest if x not in eq]
                if below and len(below) < len(rest): rest = [x for x in rest if x not in below]; other_op = below
                v = -sum(iby[c]['val'] * w for c, w in rest)
                put('operating_expenses', 'component_sum', [dict(node(iby[c], ''), st='IS', neg=w > 0) for c, w in rest], v, f"IS: -sum(weight x value) of the lines between {'/'.join(top)} and OI" + (f" (opened {'+'.join(opened)} without cost of revenue)" if opened else '') + (f"; X222 other operating items printed below the total, not opex (GP - opex + these = OI): {'+'.join(c for c, _ in other_op)}" if other_op else ''))
    elif 'NoninterestExpense' in iby and rev is not None and re.search(r'(?i)interest', rev['tag'] + rev['lb'] + ' '.join(c for c, _ in kids(rev['tag']))):
        x = iby['NoninterestExpense']; put('operating_expenses', 'mapped', [dict(node(x, ''), st='IS')], x['val'], 'bank IS: the noninterest expense total (ruling: bank opex = NoninterestExpense)')
    # X224: equity-REIT sector template (registry data_points.csv: cost_of_revenue and gross_profit OUT for equity_reit; Dhairya ruling 2026-12-25).
    # A REIT whose face prints neither a cost-of-revenue nor a gross-profit line has no cost of revenue / gross profit; its operating expenses are the
    # printed total expenses of the operating block (D&A in; interest out when the total includes it; lines below the total are other operating items).
    if oi is not None and fcik in REIT_CIKS and gp is None and not any(t in iby for t in COR_ROLE_TAGS):
        for dp_ in REIT_OUT_DPS & {'cost_of_revenue', 'gross_profit'}:
            put(dp_, 'not_in_template', [], None, f"{dp_} is outside the equity-REIT sector template: no printed cost-of-revenue or gross-profit line (ruling 2026-12-25)")
        tl = next((iby[t] for t in ('CostsAndExpenses', 'OperatingExpenses') if t in iby and iby[t]['rep'] == oi['rep'] and iby[t]['ln'] < oi['ln']), None)
        if tl is not None:
            ints = [iby[c] for c, w in kids(tl['tag']) if w > 0 and c.startswith('InterestExpense')]
            put('operating_expenses', 'component_sum' if ints else 'mapped', [dict(node(tl, ''), st='IS')] + [dict(node(x, ''), st='IS', neg=True) for x in ints],
                tl['val'] - sum((x['val'] for x in ints), D(0)), f"IS line {tl['ln']}: the printed total expenses of the operating block (equity-REIT template)" + (' less interest expense inside it' if ints else ''), 'reit_template')
    # pretax / tax / net income
    ni = iby.get('NetIncomeLoss')
    if ni is not None: put('net_income', 'mapped', [dict(node(ni, ''), st='IS')], ni['val'], f"IS line {ni['ln']} (attributable to parent)")
    after = next((iby[t] for t in ('IncomeLossFromContinuingOperations', 'ProfitLoss', 'NetIncomeLoss') if t in iby and any(w < 0 and 'IncomeTax' in c for c, w in kids(t))), None)
    if after is None:   # position, not the name: any IS face node that subtracts income tax (COP: ...IncludingPortionAttributableToNoncontrollingInterest)
        after = next((l for l in sorted(iby.values(), key=lambda l: l['ln']) if any(w < 0 and 'IncomeTax' in c for c, w in kids(l['tag']))), None)
    if after is not None:
        k = kids(after['tag'])
        tx = [iby[c] for c, w in k if w < 0 and 'IncomeTax' in c]
        pt = [iby[c] for c, w in k if w > 0 and 'BeforeIncomeTax' in c] or [iby[c] for c, w in k if w > 0]
        # X174: with no 'BeforeIncomeTax' child, the lone +1 child of the net-income node is the pretax line only when its own element or
        # label says so (PYPL prints 'Income before income taxes' under IncomeLossAttributableToParent). A +1 child that names neither is another
        # line (OXY FY2015: the 317M income from discontinued operations): the pretax line is then the face line whose element or label names
        # 'before ... tax' (never discontinued / equity-method / foreign / comprehensive), else the child stays as before.
        _PT_TAG, _PT_LB = r'BeforeIncomeTax|BeforeTax|PretaxIncome|BeforeProvision', r'(?i)before (provision for |benefit from )?(income )?tax|pre-?tax'
        _is_pt = lambda l: bool(re.search(_PT_TAG, l['tag']) or re.search(_PT_LB, l['lb'] or ''))
        if len(pt) == 1 and not _is_pt(pt[0]):
            _alt = [l for l in sorted(iby.values(), key=lambda l: l['ln']) if l['val'] is not None and _is_pt(l)
                    and not re.search(r'(?i)discontinued|equity.method|foreign|comprehensive', l['tag'] + (l['lb'] or ''))]
            if len(_alt) >= 1: pt = _alt[-1:]
        if tx: put('income_tax_expense', 'mapped', [dict(node(tx[0], ''), st='IS')], tx[0]['val'], f"IS: -1 child of {after['tag']}")
        if len(pt) == 1: put('income_before_tax', 'mapped', [dict(node(pt[0], ''), st='IS')], pt[0]['val'], f"IS: +1 child of {after['tag']}")
    # ---------------- cash flow
    cf = face(L, 'CF'); cby = {}
    for l in cf:
        if l['val'] is not None: cby.setdefault(l['tag'], l)
    oncf = cby
    root = next((t for t in ('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect',
                             'CashAndCashEquivalentsPeriodIncreaseDecrease', 'CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect',
                             'CashPeriodIncreaseDecrease') if t in cby), None)
    if root:
        k = [(c, w) for c, w in (children(arcs, root, oncf) or []) if c in cby]
        # nested: an ex-fx subtotal under the root is replaced by its children. X149: only a subtotal that IS expanded leaves the
        # sum; a leaf change line (R FY2015 'from discontinued operations', COR FY2025 disposal group, HIG held for sale) stays in it
        expanded = set()
        for c, w in list(k):
            if 'PeriodIncreaseDecrease' in c:
                kids = [(cc, ww) for cc, ww in (children(arcs, c, oncf) or []) if cc in cby]
                if kids: expanded.add(c); k += kids
        for dp, word in (('cfo', 'Operating'), ('cash_flow_investing', 'Investing'), ('cash_flow_financing', 'Financing')):
            secs = [c for c, w in k if word in c and 'Discontinued' not in c]
            tot = [c for c in secs if 'ContinuingOperations' not in c] or secs
            if tot:
                x = cby[tot[0]]; put(dp, 'mapped', [dict(node(x, ''), st='CF')], x['val'], f"CF line {x['ln']}: calc child of {root}")
            elif (hint := next((t for t in (f'NetCashProvidedByUsedIn{word}Activities', f'NetCashProvidedByUsedIn{word}ActivitiesContinuingOperations') if t in cby), None)):
                # X149: the section total may sit under a continuing-operations subtotal of the root (EXPE FY2014), not under the root
                x = cby[hint]; put(dp, 'mapped', [dict(node(x, ''), st='CF')], x['val'], f"CF line {x['ln']} (tag hint; not a calc child of {root})", 'hint_only')
        cmiss = [c for c, w in (children(arcs, root, oncf) or []) if c not in cby and 'PeriodIncreaseDecrease' not in c]
        if k:
            s = sum(cby[c]['val'] * w for c, w in k if c not in expanded)
            if abs(s - cby[root]['val']) <= tol(cby[root]['val'], *[cby[c]['val'] for c, _ in k]): checks.append(f"calc {root}: ok" + (f" [no value: {'+'.join(cmiss)}]" if cmiss else ''))
            elif face_identity_cf(cby, root): checks.append(f"calc {root}: ok (printed face)")   # X150
            else: checks.append(f"calc {root}: FAIL" + (f" [no value: {'+'.join(cmiss)}]" if cmiss else ''))
    return out, checks

DPS = ['total_assets', 'total_liabilities', 'stockholders_equity', 'current_assets', 'current_liabilities', 'mezzanine_and_nci',
       'revenue', 'cost_of_revenue', 'gross_profit', 'operating_expenses', 'operating_income', 'income_before_tax', 'income_tax_expense', 'net_income',
       'cfo', 'cash_flow_investing', 'cash_flow_financing']
if __name__ == '__main__':
    filings = json.load(open(sys.argv[1])); tick = {r[1]: r[0] for r in csv.reader(open(sys.argv[2]))}; outdir = sys.argv[3]
    import os; os.makedirs(outdir, exist_ok=True)
    rows = collections.defaultdict(list)
    for f in filings:
        tk = tick.get(f['cik'].zfill(10)) or tick.get(f['cik'])
        if not tk: continue
        res, checks = resolve(f)
        for dp in DPS:
            r = res.get(dp)
            rows[tk].append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], filed=f['fd'], data_point=dp,
                                 status=r['status'] if r else 'no_role', tags=r['tags'] if r else '', value=str(r['value']) if r else '',
                                 lines=r['line'] if r else '', path=r['path'] if r else 'no node holds this role on the face/calc tree',
                                 flag=r['note'] if r else '', filing_checks=';'.join(checks)))
    for tk, rs in rows.items():
        rs.sort(key=lambda r: (r['period_end'], DPS.index(r['data_point'])))
        w = csv.DictWriter(open(f'{outdir}/{tk}.csv', 'w', newline=''), fieldnames=list(rs[0].keys())); w.writeheader(); w.writerows(rs)
    print(len(rows), 'tickers', sum(len(v) for v in rows.values()), 'rows')
