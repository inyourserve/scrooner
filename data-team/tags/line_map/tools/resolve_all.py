"""Structural resolver for every template data point (read-only), unchanged for 110 or 1,000 companies.
Core statement roles: resolve.py (tree positions); total_debt: total_debt.py; every other data point: rules/roles.csv
(position = statement + calc parent; the element family only ranks candidates; label demotes, a custom line is accepted
only when its own label names the role). Output: one row per filing x data point with value or reason."""
import csv, json, os, re, sys, collections, itertools
from datetime import date
from decimal import Decimal as D
sys.path.insert(0, '.')
from resolve import parse, face, children, resolve, tol, note_facts, DPS as CORE_DPS
ROLES = list(csv.DictReader(open(os.environ.get('ROLES_CSV', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'roles.csv')))))
INSTANT_DPS = {'total_assets', 'total_liabilities', 'stockholders_equity', 'current_assets', 'current_liabilities', 'total_debt', 'cash_and_equivalents',
               'accounts_receivable', 'accounts_payable', 'inventory', 'goodwill', 'intangible_assets', 'ppe_net', 'shares_outstanding', 'deposits', 'loans_net'}
import resolve_bs, resolve_cf, resolve_is, standard_inputs, total_debt
from scrooner_pipeline.common.column_tie import LATEST_FAILS_TIE, parse_ties, sign_error_source   # X164
from scrooner_pipeline.common.fsn_dates import fsn_end_matches
FAMILY_DPS = set(resolve_bs.FAMILY) | {'current_assets', 'current_liabilities'} | set(resolve_cf.DPS)
POLARITY = {r['data_point']: r for r in csv.DictReader(open(os.environ.get('POLARITY_CSV', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'polarity.csv'))))}

# the member-only face fact rewrite: `Tag=value [NOTE...]` or `Tag=value [BSP]` (a balance-sheet parenthetical
# locator) -> `Tag[Axis=Member]=value [cite]`, so the loader reads the one stored fact, which carries that member.
# WMT FY2026 and CVX FY2022-25 shares_outstanding: the [BSP] node kept no member, the loader looked for an
# undimensioned fact and rejected the claim ("no stored fact for the part in that filing and column").
MEMBER_FACE_NODE = re.compile(r'^(\w+)=([-\d.]+) \[(?:[^\]]*NOTE[^\]]*|BSP)\]')


def member_face_nodes(nodes, seg, cite=None):
    """`nodes` with its leading node bound to member segment `seg` (`Axis=Member`) and cited at `cite` (an R page),
    else at the equity statement (SE) for an equity-component member, else NOTE. Other nodes are untouched. Pure."""
    loc = cite or ('SE' if seg.startswith('EquityComponents=') else 'NOTE')
    return MEMBER_FACE_NODE.sub(lambda m_: f"{m_.group(1)}[{seg}]={m_.group(2)} [{loc}]", nodes)


def _balances():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'taxonomy', 'elements.csv')
    return {r['name']: r['balance'] for r in csv.DictReader(open(p))} if os.path.exists(p) else {}


BALANCE = _balances()
CF_WC = ('cf_ar_change', 'cf_inventory_change', 'cf_ap_change')


def apply_cf_weight_flip(rows, filings):
    """Dhairya wave 3B 4 (2026-11-17): a working-capital change is stored by the element's own definition, fixed from the printed cash
    effect. A filer whose calc adds the element to operating cash with the weight its balance type forbids (a credit IncreaseDecrease
    element must enter the inflow-positive operating total at -1, a debit one at +1) entered the fact with the opposite sign to make its
    calc add up: the value is -fact, flag calc_weight_flip. QCOM FY2019 'Inventories 273' (an inflow) at weight +1: -273, as the FY2020-21
    10-Ks carry the year."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] not in CF_WC or r['status'] != 'mapped' or (r.get('column') or 'own') != 'own' or r.get('value') in (None, ''): continue
        t = (r.get('tags') or '').strip() or (re.match(r'(\w+)=', r.get('nodes') or '') or [None, None])[1]
        bal = BALANCE.get(t or '')
        f = F.get(r['accession'])
        if not t or bal not in ('debit', 'credit') or f is None: continue
        ws = {int(x.split('|')[3]) for x in (f.get('calc') or '').split('~') if len(x.split('|')) == 4 and x.split('|')[2] == t
              and x.split('|')[1].startswith('NetCashProvidedByUsedInOperatingActivities')}
        if len(ws) != 1: continue
        if ws.pop() != (1 if bal == 'debit' else -1):
            r['value'] = -D(r['value'])
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'calc_weight_flip') if x)
            r['why'] = (r.get('why') or '') + f"; sign: the filing adds {t} ({bal}) to operating cash with the weight its balance type forbids, so its fact carries the opposite sign: value = -fact (wave 3B ruling 4)"
    return rows


def _deprecated():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'taxonomy', 'deprecations.csv')
    return {r['element'] for r in csv.DictReader(open(p))} if os.path.exists(p) else set()


def _us_gaap_elements():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'taxonomy', 'elements.csv')
    return {r['name'] for r in csv.DictReader(open(p))} if os.path.exists(p) else set()


US_GAAP_ELEMENTS = _us_gaap_elements()   # every US-GAAP taxonomy element 2014-2026 (taxonomy/elements.csv); an element outside it is a filer extension
DEPRECATED = _deprecated()   # FASB deprecations (taxonomy/deprecations.csv): an element a later filing no longer uses because the taxonomy retired it
LP_NODE = re.compile(r'(-?)(\w+)(\[[^\]]*\])?=(-?[\d.]+) \[([^\]@]*)(?:@[^\]]*)?\]')
LP_SKIP = re.compile(r'^$')   # nothing skipped: Dhairya 2026-11-17 definition: per-share figures, share counts and total_debt follow one vintage too (split-adjusted history)
LP_PER_SHARE = re.compile(r'eps|per_share')
LP_SHARES = re.compile(r'eps|per_share|shares')


def _unit(v):
    """The rounding unit a figure is printed at (10^k dividing it, k <= 6)."""
    v = abs(D(v))
    if v != v.to_integral(): return D(10) ** v.normalize().as_tuple().exponent   # a per-share figure: its last printed decimal
    u = D(1)
    while u < D(10) ** 9 and v % (u * 10) == 0 and v != 0: u *= 10   # a narrative '$1.6 billion' fact is printed at 10^8 (LRCX goodwill)
    return u


def apply_opex_costs_total_less_cor(rows, filings=()):
    """Dhairya wave 4A (oi_identity_includes_operating_other_lines): an opex sum over the band that cites the costs total but not the
    cost of revenue inside it (RTX FY2021-25: 'Total costs and expenses' holds the product / service cost member lines; 'Other income'
    and goodwill impairment sit between it and OI and are not opex): opex = the costs total - cost of revenue."""
    by = {(r['accession'], r['data_point']): r for r in rows if (r.get('column') or 'own') == 'own'}
    lab = {}
    for f in filings:   # the printed label of the costs-total line: MRVL tags 'Total operating expenses' (no cost of revenue) CostsAndExpenses
        for x in (f.get('lines') or '').split('~'):
            q = x.split('|')
            if len(q) >= 9 and q[0] == 'IS' and q[3] == 'CostsAndExpenses': lab[(f['a'], f"R{q[1]}.htm:{q[2]}")] = q[7]
    for r in rows:
        if r['data_point'] != 'operating_expenses' or r['status'] not in ('component_sum', 'mapped') or (r.get('column') or 'own') != 'own' or 'opex_from_printed_totals' in (r.get('flags') or ''): continue
        m = re.search(r'(?:^|; )(CostsAndExpenses)=(-?[\d.]+) \[(R\d+\.htm:\d+)\]', r.get('nodes') or '')
        cor = by.get((r['accession'], 'cost_of_revenue'))
        if not m or not cor or cor['status'] not in ('mapped', 'component_sum') or cor.get('value') in (None, ''): continue
        ct = set(re.findall(r'(?:^|; )-?(\w+(?:\[[^\]]*\])?)=', (cor.get('nodes') or '').split(' | ')[0]))
        if not ct or any(t in (r.get('nodes') or '') for t in ct): continue   # the cost of revenue is already out of the sum
        lb = lab.get((r['accession'], m.group(3)), '')
        if not re.search(r'(?i)costs? and (other )?expenses|total costs', lb) or re.search(r'(?i)operating expenses', lb): continue
        v = D(m.group(2)) - D(cor['value'])
        r.update(status='component_sum', value=v, tags='printed totals', nodes=f"CostsAndExpenses={m.group(2)} [{m.group(3)}]; -cost_of_revenue={cor['value']}",
                 why="operating expenses = total costs and expenses - cost of revenue; the lines printed between the costs total and operating income (other income, impairment) are not operating expenses (wave 4A ruling)")
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'opex_from_printed_totals', OPEX_BADGE_TC) if y)
    return rows


def registry_badge(dp, formula):
    """The badge of the fallback step of `dp` whose derived formula starts with `formula`, read from the registry
    (pipeline metrics/registry/data_points.csv via registry.load_data_points, founder 2026-11-22; resolver .89: never a
    copy in this file). Exactly one step must match, in the general template."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.metrics import registry
    hits = [b for b in registry.load_data_points()[(dp, 'general')].badges if b.startswith('derived:' + formula)]
    if len(hits) != 1: raise ValueError(f"registry: {dp} has {len(hits)} steps derived:{formula}*")
    return hits[0]


OPEX_BADGE_TC = registry_badge('operating_expenses', 'total_costs_and_expenses-cost_of_revenue')   # fallback 2 (X98, X117)
OPEX_BADGE_SUM = registry_badge('operating_expenses', 'sum(')   # fallback 3: sum of the printed operating lines (X89, X90)
OPEX_BADGE_GPOI = registry_badge('operating_expenses', 'gross_profit-operating_income')   # fallback 4
OTHER_IN_TOTAL_LB = re.compile(r'(?i)other \(?(income|expense)|interest|investment income|equity in|foreign (currency|exchange)')


def apply_opex_combined_total_less_cor(rows, filings=()):
    """X117 (.88; registry data_points.csv operating_expenses fallback 2, founder 2026-11-22, reverses 'opex only inside total costs
    and expenses -> hide'; DIS FY2015-25, BMY precedent): an operating_expenses cell left `combined` on the own face's only costs total
    ('Total costs and expenses' CostsAndExpenses) = that total - the same filing's own cost_of_revenue - the other (income) expense /
    interest lines printed inside the total (by their calc weight). Everything from one filing; the result must tie exactly to the
    operating lines printed inside the total (calc weight, else +1); a nonoperating line inside the total without a calc weight leaves
    the cell combined.
    Status component_sum, the nodes are the printed lines (COR members included); flag derived:total_costs_and_expenses-cost_of_revenue."""
    F = {f['a']: f for f in filings}
    by = {(r['accession'], r['data_point']): r for r in rows if (r.get('column') or 'own') == 'own'}
    for r in rows:
        if r['data_point'] != 'operating_expenses' or r.get('status') != 'combined' or (r.get('column') or 'own') != 'own': continue
        m = re.match(r'(CostsAndExpenses|CostsAndExpenses\w*)=(-?[\d.]+) \[R(\d+)\.htm:(\d+)\]', r.get('nodes') or '')
        cor, f = by.get((r['accession'], 'cost_of_revenue')), F.get(r['accession'])
        if not m or not f or not cor or cor.get('status') not in ('mapped', 'component_sum') or cor.get('value') in (None, '') or cor['accession'] != r['accession']: continue
        L, arcs = parse(f)
        rep, tln, tot = int(m.group(3)), int(m.group(4)), D(m.group(2))
        isf = [l for l in L if l['st'] == 'IS' and l['rep'] == rep]
        cor_parts = re.findall(r'(?:^|; )(-?)(\w+)(\[[^\]]*\])?=(-?[\d.]+) \[R\d+\.htm:(\d+)\]', (cor.get('nodes') or '').split(' | ')[0])
        if not cor_parts or any(sg for sg, *_ in cor_parts): continue
        first = min(int(x[4]) for x in cor_parts)
        if first >= tln: continue
        inside = [l for l in isf if first < l['ln'] < tln and l['val'] is not None and l['tag'] not in {x[1] for x in cor_parts}]
        g = next((ch for ch in arcs.get(m.group(1), {}).values() if len(ch) >= 2), None)
        w = dict(g) if g else {}
        nonop = [l for l in inside if NONOP_EL.search(l['tag']) or OTHER_IN_TOTAL_LB.search(l['lb'] or '')]
        if any(l['tag'] not in w for l in nonop): continue   # sign of the line inside the total unknown
        v = tot - D(cor['value']) - sum((w[l['tag']] * l['val'] for l in nonop), D(0))
        ops = [l for l in inside if l not in nonop]
        if not ops or v != sum((w.get(l['tag'], D(1)) * l['val'] for l in ops), D(0)): continue   # exact tie with the operating lines printed inside the total
        nodes = '; '.join([f"{m.group(1)}={m.group(2)} [R{rep}.htm:{tln}]"] + [f"-{t}{dim}={x} [R{rep}.htm:{ln}]" for _, t, dim, x, ln in cor_parts]
                          + [f"{'-' if w[l['tag']] > 0 else ''}{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in nonop])
        was = r.get('why') or ''
        r.update(status='component_sum', value=v, tags='printed totals', nodes=nodes,
                 why=f"operating expenses = the only costs total printed ({tot}) - cost of revenue ({cor['value']})" + (f" - the other (income) expense lines inside it ({', '.join(l['tag'] for l in nonop)})" if nonop else '')
                     + ", all from one filing (registry fallback 2, founder 2026-11-22; replaces: " + was[:80] + ')')
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), OPEX_BADGE_TC) if y)
    return rows


CF_CASH = ('CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents', 'CashAndCashEquivalentsAtCarryingValue')
BANK_CASH_PARTS = ('CashAndDueFromBanks', 'InterestBearingDepositsInBanks')


def apply_bank_cash(rows, notefacts, compfacts, filings):
    """Dhairya rulings 2026-11-17 (3A bank_cash_from_cf_row; call 3: latest print, flag definition_change): a combined cash cell (the face
    cash line is labelled wider, C 'Cash and due from banks (including segregated cash ...)') is the cash-flow statement's cash total when
    that total equals 'cash and due from banks' + 'deposits with banks' of the balance sheet exactly. The own filing's total when it ties
    (C FY2018-25, e.g. FY2019 23,967 + 169,952 = 193,919); else the latest later 10-K printing such a total for the date (its cash-flow
    opening balance), flag definition_change: the own filing's cash flow used a narrower cash (C FY2014-17: 'cash and due from banks')."""
    later = collections.defaultdict(list)
    for f in filings: later[f['cik'].zfill(10)].append(f)
    for r in rows:
        if r['data_point'] != 'cash_and_equivalents' or r['status'] != 'combined' or (r.get('column') or 'own') != 'own': continue
        nf = {t: D(v) for t, q, v in standard_inputs._facts(notefacts.get(r['accession']), 3) if q == '0'}
        if not all(t in nf for t in BANK_CASH_PARTS): continue
        s_ = sum(nf[t] for t in BANK_CASH_PARTS)
        got = next(((t, nf[t], r['accession'], None) for t in CF_CASH if nf.get(t) == s_), None)
        if got is None:
            pe = str(r['period_end'])
            for g in sorted(later[str(r['cik']).zfill(10)], key=lambda g: g['p'], reverse=True):
                if g['p'] <= pe: break
                hit = next(((t, D(v)) for t, q, v, dd in standard_inputs._facts(compfacts.get(g['a']), 4) if t in CF_CASH and q == '0' and dd == pe and D(v) == s_), None)
                if hit: got = (hit[0], hit[1], g['a'], 'definition_change'); break
        if got is None: continue
        t, v, a, flag = got
        loc = 'NOTE' if a == r['accession'] else f'NOTE@{a}'
        r.update(status='mapped', value=v, tags=t, accession=a, column='own' if a == r['accession'] else 'comparative',
                 nodes=f"{t}={v} [{loc}]",
                 why=f"the cash-flow cash total {t} {v} equals the balance sheet's cash and due from banks {nf['CashAndDueFromBanks']} + deposits with banks {nf['InterestBearingDepositsInBanks']} (rulings 2026-11-17: bank cash from the cash-flow row" + (f"; the own filing's cash flow used a narrower cash, the latest print {a} restates it: definition_change)" if flag else ')'))
        keep = [x for x in (r.get('flags') or '').split(';') if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')]
        r['flags'] = ';'.join(keep + ['bank_cash_cf_row'] + ([flag] if flag else []))
    # B06 (WFC) and rule cf_instant_as_printed_source (Dhairya wave 4B, 2026-11-20): where a later face prints the cash total as the calc parent
    # of 'Cash and due from banks' (flag cash_face_subtotal), an earlier year whose own face prints only that component is the restricted-
    # inclusive total of the latest 10-K that prints the date: its cash-flow beginning/end balance (the CF instant is the printed source)
    sub = {str(r['cik']).zfill(10) for r in rows if r['data_point'] == 'cash_and_equivalents' and 'cash_face_subtotal' in (r.get('flags') or '')
           and str(r.get('nodes', '')).split('=')[0] in CF_CASH}
    for r in rows:
        ck = str(r['cik']).zfill(10)
        if r['data_point'] != 'cash_and_equivalents' or ck not in sub or r['status'] != 'mapped' or not str(r.get('nodes', '')).startswith('CashAndDueFromBanks='): continue
        pe = str(r['period_end']); found = False
        for g in sorted(later[ck], key=lambda g: g['p'], reverse=True):
            if g['p'] <= pe: break
            hit = next(((t, D(v)) for t, q, v, dd in standard_inputs._facts(compfacts.get(g['a']), 4) if t == CF_CASH[0] and q == '0' and dd == pe), None)
            if hit:
                t, v = hit
                r.update(value=v, tags=t, accession=g['a'], column='comparative', nodes=f"{t}={v} [NOTE@{g['a']}]",
                         why=f"the face prints only 'Cash and due from banks' ({r['value']}), a component; the cell is the cash total including restricted cash "
                             f"(B06), printed for {pe} by the latest 10-K {g['a']} as its cash-flow balance {t} {v} (rule cf_instant_as_printed_source, Dhairya 2026-11-20)")
                r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x] + ['cf_instant_latest_print'])
                found = True; break
        if not found:
            # no later 10-K prints the date (WFC FY2025): the own filing's cash-flow end-of-year total is the latest print
            own = next((D(v) for t, q, v in standard_inputs._facts(notefacts.get(r['accession']), 3) if t == CF_CASH[0] and q == '0'), None)
            if own is not None and r['status'] == 'mapped' and str(r.get('nodes', '')).startswith('CashAndDueFromBanks='):
                r.update(value=own, tags=CF_CASH[0], nodes=f"{CF_CASH[0]}={own} [NOTE]",
                         why=f"the face prints only 'Cash and due from banks' ({r['value']}), a component; the cell is the cash total including restricted cash "
                             f"(B06), the own filing's cash-flow balance {CF_CASH[0]} {own} (rule cf_instant_as_printed_source, Dhairya 2026-11-20)")
                r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x] + ['cf_instant_own'])
    return rows


def _home_stmt(dp):
    """The statement a data point's own cell lives on (the fallback when a part's own report page maps to no known statement)."""
    return 'BS' if dp in INSTANT_DPS else 'CF' if dp in CF_FAMILY else 'IS'


def _part_stmt(rep_stmt, acc, loc, dp):
    """X163 (D21): the face statement a node's locator (R<report>.htm:<line>) sits on in filing `acc`, from the extract's own face lines
    (report number -> statement). Unknown report (no face lines held, or the page is no face statement): the data point's home
    statement, so a part is never re-read from a statement the cell does not live on. Returns None for a NOTE or empty locator."""
    m = re.match(r'R(\d+)', loc or '')
    if not m: return None
    return rep_stmt.get(acc, {}).get(m.group(1)) or _home_stmt(dp)


def _total_tie(dp, facts, parts):
    """X163: the later 10-K's column ties the re-read parts to a total IT prints (a take-over from the later filing is proven, never
    assumed). operating_expenses: sum = GrossProfit - OperatingIncomeLoss; other_income_expense_net: sum = pretax income - operating
    income - the interest lines the column prints. Any other data point: no printed total to tie to, so False (the own print stays)."""
    one = lambda t: next(iter(facts[t])) if len(facts.get(t, ())) == 1 else None
    if any(len(facts.get(t, ())) != 1 for _, t, _, _ in parts): return False
    tot = sum((w * next(iter(facts[t])) for w, t, _, _ in parts), D(0))
    if dp == 'operating_expenses':
        oi = one('OperatingIncomeLoss')
        gp = one('GrossProfit')
        if gp is None:   # no gross profit line (NRG): top line - the printed cost of revenue
            rv = [one(t) for t in ('Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'SalesRevenueNet') if one(t) is not None]
            cr = [one(t) for t in ('CostOfRevenue', 'CostOfGoodsAndServicesSold', 'CostOfServices', 'CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization') if one(t) is not None]
            gp = rv[0] - cr[0] if len(rv) == 1 and len(cr) == 1 else None
        return gp is not None and oi is not None and tot == gp - oi
    if dp == 'other_income_expense_net':
        oi = one('OperatingIncomeLoss')
        pt = [t for t in facts if t.startswith('IncomeLossFromContinuingOperationsBeforeIncomeTaxes') and not t.endswith(('Domestic', 'Foreign')) and len(facts[t]) == 1]
        if oi is None or not pt or len({next(iter(facts[t])) for t in pt}) != 1: return False   # the filer's pretax tags (2 names for one line) agree
        net = one('InterestIncomeExpenseNet')
        if net is None:
            ie = [one(t) for t in ('InterestExpense', 'InterestExpenseNonoperating', 'InterestAndDebtExpense') if one(t) is not None]
            ii = [one(t) for t in ('InvestmentIncomeInterest', 'InterestIncomeOther') if one(t) is not None]
            if len(ie) != 1: return False
            net = -ie[0] + (ii[0] if len(ii) == 1 else D(0))
        return tot == next(iter(facts[pt[0]])) - oi - net
    return False


def apply_latest_print(rows, compfacts, filings=(), only=None):
    """One vintage per year (Dhairya rulings 2026-11-17: IS 'one vintage per year, latest print' (Group B); CF 'flow_latest_print' (wave 2B/3A);
    BS 'bs_latest_print' (wave 2A); 'authoritative_copy_follows_line_role' (Group A 3); rounding (Group B): a served own cell takes the
    figure of the LATEST later 10-K that presents its period (flows: FY+2, else FY+1; instants: FY+1), recomputed the way THAT filing
    resolves the data point (its elements and weights) from its comparative column, when every part has one undimensioned value at the
    date. A later coarser copy that agrees within half its unit never replaces a precise value. Restated years (SPGI FY2017, VLO FY2016,
    TMO FY2016-17, FTNT FY2018, MSFT FY2016 opex, MPC FY2018 GP 9,039). Per-share figures, share counts and total_debt are not touched.
    X164 (AMD FY2021 cash flow: the FY2023 10-K column prints investing +686 and financing +1,895 with flipped signs): a later column
    whose sign error alone breaks its own printed totals yields to the latest earlier column that passes (common/column_tie); flag
    latest_column_fails_own_tie."""
    from scrooner_pipeline.mapper import cell_rules
    served = ('mapped', 'component_sum', 'derived')
    face_loc = {}
    for f in filings:   # element -> its first face line in THAT filing (the locator cited for a later print)
        d = face_loc.setdefault(f['a'], {})
        for x in (f.get('lines') or '').split('~'):
            q = x.split('|')
            if len(q) >= 9 and q[0] in ('IS', 'BS', 'CF', 'EQ', 'SE') and q[3] not in d: d[q[3]] = f"R{q[1]}.htm:{q[2]}"
    face_tags = face_loc
    cf_faces = {f['a']: _cf_face(f) for f in filings}
    ties = {f['a']: parse_ties(f.get('ties')) for f in filings}   # X164: filing -> its cash-flow column checks
    filed, accepted = ({f['a']: f.get(k) for f in filings} for k in ('fd', 'acc'))
    restated_cols = collections.defaultdict(list)   # (accession, date, quarters) -> that year's statement footnotes about restatement
    for f in filings:
        for x in (f.get('rfoot') or '').split('~'):
            q_ = x.split('|', 2)
            if len(q_) == 3: restated_cols[(f['a'], q_[0], q_[1])].append(q_[2])
    face_stmts, rep_stmt, face_line = {}, {}, {}   # X163: accession -> element -> face statements; accession -> report -> statement; (acc, element, stmt) -> first line
    for f in filings:
        d = face_stmts.setdefault(f['a'], {}); rs = rep_stmt.setdefault(f['a'], {})
        for x in (f.get('lines') or '').split('~'):
            q = x.split('|')
            if len(q) >= 9 and q[0] in ('IS', 'BS', 'CF', 'EQ', 'SE'):
                d.setdefault(q[3], set()).add(q[0]); rs.setdefault(q[1], q[0]); face_line.setdefault((f['a'], q[3], q[0]), f"R{q[1]}.htm:{q[2]}")
    by, cand = collections.defaultdict(list), collections.defaultdict(list)
    for r in rows:
        cand[(r['cik'], r['data_point'])].append(r)   # own cells and cells already filled from a comparative column
        # a section total looks up the later filing as that year's OWN row says, not as this pass has already moved it (HMMR: the
        # FY2025 cfo had taken the FY2026 10-K's print, so FY2024 looked in the FY2026 10-K instead of the FY2025 one)
        if (r.get('column') or 'own') == 'own': by[(r['cik'], r['data_point'])].append(dict(r) if r['data_point'] in cell_rules.SECTION_TOTALS else r)
    dates = {}
    def presents(a, d, q):
        if a not in dates:
            dates[a] = {(dd, int(qq)) for t, qq, v, dd in standard_inputs._facts(compfacts.get(a), 4)}
        return (d, q) in dates[a]
    def parse(r):
        ns = LP_NODE.findall((r.get('nodes') or '').split(' | ')[0])
        # one dimension is replayable: a ProductOrService member line (RTX, TMO cost of products / services), keyed as the extract keys it
        if not ns or any(dim and not re.fullmatch(r'\[ProductOrService=[^\]=;]+\]', dim) for _, _, dim, _, _ in ns): return None
        return [(-1 if neg else 1, t + dim, D(v), loc) for neg, t, dim, v, loc in ns]
    for (cik, dp), lst in by.items():
        if LP_SKIP.search(dp): continue
        q = 0 if dp in INSTANT_DPS else 4
        for r in [x for x in cand[(cik, dp)] if (x.get('column') or 'own') == 'own' or 'comparative_fill' in (x.get('flags') or '')]:
            if r['status'] not in served or r.get('value') in (None, '') or not parse(r): continue
            if only is not None and id(r) not in only: continue
            pe = date.fromisoformat(str(r['period_end']))
            later = []
            for k in ((1,) if q == 0 else (2, 1)):
                b = next((x for x in lst if abs((date.fromisoformat(str(x['period_end'])) - pe).days - 365 * k) <= 45), None)
                if b is not None and presents(b['accession'], str(r['period_end']), q): later.append((k, b))   # latest first
            if not later: continue
            # two later filings of ONE filing date: the one accepted last is the latest print (LFT: two bases in one day). A tie-break
            # only; different filing dates keep the fiscal-year order
            if len(later) == 2:
                a1, a2 = (x['accession'] for _, x in later)
                if filed.get(a1) and filed.get(a1) == filed.get(a2) and (accepted.get(a2) or '') > (accepted.get(a1) or '') > '': later.reverse()
            def check_of(x):
                return next((c for d_, q_, c in ties.get(x['accession'], ()) if q_ == q and fsn_end_matches(date.fromisoformat(d_), pe)), None)
            chosen, rejected = sign_error_source([x for _, x in later] + [r], check_of, {t for _, t, _, _ in parse(r)})
            if rejected:
                why_ = (f"{LATEST_FAILS_TIE}: the column of {', '.join(x['accession'] for x in rejected)} for {r['period_end']} fails its own printed-totals "
                        f"check by the sign error alone; the source is {chosen['accession']}, whose column passes (X164)")
                later = [(k, x) for k, x in later if x is chosen]
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), LATEST_FAILS_TIE) if x)
                r['why'] = f"{r.get('why') or ''}; {why_}"
                if not later: continue   # the cell's own column is the passing one
            k, b = later[0]
            if b['accession'] == r['accession'] or 'calc_weight_flip' in (b.get('flags') or ''): continue   # a filing with inverted signs is no source (QCOM FY2019)
            facts = collections.defaultdict(set)
            for t, qq, v, dd in standard_inputs._facts(compfacts.get(b['accession']), 4):
                if dd == str(r['period_end']) and int(qq) == q: facts[t].add(D(v))
            for t, vs in facts.items():   # X229: a narrative's rounded copy beside the precise figure is one value
                fine = cell_rules.finest_print(vs) if len(vs) > 1 else None
                if fine is not None: facts[t] = {fine}
            mine = parse(r)
            how = 'its own elements'; total_of_parts = line_renamed = False
            # 1. the same parts set (Group B): the own cell's elements and weights, read from the latest filing's column for the year
            # a face part must be a face line of the later filing too: the same element as a note fact is another line (NFLX FY2015 R&D)
            bparts = parse(b) if b['status'] in served and b.get('value') not in (None, '') else None
            # X163 (D21, decision 12): every part of a re-read total comes from ONE filing's column and statement. A multi-part cell whose
            # own part sits on a statement the later 10-K does not print that element on (ALV GoodwillImpairmentLoss: own IS, later CF only)
            # would mix the later restated face with an own-filing part, so the own parts are not re-read; the later filing's own parts take
            # over (case 3 below). A single-part cell is one line: it follows the latest print when the later filing prints the element on a
            # statement the own filing printed it on (NRG D&A: IS and CF in both), never from a statement the own filing did not print it on
            # (GEN amortization: own CF 86M, later IS 57M is another line). Unknown own statement: the data point's home statement.
            def _mix_ok():
                if mine is None: return True
                R_ = [(t, l) for _, t, _, l in mine if l.startswith('R')]
                if len(mine) == 1:
                    return all((face_stmts.get(r['accession'], {}).get(t.split('[')[0]) or {_home_stmt(dp)}) & face_stmts.get(b['accession'], {}).get(t.split('[')[0], {_home_stmt(dp)}) for t, _ in R_)
                return all(_part_stmt(rep_stmt, r['accession'], l, dp) in face_stmts.get(b['accession'], {}).get(t.split('[')[0], {_part_stmt(rep_stmt, r['accession'], l, dp)}) for t, l in R_)
            mix_ok = _mix_ok()
            if not mix_ok and _total_tie(dp, facts, mine): mix_ok = True   # the re-read parts tie to the later column's printed total: not a mix, the established re-read stands
            # X163 (decision 12, AWI FY2016): the later 10-K prints the band's parts but its own cell is 'combined' (no parts to take over). The own
            # parts that sit on the same statement of the later 10-K are its parts when they tie to ITS printed identity: sum = GrossProfit -
            # OperatingIncomeLoss of the same column (SG&A 184.2 - JV equity earnings 73.1 = 307.0 - 195.9 = 111.1; the own restructuring line is
            # not printed there). A tie is the proof that nothing printed is missing and nothing is added from another statement.
            # a take-over (tied parts, or the later filing's own parts) replaces ONLY a cell the mixed re-read would have taken over: every own
            # part is a face line of the later 10-K with one value in its column (c1lite; c1full adds: the later cell's elements are its own)
            c1lite = (sum(w * v for w, _, v, _ in mine) == D(r['value']) and all(len(facts.get(t, ())) == 1 for _, t, _, _ in mine)
                      and all(t.split('[')[0] in face_tags.get(b['accession'], ()) for _, t, _, l in mine if l.startswith('R')))
            c1full = c1lite and bparts is not None and {t for _, t, _, _ in bparts} <= {t for _, t, _, _ in mine}
            tied = None
            if c1lite and not mix_ok and dp in ('operating_expenses', 'other_income_expense_net') and r['status'] == 'component_sum':
                gp_, oi_ = facts.get('GrossProfit', ()), facts.get('OperatingIncomeLoss', ())
                kept = [x for x in mine if x[3].startswith('R') and _part_stmt(rep_stmt, r['accession'], x[3], dp) in face_stmts.get(b['accession'], {}).get(x[1].split('[')[0], ())]
                if kept and len(kept) < len(mine) and _total_tie(dp, facts, kept):
                    tied = kept
            # ...and the later filing resolves its own year with no element the own cell lacks (PFE FY2021: the own RevenueFromContract
            # 81,288 total became a part under a new Revenues total in the FY2023 10-K; same element, another line)
            # X173: an own equity cell read through a StockholdersEquity node that is total equity (equity_total_tag_misuse) never re-reads its
            # parts from a later column: the later filing may tag the same element as the parent line (XPO FY2015: 2,717.1 is already parent)
            # X228: the later column's element that is our definition (recast, re-tag, section total as two lines)
            recast = None
            section = dp in cell_rules.SECTION_TOTALS and all(w == 1 for w, _, _, _ in mine)
            if section or (len(mine) == 1 and r['status'] == 'mapped' and mine[0][0] == 1):
                column_tags = {t for t, vs in facts.items() if len(vs) == 1}
                holds = completes = False
                if section:   # two parts are summed only when that filing's cash-flow statement prints them as two parts
                    pos, _, arcs = cf_faces.get(b['accession'], ({}, {}, set()))
                    total, cont, disc = cell_rules.SECTION_TOTALS[dp]
                    holds = cell_rules.section_line_holds_disc(dp, pos, arcs)
                    # only a cell that had a discontinued part or a printed total: a continuing-only cell follows X87 as before
                    completes = (any(t in (total, disc) for _, t, _, _ in mine)
                                 and cell_rules.section_print_is_complete(dp, {t: next(iter(vs)) for t, vs in facts.items() if len(vs) == 1}, pos))
                    if not cell_rules.section_parts_printed(dp, pos, arcs): column_tags.discard(disc)
                    elif {cont, disc} <= column_tags: column_tags.discard(total)   # a note total (guarantor schedule) is not the statement's (HTZ FY2016)
                recast = cell_rules.recast_parts(dp, mine[0][1], {t for _, t, _, _ in (bparts or ())}, column_tags, holds, completes)
            if recast:
                parts = [(1, t, next(iter(facts[t])), 'R' if t in face_tags.get(b['accession'], {}) else 'NOTE') for t in recast[0]]
                sgn, how = 1, f"the lines that are {dp} by our definition ({' + '.join(recast[0])})"
            elif c1full and mix_ok and 'equity_total_tag_misuse' not in (r.get('flags') or ''):
                parts, sgn = mine, 1
            elif tied is not None:
                parts, sgn, how = tied, 1, 'the parts it prints on the same statement, tied to its own gross profit - operating income'
            else:
                # 2. an element the later filing no longer uses (SalesRevenueNet -> Revenues, FTNT FY2018): the cell follows the later
                # filing's line role (Group A 3) when both are face lines, or a C1 derivation takes the later filing's parts (MPC FY2018)
                parts = bparts
                if not parts or sum(w * v for w, _, v, _ in parts) != D(b['value']): continue   # not exactly its nodes' weighted sum
                # X163: the later filing's own parts must sit on the statement the own cell's same element sat on (else the data point's home
                # statement): an IS band never takes a CF-statement line (ALV GoodwillImpairmentLoss R6, PNR AssetImpairmentCharges R6)
                own_st = {t.split('[')[0]: _part_stmt(rep_stmt, r['accession'], l, dp) for _, t, _, l in mine if l.startswith('R')}
                if any(_part_stmt(rep_stmt, b['accession'], l, dp) != own_st.get(t.split('[')[0], _home_stmt(dp)) for _, t, _, l in parts if l.startswith('R')): continue
                gone = [t for _, t, _, _ in mine if t not in facts]   # own elements the later filing no longer reports for the year
                ot, lt = {t for _, t, _, _ in mine}, {t for _, t, _, _ in parts}
                face = all(l.startswith('R') for _, _, _, l in mine) and all(l.startswith('R') for _, _, _, l in parts)
                renamed = (b['status'] == r['status'] == 'mapped' and face and gone and all(t in DEPRECATED for t in gone))   # FTNT SalesRevenueNet (deprecated 2018)
                c1 = b['status'] == r['status'] == 'derived' and dp in ('gross_profit', 'total_liabilities')   # MPC FY2018
                one_renamed = (b['status'] == r['status'] == 'component_sum' and len(ot) == len(lt) and ot - lt and set(gone) == ot - lt)   # renamed lines, same count: MSFT FY2016 impairment line; RTX FY2016-17 cost lines -> member lines
                # AVGO FY2016-17: the own face splits intangible amortization by section (cost of sales + opex); the later 10-K prints the
                # year as one cash-flow total under one of those elements: its total is the year's latest print
                total_of_parts = (dp == 'amortization_of_intangibles' and b['status'] == 'mapped' and r['status'] == 'component_sum' and len(lt) == 1 and lt <= ot)
                # one face line renamed (AMZN FY2015 capex: own net PaymentsToAcquirePropertyPlantAndEquipment 4,589 no longer reported for the year;
                # the latest print's line is gross PaymentsToAcquireProductiveAssets 5,387): the cell follows the latest print's line
                # X140 (.94, BAC FY2017 revenue, ORCL FY2017 pretax): the same holds for any data point whose single face line a later
                # filing re-tagged under another element (often a filer extension: bac:RevenuesNetOfInterestExpenseBeforeProvisionForLoanLoss,
                # orcl:IncomeLoss...BeforeIncomeTaxes...): the own element is gone from the latest print's column for the year and the
                # later line is a filer extension (not in the US-GAAP taxonomy); another standard element is another concept (AVGO
                # ProfitLoss for NetIncomeLoss), never a re-tag
                line_renamed = (b['status'] == r['status'] == 'mapped' and face and len(ot) == len(lt) == 1 and set(gone) == ot
                                and (dp == 'capex' or not (lt & US_GAAP_ELEMENTS)))
                restated_parts = c1full and (not mix_ok) and b['status'] == r['status'] == 'component_sum'   # case 3: the later filing's own parts (ALV FY2017 opex 820.1M)
                if not (renamed or c1 or one_renamed or total_of_parts or line_renamed or restated_parts): continue
                if any(len(facts.get(t, ())) != 1 for _, t, _, _ in parts): continue
                if restated_parts and not (renamed or c1 or one_renamed or total_of_parts or line_renamed) and not _total_tie(dp, facts, parts): continue   # X163: a take-over needs the later column's printed total
                sgn, how = 1, f"the way it resolves {dp}"
            # X211 (population audit 2026-12-21, MAN FY2023): an interest-expense note part is a magnitude in every column. The later
            # 10-K tags the year's InterestExpense -79.7 where the own filing tagged +79.7: the part keeps the sign it had in the
            # cell, not the later filer's tag sign (the replayed weights gave -163.8 for a true -4.4)
            split_row = dp == 'other_income_expense_net' and 'interest_split' in (r.get('flags') or '').split(';')   # a data point's own sign rule is polarity
            def keep_sign(ps):
                if not split_row: return ps
                return [(-w if l == 'NOTE' and resolve_is.IE_TAG.match(t) and v * next(iter(facts[t])) < 0 else w, t, v, l) for w, t, v, l in ps]
            is_mine, own_parts = parts is mine, parts is mine or parts is tied   # before keep_sign makes a new list
            parts = keep_sign(parts)
            new = sgn * sum(w * next(iter(facts[t])) for w, t, _, _ in parts)
            old = D(r['value'])
            if dp == 'other_income_expense_net' and 'interest_split' in (r.get('flags') or '').split(';') and not is_mine:
                # X169 (APH FY2017): the own cell is the face line less the interest parts its calc breakdown names (X146 / ruling 2026-11-16);
                # a later filing's recompute from ITS line elements must take the same interest parts out, from its own column for the year,
                # or the cell keeps the own print when that column has no single fact for them
                ints = [(w, t, v, l) for w, t, v, l in mine if l == 'NOTE']
                if not ints or any(len(facts.get(t, ())) != 1 for _, t, _, _ in ints): continue
                ints = keep_sign(ints)
                new += sgn * sum(w * next(iter(facts[t])) for w, t, _, _ in ints)
                parts = list(parts) + [(w, t, None, 'NOTE') for w, t, _, _ in ints]
            # X115 (.88, DIS interest_expense FY2021-22): the later column takes the concept's sign too (rules/polarity.csv): a single
            # mapped element the later filing stores negated (InterestExpense -1,546 in the FY2023 10-K) is normalised; the node keeps the raw fact
            pol = POLARITY.get(dp)
            flip = bool(pol and pol['normalise'] == 'Y' and pol['sign'] == '+' and (r['status'] if own_parts else b['status']) == 'mapped' and new < 0)
            if flip: new = -new
            if new == old and not (recast and recast[1]): continue   # a section total as two lines moves to that column even when it ties
            if line_renamed and (old == 0 or not D('0.5') <= new / old <= 2): continue   # another line's role, not a rename (PLD FY2017 development spend 1,606 vs capex 111)
            if not LP_PER_SHARE.search(dp) and (new != new.to_integral() or old != old.to_integral()): continue   # money only: a ratio fact under the element (LOW 0.0593) is not the figure
            split = None
            if LP_SHARES.search(dp) and old != 0 and new != 0:
                q_ = abs(new / old); q_ = q_ if q_ >= 1 else 1 / q_
                if any(abs(q_ / D(1000) ** k - 1) < D('0.01') for k in (1, 2, 3)): continue   # a scale error, not a split (MCD 727.9 shares; STX DPS 2,770,000)
                n_ = q_.to_integral_value()
                if (q_ >= D('1.4') and abs(q_ - n_) <= n_ * D('0.02')) or abs(q_ - D('1.5')) <= D('0.03'):
                    split = n_ if abs(q_ - n_) <= n_ * D('0.02') else D('1.5')
            u_new, u_old = _unit(new), _unit(old)
            # X230: a face figure at the statement's own scale is a restatement, not a rounded copy (PFE CFI 4,741 -> 4,740)
            stmts_ = {s_ for _, t, _, l in parts if l.startswith('R') for s_ in face_stmts.get(b['accession'], {}).get(t.split('[')[0], ())}
            restated = (all(l.startswith('R') for _, _, _, l in parts) and r['accession'] != b['accession'] and cell_rules.printed_at_statement_scale(
                [v for t, vs in facts.items() if stmts_ & face_stmts.get(b['accession'], {}).get(t, set()) and 'Shares' not in t for v in vs], old))
            if u_new > u_old and abs(new - old) <= u_new / 2 * len(parts) and not total_of_parts and not restated and not (recast and not (holds or completes)): continue   # a total of other lines is not a rounded copy (AVGO FY2016 2,640 vs 763 + 1,873)   # a rounded later copy (each rounded part) never replaces a precise figure
            # no path sums a discontinued figure the later cash-flow statement does not print (decision 12: keep the original total)
            if dp in cell_rules.SECTION_TOTALS and any(t == cell_rules.SECTION_TOTALS[dp][2] and t not in cf_faces.get(b['accession'], ({},))[0] for _, t, _, _ in parts): continue
            fl = face_loc.get(b['accession'], {})
            loc = lambda t, l: f"{fl[t.split('[')[0]]}@{b['accession']}" if t.split('[')[0] in fl and l.startswith('R') else f"NOTE@{b['accession']}"   # the later filing's own line
            status_ = r['status'] if own_parts else 'component_sum' if recast and len(parts) > 1 else 'mapped' if recast else b['status']
            tags_ = r.get('tags', '') if own_parts else '+'.join(t for _, t, _, _ in parts) if recast else b.get('tags', '')
            r.update(status=status_, value=new, tags=tags_, accession=b['accession'], column='comparative',
                     nodes='; '.join(f"{'-' if w < 0 else ''}{t}={next(iter(facts[t]))} [{loc(t, l)}]" for w, t, _, l in parts),
                     why=f"latest print: the FY+{k} 10-K {b['accession']} re-presents the year as {new} (own filing {old}), recomputed from {how}; one vintage per year (rulings 2026-11-17)" + (f"; {why_}" if rejected else ''))
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'latest_print', 'split_adjusted' if split else '', 'polarity_flip' if flip else '') if x)
            if dp == 'total_debt' and not own_parts:   # X238: the VIE badge describes the print the value now comes from
                r['flags'] = ';'.join([x for x in r['flags'].split(';') if not x.strip().startswith('perimeter:')] + total_debt.perimeter_flags(b.get('flags')))
            if recast:   # the badge is the recast's own: a sum moved to a column that prints the total is no longer a sum
                r['flags'] = ';'.join([x for x in r['flags'].split(';') if x != cell_rules.SECTION_SUM_BADGE] + ([recast[1]] if recast[1] else []))
                if completes and new != old:   # decision 12: `restated` when the column says so, else `latest print`
                    labelled = cell_rules.column_labelled_restated(restated_cols.get((b['accession'], str(r['period_end']), str(q)), ()))
                    r['flags'] += f';{cell_rules.RESTATED if labelled else cell_rules.LATEST_PRINT_BADGE}'
            if flip: r['why'] += f"; polarity: the later filing reports {-new} on an element of the opposite sign; {dp} is positive (rules/polarity.csv), value normalised"
            if split: r['why'] += f"; split_adjusted: the later print differs from the own print {old} by a {split}-for-1 split ratio"
    # Dhairya wave 4A (RTX FY2016-19, recast for the Otis / Carrier spin): a year whose latest-print revenue differs from its own print by
    # more than 10% was recast to another basis (discontinued operations, a spin): its latest-print cells carry definition_change
    rev = {(r['cik'], str(r['period_end'])): r for r in rows if r['data_point'] == 'revenue' and 'latest_print' in (r.get('flags') or '')}
    for k, r in rev.items():
        m = re.search(r'own filing (-?[\d.]+)\)', r.get('why') or '')
        if not m or D(m.group(1)) == 0 or abs(D(r['value']) - D(m.group(1))) <= abs(D(m.group(1))) * D('0.10'): continue
        for x in rows:
            if (x['cik'], str(x['period_end'])) == k and 'latest_print' in (x.get('flags') or '') and 'definition_change' not in x['flags']:
                x['flags'] += ';definition_change'
    return rows


def _cf_face(f):
    """(element -> (report, line), element -> own-column value, calc (parent, child) arcs) of one filing's cash-flow statement."""
    pos, val = {}, {}
    for x in (f.get('lines') or '').split('~'):
        q = x.split('|')
        if len(q) >= 9 and q[0] == 'CF' and q[3] not in pos:
            pos[q[3]] = (int(q[1]), int(q[2]))
            if q[8] not in ('', None): val[q[3]] = D(q[8])
    arcs = {(q[1], q[2]) for q in (x.split('|') for x in (f.get('calc') or '').split('~')) if len(q) >= 4}
    return pos, val, arcs


def apply_own_section_totals(rows, filings):
    """X228, the filing's own column: it prints continuing and discontinued and no total line (MRK FY2021 10-K R9: 13,122 and
    987), so the section total is their sum. Runs before the latest print, which moves the cell to a later column that
    prints both parts and keeps this sum when a later column lacks one."""
    from scrooner_pipeline.mapper import cell_rules
    faces = {f['a']: _cf_face(f) for f in filings}
    for r in rows:
        dp = r['data_point']
        if dp not in cell_rules.SECTION_TOTALS or r.get('status') != 'mapped' or (r.get('column') or 'own') != 'own' or r['accession'] not in faces: continue
        pos, val, arcs = faces[r['accession']]
        total, cont, disc = cell_rules.SECTION_TOTALS[dp]
        if not cell_rules.section_parts_printed(dp, pos, arcs) or cont not in val or disc not in val: continue
        if not (r.get('nodes') or '').startswith(cont + '='): continue   # the served node is the continuing line: nothing else is widened
        r.update(status='component_sum', value=val[cont] + val[disc], tags=f'{cont}+{disc}',
                 nodes='; '.join(f"{t}={val[t]} [R{pos[t][0]}.htm:{pos[t][1]}]" for t in (cont, disc)),
                 why=f"the cash-flow statement prints no total: continuing {val[cont]} plus discontinued {val[disc]} (X228)")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), cell_rules.SECTION_SUM_BADGE) if x)
    return rows


def _column(compfacts, accession, end):
    """element -> the one annual value the filing's column for the year ending `end` states (X229: finest print)."""
    from scrooner_pipeline.mapper import cell_rules
    facts = collections.defaultdict(set)
    for t, q, v, d in standard_inputs._facts(compfacts.get(accession), 4):
        if d == end and int(q) == 4: facts[t].add(D(v))
    out = {}
    for t, vs in facts.items():
        v = cell_rules.finest_print(vs) if len(vs) > 1 else next(iter(vs))
        if v is not None: out[t] = v
    return out


def _column_section(dp, own_tags, column, pos, arcs, ties):
    """The elements of one filing column that are this cash-flow section's total; None when the column does not give it. A
    printed total; else the continuing line, with the discontinued line when the statement prints it as a part. A continuing
    line alone stands for a sum that had a discontinued part only when the column ties to its own cash change. Elements not
    on the statement's face: the cell's own, when the column has them all."""
    from scrooner_pipeline.mapper import cell_rules
    total, cont, disc = cell_rules.SECTION_TOTALS[dp]
    if total in pos and total in column: return [total]
    if cont in pos and cont in column:
        if disc in pos:
            if cell_rules.section_line_holds_disc(dp, pos, arcs): return [cont]
            if cell_rules.section_parts_printed(dp, pos, arcs):
                if disc in column: return [cont, disc]
                return [cont] if ties else None   # no figure for the year on the printed line, and the column ties without it
        had_disc = disc in own_tags or total in own_tags
        return [cont] if ties or not had_disc else None
    return own_tags if disc not in own_tags and all(t in column for t in own_tags) else None


def apply_one_column_sections(rows, before, compfacts, filings):
    """Ritwik 2026-12-26 (ADC FY2014): one year's cash-flow sections come from ONE filing column. When the latest print moved
    a section of a year to a later column, every other section of that year is read from that column too (the rounded-copy
    guard does not hold one back); when any of them cannot be read there, every section of the year goes back to what it was
    (`before`: id(row) -> the row before the latest print). All move or none."""
    from scrooner_pipeline.mapper import cell_rules
    faces = {f['a']: _cf_face(f) for f in filings}
    filed = {f['a']: (str(f.get('fd') or ''), f['a']) for f in filings}
    years = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] in cell_rules.SECTION_TOTALS and r.get('value') not in (None, ''):
            years[(r['cik'], str(r['period_end']))].append(r)
    for (_, end), cells in years.items():
        moved = [r for r in cells if id(r) in before and r['accession'] != before[id(r)]['accession']]
        if not moved: continue
        target = max((r['accession'] for r in moved), key=lambda a: filed.get(a, ('', a)))
        column = _column(compfacts, target, end)
        pos, _, arcs = faces.get(target, ({}, {}, set()))
        ties = cell_rules.cash_tie(column, pos) is not None
        changes = []
        for r in cells:
            if r['accession'] == target: continue
            ns = LP_NODE.findall((r.get('nodes') or '').split(' | ')[0])
            parts = None if not ns or any(neg or dim for neg, _, dim, _, _ in ns) else _column_section(r['data_point'], [t for _, t, _, _, _ in ns], column, pos, arcs, ties)
            if parts is None: changes = None; break
            new = sum(column[t] for t in parts)
            if new != D(r['value']): changes.append((r, parts, new))   # an equal figure is printed by that column already
        if changes is None:
            for r in moved:
                old = before[id(r)]
                r.clear(); r.update(old)
                r['why'] = f"{r.get('why') or ''}; not moved to {target}: not every cash-flow section of the year can be read from that column (one column per year)"
            continue
        for r, parts, new in changes:
            old = D(r['value'])
            r.update(value=new, accession=target, column='comparative', tags='+'.join(parts),
                     status='component_sum' if len(parts) > 1 else 'mapped',
                     nodes='; '.join(f"{t}={column[t]} [{f'R{pos[t][0]}.htm:{pos[t][1]}' if t in pos else 'NOTE'}@{target}]" for t in parts),
                     why=f"latest print: one column per year, the year's cash-flow sections are read from {target}: {new} (was {old})")
            flags = [x for x in (r.get('flags') or '').split(';') if x and x != cell_rules.SECTION_SUM_BADGE and x != 'latest_print']
            r['flags'] = ';'.join(flags + ['latest_print'] + ([cell_rules.SECTION_SUM_BADGE] if len(parts) > 1 else []))
    return rows


# derived metric -> its inputs (registry formulas); a cell of one of them mixes vintages or perimeters when its inputs do
DERIVED_INPUTS = {'net_change_in_cash': ('cfo', 'cash_flow_investing', 'cash_flow_financing'), 'fcf': ('cfo', 'capex'),
                  'fcf_margin': ('cfo', 'capex', 'revenue'), 'fcf_gt_net_income': ('cfo', 'capex', 'net_income'),
                  'ocf_to_net_income': ('cfo', 'net_income'), 'capex_pct_revenue': ('capex', 'revenue')}
_DISC_CASH = re.compile(r'Cash|Capital|PaymentsTo|Proceeds')


def _parts(r):
    """[(element, value)] of a cell's nodes and the set of filings they are read from."""
    text = (r.get('nodes') or '').split(' | ')[0]
    ns = [(t, D(v)) for _, t, _, v, _ in LP_NODE.findall(text)]
    return ns, set(re.findall(r'@(\d{10}-\d\d-\d{6})', text)) or {r['accession']}


def _prints_all(column, inputs, accession):
    """Every part of every input is in this filing's column (its own cells, or the same element within the coarser unit)."""
    for r in inputs:
        parts, src = _parts(r)
        if src == {accession}: continue
        if not parts: return False
        for el, v in parts:
            base = el.replace('ContinuingOperations', '')
            if v and not any(t.replace('ContinuingOperations', '') == base and abs(abs(x) - abs(v)) <= min(max(_unit(x), _unit(v)), D(10 ** 6)) / 2 for t, x in column.items()):
                return False
    return True


def latest_face_print(cik, end, filings, faces, column):
    """(value, citation) of the net change the latest authority-eligible FACE column prints for the year ending `end`
    (doc 02 authority eligibility: a 10-K up to two years and 10 days after; decision 12). Only a line on the filing's own
    cash-flow statement counts, never a note. A later rounded reprint never replaces the finer figure (ruling 15): the
    latest filing printing that figure is cited. None when no eligible face column prints it."""
    from scrooner_pipeline.common.authority import face_column_eligible
    from scrooner_pipeline.mapper import cell_rules
    year_end = date.fromisoformat(end)
    prints = []
    for f in sorted((f for f in filings if f.get('cik') == cik and f.get('p')), key=lambda f: (str(f.get('fd') or ''), str(f.get('acc') or ''), f['a']), reverse=True):
        period = date.fromisoformat(str(f['p']))
        if period < year_end or not face_column_eligible('10-K', period, year_end, 'duration'): continue
        pos, _, arcs = faces[f['a']]
        col = {t: v for t, v in column(f['a'], end).items() if t in pos}
        value = cell_rules.printed_net_change(col, pos, arcs)
        if value is None: continue
        line, includes_fx = cell_rules.net_change_line(col, pos, arcs)
        used = [line] + ([] if includes_fx else [t for t in cell_rules._fx_lines(col, pos) if col[t]])
        cite = f"R{pos[line][0]}.htm:{'+'.join(str(pos[t][1]) for t in used)}@{f['a']}"
        prints.append((value, cite, list(col.values())))
    best = cell_rules.latest_finest_print(prints)
    return None if best is None else (best[0], best[1])


def apply_derived_holds(rows, compfacts, filings):
    """Ritwik 2026-12-26 condition 2: a derived cell whose inputs mix vintages (no one filing column prints all of them) or
    perimeters (doc 02 ruling 6) is not verified: flag derived_hold:<metric>:<code> on its first input. net_change_in_cash
    with all three sections in one column that ties serves the printed net change of that year's latest eligible face column
    (latest_face_print): flag printed_net_change=<value>|<sum>|<citation>; printed_net_change_hold when that column states
    another figure than the sections' column."""
    from scrooner_pipeline.mapper import cell_rules
    faces = {f['a']: _cf_face(f) for f in filings}
    periods = {f['a']: str(f.get('p') or '') for f in filings}
    columns = {}
    def column(a, end):
        if (a, end) not in columns: columns[(a, end)] = _column(compfacts, a, end)
        return columns[(a, end)]
    def printed_column(a, end):   # compfacts has the earlier columns only: the filing's own year is its face values
        return {**faces[a][1], **column(a, end)} if periods.get(a, '').replace('-', '') == end.replace('-', '') else column(a, end)
    years = collections.defaultdict(dict)
    for r in rows:
        if r['data_point'] in {d for v in DERIVED_INPUTS.values() for d in v} and r.get('value') not in (None, '') and r.get('status') in VALUED:
            years[(r['cik'], str(r['period_end']))][r['data_point']] = r
    for (cik, end), cells in years.items():
        for metric, names in DERIVED_INPUTS.items():
            if not all(n in cells for n in names): continue
            inputs = [cells[n] for n in names]
            accs = set().union(*(_parts(r)[1] for r in inputs))
            one = [a for a in sorted(accs) if _prints_all(column(a, end), inputs, a)] if len(accs) > 1 else sorted(accs)
            if metric == 'net_change_in_cash':
                served = sum(D(r['value']) for r in inputs)
                printed = None
                for a in reversed(one):
                    col, pos = printed_column(a, end), faces.get(a, ({},))[0]
                    sections = [col.get(t, col.get(c, 0) + col.get(d, 0)) for t, c, d in cell_rules.SECTION_TOTALS.values()]
                    if all(abs(D(r['value']) - s) <= min(_unit(r['value']), D(10 ** 6)) / 2 for r, s in zip(inputs, sections)):
                        printed = cell_rules.printed_net_change(col, pos, faces.get(a, ({}, {}, set()))[2])
                    if printed is not None: break
                if printed is not None:   # the printed line is served: nothing is derived from the inputs
                    latest = latest_face_print(cik, end, filings, faces, printed_column)
                    if latest is not None:
                        same = latest[0] == printed or cell_rules.finest_print([latest[0], printed]) == latest[0]
                        flag = f'printed_net_change={latest[0]}|{served}|{latest[1]}' if same else 'printed_net_change_hold=printed_line_superseded'
                        inputs[0]['flags'] = ';'.join(x for x in (inputs[0].get('flags', ''), flag) if x)
                        continue
            codes = [] if one else ['mixed_vintage_inputs']
            disc = {t for a in accs for t, v in column(a, end).items() if 'DiscontinuedOperation' in t and v and _DISC_CASH.search(t) and not re.match(r'(Income|Gain|Loss)', t)}
            if disc:
                tags = {n: {t for t, _ in _parts(r)[0]} for n, r in zip(names, inputs)}
                kind = lambda n: ('total' if any('DiscontinuedOperation' in t for t in tags[n]) else
                                  'continuing' if any(t.endswith('ContinuingOperations') for t in tags[n]) else 'plain')
                activity = {'cfo': 'Operating', 'cash_flow_investing': 'Investing', 'cash_flow_financing': 'Financing'}
                short = [n for n in names if n in activity and kind(n) == 'continuing' and any(activity[n] + 'Activities' in t for a in _parts(cells[n])[1] for t in column(a, end) if t in disc)]
                if short and any(n in activity and n not in short for n in names): codes.append('mixed_perimeter_inputs')
                elif 'capex' in names and 'cfo' in names and kind('cfo') != 'continuing' and kind('capex') != 'total' and (
                        kind('cfo') == 'total' or any('OperatingActivities' in t and t in disc for a in _parts(cells['cfo'])[1] for t in column(a, end))):
                    codes.append('mixed_perimeter_inputs')
            for code in codes[:1]:
                inputs[0]['flags'] = ';'.join(x for x in (inputs[0].get('flags', ''), f'derived_hold:{metric}:{code}') if x)
    return rows


def own_prints(rows):
    """(cik, period_end, data point) -> the own filing's figure, taken before the latest print moves a year."""
    dps = {d for v in DERIVED_INPUTS.values() for d in v}
    return {(r['cik'], str(r['period_end']), r['data_point']): D(r['value']) for r in rows
            if r['data_point'] in dps and r.get('value') not in (None, '') and (r.get('column') or 'own') == 'own'}


def mark_restated_years(rows, own):
    """Flag restated_year=<own print> on a year whose served figure is not the own filing's (empty: it has none): a Q4
    cut from it and the own-year nine months would mix vintages (Ritwik 2026-12-26)."""
    dps = {d for v in DERIVED_INPUTS.values() for d in v}
    for r in rows:
        if r['data_point'] not in dps or r.get('value') in (None, '') or r.get('status') not in VALUED: continue
        was = own.get((r['cik'], str(r['period_end']), r['data_point']))
        if was is None and (r.get('column') or 'own') == 'own': continue
        if was is not None and abs(D(r['value']) - was) <= min(_unit(was), D(10 ** 6)) / 2: continue
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), f"restated_year={'' if was is None else was}") if x)
    return rows


def apply_badged_latest_print(rows, compfacts, filings, served_late):
    """X87 for the lines served badged after the latest print ran (X133, X137, X143; `served_late` = id() of the rows that were
    still `combined` then): JNJ FY2015 cf_ap_change -3 -> 287."""
    return apply_latest_print(rows, compfacts, filings, only={id(r) for r in rows if id(r) in served_late and r.get('status') == 'mapped'})


BRIDGE_DPS = ('gross_profit', 'operating_income', 'operating_expenses', 'other_income_expense_net', 'interest_expense', 'interest_income', 'income_before_tax')
GROSS_INCURRED = 'InterestCostsIncurred'
BRIDGE_BAND = ('other_income_expense_net', 'interest_expense', 'interest_income')
BRIDGE_SERVED = ('mapped', 'component_sum', 'derived')


def _bridge_years(rows):
    years = collections.defaultdict(dict)
    for r in rows:
        if r['data_point'] in BRIDGE_DPS: years[(r['cik'], str(r['period_end']))][r['data_point']] = r
    return years


def bridge_mixed_vintage(rows):
    """X199: company-years whose served bridge cells (gross profit, OI, opex, other income, interest lines, pretax) cite different accessions:
    {(cik, period_end): {data_point: accession}}."""
    out = {}
    for k, cells in _bridge_years(rows).items():
        acc = {dp: r['accession'] for dp, r in cells.items() if r['status'] in BRIDGE_SERVED and r.get('value') not in (None, '')}
        if len(set(acc.values())) > 1: out[k] = acc
    return out


def flag_bridge_mixed_vintage(rows):
    mixed = bridge_mixed_vintage(rows)
    for r in rows:
        if r['data_point'] in mixed.get((r['cik'], str(r['period_end'])), ()):
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'bridge_mixed_vintage') if x)
    if mixed: print(f'bridge cells of different filings (X199): {len(mixed)} company-years', file=sys.stderr)
    return rows


def _replay(row, facts):
    """The row's own elements and weights read from another column: (value, [(weight, element, value, locator)]) or None when the
    nodes do not add up to the row's value or an element has no single fact in the column."""
    if row is None or row['status'] not in BRIDGE_SERVED or row.get('value') in (None, ''): return None
    ns = LP_NODE.findall((row.get('nodes') or '').split(' | ')[0])
    if not ns or sum((-D(v) if neg else D(v)) for neg, _, _, v, _ in ns) != D(row['value']): return None
    parts = []
    for neg, t, dim, _, loc in ns:
        vals = facts.get(t + dim, ())
        if len(vals) != 1: return None
        parts.append((-1 if neg else 1, t + dim, next(iter(vals)), loc))
    return sum(w * v for w, _, v, _ in parts), parts


def _signed_nodes(m, value):
    """A band result's nodes as signed (weight, element, value, locator) parts that add up to `value` (None: they cannot)."""
    ns = [(t + dim, D(v), loc) for _, t, dim, v, loc in LP_NODE.findall(m.get('nodes') or '')]
    for signs in itertools.product((1, -1), repeat=len(ns)) if len(ns) <= 12 else ():
        if sum(w * v for w, (_, v, _) in zip(signs, ns)) == value: return [(w, t, v, loc) for w, (t, v, loc) in zip(signs, ns)]
    return None


def _bridge_gaps(v):
    """[(gap, tolerance) of OI + other - interest expense + interest income = pretax, and of GP - opex = OI] over served values;
    None where not computable. Tolerance: half a print unit of each term."""
    g = v.get
    out = []
    for need, optional, signs in ((('operating_income', 'other_income_expense_net', 'income_before_tax'), ('interest_expense', 'interest_income'),
                                   dict(operating_income=1, other_income_expense_net=1, income_before_tax=-1, interest_expense=-1, interest_income=1)),
                                  (('gross_profit', 'operating_expenses', 'operating_income'), (), dict(gross_profit=1, operating_expenses=-1, operating_income=-1))):
        if any(g(k) is None for k in need): out.append(None); continue
        keys = need + tuple(k for k in optional if g(k) is not None)
        out.append((abs(sum(signs[k] * g(k) for k in keys)), tol(*[g(k) for k in keys])))
    return out


def _bridge_worse(before, after):
    """An identity's gap grows beyond print rounding (NXT FY2023: other income 598 -> 2,431 (thousands) with no interest cell to net it)."""
    return any(a is not None and b is not None and b[0] > max(a[0], b[1]) for a, b in zip(_bridge_gaps(before), _bridge_gaps(after)))


CAP_TAG = re.compile(r'^(InterestCostsCapitalized\w*|CapitalizedInterest\w*|\w*BorrowedFundsUsedDuringConstruction\w*)$')
CAP_LB = re.compile(r'(?i)capitali[sz]ed|borrowed funds used during construction|funds used during construction\W+borrowed')
NET_INTEREST_LB = re.compile(r'(?i)^\s*(total |net )?interest (expense|charges?|costs?)\b.*\bnet\b|^\s*(total|net) interest\b(?!.*\b(income|capitali[sz]ed)\s*$)')


def _incurred_line(f):
    """(IS face lines, index of the InterestCostsIncurred line) of a filing, or (lines, None)."""
    import resolve_is
    L = resolve_is.face(resolve_is.parse(f)[0], 'IS')
    return L, next((i for i, l in enumerate(L) if l['tag'] == GROSS_INCURRED and l['val'] is not None), None)


def _gross_before_net(f):
    """The face prints InterestCostsIncurred gross: a capitalized-interest deduction below it and then a net interest line."""
    L, i = _incurred_line(f)
    if i is None: return False
    deducted = False
    for l in L[i + 1:]:
        if _is_pretax(l): break
        if CAP_TAG.match(l['tag']): deducted = True
        elif deducted and NET_INTEREST_LB.search(l['lb'] or ''): return True
        elif CAP_LB.search(l['lb'] or ''): deducted = True
    return False


def _is_pretax(l):
    import resolve_is
    return bool(resolve_is.PRETAX.search(l['tag']) or resolve_is.PRETAX_LB.search(l['lb'] or ''))


def incurred_refusal(row, accession, filings_by_accession):
    """Why InterestCostsIncurred read from `accession` is not this year's interest expense (None: it is). `row` gives cik and period."""
    f = filings_by_accession.get(accession)
    if f is None: return None
    if _gross_before_net(f): return 'gross interest before capitalization: the face deducts capitalized interest below it and prints a net interest line'
    end = date.fromisoformat(str(row['period_end']))
    own = [x for x in filings_by_accession.values() if x['cik'] == f['cik'] and abs((date.fromisoformat(str(x['p'])) - end).days) <= 45]
    if own and all(x['a'] != accession and _incurred_line(x)[1] is None for x in own):
        return f"read from another filing ({accession}); the year's own face prints its interest expense on another element"
    return None


def apply_interest_incurred_hold(rows, filings):
    """X213 (Dhairya 2026-12-25, narrowed): the face label and position decide, not the element. InterestCostsIncurred is interest
    expense when it is the income statement's interest line (LUV FY2023 259M beside its own capitalized-interest line, WMB, BKH 'net of
    amounts capitalized'). Held only when the face shows it as gross with capitalized interest deducted before a net interest line, or
    when it is another vintage's reading of a year whose own face prints another element (UAL FY2017). A reviewed filing read stays."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'interest_expense' or r['status'] not in BRIDGE_SERVED or 'filing_read' in (r.get('flags') or ''): continue
        if not any(t == GROSS_INCURRED for _, t, _, _, _ in LP_NODE.findall((r.get('nodes') or '').split(' | ')[0])): continue
        why = incurred_refusal(r, r['accession'], F)
        if why is None: continue
        r.update(status='not_presented', value=None, why=f"the line is {GROSS_INCURRED} ({r.get('value')}), {why}")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'gross_interest_incurred') if x)
    return rows


def apply_bridge_vintage(rows, filings, compfacts):
    """X198 (Dhairya 2026-12-25, decision 12): the bridge of one company-year - operating income, operating expenses, other income,
    interest lines, pretax (and gross profit, which opex and OI hang from) - comes from ONE filing's column, so OI + other income - net interest = pretax. When the latest later
    10-K (FY+2, else FY+1) restates any bridge cell, every bridge cell is read from that filing's comparative column: OI, opex and
    pretax by the elements that filing uses for its own year, other income and the interest lines by the band rule over the lines
    that column prints. Applied to the whole served bridge or not at all: the column must tie (OI + band = pretax), give every served cell, be no older
    than any filing a cell already cites, and never break an identity that held; a reviewed filing read is never overwritten. A year
    left as it was, if its cells cite different accessions, is flagged by X199. TKR FY2016: OI 244.4 had been served beside the own filing's other
    income 58.7; the FY2018 10-K column gives -11.2, opex 461.9, pretax 201.6."""
    import resolve_is
    F = {f['a']: f for f in filings}
    by_dp = collections.defaultdict(list)
    for r in rows: by_dp[(r['cik'], r['data_point'])].append(r)

    def own_year(f):
        """data_point -> the row of the year that filing reports as its own, whichever filing the row cites NOW: a later print re-cites
        it (TKR: the FY2018 opex row cites the FY2020 10-K), and its elements are still how the filing's year is resolved."""
        end = date.fromisoformat(str(f['p']))
        return {dp: r for (cik, dp), lst in by_dp.items() if cik == f['cik'] for r in lst if abs((date.fromisoformat(str(r['period_end'])) - end).days) <= 45}
    by_cik = collections.defaultdict(list)
    for f in filings: by_cik[f['cik']].append(f)
    by_year = {}
    restated_revenue = {(r['cik'], str(r['period_end'])) for r in rows if r['data_point'] == 'revenue' and 'definition_change' in (r.get('flags') or '')}
    revenue = {(r['cik'], str(r['period_end'])): D(r['value']) for r in rows if r['data_point'] == 'revenue' and r['status'] in BRIDGE_SERVED and r.get('value') not in (None, '')}
    for (cik, d), cells in _bridge_years(rows).items():
        pe = date.fromisoformat(d)
        for k in (2, 1):
            b = next((f for f in by_cik.get(cik, ()) if abs((date.fromisoformat(str(f['p'])) - pe).days - 365 * k) <= 45), None)
            if b is None: continue
            mine = by_year[b['a']] if b['a'] in by_year else by_year.setdefault(b['a'], own_year(b))
            if any('calc_weight_flip' in (x.get('flags') or '') for x in mine.values() if x['accession'] == b['a']): continue
            facts, notes = collections.defaultdict(set), {}
            for t, q, v, dd in standard_inputs._facts(compfacts.get(b['a']), 4):
                if dd == d and int(q) == 4: facts[t].add(D(v))
            notes = {(t, 4): next(iter(v)) for t, v in facts.items() if len(v) == 1}
            L, arcs = resolve_is.parse(b)
            lines = [dict(l, val=notes.get((l['tag'], 4))) for l in L if l['st'] == 'IS']
            band = resolve_is.band(lines, arcs)
            if band is None: continue
            oi, pt, keep, _ = band
            if not (resolve_is.OI_TAG.match(oi['tag']) or resolve_is.OI_LB.search(oi['lb'] or '')): break
            # the column as the face strings the band rule reads
            col = '~'.join('|'.join(['IS', str(l['rep']), str(l['ln']), l['tag'], str(int(l['custom'])), str(int(l['neg'])), l['prole'], l['lb'], '' if l['val'] is None else str(l['val'])]) for l in lines)
            res = resolve_is.resolve_band(*resolve_is.parse(dict(b, lines=col)), notes)
            if any('identity_break' in m.get('flags', '') for m in res.values()): break
            cand = {}
            # the band rule must give what that filing's final rows give for its OWN year, or a later pass decides there and the bare
            # band on its comparative column is not how the filing is resolved (ARW FY2018: bare band 'combined', served lines split)
            own_res = resolve_is.resolve_band(L, arcs, resolve_is.note_facts(None), None)

            def same_as_own(dp):
                r, m = mine.get(dp), own_res.get(dp)
                if r is None: return False
                if m is None or m['value'] is None: return r['status'] not in BRIDGE_SERVED
                return r['status'] in BRIDGE_SERVED and r.get('value') not in (None, '') and abs(D(r['value'])) == abs(D(m['value']))
            for dp, line in (('operating_income', oi), ('income_before_tax', pt)):
                got = _replay(mine.get(dp), facts)
                if got and got[0] == line['val']: cand[dp] = dict(status=mine[dp]['status'], value=got[0], parts=got[1], tags=mine[dp].get('tags', ''))
                elif dp not in mine or mine[dp]['status'] not in BRIDGE_SERVED:
                    cand[dp] = dict(status='mapped', value=line['val'], parts=[(1, line['tag'], line['val'], f"R{line['rep']}.htm:{line['ln']}")], tags=line['tag'])
            if not {'operating_income', 'income_before_tax'} <= set(cand): break   # the served element is not the column's line: no proof
            onf = {l['tag']: l for l in resolve_is.face(lines, 'IS') if l['val'] is not None}
            wt = resolve_is.weights(arcs, pt['tag'], onf)
            total = oi['val'] + sum(wt.get(l['tag'], D(1)) * l['val'] for l in keep)
            if abs(total - pt['val']) > resolve_is.tol(total, pt['val'], *[l['val'] for l in keep]): break   # the column does not tie: no proof
            for dp in BRIDGE_BAND:
                m = res.get(dp)
                if m is None or ('note_only' not in (m.get('flags') or '') and not same_as_own(dp)): continue
                if m['value'] is None:
                    if dp == 'other_income_expense_net': cand[dp] = dict(status=m['status'], value=None, parts=[], tags=m['tags'], why=m['why'])
                    continue
                v = D(m['value'])
                parts = _signed_nodes(m, v)
                if parts is None: continue
                if dp == 'interest_expense' and v < 0 and len(parts) == 1: v, parts = -v, [(-parts[0][0],) + parts[0][1:]]
                cand[dp] = dict(status=m['status'], value=v, parts=parts, tags=m['tags'])
            opex = _replay(mine.get('operating_expenses'), facts)
            gp = _replay(mine.get('gross_profit'), facts)
            rev, cor = _replay(mine.get('revenue'), facts), _replay(mine.get('cost_of_revenue'), facts)
            top = gp[0] if gp else rev[0] - cor[0] if rev and cor else None
            ties = lambda v: top is not None and abs(top - v - oi['val']) <= resolve_is.tol(top, v, oi['val'])
            single_step = lambda v: rev is not None and abs(rev[0] - v - oi['val']) <= resolve_is.tol(rev[0], v, oi['val'])
            served = {dp: r for dp, r in cells.items() if r['status'] in BRIDGE_SERVED and r.get('value') not in (None, '')}
            if opex and (ties(opex[0]) or ('gross_profit' not in served and top is None and single_step(opex[0]) and (cik, d) in revenue
                                                  and 'operating_expenses' in served and 'operating_income' in served
                                                  and abs(revenue[(cik, d)] - D(served['operating_expenses']['value']) - D(served['operating_income']['value'])) <= resolve_is.tol(revenue[(cik, d)], D(served['operating_income']['value'])))):
                cand['operating_expenses'] = dict(status=mine['operating_expenses']['status'], value=opex[0], parts=opex[1], tags=mine['operating_expenses'].get('tags', ''))
            elif top is not None and 'operating_expenses' in mine and mine['operating_expenses']['status'] == 'derived':
                cand['operating_expenses'] = dict(status='derived', value=top - oi['val'], parts=[(1, 'GrossProfit', top, f"R{oi['rep']}.htm"), (-1, 'OperatingIncomeLoss', oi['val'], f"R{oi['rep']}.htm:{oi['ln']}")], tags='GrossProfit+OperatingIncomeLoss')
            if gp and ('operating_expenses' not in cand or ties(cand['operating_expenses']['value'])):
                # gross profit moves with the column: GP - opex = OI (TKR FY2021: cost of revenue restated, GP had stayed own)
                cand['gross_profit'] = dict(status=mine['gross_profit']['status'], value=gp[0], parts=gp[1], tags=mine['gross_profit'].get('tags', ''))

            def restates(dp, c):
                if c['value'] is None: return False
                old, new = D(served[dp]['value']), c['value']
                # a rounded later copy never replaces a precise figure; a finer or equal print that differs is a restatement
                # (IREN FY2024: own other income -5,000,000 is -253,000 - 4,747,000, the latest column prints -3,966,000)
                return new != old and not (_unit(new) > _unit(old) and abs(new - old) <= _unit(new) / 2 * max(1, len(c['parts'])))
            if not (any(restates(dp, c) for dp, c in cand.items() if dp in served) or any('latest_print' in (r.get('flags') or '') for r in cells.values())): break
            # all of the served bridge or nothing: a partly moved bridge is a new mix
            if any(r['accession'] != b['a'] and (dp not in cand or 'filing_read' in (r.get('flags') or '') or (r['accession'] in F and str(F[r['accession']]['p']) > str(b['p'])))
                   for dp, r in served.items()): break
            if 'interest_expense' in served and any(t.split('[')[0] == GROSS_INCURRED for _, t, _, _ in cand.get('interest_expense', {}).get('parts', ())) \
                    and incurred_refusal(served['interest_expense'], b['a'], F): break   # X213
            move, stays = {}, False
            for dp, r in served.items():
                c = cand.get(dp)
                # a cell that already cites this filing was read from this column by an earlier rule: it is of the bridge's vintage
                if c is None or r['accession'] == b['a']: continue
                changed = c['value'] is None or D(r['value']) != c['value']
                if changed and c['value'] is not None and not restates(dp, c): stays = True   # it cannot cite a column that prints it rounded
                move[dp] = (c, changed)
            if stays: break   # one vintage for every line of the bridge, or the year does not move
            before = {dp: D(r['value']) for dp, r in served.items()}
            after = dict(before)
            after.update({dp: c['value'] for dp, (c, _) in move.items()})
            if _bridge_worse(before, after): break
            for dp, (c, changed) in move.items():
                r = served[dp]; old = r['value']
                r.update(status=c['status'], value=c['value'], tags=c['tags'], accession=b['a'], column='comparative',
                         nodes='; '.join(f"{'-' if w < 0 else ''}{t}={v} [{loc}@{b['a']}]" for w, t, v, loc in c['parts']),
                         why=f"one vintage per bridge (decision 12): the FY+{k} 10-K {b['a']} restates the year's operating-income to pretax bridge; {dp} is read from that column"
                             + (f" (own filing {old})" if changed else '') + (f": {c['why']}" if c.get('why') else ''))
                extra = ['bridge_vintage'] + (['latest_print'] if changed else []) + (['definition_change'] if (cik, d) in restated_revenue else [])
                flags = [x for x in (r.get('flags') or '').split(';') if x]
                r['flags'] = ';'.join(flags + [x for x in extra if x not in flags])
            break
    return rows


def apply_amort_finer_print(rows, compfacts):
    """X116 (.88, MRK FY2018/2019/2023; ruling 15 'finer figure wins'): an amortization_of_intangibles cell served from a rounded
    note fact (note_only; the fact rounds to 10^8 or coarser: '$2.9 billion') yields to the CF face figure of the latest later
    10-K that presents the year (FY+2, else FY+1), when THAT filing proves its own amortization from the same CF element
    (amort_by_note_equality: the generic 'Amortization' add-back equals its intangible note) and its comparative column carries
    exactly one value of that element for the year, within 20% of the rounded note (MRK FY2018 2,900 -> 3,103; FY2019 2,000 ->
    1,695, recast for the Organon spin-off). Flags finer_print;latest_print; the node cites the later filing's line."""
    dp = 'amortization_of_intangibles'
    own = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] == dp and (r.get('column') or 'own') == 'own': own[r.get('cik')].append(r)
    for cik, lst in own.items():
        for r in lst:
            if r.get('status') != 'mapped' or 'note_only' not in (r.get('flags') or '') or r.get('value') in (None, ''): continue
            v = D(r['value'])
            if v <= 0 or v % (10 ** 8): continue
            pe = date.fromisoformat(str(r['period_end']))
            for k in (2, 1):
                b = next((x for x in lst if abs((date.fromisoformat(str(x['period_end'])) - pe).days - 365 * k) <= 45), None)
                if b is None or b.get('status') != 'mapped' or 'amort_by_note_equality' not in (b.get('flags') or ''): continue
                m = re.match(r'(\w+)=(-?[\d.]+) \[(R\d+\.htm:\d+)\]', b.get('nodes') or '')
                if not m: continue
                tag, loc = m.group(1), m.group(3)
                vals = {D(x) for t, q, x, dd in standard_inputs._facts(compfacts.get(b['accession']), 4) if t == tag and q == '4' and dd == str(r['period_end'])}
                if len(vals) != 1: continue
                nv = abs(next(iter(vals)))
                if nv == v or abs(nv - v) > v / 5: break
                r.update(value=nv, tags=tag, accession=b['accession'], column='comparative', nodes=f"{tag}={next(iter(vals))} [{loc}@{b['accession']}]",
                         why=f"finer figure wins (ruling 15): the own filing states intangible amortization only as the rounded note fact {v}; the FY+{k} 10-K "
                             f"{b['accession']} prints the year on its CF face line {tag} ({loc}), the line it proves against its own intangible note")
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'finer_print', 'latest_print') if x)
                break
    return rows


def apply_polarity(rows):
    """Ruling 2026-11-14: every concept has one sign. An expense (or payment) read from a single element whose filer polarity
    is reversed (DIS InterestExpense -1,973; V InterestIncomeExpenseNet printed 'Interest expense') is normalised to the
    concept's sign; the flip is recorded in flags (polarity_flip) and the why. Component sums keep their computed sign."""
    for r in rows:
        p = POLARITY.get(r['data_point'])
        v = r.get('value')
        if not p or p['normalise'] != 'Y' or v is None or r['status'] != 'mapped': continue
        if p['sign'] == '+' and D(v) < 0:
            r['value'] = -D(v)
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'polarity_flip') if x)
            r['why'] = (r.get('why') or '') + f"; polarity: the filer reports {v} on an element of the opposite sign; {r['data_point']} is positive (rules/polarity.csv), value normalised"
    return rows
EXT = {'ap': {}, 'ar': {}, 'cf': {}, 'pz': {}, 'lt': {}, 'cor': {}, 'gp': {}}   # derived from the standard extract (tools/standard_inputs.py); the side files below stay the fallback
def fill_printed_zero_and_comparative(rows, td):
    """Rulings 2026-11-14 (Dhairya). (a) A line printed on the own face with a dash or zero is served as 0, flag printed_zero
    with its R:line (EXT['pz'] = standard_inputs.printed_zero over the extract's zlines: the line is on the face, no own-period fact
    exists in any dimension, the line has values in other columns); a line absent from the face stays not_presented. (b) A value the
    next 10-K prints in its comparative column fills a cell the own filing does not present: column=comparative, that filing's accession
    and R page (EXT['cf'] = standard_inputs.comparative_fill over the extract's cvals; total_debt from total_debt's comparative column)."""
    pz = dict(EXT.get('pz', {}))
    cf = {}
    for (own_a, dp), c in EXT.get('cf', {}).items():   # loc = where the later filing itself resolved the data point
        if any(x['accession'] == c['accession'] and x['data_point'] == dp and 'fallback_label_rejected' in (x.get('flags') or '').split(';') for x in rows): continue   # X145: the later filing's fallback line is a mistag; its comparative column is the same line
        nodes_loc = next((x.get('nodes') or '' for x in rows if x['accession'] == c['accession'] and x['data_point'] == dp), '')
        m = re.search(r'\[(R[^\]]*|NOTE|BSP|BS parenthetical[^\]]*)\]', nodes_loc)
        cf[(own_a, dp)] = dict(c, loc=c.get('loc') or (m.group(1) if m else 'NOTE'))   # a FY-2 instant is not on the balance-sheet line the later filing resolves
    nxt = {}
    by = collections.defaultdict(list)
    for (a, col), t in td.items():
        if col == 'comparative': by[t['ticker']].append(t)
    for r in rows:
        k = (r['accession'], r['data_point'])
        # a combined own working-capital line yields to the pure element a later 10-K prints for the year (TSLA FY2015-16 'Inventories and operating lease vehicles'; standard_inputs.WC_PURE)
        if r['status'] == 'combined' and k in cf and (r.get('column') or 'own') == 'own': r['status'] = 'not_presented'
        if r['status'] == 'no_role' and r['data_point'] in standard_inputs.NO_ROLE_YIELDS_TO and k in cf and (r.get('column') or 'own') == 'own': r['status'] = 'not_presented'
        if r['status'] == 'derived' and r['data_point'] in standard_inputs.DERIVED_YIELDS_TO and k in cf and (r.get('column') or 'own') == 'own':   # printed beats derived (SPGI FY2014, BA CI FY2018-19)
            r['status'] = 'not_presented'
            r['flags'] = ';'.join(x for x in (r.get('flags') or '').split(';') if x and x not in ('ci_parent_derived', 'derived_issued_less_treasury', 'equity_parent_derived'))
        if r['status'] != 'not_presented': continue
        if k in pz and not (pz[k].get('stmt') == 'EQ' and k in cf and D(cf[k]['value']) != 0):   # an equity-statement dash yields to a later 10-K's printed value (MU FY2021 DPS 0.10)
            z = pz[k]
            r.update(status='mapped', value=D(0), tags=z['tag'], nodes=f"{z['tag']}=0 [{z['r_line']}]",
                     why=f"the own face prints '{z['label']}' with a dash or zero for this period (ruling 2026-11-14: printed dash = 0)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'printed_zero') if x)
        elif k in cf:
            c = cf[k]; v = D(c['value'])
            r.update(status='mapped', value=v, tags=c['tag'], accession=c['accession'], column='comparative',
                     nodes=f"{c['tag']}={c['value']} [{c['loc']} of {c['accession']}, {c.get('window') or 'FY-1'} column]",
                     why=f"the own filing does not present the line; a later 10-K prints it in its {c.get('window') or 'FY-1'} column (rulings 2026-11-14: comparative fill from the latest face-eligible filing)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'comparative_fill', 'printed_zero' if v == 0 else '') if x)
        elif r['data_point'] == 'total_debt':
            t = next((t for t in by.get(r['ticker'], []) if t['period_end'] == r['period_end'] and t['status'] in ('mapped', 'component_sum')), None)
            if t:
                r.update(status=t['status'], value=D(t['value']), tags=t['tags'], accession=t['accession'], column='comparative', nodes=t['parts'] + f" [comparative column of {t['accession']}]",
                         why='total_debt rule on the next 10-K comparative column (the own filing presents no debt line; ruling 2026-11-14)')
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'comparative_fill', 'printed_zero' if D(t['value']) == 0 else '', *total_debt.perimeter_flags(t.get('flags'))) if x)
    return rows
COR_MX_LB = re.compile(r'(?i)^(total )?costs? of (revenues?|sales|goods sold|goods and services sold)$')
COR_ANY_LB = re.compile(r'(?i)\bcosts? of (revenues?|sales|goods)')
AP_RELATED = re.compile(r'^(AccountsPayableRelatedPartiesCurrent|DueToRelatedPartiesCurrent)$')
AR_RELATED = re.compile(r'^(DueFromRelatedPartiesCurrent|DueFromRelatedParties|DueFromAffiliateCurrent|AccountsReceivableRelatedPartiesCurrent|RelatedPartyTransactionDueFromToRelatedPartyCurrent|NotesAndLoansReceivableRelatedPartiesCurrent)$')
def apply_ar_related(rows, filings):
    """Ruling 2026-11-14 (AR mirrors AP): accounts_receivable = the trade line + a current face line whose own label names a
    receivable from related parties or affiliates (COP, PSX, TMUS, DE, AMD 2020-22), flag ar_related_sum; member splits
    (EXT['ar'] = standard_inputs.related_splits: COP 2023-24, GEV, DELL 2024). A mixed line ('Prepayment and receivables', AMD 2017-19), an 'other receivables
    (including related parties)' line (SCCO) and 'Due from related party' without 'receivable' (DELL) are not added."""
    split = dict(EXT.get('ar', {}))
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'accounts_receivable': continue
        a = r['accession']
        if a in split and r['status'] in ('mapped', 'not_presented'):   # member-only face lines leave the row not_presented (GEV, DELL 2024)
            s = split[a]; n, rel = D(s['nonrelated']), D(s['related'])
            r.update(status='component_sum', value=n + rel, tags=f"{s['tag']}+{s['tag']}",
                     nodes=f"{s['tag']}[RelatedPartyTransactionsByRelatedParty=NonrelatedParty]={n} [face line]; {s['tag']}[RelatedPartyTransactionsByRelatedParty=RelatedParty]={rel} [face line]",
                     why='the face prints receivables from third parties and from related parties on two lines (RelatedPartyTransactionsByRelatedPartyAxis members): sum (ruling 2026-11-14)')
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'ar_related_sum') if x)
            continue
        if a not in F or r['status'] != 'mapped' or r['value'] is None: continue
        L, _ = parse(F[a])
        rel = [l for l in face(L, 'BS') if l['val'] and AR_RELATED.match(l['tag']) and re.search(r'(?i)receivable', l['lb'] or '') and re.search(r'(?i)related part|affiliate', l['lb'] or '') and not re.search(r'(?i)prepay|other|noncurrent|long-term', l['lb'] or '')]
        if rel:
            l = rel[0]
            r['nodes'] = (r.get('nodes') or '').split(' | why')[0] + f"; {l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]"
            r.update(status='component_sum', value=D(r['value']) + l['val'], tags=(r.get('tags') or '') + '+' + l['tag'],
                     why=f"accounts receivable = the trade line plus '{l['lb']}' (ruling 2026-11-14: AR mirrors AP)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'ar_related_sum') if x)
    return rows
PERSONNEL_LB = re.compile(r'(?i)^(personnel|salaries|compensation and benefits|employee compensation)')


DP_REF = re.compile(r'^(-?)(revenue|cost_of_revenue|gross_profit|operating_income|operating_expenses)(?: (\w+))?=(-?[\d.]+)$')
PART = re.compile(r'^(-?)([A-Za-z_]\w*)(\[[\w;=-]+\])?(?:=(-?[\d.]+))?$')
LOC_R = re.compile(r'^(?:(?:BS|IS|CF) )?R(\d+)(?:\.htm)?(?::(\d+))?\b')
ACC = re.compile(r'\b(\d{10}-\d{2}-\d{6})\b')
NODE_GRAMMAR = re.compile(r'^-?\w+(\[\w+=[\w-]+\])?(=-?[\d.]+)? \[(R\d+\.htm(:\d+)?|NOTE|SE|BSP)(@\d{10}-\d{2}-\d{6})?\]$')


def _split_parts(s):
    """'; '-separated parts, never splitting inside [...] (lease reasons carry '; ' inside their bracket)."""
    out, depth, cur = [], 0, ''
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '[': depth += 1
        elif ch == ']': depth -= 1
        if depth == 0 and s.startswith('; ', i):
            out.append(cur); cur = ''; i += 2; continue
        cur += ch; i += 1
    if cur: out.append(cur)
    return out


def normalize_nodes(rows, filings):
    """Every node in one grammar (Dhairya 2026-11-14): part := [-]Tag[Axis=Member][=value] [LOC]; LOC := Rn.htm[:line] | NOTE | SE | BSP,
    optionally @ACC when the figure comes from another filing than the row's own (comparative fills); parts joined by '; '. SE = the
    statement of equity, BSP = the balance-sheet parenthetical. A part names a value whenever the row has one; reason rows (combined,
    not_presented) keep the line and may carry no value. A gross profit derived from other cells lists those cells' parts, signed.
    Everything else a builder wrote inside a location bracket moves to why."""
    F = {f['a']: f for f in filings}
    cell = {(r.get('ticker'), str(r.get('period_end')), r['data_point']): r for r in rows}
    def loc_of(text, row_acc, tag):
        acc = ACC.findall(text); m = LOC_R.match(text.strip())
        # a figure read from another filing's column (comparative fill: 'of ACC, FY-1 column', 'comparative column of ACC') names it;
        # the row's own 10-K ('own 10-K ACC') does not
        ext = next((a for a in acc if a != row_acc or re.search(r'(?:of|column of) ' + a, text)), None)
        if m: loc = f"R{m.group(1)}.htm" + (f":{m.group(2)}" if m.group(2) else '')
        elif text.strip().startswith('BS parenthetical') or text.strip().startswith('BSP'): loc = 'BSP'
        elif text.strip().startswith('NOTE'): loc = 'NOTE'
        elif text.strip() == 'SE': loc = 'SE'
        else:
            ps = face_positions(F.get(ext or row_acc), tag)
            loc = f"R{ps[0]['rep']}.htm:{ps[0]['ln']}" if ps else 'NOTE'
        rest = text.strip()
        rest = re.sub(r'^(?:(?:BS|IS|CF) )?R\d+(?:\.htm)?(?::\d+)?|^BS parenthetical( / NOTE)?|^BSP|^NOTE|^SE$', '', rest).strip(' ,')
        return loc + (f"@{ext}" if ext else ''), rest
    def norm(r, depth=0):
        raw = (r.get('nodes') or '').split(' | why')[0]
        if not raw: return '', []
        out, prose = [], []
        for p in _split_parts(raw):
            p = p.strip()
            m_ = re.match(r'^(-?\w+(?:\[[\w;=-]+\])?(?: \w+)?(?:=-?[\d.]+)?)\s*(?:\[([^\]]*)\])?\s*(?:\[comparative column of (\d{10}-\d{2}-\d{6})\])?$', p)
            head, inside, comp = (m_.group(1), m_.group(2) or '', m_.group(3)) if m_ else (p, '', None)
            d = DP_REF.match(head)
            if d and depth == 0:
                ref = cell.get((r.get('ticker'), str(r.get('period_end')), d.group(2)))
                sub_parts = norm(ref, 1)[0].split('; ') if ref is not None and ref.get('nodes') else []
                if sub_parts and sub_parts != ['']:
                    for q in sub_parts:
                        neg = q.startswith('-')
                        out.append((q[1:] if neg else '-' + q) if d.group(1) == '-' else q)
                    continue
                head = f"{d.group(1)}{d.group(3) or d.group(2)}={d.group(4)}"
            m = PART.match(head)
            if not m:
                prose.append(p); continue
            sign, tag, mem, val = m.groups()
            if val is None and r.get('value') not in (None, '') and len(_split_parts(raw)) == 1 and r.get('status') in ('mapped', 'component_sum', 'derived'):
                val = str(r['value'])
            text = inside + (f' of {comp}' if comp else '')
            loc, rest = loc_of(text, r.get('accession'), tag)
            if rest and not re.fullmatch(r'(?:of )?\d{10}-\d{2}-\d{6}(?:, FY-\d column)?|FY-\d column|own 10-K \d{10}-\d{2}-\d{6}', rest): prose.append(f"{tag}: {rest}")
            out.append(f"{sign}{tag}{mem or ''}{'=' + val if val is not None else ''} [{loc}]")
        # a comparative row's figures all come from the same later filing: every part names it (QCOM: one trailing 'comparative column of')
        accs = {m_.group(1) for q in out for m_ in [re.search(r'@(\d{10}-\d{2}-\d{6})\]$', q)] if m_}
        if len(accs) == 1 and r.get('column') == 'comparative':
            a_ = accs.pop(); out = [q if '@' in q else q[:-1] + f'@{a_}]' for q in out]
        return '; '.join(out), prose
    bad = 0
    for r in rows:
        n, prose = norm(r)
        if not n and not (r.get('nodes') or ''): continue
        if prose: r['why'] = ((r.get('why') or '') + ' | node notes: ' + '; '.join(prose)).strip(' |')
        r['nodes'] = n
        if n and not all(NODE_GRAMMAR.match(q) for q in n.split('; ')): bad += 1
    return bad


CI_PARENT_LB = re.compile(r'(?i)comprehensive (income|earnings|\(loss\) income|income \(loss\)|loss)\b.*\battributable to (?!.*\b(non-?controlling|minority|redeemable)\b)')
NCI_IN_TAG = re.compile(r'Noncontrolling|MinorityInterest|IncludingPortion')


PARENT_SEG = re.compile(r'^(EquityComponents=Parent|ConsolidatedEntities=ParentCompany);$')


CI_INCL = 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest'


def apply_ci_parent(rows, clines, notefacts, memberfacts=None):
    """Ruling 2026-11-14 (PM): 'parent figure not printed' is false when the CI statement prints the parent line: the element
    ComprehensiveIncomeNetOfTax, or a line whose label reads 'attributable to <company>' / '<ticker>' (PM: 'Comprehensive earnings
    attributable to PMI'), with an undimensioned own-period fact. The parent line is served; the reason is never given then."""
    for r in rows:
        if r['data_point'] != 'comprehensive_income' or r['status'] not in ('combined', 'not_presented', 'no_role') or r.get('column', 'own') != 'own': continue
        und = standard_inputs._undim(notefacts, r['accession'])
        cand = []
        for t, rep, ln, lb in standard_inputs._facts(clines.get(r['accession']), 4):
            if NCI_IN_TAG.search(t): continue
            if t == 'ComprehensiveIncomeNetOfTax' or CI_PARENT_LB.search(lb or ''):
                v = und.get((t, 4)); seg = ''
                if v is None:   # WFC FY2021: the parent line's fact carries only parent-scoped members, all equal (19,652)
                    pv = {(sg, D(x)) for t_, q, x, sg in standard_inputs._facts((memberfacts or {}).get(r['accession']), 4) if t_ == t and int(q) == 4 and PARENT_SEG.match(sg)}
                    if pv and len({x for _, x in pv}) == 1: seg, v = sorted(pv)[0][0].rstrip(';'), next(iter(pv))[1]
                if v is not None: cand.append((t != 'ComprehensiveIncomeNetOfTax', int(rep), int(ln), t, lb, v, seg))
        if not cand:
            # Ritwik draw 2026-11-16 (BA FY2015-17): the CI statement prints the total including NCI and the NCI line, not the parent:
            # parent = total including NCI - NCI, same statement and column (ruling C2, derived_not_printed). BA FY2018 checks:
            # 11,729 - (-21) = 11,750, the parent line the FY2020 10-K prints for 2018
            cl = {t: (rep, ln, lb) for t, rep, ln, lb in standard_inputs._facts(clines.get(r['accession']), 4)}
            inc, nci = CI_INCL, 'ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest'
            if inc in cl and nci in cl and und.get((inc, 4)) is not None and und.get((nci, 4)) is not None:
                vi, vn = D(standard_inputs._plain(und[(inc, 4)])), D(standard_inputs._plain(und[(nci, 4)]))
                (ri, li, lbi), (rn, ln_, lbn) = cl[inc], cl[nci]
                r.update(status='derived', value=vi - vn, tags=f'{inc}-{nci}',
                         nodes=f"{inc}={standard_inputs._plain(vi)} [R{ri}.htm:{li}]; -{nci}={standard_inputs._plain(vn)} [R{rn}.htm:{ln_}]",
                         why=f"the CI statement prints '{lbi}' and '{lbn}' but not the parent line: parent = total including NCI - NCI (ruling C2, derived_not_printed)")
                r['flags'] = ';'.join(x for x in (r.get('flags', '').replace('ci_incl_nci', ''), 'ci_parent_derived') if x).replace(';;', ';').strip(';')
            continue
        _, rep, ln, t, lb, v, seg = sorted(cand)[0]
        r.update(status='mapped', value=D(standard_inputs._plain(v)), tags=t, nodes=f"{t}{'[' + seg + ']' if seg else ''}={standard_inputs._plain(v)} [R{rep}.htm:{ln}]",
                 why=f"CI statement prints the parent line '{lb}' (R{rep}.htm:{ln}) (ruling 2026-11-14: a line attributable to the company is the parent figure)")
        r['flags'] = ';'.join(x for x in (r.get('flags', '').replace('ci_incl_nci', ''), 'ci_parent_line') if x).replace(';;', ';').strip(';')
    return rows


CAPTION_CHILDREN = frozenset({'CommitmentsAndContingencies'})   # a statement caption the filer never gives a value (X150)


def finalize_calc(chk, accession, compfacts):
    """Ruling 2026-11-14: never sum an incomplete group. A calc child with no value in this column is MISSING when the filing tags it in
    another column (RTX FY2019: Liabilities 2018 tagged, 2019 printed but untagged): the check is 'skipped: child missing (...)'. A child
    the filing tags in no column (CommitmentsAndContingencies, a caption) is not printed with a value, and a group that foots without the
    child shows it as a dash: in both cases the check stands."""
    tagged = {x[0] for x in standard_inputs._facts(compfacts.get(accession), 4)}
    out = []
    for c in (chk or '').split(';'):
        m = re.match(r'^(calc \w+): (ok|FAIL) \[no value: ([\w+]+)\]$', c)
        if not m: out.append(c); continue
        # X150: a child with no consolidated value in this column that is not a caption (PCAR's segment-only 'Total Liabilities', ARES
        # temporary equity tagged only with a member) leaves the group incomplete as well: the identity is skipped, never a FAIL that
        # quarantines the filing. Only a caption (CommitmentsAndContingencies) is a dash, so its group's check stands.
        miss = [t for t in m.group(3).split('+') if t in tagged or t not in CAPTION_CHILDREN]
        # a group that foots without the child shows the child as a printed dash (= 0, ruling 2026-11-14: ABT disposal-group
        # liabilities, TSLA temporary equity after conversion); a group that fails with it missing is incomplete, never judged
        out.append(f"{m.group(1)}: skipped: child missing ({'+'.join(miss)})" if miss and m.group(2) == 'FAIL' else f"{m.group(1)}: {m.group(2)}")
    return ';'.join(out)


def face_positions(f, tag):
    """The IS/BS/CF face lines of `f` with this tag, in face order (value or not): their (report, line) are the node location."""
    if not f: return []
    L, _ = parse(f)
    return [l for st in ('IS', 'BS', 'CF') for l in face(L, st) if l['tag'] == tag]


def apply_expenses_by_nature(rows, filings):
    """Dhairya ruling 2026-11-14 (c): an IS that classifies operating expenses by nature (a personnel line spanning functions,
    BKNG: marketing, sales and other, personnel, G&A) and prints no SG&A line has no SG&A: not_presented, expenses_by_nature.
    SG&A is never built from parts that mix functions."""
    nat = {}
    for f in filings:
        L, _ = parse(f)
        isf = [l for l in face(L, 'IS') if l['val'] is not None]
        tags = {l['tag'] for l in isf}
        per = next((l for l in isf if l['tag'] == 'LaborAndRelatedExpense' or PERSONNEL_LB.search(l['lb'] or '')), None)
        if per and not any(t.startswith('SellingGeneralAndAdministrativeExpense') for t in tags):
            nat[f['a']] = per
    for r in rows:
        p = nat.get(r['accession'])
        if p is not None and r['data_point'] == 'sga_expense' and r.get('column', 'own') != 'comparative':
            r.update(status='not_presented', value=None, tags='', nodes=f"{p['tag']}={p['val']} [R{p['rep']}:{p['ln']}]",
                     why=f"the IS classifies operating expenses by nature ('{p['lb']}' spans functions) and prints no SG&A line: SG&A is not built from parts (ruling 2026-11-14 c)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'expenses_by_nature') if x)
    return rows


IE_PART_LB = re.compile(r'(?i)^interest expense,? (of|excluding) (.+?)\s*$')


def apply_complement_interest(rows, filings, memberfacts):
    """Ruling 2026-11-14 (Dhairya, CAT): consolidated gross interest expense includes the finance arm's interest even where it sits in
    operating costs. The income statement prints the two parts as 'Interest expense of Financial Products' and 'Interest expense
    excluding Financial Products' (lines, or ProductOrService members AllOtherExcluding<X> and <X> of one line): a part and its
    complement are exhaustive by their own names (member-sum ruling 4), so interest_expense is their sum (flag member_sum)."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'interest_expense' or r['accession'] not in F: continue
        isf = [l for l in face(parse(F[r['accession']])[0], 'IS') if not l['tag'].endswith('Abstract')]
        mem = {}
        for e in (memberfacts.get(r['accession']) or '').split('~'):
            x = e.split('|')
            if len(x) >= 4 and x[1] == '4':
                m = re.fullmatch(r'ProductOrService=(\w+);', x[3])
                if m: mem.setdefault(x[0], {})[m.group(1)] = D(x[2])
        parts = []
        lab = {l['ln']: IE_PART_LB.match((l['lb'] or '').strip()) for l in isf}
        of = [l for l in isf if lab[l['ln']] and lab[l['ln']].group(1).lower() == 'of']
        ex = [l for l in isf if lab[l['ln']] and lab[l['ln']].group(1).lower() == 'excluding']
        if len(of) == 1 and len(ex) == 1 and lab[of[0]['ln']].group(2).lower() == lab[ex[0]['ln']].group(2).lower():
            for l in (of[0], ex[0]):
                if l['val'] is not None: parts.append((l['tag'], l['val'], l))
                elif len(mem.get(l['tag'], {})) == 1:
                    (k, v), = mem[l['tag']].items(); parts.append((f"{l['tag']}[ProductOrService={k}]", v, l))
        else:
            for l in isf:
                d = mem.get(l['tag'], {})
                if l['val'] is None and re.match(r'^(InterestExpense\w*|InterestAndDebtExpense)$', l['tag']) and len(d) == 2:
                    a_, b_ = sorted(d)
                    if a_ == f'AllOtherExcluding{b_}' or b_ == f'AllOtherExcluding{a_}':
                        parts = [(f"{l['tag']}[ProductOrService={k}]", v, l) for k, v in sorted(d.items())]
        if len(parts) != 2: continue
        r.update(status='component_sum', value=sum(v for _, v, _ in parts), tags='+'.join(t.split('[')[0] for t, _, _ in parts),
                 nodes='; '.join(f"{t}={v} [R{l['rep']}.htm:{l['ln']}]" for t, v, l in parts),
                 why="consolidated gross interest expense: the finance arm's part and its complement as printed (ruling 2026-11-14, CAT: Financial Products interest is interest expense although it sits in operating costs)")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'member_sum') if x)
    return rows


TAX_JUR = ('IncomeTaxPaidFederalAfterRefundReceived', 'IncomeTaxPaidStateAndLocalAfterRefundReceived', 'IncomeTaxPaidForeignAfterRefundReceived')


def apply_cash_paid_taxes(rows, filings, notefacts):
    """cash_paid_for_income_taxes (false-reason sweep 2026-11-15, UNP FY2025): the CF supplemental section prints taxes paid by
    jurisdiction only, federal + state and local + foreign (the ASU 2023-09 split, complete by its own definition): their sum.
    Sign: a filer that prints the 'Cash paid during the year for:' amounts in parentheses has its parentheses proven as presentation
    when the same section's interest-paid line is printed negative through a negated label while stored as the positive
    payment (UNP: '(1,311)' printed, InterestPaidNet 1,311 with a negated label; its tax lines print '(543)' stored -543); then the taxes-paid figure is a payment and is served positive (flag
    polarity_flip). Without that proof a negative stays (a net refund is negative: AMD FY2018)."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'cash_paid_for_income_taxes' or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        cf = [l for l in face(parse(F[r['accession']])[0], 'CF') if l['val'] is not None]
        ip = next((l for l in cf if l['tag'] == 'InterestPaidNet'), None)
        proven = ip is not None and ip['neg'] and ip['val'] > 0   # printed in parentheses through a negated label, stored as the positive payment
        jur = [l for l in cf if l['tag'] in TAX_JUR]
        if r['status'] == 'not_presented' and len({l['tag'] for l in jur}) == 3 and len(jur) == 3:
            neg = all(l['val'] <= 0 for l in jur) and proven
            v = sum((l['val'] for l in jur), D(0))
            r.update(status='component_sum', value=-v if neg else v, tags='+'.join(l['tag'] for l in jur), r_page=f"R{jur[0]['rep']}.htm",
                     nodes='; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in jur),
                     why='the CF supplemental section prints income taxes paid by jurisdiction only (federal + state and local + foreign, a complete split): their sum'
                         + ('; the section prints payments in parentheses (its interest paid is printed (1,311) through a negated label and stored positive), so the sum is served positive' if neg else ''))
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'tax_jurisdiction_sum', 'polarity_flip' if neg else '') if x)
        elif r['status'] == 'mapped' and r.get('value') is not None and D(r['value']) < 0 and proven:
            t = (r.get('tags') or '').split('+')[0]
            if any(l['tag'] == t and l['val'] == D(r['value']) for l in cf):
                r['value'] = -D(r['value'])
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'polarity_flip') if x)
                r['why'] = (r.get('why') or '') + '; the CF section prints payments in parentheses (its interest paid is printed in parentheses through a negated label and stored positive): served as the payment'
    return rows


RPART = re.compile(r'^(-?)(\w+)=(-?[\d.]+) \[(R\d+(?:\.htm)?:\d+|NOTE|SE|BSP)\]$')
COMB_NOVAL = re.compile(r'^(-?)(\w+)() \[(R\d+(?:\.htm)?:\d+)\]$')   # same groups as RPART: sign, tag, (no value), location
NOTE_NATURED = {'sbc', 'cash_paid_for_income_taxes', 'cash_paid_for_interest'}   # data points whose own cells are note facts by nature (§AG)
REPLAY_SKIP = {'gross_profit', 'total_debt'}   # gross profit is derived (ruling C1), total_debt has its own comparative column


def replay_fill(rows, compfacts, instant_dps):
    """Founder decision 2026-11-16 (every shown cell a proven value) and the GEV final draw (Ritwik, 2026-11-15): a year the own filing
    does not present, printed by a later 10-K's comparative column, is filled from that column even when the later 10-K's own cell is a
    sum of several printed lines (GEV FY2022 opex = 'Total costs and expenses' - cost of sales; other income = band lines). The later
    cell's parts are re-read at the earlier column: every part must have exactly one undimensioned fact at that date, each part keeps
    the coefficient (+1 / -1) that reproduces the later cell's own value, and member, comparative or prose parts are not replayed.
    Instants fill from FY-1 only (a balance sheet prints two columns), flows from FY-1 then FY-2."""
    by = collections.defaultdict(list)
    for r in rows:
        if (r.get('column') or 'own') == 'own' and r.get('cik'): by[(r['cik'], r['data_point'])].append(r)
    for r in rows:
        dp = r['data_point']
        if r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or dp in REPLAY_SKIP or not r.get('cik'): continue
        q = 0 if dp in INSTANT_DPS or dp in instant_dps else 4
        pe = date.fromisoformat(str(r['period_end']))
        for k, w in ((1, 'FY-1'), (2, 'FY-2'))[:1 if q == 0 else 2]:
            b = next((x for x in by[(r['cik'], dp)] if abs((date.fromisoformat(str(x['period_end'])) - pe).days - 365 * k) <= 45 and x['status'] in ('mapped', 'component_sum', 'combined')), None)
            if b is None: continue
            if b['status'] == 'combined':
                # the later 10-K's cell is a combined line (GEV 'Interest and other financial charges, net'): the same line in the earlier
                # column is the same reason, not 'no 10-K covers this year'; its value is cited for the split (founder decision 2026-11-16)
                p0 = _split_parts(b.get('nodes') or '')[0] if b.get('nodes') else ''
                m = RPART.match(p0) or COMB_NOVAL.match(p0)
                vals = {D(v) for t, qq, v, dd in standard_inputs._facts(compfacts.get(b['accession']), 4) if m and t == m.group(2) and int(qq) == q and dd == str(r['period_end'])}
                if m and (len(vals) == 1 or (m.re is COMB_NOVAL and q == 0 and k == 1)):   # a valueless bundled line (GEV AP) is on both balance-sheet columns
                    vv_ = f"={vals.pop()}" if vals else ''
                    r.update(status='combined', value=None, accession=b['accession'], column='comparative', tags=m.group(2),
                             nodes=f"{m.group(2)}{vv_} [{re.sub(r'^R(\d+):', r'R\1.htm:', m.group(4))}@{b['accession']}]",
                             why=f"the later 10-K {b['accession']} prints the year in its {w} column on the combined line it uses for its own year: " + (b.get('why') or ''))
                    r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'comparative_fill', 'structure_replay') if x)
                    break
                continue
            if b.get('value') in (None, ''): continue
            parts = [RPART.match(p) for p in _split_parts(b.get('nodes') or '')]
            if not parts or not all(parts): continue
            if dp not in standard_inputs.NOTE_FILL_OK and dp not in NOTE_NATURED and not any(m.group(4).startswith('R') for m in parts): continue
            if dp == 'interest_income' and any(m.group(2) in standard_inputs.WIDER_THAN_INTEREST for m in parts): continue   # wider than interest (label_beyond)
            cv = []
            for m in parts:
                vals = {D(v) for t, qq, v, dd in standard_inputs._facts(compfacts.get(b['accession']), 4) if t == m.group(2) and int(qq) == q and dd == str(r['period_end'])}
                if len(vals) != 1: break
                cv.append(vals.pop())
            else:
                own_v = [D(m.group(3)) for m in parts]
                signs = [s for s in itertools.product((1, -1), repeat=len(parts)) if sum(c * v for c, v in zip(s, own_v)) == D(b['value'])] if len(parts) <= 8 else []
                if len({tuple(s) for s in signs}) != 1:
                    pref = [s for s in signs if all((c == -1) == (m.group(1) == '-') for c, m in zip(s, parts))]
                    if len(pref) != 1: continue
                    signs = pref
                s = signs[0]
                val = sum((c * v for c, v in zip(s, cv)), D(0))
                loc = lambda m: re.sub(r'^R(\d+):', r'R\1.htm:', m.group(4))
                r.update(status='mapped' if len(parts) == 1 else 'component_sum', value=val, accession=b['accession'], column='comparative',
                         tags='+'.join(m.group(2) for m in parts),
                         nodes='; '.join(f"{'-' if c == -1 else ''}{m.group(2)}={v} [{loc(m)}@{b['accession']}]" for c, m, v in zip(s, parts, cv)),
                         why=f"the own filing does not present the year; the later 10-K {b['accession']} prints it in its {w} column: the parts of that 10-K's own cell ({b.get('tags') or ''}) read at this column (founder decision 2026-11-16)")
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'comparative_fill', 'structure_replay') if x)
                break
    return rows


AP_BUNDLED_TAG = re.compile(r'^(AccountsPayableAndOtherAccruedLiabilities\w*|AccountsPayableAndAccruedLiabilities\w*)$')


def apply_bundled_ap(rows, filings):
    """Dhairya 2026-11-15 (GEV): a balance-sheet line that prints accounts payable together with other payables ('Accounts payable and
    equipment project payables', AccountsPayableAndOtherAccruedLiabilitiesCurrent) is combined, never 'no line' (founder decision
    2026-11-16: combined lines are split from the note where it gives the parts)."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'accounts_payable' or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        l = next((l for l in face(parse(F[r['accession']])[0], 'BS') if AP_BUNDLED_TAG.match(l['tag']) or re.match(r'(?i)^(trade )?accounts payable and (?!accrued expenses$)', (l['lb'] or '').strip())), None)
        if l is None: continue
        r.update(status='combined', value=None, tags=l['tag'], nodes=f"{l['tag']}{'=' + str(l['val']) if l['val'] is not None else ''} [R{l['rep']}.htm:{l['ln']}]",
                 why=f"the balance sheet prints accounts payable only inside '{l['lb']}', which holds other payables too: combined (Dhairya 2026-11-15, GEV)")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'bundled_ap') if x)
    return rows


# pure interest elements: dividends and investment gains (InvestmentIncomeInterestAndDividend, InvestmentIncomeDividend,
# InvestmentIncomeNet: QCOM, NEM, CAT) are not interest and stay in other income
PURE_II = re.compile(r'^(InvestmentIncomeInterest|InterestIncomeOther|InterestIncomeOperating|InterestIncomeNonoperating|InterestIncome|InterestIncomeExpenseNet|InterestIncomeExpenseNonoperatingNet|InterestIncomeDueToEmploymentTaxRefund|InterestRevenueExpenseNet)$')
def _int_div_lines():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'interest_dividend_lines.csv')
    return {(r['accession'], r['element']) for r in csv.DictReader(open(p))} if os.path.exists(p) else set()


INT_DIV_LINES = _int_div_lines()
NET_II = re.compile(r'^(InterestIncomeExpense\w*Net|InterestRevenueExpenseNet)$')   # META 'Interest income, net': an interest part, never interest income


def is_interest_child(c, accession=''):
    """A calc child of an other-income line that is interest (expense, pure interest income, or interest-and-dividend income). Pure."""
    return bool(resolve_is.IE_TAG.match(c) or PURE_II.match(c) or c == 'InvestmentIncomeInterestAndDividend' or (accession, c) in INT_DIV_LINES)


def company_calc_kids(r, tag, F, by_cik=None, arcs_of=None):
    """X146: (children, accession) of `tag`'s calc breakdown in the company's other filing nearest the row's period (same cik), or
    ([], '') when no other filing breaks the element down. The element is the same line across the company's filings. `by_cik`
    (cik -> filings) and `arcs_of` (accession -> parsed arcs) are optional caches. Pure."""
    me = F[r['accession']]
    cik, pe = me.get('cik'), me.get('p') or ''
    if by_cik is None:
        by_cik = collections.defaultdict(list)
        for f in F.values(): by_cik[f.get('cik')].append(f)
    arcs_of = {} if arcs_of is None else arcs_of
    best = None
    for f in by_cik.get(cik, ()):
        a = f['a']
        if a == r['accession']: continue
        if a not in arcs_of: arcs_of[a] = parse(f)[1]
        kids = [(c, w) for g in arcs_of[a].get(tag, {}).values() for c, w in g]
        if not kids: continue
        try: gap = abs((date.fromisoformat(f.get('p') or '') - date.fromisoformat(pe)).days)
        except ValueError: continue
        if best is None or (gap, a) < best[0]: best = ((gap, a), kids)
    return (best[1], best[0][1]) if best else ([], '')


def apply_other_income_split(rows, filings, notefacts):
    """Dhairya ruling 2026-11-16 (PANW, BMY; founder decision: combined lines are split, not chosen): an other-income line whose own
    calc breakdown in the filing names interest income or interest expense with undimensioned values (PANW 'Other income, net' =
    InterestIncomeOther 363.5 + other; BMY 'Other (income)/expense, net' = InvestmentIncomeInterest 449 - InterestExpense 1,166 + other)
    serves other_income_expense_net as the line less those interest parts, every part cited; interest_income / interest_expense serve
    the same note amounts (their own rows). Without such a breakdown the line is served under the label rule."""
    F = {f['a']: f for f in filings}
    by_cik, arcs_of = collections.defaultdict(list), {}
    for f in filings: by_cik[f.get('cik')].append(f)
    by = {(x['accession'], x['data_point']): x for x in rows if (x.get('column') or 'own') == 'own'}
    for r in rows:
        if r['data_point'] != 'other_income_expense_net' or r['status'] not in ('mapped', 'combined') or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        ps = _split_parts(r.get('nodes') or '')
        m = re.match(r'^(\w+)=(-?[\d.]+) \[(R\d+(?:\.htm)?:\d+)\]$', ps[0]) if len(ps) == 1 else None
        if not m or D(m.group(2)) == 0: continue
        tag, lv = m.group(1), D(m.group(2))
        sg = D(r['value']) / lv if r.get('value') not in (None, '') else (D(1) if r['status'] == 'combined' else None)   # a combined line is cited at its own sign
        if sg not in (D(1), D(-1)): continue
        L, arcs = parse(F[r['accession']])
        notes = note_facts(notefacts.get(r['accession']))
        kids = [(c, w) for g in arcs.get(tag, {}).values() for c, w in g]
        src = ''
        if not kids:
            # X146 (.97, approver FAIL LLY 2026-11-29): the filing's own calc gives the line no breakdown (LLY FY2025 10-K 'Other-net,
            # (income) expense' NonoperatingIncomeExpense -571M, while the same filing tags InterestExpenseNonoperating 895M). The same
            # element's breakdown in the company's nearest other filing is the line's structure (LLY FY2024: NonoperatingIncomeExpense =
            # ... - InterestExpenseNonoperating + InvestmentIncomeInterest + ...)
            kids, src = company_calc_kids(r, tag, F, by_cik, arcs_of)
            # an interest child printed on this filing's own face is its own line here, not inside the other line: no borrowed structure
            if any(l['tag'] == c for l in L if l['st'] == 'IS' for c, _ in kids if is_interest_child(c, r['accession'])): kids, src = [], ''
        # Dhairya 2026-11-17 call 2: a line printed as interest and dividends income is interest income for the band (MSFT 'Interest and dividends
        # income', AAPL): the element InvestmentIncomeInterestAndDividend always; another element when the filing prints it so (rules/interest_dividend_lines.csv)
        named = [(c, w) for c, w in kids if is_interest_child(c, r['accession'])]
        ints = [(c, w, notes.get((c, 4))) for c, w in named if notes.get((c, 4)) is not None]
        if r['status'] == 'mapped' and named and len(ints) < len(named):
            # X146: a printed 'other' line whose calc children include interest is never served as printed. Without a fact in this filing
            # for every interest child its structure names, it cannot be split ex-interest: the cell stays open (no_role), never as_printed
            miss = [c for c, _ in named if notes.get((c, 4)) is None]
            r.update(status='no_role', value=None,
                     why=(r.get('why') or '') + f"; the line holds interest (its calc breakdown{' in ' + src if src else ' in the filing'} names "
                     + ', '.join(c for c, _ in named) + f") and this filing has no fact for {', '.join(miss)}: it cannot be served ex-interest, and is never served as printed (X146)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'interest_inside_unsplit') if x)
            continue
        if not ints or all(v == 0 for _, _, v in ints) or (src and len(ints) < len(named)): continue
        # X206 (population audit 2026-12-21, MAN FY2023 'Interest and other expenses, net' 49,900, weight -1 to pretax, served as
        # +163,800 for a true -4,400): the line's sign is its calc weight toward pretax, never the sign of the served or missing
        # value; an interest-expense part is a magnitude, whatever sign the filer tagged it with (MAN tags InterestExpense -79,700)
        b = resolve_is.band(L, arcs)
        if b:
            w_pt = resolve_is.weights(arcs, b[1]['tag'], {l['tag']: l for l in face(L, 'IS') if l['val'] is not None}).get(tag)
            if w_pt in (1, -1): sg = w_pt
        fs = {c: (-1 if v < 0 and resolve_is.IE_TAG.match(c) else 1) for c, _, v in ints}   # fact sign to magnitude
        val = sg * (lv - sum((w * fs[c] * v for c, w, v in ints), D(0)))
        r.update(status='component_sum', value=val, tags='+'.join([tag] + [c for c, _, _ in ints]),
                 nodes='; '.join([f"{'-' if sg < 0 else ''}{tag}={lv} [{re.sub(r'^R(\d+):', r'R\1.htm:', m.group(3))}]"] +
                                 [f"{'-' if -sg * w * fs[c] < 0 else ''}{c}={v} [NOTE]" for c, w, v in ints]),
                 why=(r.get('why') or '') + f"; the line holds interest (its calc breakdown{' in ' + src if src else ' in the filing'} names " + ', '.join(c for c, _, _ in ints) + "): other income is the line less the interest parts, served on their own data points (ruling 2026-11-16)")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'interest_split', 'company_calc' if src else '') if x)
        # the interest parts serve their own data points where those are still a reason (ruling: both from the same filing)
        for dp_, pick in (('interest_income', lambda c: PURE_II.match(c) and not NET_II.match(c)), ('interest_expense', lambda c: resolve_is.IE_TAG.match(c))):
            got = [(c, v) for c, w, v in ints if pick(c)]
            x = by.get((r['accession'], dp_))
            if len(got) == 1 and x is not None and x['status'] in ('not_presented', 'combined') and (x.get('column') or 'own') == 'own':
                c, v = got[0]
                x.update(status='mapped', value=abs(v), tags=c, nodes=f"{c}={v} [NOTE]",
                         why=f"the interest part of '{tag}' as its calc breakdown in the filing names it (ruling 2026-11-16: the combined line split)")
                x['flags'] = ';'.join(y for y in (x.get('flags', ''), 'interest_split') if y)
    return rows


_II_ELEMENT = lambda t: bool(t) and ((PURE_II.match(t) and not NET_II.match(t)) or t == 'InvestmentIncomeInterestAndDividend')


COMBINED_II_ELEMENTS = ('InterestAndOtherIncome', 'InterestAndOtherNet', 'InterestAndOtherIncomeExpenseNet', 'InterestAndDividendIncomeOperating')   # an element that names interest AND other: never proof of interest only


def apply_interest_split_step(rows, filings=(), notefacts=None):
    """X218 (Dhairya ruling 2026-12-25; consistent with X214, a pure source replaces a combined line, and the TKR ruling, other
    income is the non-interest lines between OI and pretax): registry order for other_income_expense_net. When the filing splits
    interest income out of the printed combined line (note or face) and pretax - OI + IE - II ties to that split, the formula
    step goes ahead of the printed combined line, badged INTEREST_SPLIT_BADGE; with no split the printed line stays, badged
    COMBINED_INTEREST_BADGE. Two inputs: (a) a line already split (flag interest_split): value unchanged, the badge names the
    step; (b) a line served or held whole as combined beside an interest_income cell the same filing serves from another element:
    served ex-interest (never over a reviewed filing read; never when interest expense is only a note fact, which would sit
    inside the line unsplit). For (b) the interest income must be inside the line: the line's label says interest or other (never
    'Gain on sale of business', HUM FY2015), and the face prints neither that element nor that amount (HUM FY2015/FY2021 'Investment
    income' is a revenue line; noncontrolling-interest lines aside); the filing's calculation linkbase reconciles it (X245); without the filing's face only a label naming interest is enough. Runs last: the badge is judged on
    the cells as served."""
    from scrooner_pipeline.mapper import cell_rules
    import resolve_is
    F = {f['a']: f for f in filings}
    by = {(r.get('ticker'), str(r.get('cik')), str(r['period_end']), r['data_point']): r for r in rows if (r.get('column') or 'own') == 'own'}
    for r in rows:
        if r['data_point'] != 'other_income_expense_net': continue
        flags = [x for x in (r.get('flags') or '').split(';') if x]
        # the earlier label of the combined step (reviewed reads carry it)
        flags = [cell_rules.COMBINED_INTEREST_BADGE if x == 'combined:interest income' else x for x in flags]
        r['flags'] = ';'.join(flags)
        if (r.get('column') or 'own') != 'own' or r['status'] not in ('mapped', 'component_sum', 'combined'): continue
        key = (r.get('ticker'), str(r.get('cik')), str(r['period_end']))
        pt, oi, ie, ii = (by.get(key + (k,)) for k in ('income_before_tax', 'operating_income', 'interest_expense', 'interest_income'))
        val = lambda x: D(x['value']) if x is not None and x.get('status') in ('mapped', 'component_sum') and x.get('value') not in (None, '') else None
        if val(pt) is None or val(oi) is None: continue
        iev = val(ie) if val(ie) is not None else (D(0) if ie is None or ie.get('status') == 'not_presented' else None)
        if iev is None: continue
        parts = _split_parts((r.get('nodes') or '').split(' | why')[0].strip())
        m = [re.match(r'^(-?)(\w+)=(-?[\d.]+) \[([^\]]+)\]$', p.strip()) for p in parts]
        if not m or not all(m): continue
        if 'interest_split' in flags:
            inc = [D(x.group(3)) for x in m[1:] if x.group(1) and _II_ELEMENT(x.group(2))]
            v = val(r)
            if len(inc) != 1 or not inc[0] or v is None: continue
            if abs(val(pt) - val(oi) + abs(iev) - abs(inc[0]) - v) > tol(val(pt), val(oi), iev, inc[0], v): continue
        else:
            label = _combined_line_label(r)
            if not (cell_rules.COMBINED_INTEREST_BADGE in flags or (r['status'] == 'combined' and cell_rules.names_interest(label))): continue
            if len(m) != 1 or 'filing_read' in flags or val(ii) is None or not val(ii): continue
            if ii.get('accession') != r['accession'] or pt.get('accession') != r['accession'] or oi.get('accession') != r['accession']: continue
            if val(ie) is not None and '[NOTE]' in (ie.get('nodes') or ''): continue
            line, ii_nodes = m[0], [re.match(r'^-?(\w+)(?:\[[^\]]*\])?=', p.strip()) for p in _split_parts((ii.get('nodes') or '').split(' | why')[0].strip())]
            if len(ii_nodes) != 1 or not ii_nodes[0] or not _II_ELEMENT(ii_nodes[0].group(1)) or ii_nodes[0].group(1) == line.group(2): continue
            fact = D(line.group(3))
            if notefacts:
                # Ritwik 2026-12-26 (WMS FY2026): the interest amount must be interest only. The same amount also tagged with a combined
                # 'interest and other' element (WMS 25,000,000 = InterestIncomeOther and InterestAndOtherIncome, a round note figure) is not shown
                # to be interest only: the printed line stays, badged combined
                nf = note_facts(notefacts.get(r['accession']))
                if any(nf.get((t, 4)) is not None and abs(D(str(nf[(t, 4)]))) == abs(val(ii)) for t in COMBINED_II_ELEMENTS): continue
            if not (cell_rules.names_interest(label) or re.search(r'(?i)\bother\b', label)): continue
            # X245: the same filing must print a breakdown that reconciles to the line, with this interest fact as one part
            el = ii_nodes[0].group(1)
            if not cell_rules.reconciling_breakdown(F.get(r['accession'], {}).get('iicalc'), fact, el, val(ii), tol, resolve_is.NCI_TAG.search):
                r['why'] = f"{r.get('why') or ''}; X245: interest income {el} is not split out: the filing has no breakdown reconciling it to the printed line"
                continue
            if r['accession'] in F:
                if any(l['tag'] == ii_nodes[0].group(1) or (l['val'] is not None and abs(l['val']) == abs(val(ii)) and not resolve_is.NCI_TAG.search(l['tag']))
                       for l in face(parse(F[r['accession']])[0], 'IS')): continue   # a noncontrolling-interest line is never that line (BCO FY2021)
            elif not cell_rules.names_interest(label): continue
            served = val(r)
            shown = served if served is not None else fact
            got = cell_rules.split_from_combined_line(val(pt), val(oi), iev, val(ii), shown, tol(val(pt), val(oi), iev, val(ii), shown))
            if got is None or (served is not None and got[1] != 1): continue   # a served line's sign is proven; the split never flips it
            v, sign = got
            signed = got[1] * shown
            sg = '' if signed == fact else '-'
            amt = abs(val(ii))
            ii_tag = ii_nodes[0].group(1)
            r.update(status='component_sum', value=v, tags=f"{line.group(2)}+{ii_tag}",
                     nodes=f"{sg}{line.group(2)}={line.group(3)} [{line.group(4)}]; -{ii_tag}={standard_inputs._plain(amt)} [NOTE]",
                     why=f"X218: '{label}' holds interest income, which this filing splits out ({ii_tag}); pretax - OI + IE - II ties to the line less that part (ruling 2026-12-25)")
        r['flags'] = ';'.join([x for x in flags if x != cell_rules.COMBINED_INTEREST_BADGE and not x.startswith('derived:')] + [cell_rules.INTEREST_SPLIT_BADGE])
    return rows


def apply_revenue_line_step(rows, filings):
    """X250 (2026-12-26, CACC FY2015 'Other Income' 46.6 inside 'Total revenue' 825.3): a line in the revenue section or added
    into total revenue by the filer's calc is revenue and never serves other_income_expense_net, whichever pass chose it. Every
    cited part revenue: not_presented. Only some: the sum is not the data point, held (no_role). A cited note fact is not judged."""
    import resolve_is
    F, seen = {f['a']: f for f in filings}, {}

    def rev(acc):
        if acc not in seen: seen[acc] = resolve_is.revenue_lines(*parse(F[acc])) if acc in F else set()
        return seen[acc]

    blanked = []
    for r in rows:
        if r['data_point'] != 'other_income_expense_net' or r['status'] not in ('mapped', 'component_sum', 'combined'): continue
        if 'filing_read' in (r.get('flags') or ''): continue   # a reviewed read is never overwritten
        cited = re.findall(r'\[R(\d+)(?:\.htm)?:(\d+)(?:@([\d-]+))?\]', (r.get('nodes') or '').split(' | why')[0])
        hit = [(int(rep), int(ln)) in rev(acc or r['accession']) for rep, ln, acc in cited]
        if not any(hit): continue
        whole = all(hit) and len(hit) == len(_split_parts((r.get('nodes') or '').split(' | why')[0].strip()))
        r.update(status='not_presented' if whole else 'no_role', value=None,
                 why=f"X250: the cited line is revenue (in the revenue section or added into total revenue), never other income; was: {r.get('why') or ''}")
        r['flags'] = ';'.join(x for x in ((r.get('flags') or '').split(';') + ['revenue_line']) if x and not x.startswith('combined:'))
        if whole: blanked.append(r)
    # SXC FY2015 (operating income 79.8, interest expense net 56.7, pretax 23.1): with the revenue line gone, a band that holds
    # only interest lines derives 0 (registry, income_before_tax-operating_income). Run the band identity again for those rows only
    if blanked:
        accs = {r['accession'] for r in blanked}
        ends = [r for r in rows if r['accession'] in accs and r['data_point'] in ('operating_income', 'income_before_tax')]
        apply_other_income_band(ends + blanked, filings, zero_ok={id(r) for r in blanked})
    return rows


_PART_KEY = re.compile(r'^-?(\w+)(?:\[[^\]]*\])?=(-?[\d.]+) \[R(\d+)(?:\.htm)?:(\d+)')
# X253: the equity part of AFUDC is other income; the borrowed part and capitalized interest are not (FE 'Capitalized financing costs')
EQUITY_AFUDC = ('PublicUtilitiesAllowanceForFundsUsedDuringConstructionCapitalizedCostOfEquity', 'AllowanceForFundsUsedDuringConstructionCapitalizedCostOfEquity')
BORROWED_CAP = ('InterestCostsCapitalized', 'PublicUtilitiesAllowanceForFundsUsedDuringConstructionCapitalizedInterest')


def _cited(r):
    return _split_parts((r.get('nodes') or '').split(' | why')[0].strip())


def _calc_part(iicalc, element, line, child, amount):
    """X253 (PNW 'Other income' 621 = interest income 493 + untagged rest): the filing's calculation linkbase adds the
    interest element into the printed line's own element (weight +1), the line's value is the parent's and the positive part
    fits inside it. A partly tagged breakdown still places the interest in the line."""
    for item in (iicalc or '').split('~'):
        x = item.split('|')
        if len(x) == 6 and x[1] == element and x[2] == child and D(x[3]) == 1 and x[4] and x[5] and not resolve_is.NCI_TAG.search(element):
            if D(x[4]) == line and D(x[5]) == amount and 0 < amount <= line: return True
    return False


def _unplaced_interest(face, parts, filing):
    """X253: a cited other-income line that can hold note interest ('other' element or label, not an expense line), with no
    interest line on the statement and no calculation arc putting the interest element under another statement line."""
    face = list(face)
    if any(resolve_is.II_TAG.match(l['tag']) for l in face): return False
    cited = {m.group(1) for _, m in parts}
    holders = [l for l in face if l['tag'] in cited and re.search(r'(?i)\bother\b|^(Other)?NonoperatingIncome', f"{l['lb']} {l['tag']}")
               and not re.match(r'OtherNonoperatingExpense', l['tag'])]
    if not holders: return False
    printed = {l['tag'] for l in face} - cited
    elsewhere = any(len(x) == 6 and x[2] in resolve_is.II_NOTE and x[1] in printed
                    for x in (i.split('|') for i in ((filing or {}).get('iicalc') or '').split('~')))
    return not elsewhere


def _x253_column(r, F, notefacts, compfacts):
    """X253 (decision 12): the filing and note facts AS OF the column a cell is served from. A cell X198 moved to a later
    10-K's comparative column is judged on that column's own figures (face values, note facts, calculation-group values);
    the filing's own-year values are another period and are never read for it."""
    f = F.get(r['accession'])
    if f is None or (r.get('column') or 'own') == 'own': return f, (notefacts or {}).get(r['accession'])
    d = str(r.get('period_end'))
    raw = '~'.join(f'{t}|{q}|{v}' for t, q, v, dd in standard_inputs._facts((compfacts or {}).get(r['accession']), 4) if dd == d and int(q) == 4)
    nf = note_facts(raw)
    val = lambda tag: '' if nf.get((tag, 4)) is None else str(nf[(tag, 4)])
    lines = [x.split('|') for x in (f.get('lines') or '').split('~') if x]
    col = '~'.join('|'.join(x[:8] + [val(x[3]) if x[0] == 'IS' else '']) for x in lines)
    arcs = [x.split('|') for x in (f.get('iicalc') or '').split('~') if x.count('|') == 5]
    iicalc = '~'.join('|'.join(x[:4] + [val(x[1]), val(x[2])]) for x in arcs)
    return dict(f, lines=col, iicalc=iicalc), raw


def _equity_inside_line(r, parts, F, compfacts):
    """X253 (FE FY2020: 'Miscellaneous income, net' 432 holds 2 of equity-method earnings the FY2022 10-K prints on their
    own line, 430 + 2): the own statement prints no equity-method line, the later 10-K's column of the same period prints a
    nonzero one inside its other-income total, and the own line less that column's line is exactly it."""
    f = F.get(r['accession'])
    if f is None or not f.get('p') or (r.get('column') or 'own') != 'own': return False
    mine = {(str(l['rep']), str(l['ln'])): l for l in resolve_is.face(parse(f)[0], 'IS')}
    if any('EquityMethod' in l['tag'] for l in mine.values()): return False
    name = lambda x: re.sub(r'\W+', ' ', re.sub(r'\([^)]*\)', ' ', x or '')).strip().lower()
    pe = date.fromisoformat(str(r['period_end']))
    for k in (2, 1):
        b = next((x for x in F.values() if x.get('p') and x.get('cik') == f.get('cik') and abs((date.fromisoformat(str(x['p'])) - pe).days - 365 * k) <= 45), None)
        if b is None: continue
        view, _ = _x253_column(dict(accession=b['a'], column='comparative', period_end=r['period_end']), F, None, compfacts)
        L, arcs = parse(view)
        column = [l for l in resolve_is.face(L, 'IS') if l['val'] is not None]
        face = {l['tag']: l['val'] for l in column}
        total = {c for g in arcs.get('NonoperatingIncomeExpense', {}).values() for c, _ in g}
        equity = [v for t, v in face.items() if 'EquityMethod' in t and t in total and v != 0]
        if len(equity) != 1: continue
        # the same line by element or printed label (FE re-tagged 'Miscellaneous income, net' between the two filings)
        return any(D(m.group(2)) - l['val'] == equity[0] for _, m in parts for l in column if (m.group(3), m.group(4)) in mine
                   and (l['tag'] == m.group(1) or name(l['lb']) == name(mine[(m.group(3), m.group(4))]['lb'])))
    return False


def _x253_hold(r, code, why):
    """HOLD: no value, and the code the display gate reads (cell_rules.HELD_REASONS) to show 'not yet verified'."""
    from scrooner_pipeline.mapper import cell_rules
    r.update(status='no_role', value=None, why=f"X253: {why}; was: {r.get('why') or ''}")
    r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and not x.startswith(('derived:', 'perimeter:', 'combined:'))] + [getattr(cell_rules, code)])


def apply_x253_steps(rows, filings, notefacts=None, compfacts=None):
    """The two X253 rules, then Dhairya's ruling (a) of 2026-12-26: a cell they derive (other income, and the interest income
    beside it) that stays on the filing's own column although decision 12's later column gives another figure (X198 or X213
    refused the move) is held, latest_print_unavailable. Never widened to other data points."""
    mine = [r for r in rows if r['data_point'] in ('other_income_expense_net', 'interest_income')]
    F = {f['a']: f for f in filings}
    _serve_itemized_interest(mine, F, notefacts, compfacts)   # before the interest rule: it splits what is served
    _take_itemized_over_subtotal(mine, F, notefacts, compfacts)
    before = {id(r): (r.get('status'), str(r.get('value')), r.get('flags') or '', r.get('column') or 'own') for r in mine}
    own = {id(r): dict(r) for r in mine}
    rows = apply_equity_afudc_step(rows, filings, notefacts, compfacts)   # X253: equity AFUDC stays in other income
    rows = apply_interest_basis_step(rows, filings, notefacts, compfacts)   # X253: one interest rule, over the served interest_income cells
    _withdraw_mixed_investment_income(mine, own, F, notefacts, compfacts)
    acted = [r for r in mine if (r.get('status'), str(r.get('value')), r.get('flags') or '', r.get('column') or 'own') != before[id(r)]]
    year = lambda r: (r['accession'], str(r.get('period_end')))
    keys = {year(r) for r in acted if r['data_point'] == 'other_income_expense_net'}
    refused = []
    for r in mine:
        if year(r) not in keys or r.get('value') in (None, '') or (r.get('column') or 'own') != 'own' or 'filing_read' in (r.get('flags') or ''): continue
        ii = next((own[id(x)] for x in mine if x['data_point'] == 'interest_income' and year(x) == year(r) and own[id(x)].get('value') not in (None, '')), None)
        if _latest_print_differs(r, own[id(r)], ii, F, compfacts): refused.append(r)
    for r in refused:
        _x253_hold(r, 'LATEST_PRINT_UNAVAILABLE', 'a later 10-K restates this figure and its column cannot be served (X198/X213)')
    _one_side_of_interest(mine, F, notefacts, compfacts)
    _pair_withdrawn_interest(mine)
    return rows


def _withdraw_mixed_investment_income(mine, own, F, notefacts, compfacts):
    """Ruling (d) with 2026-12-25 (FE FY2014 'Investment income' 72): interest_income never serves the figure of a line labelled
    investment income that other_income_expense_net counts, whether it was read off that line or off a note fact of the same
    amount, and whichever column each of the two cells serves. A smaller interest note fact of its own stays."""
    from scrooner_pipeline.mapper import cell_rules
    mixed = collections.defaultdict(list)   # (cik, period) -> (value, label) of the investment-income lines other income counts
    for r in mine:
        if r['data_point'] != 'other_income_expense_net': continue
        for side, moved in ((r, r), (own[id(r)], own[id(r)])):
            if side.get('accession') not in F: continue
            view, _ = _x253_column(moved, F, notefacts, compfacts)
            face = {(str(l['rep']), str(l['ln'])): l for l in resolve_is.face(parse(view)[0], 'IS')}
            for m in (_PART_KEY.match(p.strip()) for p in _cited(side)):
                line = m and face.get((m.group(3), m.group(4)))
                if line and re.search(r'(?i)investment(-related)? (income|and other income)', line['lb'] or '') and not cell_rules.names_interest(line['lb']):
                    mixed[(r.get('cik'), str(r.get('period_end')))].append((abs(D(m.group(2))), line['lb']))
    for r in mine:
        if r['data_point'] != 'interest_income' or r.get('value') in (None, '') or 'filing_read' in (r.get('flags') or ''): continue
        hit = next((lb for v, lb in mixed.get((r.get('cik'), str(r.get('period_end'))), ()) if v == abs(D(str(r['value'])))), None)
        if hit is None: continue
        _drop_combined_interest(r, f"the figure is '{hit}', mixed investment income that other_income_expense_net holds")


def _latest_print_differs(r, row, ii, F, compfacts):
    """True when the decision-12 column (the FY+2, else FY+1, 10-K) gives another figure for a cell served from its own year.
    Other income: the band rule and the two X253 steps run on that column, against the served value; where the column gives no
    band figure, the cell's own elements printed there. Interest income: the column prints the element with another figure."""
    f = F.get(r['accession'])
    if f is None or not f.get('p') or not r.get('period_end'): return False
    d = str(r['period_end'])
    pe = date.fromisoformat(d)
    b = next((x for k in (2, 1) for x in F.values()
              if x.get('p') and x.get('cik') == f.get('cik') and abs((date.fromisoformat(str(x['p'])) - pe).days - 365 * k) <= 45), None)
    if b is None: return False
    view, raw = _x253_column(dict(accession=b['a'], column='comparative', period_end=d), F, None, compfacts)
    facts = note_facts(raw)
    if not facts: return False
    differs = lambda old, new: abs(D(str(old)) - D(str(new))) > tol(D(str(old)), D(str(new)))
    elements = [(m.group(1), D(m.group(2))) for m in (re.match(r'-?(\w+)(?:\[[^\]]*\])?=(-?[\d.]+)', p.strip()) for p in _cited(r)) if m]
    printed = lambda: any((t, 4) in facts and differs(v, facts[(t, 4)]) for t, v in elements)
    if r['data_point'] == 'interest_income':
        note = [facts[(t, 4)] for t, _ in elements if (t, 4) in facts]
        return bool(note) and all(differs(r['value'], v) for v in note)
    L, arcs = parse(view)
    got = resolve_is.resolve_band(L, arcs, facts, b['a'])
    other = got.get('other_income_expense_net')
    if not other or other.get('value') is None or other['status'] not in ('mapped', 'component_sum'): return printed()
    at = lambda nodes: (nodes or '').replace(']', f"@{b['a']}]")
    base = dict(cik=r.get('cik'), accession=b['a'], column='comparative', period_end=d)
    restated_ii = False
    if ii:
        tags = [p.strip().lstrip('-').split('=')[0] for p in _cited(ii)]
        v = next((facts[(t, 4)] for t in tags if (t, 4) in facts), None)
        restated_ii = v is not None and differs(ii['value'], v)
    # the column's band gives the figure the own year's band gave, over the same interest income: nothing was restated
    if not restated_ii and not differs(row['value'], other['value']): return False
    cand = [dict(base, data_point='other_income_expense_net', status=other['status'], value=D(str(other['value'])), flags=other.get('flags') or '', nodes=at(other['nodes']), why='')]
    if ii:
        tags = [p.strip().lstrip('-').split('=')[0] for p in _cited(ii)]
        v = next((facts[(t, 4)] for t in tags if (t, 4) in facts), None)
        if v is not None:
            cited = next((p.strip() for p in _cited(ii)), '')
            loc = cited[cited.index('['):] if '[' in cited else '[NOTE]'   # a face line stays a face line, a note figure a note figure
            cand.append(dict(base, data_point='interest_income', status='mapped', value=v, flags=ii.get('flags') or '', nodes=f"{tags[0]}={v} {at(loc)}"))
    apply_equity_afudc_step(cand, list(F.values()), None, compfacts)
    apply_interest_basis_step(cand, list(F.values()), None, compfacts)
    return cand[0]['value'] is None or differs(r['value'], cand[0]['value'])


# X253 (VHI FY2019): elements whose amount holds interest income, alone or with dividends; a net interest line is not one
HOLDS_INTEREST = re.compile(r'^(InterestIncome(?!Expense)|InterestAndDividendIncome|InvestmentIncomeInterest|InvestmentIncomeNet$|DividendsAndInterest|InterestAndOtherIncome)')


def _calc_below(iicalc, element):
    """(child, value) of every element the filing's calculation linkbase adds (weight +1, through any subtotal) into `element`."""
    kids = collections.defaultdict(list)
    for item in (iicalc or '').split('~'):
        x = item.split('|')
        if len(x) == 6 and D(x[3]) == 1: kids[x[1]].append((x[2], x[5]))
    seen, todo = set(), [element]
    while todo:
        for child, value in kids.get(todo.pop(), ()):
            yield child, value
            if child not in seen: seen.add(child); todo.append(child)


def _interest_below(iicalc, element):
    """True when the calculation linkbase adds a nonzero interest or interest-and-dividend element into `element`
    (VHI 'Other income' <- securities earnings <- dividends and interest)."""
    return any(HOLDS_INTEREST.match(c) and v and D(v) for c, v in _calc_below(iicalc, element))


# X253 (ruling 2026-12-27 (ii)): itemized interest-and-dividend elements the note list does not carry (VHI 'Dividends and interest')
ITEMIZED_NOTE_INTEREST = ('InterestAndDividendIncomeSecurities',)


def _serve_itemized_interest(mine, F, notefacts, compfacts):
    """Dhairya 2026-12-27 (ii): an interest component itemized with its own amount is interest_income, dividends inside the
    perimeter. VHI FY2019 'Dividends and interest' 10.9M, a calculation-linkbase part of 'Other income' 40.9M, is served;
    the interest rule then takes it out of other income where the split reconciles."""
    other = collections.defaultdict(list)
    for r in mine:
        if r['data_point'] == 'other_income_expense_net' and r.get('value') not in (None, ''):
            other[(r['accession'], str(r.get('period_end')), r.get('column') or 'own')].append(r)
    for r in mine:
        if r['data_point'] != 'interest_income' or r['status'] not in ('not_presented', 'no_role') or r.get('value') not in (None, '') or 'filing_read' in (r.get('flags') or ''): continue
        for oi in other.get((r['accession'], str(r.get('period_end')), r.get('column') or 'own'), ()):
            view, raw = _x253_column(oi, F, notefacts, compfacts)
            facts = note_facts(raw)
            elements = [m.group(1) for m in (re.match(r'-?(\w+)(?:\[[^\]]*\])?=', p.strip()) for p in _cited(oi)) if m]
            hit = next(((t, D(str(facts[(t, 4)]))) for t in ITEMIZED_NOTE_INTEREST if facts.get((t, 4)) and view
                        for e in elements if e != t and not resolve_is.PRETAX.search(e)
                        and any(c == t and v and D(v) == D(str(facts[(t, 4)])) for c, v in _calc_below(view.get('iicalc'), e))), None)
            if not hit: continue
            tag, value = hit
            at = '' if (r.get('column') or 'own') == 'own' else f"@{r['accession']}"
            flags = [x for x in (r.get('flags') or '').split(';') if x and x != 'absent_in_own_filing']
            r.update(status='mapped', value=value, tags=tag, r_page='NOTE', nodes=f"{tag}={standard_inputs._plain(value)} [NOTE{at}]",
                     flags=';'.join(flags + ['note_only', 'combined:Interest and dividend income']),
                     why=f"X253: {tag} is an itemized part of the other-income line, served as interest_income (ruling 2026-12-27)")
            break


def _take_itemized_over_subtotal(mine, F, notefacts, compfacts):
    """Rulings (d)/(g): interest_income never serves a calculation subtotal that mixes interest with gains (VHI FY2022 'Interest
    income and other' 10.4M = interest and dividends 10.9 + securities transactions (0.5)): the itemized interest part serves."""
    ii_by = {(r.get('cik'), str(r.get('period_end'))): r for r in mine if r['data_point'] == 'interest_income' and r.get('value') not in (None, '')}
    for oi in mine:
        ii = ii_by.get((oi.get('cik'), str(oi.get('period_end')))) if oi['data_point'] == 'other_income_expense_net' else None
        if ii is None or oi.get('value') in (None, '') or '[NOTE' not in (ii.get('nodes') or '') or 'filing_read' in (ii.get('flags') or ''): continue
        view, _ = _x253_column(oi, F, notefacts, compfacts)
        if not view: continue
        value = D(str(ii['value']))
        for m in (re.match(r'-?(\w+)(?:\[[^\]]*\])?=', p.strip()) for p in _cited(oi)):
            if not m or resolve_is.PRETAX.search(m.group(1)): continue
            part = None
            for subtotal, v in _calc_below(view.get('iicalc'), m.group(1)):
                if not v or D(v) != value: continue
                kids = [(c, D(k)) for c, k in _calc_below(view.get('iicalc'), subtotal) if k and D(k)]
                items = [(c, k) for c, k in kids if HOLDS_INTEREST.match(c) and k != value]
                if len(items) == 1 and any(not HOLDS_INTEREST.match(c) for c, _ in kids): part = items[0]; break
            if not part: continue
            at = '' if (oi.get('column') or 'own') == 'own' else f"@{oi['accession']}"
            flags = [x for x in (ii.get('flags') or '').split(';') if x and x != 'comparative_fill' and not x.startswith('combined:')]
            ii.update(status='mapped', value=part[1], tags=part[0], r_page='NOTE', accession=oi['accession'], column=oi.get('column') or 'own',
                      nodes=f"{part[0]}={standard_inputs._plain(part[1])} [NOTE{at}]", flags=';'.join(flags + ['combined:Interest and dividend income']),
                      why=f"X253: {value} is a subtotal mixing interest with gains; its itemized interest part {part[0]} is interest_income")
            break


def _one_side_of_interest(mine, F, notefacts, compfacts):
    """Invariant: a served interest_income never sits beside an other-income cell of the same period badged includes interest
    income. Other income excludes it where the statement or the calculation linkbase shows where it sits; else interest_income
    is withdrawn (bundled with the rest of the line)."""
    from scrooner_pipeline.mapper import cell_rules
    including = {cell_rules.COMBINED_INTEREST_BADGE: cell_rules.EXCLUDES_INTEREST_BADGE,
                 cell_rules.COMBINED_INTEREST_EQUITY_BADGE: cell_rules.EXCLUDES_INTEREST_EQUITY_FLAG}
    ii_by = {(r.get('cik'), str(r.get('period_end'))): r for r in mine if r['data_point'] == 'interest_income' and r.get('value') not in (None, '')}
    for r in mine:
        ii = ii_by.get((r.get('cik'), str(r.get('period_end')))) if r['data_point'] == 'other_income_expense_net' else None
        flags = [x for x in (r.get('flags') or '').split(';') if x]
        if ii is None or ii.get('value') in (None, '') or r.get('value') in (None, '') or 'filing_read' in flags or not including.keys() & set(flags): continue
        view, _ = _x253_column(r, F, notefacts, compfacts)
        face = resolve_is.face(parse(view)[0], 'IS') if view else []
        amount, value = D(str(ii['value'])), D(str(r['value']))
        parts = [(p.strip(), _PART_KEY.match(p.strip())) for p in _cited(r)]
        lines = {(m.group(3), m.group(4)) for _, m in parts if m}
        own_line = {l['tag'] for l in face if (str(l['rep']), str(l['ln'])) not in lines}
        back, kept = D(0), []
        for p in _cited(r):
            m = re.match(r'-(\w+)(?:\[[^\]]*\])?=(-?[\d.]+)', p.strip())
            if m and HOLDS_INTEREST.match(m.group(1)) and m.group(1) in own_line: back += D(m.group(2))
            else: kept.append(p.strip())
        if back:   # the statement prints interest on its own line: other income never held it (BKNG FY2022)
            r.update(value=value + back, nodes='; '.join(kept), why=f"X253: interest income is its own printed line, not subtracted again; was: {r.get('why') or ''}")
        elif _inside_and_separable(view, parts, ii, amount, F):
            r.update(value=value - amount, status='component_sum', why=f"X253: less the interest income served as its own cell ({amount}); was: {r.get('why') or ''}")
        else:
            _drop_combined_interest(ii, 'the figure is bundled in the line other_income_expense_net serves and cannot be split out')
            continue
        r['flags'] = ';'.join([x for x in flags if x not in including and x != 'interest_split' and not x.startswith('derived:')]
                              + [including[next(x for x in flags if x in including)]])


def _inside_and_separable(view, parts, ii, amount, F):
    """The cited other-income line holds the interest figure and it can be taken out: the calculation linkbase reconciles it,
    or interest_income is its own filing's printed line of pure interest and the cited line is that amount."""
    from scrooner_pipeline.mapper import cell_rules
    iicalc = (view or {}).get('iicalc')
    for _, m in parts:
        if not m or resolve_is.PRETAX.search(m.group(1)): continue
        # the linkbase adds it into the line through any subtotal, whether or not every other part is listed (VHI FY2020)
        if any(HOLDS_INTEREST.match(c) and v and D(v) == amount for c, v in _calc_below(iicalc, m.group(1))): return True
        for tag in (resolve_is.II_NOTE + ('InterestIncomeOperating',) + ITEMIZED_NOTE_INTEREST):
            if cell_rules.reconciling_breakdown(iicalc, D(m.group(2)), tag, amount, tol, resolve_is.NCI_TAG.search) or _calc_part(iicalc, m.group(1), D(m.group(2)), tag, amount):
                return True
    if not any(m and abs(D(m.group(2))) == amount for _, m in parts): return False
    own = F.get(ii['accession'])
    return own is not None and any(l['val'] is not None and abs(l['val']) == amount and cell_rules.names_interest(l['lb'])
                                   and not re.search(r'(?i)\bother\b', l['lb']) for l in resolve_is.face(parse(own)[0], 'IS'))


def _pair_withdrawn_interest(mine):
    """Other income never subtracts an interest figure that interest_income does not serve: where interest_income has no value
    (withdrawn as bundled in another line, or not presented), an other-income row that subtracted it gets it back, badged
    includes interest income."""
    from scrooner_pipeline.mapper import cell_rules
    key = lambda r: (r.get('cik'), str(r.get('period_end')))   # one cell per company year: the two may come from different filings
    gone = {key(r) for r in mine if r['data_point'] == 'interest_income' and r.get('value') in (None, '')}
    # withdrawn as a mixed line other income counts (ruling d): other income holds it whether or not it was ever subtracted
    counted = {key(r) for r in mine if r['data_point'] == 'interest_income' and r.get('value') in (None, '') and (r.get('why') or '').startswith('X253:')}
    for r in mine:
        if r['data_point'] != 'other_income_expense_net' or key(r) not in gone or r.get('value') in (None, ''): continue
        kept, back = [], D(0)
        for p in _cited(r):
            m = re.match(r'-(\w+)(?:\[[^\]]*\])?=(-?[\d.]+)', p.strip())
            if m and HOLDS_INTEREST.match(m.group(1)): back += D(m.group(2))
            else: kept.append(p.strip())
        if not back and key(r) not in counted: continue
        flags = [x for x in (r.get('flags') or '').split(';') if x and x != 'interest_split' and not x.startswith(('derived:', 'perimeter:excludes'))]
        if cell_rules.COMBINED_INTEREST_BADGE not in flags: flags.append(cell_rules.COMBINED_INTEREST_BADGE)
        r['flags'] = ';'.join(flags)
        if back:
            r.update(value=D(str(r['value'])) + back, nodes='; '.join(kept),
                     why=f"X253: interest income {back} is not served as its own cell and stays in other income; was: {r.get('why') or ''}")


def _drop_combined_interest(r, why):
    r['flags'] = ';'.join(x for x in (r.get('flags') or '').split(';') if x and not x.startswith('combined:'))
    r.update(status='combined', value=None, why=f"X253: {why}; was: {r.get('why') or ''}")


def apply_equity_afudc_step(rows, filings, notefacts=None, compfacts=None):
    """X253 (FE FY2014 118M = 49M equity AFUDC + 69M capitalized interest; FY2022 84M = 56M + 28M): a capitalized-financing line
    left out of other_income_expense_net that the filing's own note facts split into equity AFUDC and capitalized interest
    gives its equity part back. The two facts present but not adding up to the line: the cell is held."""
    F, notefacts = {f['a']: f for f in filings}, notefacts or {}
    for r in rows:
        if r['data_point'] != 'other_income_expense_net' or r['status'] not in ('mapped', 'component_sum') or r['accession'] not in F: continue
        if 'filing_read' in (r.get('flags') or ''): continue
        view, raw = _x253_column(r, F, notefacts, compfacts)
        face = resolve_is.face(parse(view)[0], 'IS')
        if any(l['tag'] in EQUITY_AFUDC for l in face): continue   # the equity part has its own line
        cap = [l for l in face if l['val'] is not None and resolve_is.interest_cost_element(l['tag']) == 'IEcap']
        nf = note_facts(raw)
        eq = next((D(str(nf[(t, 4)])) for t in EQUITY_AFUDC if nf.get((t, 4)) is not None), None)
        br = next((D(str(nf[(t, 4)])) for t in BORROWED_CAP if nf.get((t, 4)) is not None), None)
        if len(cap) != 1 or eq is None or br is None or eq == 0: continue
        line = abs(cap[0]['val'])
        if abs(abs(eq) + abs(br) - line) > tol(line, eq, br):
            if abs(br) == line: continue   # the line is the capitalized interest alone
            _x253_hold(r, 'X253_AFUDC_NOT_SPLIT', f"'{cap[0]['lb']}' {line} holds equity AFUDC {eq} and the filing's figures do not split it")
            continue
        at = '' if (r.get('column') or 'own') == 'own' else f"@{r['accession']}"
        r.update(value=D(str(r['value'])) + abs(eq), status='component_sum', nodes='; '.join(_cited(r) + [f"{EQUITY_AFUDC[0]}={abs(eq)} [NOTE{at}]"]),
                 why=f"X253: the equity AFUDC part {abs(eq)} of '{cap[0]['lb']}' {line} is other income; was: {r.get('why') or ''}")
    return rows


def apply_interest_basis_step(rows, filings=(), notefacts=None, compfacts=None):
    """X253 (Dhairya 2026-12-26, one interest rule). When interest_income serves as its own cell from the same filing and column,
    other_income_expense_net excludes it (BKH FY2015 2,781; KNTK FY2020 20,353), whether the interest is a line of its own or one
    part of a printed other line whose calculation breakdown reconciles (PNW FY2024 101,968 - 24,322). A mixed 'Investment income'
    line (no 'interest' in its label) is not interest_income: other income keeps it, badged includes interest income (FE FY2014).
    Interest inside with no cell of its own: the combined value, badged. Also badges equity-method income printed inside the
    filer's own other-income total (KNTK)."""
    from scrooner_pipeline.mapper import cell_rules
    F = {f['a']: f for f in filings}
    key = lambda r: (r['accession'], str(r.get('period_end')), r.get('column') or 'own')
    served = {key(r): r for r in rows if r['data_point'] == 'interest_income' and r['status'] in ('mapped', 'component_sum') and r.get('value') not in (None, '')}
    for r in rows:
        if r['data_point'] != 'other_income_expense_net' or r['status'] not in ('mapped', 'component_sum') or 'filing_read' in (r.get('flags') or ''): continue
        flags = [x for x in (r.get('flags') or '').split(';') if x]
        if 'interest_split' in flags or ('band_identity' not in flags and any(p.strip().startswith('-') and HOLDS_INTEREST.match(p.strip()[1:]) for p in _cited(r))): continue   # already split
        ii = served.get(key(r))
        f, raw = _x253_column(r, F, notefacts, compfacts)
        if ii is None and (r.get('column') or 'own') != 'own':
            # a later print moved this cell alone: the served interest_income is the same period's when the column prints its figure
            printed = {v for (t, q), v in note_facts(raw).items() if t in resolve_is.II_NOTE}
            ii = next((x for x in served.values() if x.get('cik') == r.get('cik') and str(x.get('period_end')) == str(r.get('period_end'))
                       and D(str(x['value'])) in printed), None)
        parsed = parse(f) if f else ([], {})
        face = {(str(l['rep']), str(l['ln'])): l for l in parsed[0] if l['st'] == 'IS'}
        parts = [(p, m) for p, m in ((p, _PART_KEY.match(p.strip())) for p in _cited(r)) if m]
        lines = {(m.group(1), m.group(3), m.group(4)) for m in (_PART_KEY.match(p.strip()) for p in (_cited(ii) if ii else [])) if m}
        label = lambda m: (face.get((m.group(3), m.group(4))) or {}).get('lb') or ''
        value, excluded, includes, drop = D(str(r['value'])), False, False, []
        for p, m in parts:
            sign = D(-1) if p.strip().startswith('-') else D(1)
            own = (m.group(1), m.group(3), m.group(4)) in lines
            investment = bool(resolve_is.II_TAG.match(m.group(1))) and label(m) and not cell_rules.names_interest(label(m))
            if investment and 'band_identity' not in flags:
                includes = True   # mixed investment income: it stays in other income and is no interest_income cell
                if own:
                    ii.update(status='combined', value=None, why=f"X253: '{label(m)}' is mixed investment income, not interest income; other_income_expense_net holds it")
                    served.pop(key(r), None)
                    ii = None
                continue
            if own:
                if 'band_identity' in flags:   # the identity's parts already subtract the interest lines
                    excluded = True
                elif cell_rules.names_interest(label(m)) and not re.search(r'(?i)\bother\b', label(m)):
                    value -= sign * D(m.group(2)); drop.append(p); excluded = True
                continue
            if not f: continue
            for tag in (resolve_is.II_NOTE + ('InterestIncomeOperating',) + ITEMIZED_NOTE_INTEREST):
                amount = D(str(ii['value'])) if ii else None
                if amount is None:
                    nf = note_facts(raw)
                    amount = D(str(nf[(tag, 4)])) if nf.get((tag, 4)) is not None else None
                if not amount or not (cell_rules.reconciling_breakdown(f.get('iicalc'), D(m.group(2)), tag, amount, tol, resolve_is.NCI_TAG.search)
                                      or _calc_part(f.get('iicalc'), m.group(1), D(m.group(2)), tag, amount)): continue
                if ii and 'band_identity' not in flags:
                    value -= sign * amount; excluded = True
                else:
                    includes = not ii
                break
        if not excluded and not includes and 'band_identity' not in flags and f:
            includes = any(_interest_below(f.get('iicalc'), m.group(1)) for _, m in parts)
        if ii and not lines and not excluded and not includes and 'band_identity' not in flags and _unplaced_interest(face.values(), parts, f):
            # interest_income serves a note figure and nothing places it inside or outside the other-income line: hold
            _x253_hold(r, 'X253_INTEREST_NOT_PLACED', f"interest income {ii['value']} serves from a note and neither the calculation linkbase nor a reconciling breakdown says whether this line holds it")
            continue
        rest = [p for p in _cited(r) if p not in drop]
        if drop and not rest:
            _x253_hold(r, 'X253_ONLY_INTEREST_LINE', "the only other-income line is the one interest_income serves")
            continue
        if not excluded and not includes and ii and ({'band', 'band_identity'} & set(flags)) and 'band' in (ii.get('flags') or '').split(';'):
            excluded = True   # the interest income line is between operating income and pretax and was never added
        if value != D(str(r['value'])):
            r.update(value=value, nodes='; '.join(x.strip() for x in rest), status='component_sum' if len(rest) > 1 or len(drop) == 0 else 'mapped',
                     why=f"X253: less the interest income served as its own cell ({D(str(r['value'])) - value}); was: {r.get('why') or ''}")
        # equity-method income the filer adds into its own printed other-income total (Dhairya ruling a)
        arcs = parsed[1]
        total = {c for g in arcs.get('NonoperatingIncomeExpense', {}).values() for c, _ in g} if any(l['tag'] == 'NonoperatingIncomeExpense' for l in face.values()) else set()
        equity = any('EquityMethod' in m.group(1) and m.group(1) in total and D(m.group(2)) for _, m in parts) or _equity_inside_line(r, parts, F, compfacts)
        badge = None
        if includes or (equity and not excluded and cell_rules.COMBINED_INTEREST_BADGE in flags):
            badge = cell_rules.COMBINED_INTEREST_EQUITY_BADGE if equity else cell_rules.COMBINED_INTEREST_BADGE
        elif excluded:
            badge = cell_rules.EXCLUDES_INTEREST_EQUITY_FLAG if equity else cell_rules.EXCLUDES_INTEREST_BADGE
        elif equity:
            badge = cell_rules.EQUITY_METHOD_BADGE
        if badge:
            r['flags'] = ';'.join([x for x in flags if x != cell_rules.COMBINED_INTEREST_BADGE and not x.startswith('derived:')] + [badge])
    return rows


FY_W = re.compile(r"first 10-K \((\d{10}-\d{2}-\d{6})\), and that 10-K's FY-(\d) column")
VALUED = ('mapped', 'component_sum', 'derived', 'combined')


CF_FAMILY = set(resolve_cf.DPS) | {'cfo', 'cash_flow_investing', 'cash_flow_financing', 'cash_paid_for_income_taxes', 'cash_paid_for_interest', 'depreciation_and_amortization'}


def column_printed(f, dp, dd, compfacts):
    """Engineering's no-filing guard (10f6146e): a filing prints a column of a statement when at least half of that statement's valued
    face elements have a fact at the column's date. The statement is the data point's: balance sheet for instants, cash flow for the
    cash-flow family, income statement otherwise."""
    if f is None: return True
    st = 'BS' if dp in INSTANT_DPS else 'CF' if dp in CF_FAMILY else 'IS'
    tags = {l['tag'] for l in face(parse(f)[0], st) if l['val'] is not None}
    if not tags: return True
    have = {t for t, q, v, d in standard_inputs._facts(compfacts.get(f['a']), 4) if d == dd}
    return len(tags & have) * 2 >= len(tags)


def mark_presented_and_never_reported(rows, filings=None, compfacts=None):
    """Founder decision 2026-11-16: reasons now only justify hiding, so a reason must say what the filing shows. (1) A year before the
    first 10-K that this 10-K presents in a comparative column (flows FY-1/FY-2, balance sheet FY-1) is not 'no public filing': the
    period is presented and the line is not printed for it (_comparative-presented-2026-11-16.csv: PLTR, CRWD, UBER, SNDK); the row
    cites that 10-K, column comparative, flag line_not_printed. A balance-sheet year the 10-K has no column for (GEV FY2022) stays
    pre-filing. (2) never_reported: the company reports the data point in no year at all (no value and no combined line in any row),
    so a hide cannot hide a printed value."""
    F_ = {f['a']: f for f in (filings or [])}
    for r in rows:
        if r['status'] != 'not_presented' or 'before_first_10k' not in (r.get('flags') or ''): continue
        m = FY_W.search(r.get('why') or '')
        if not m: continue
        acc, w = m.group(1), int(m.group(2))
        if r['data_point'] in INSTANT_DPS and w == 2: continue
        if filings is not None and not column_printed(F_.get(acc), r['data_point'], str(r['period_end']), compfacts or {}): continue   # Engineering's no-filing guard: < 50% of the statement
        r.update(accession=acc, column='comparative',
                 why=f"the 10-K {acc} presents the year in its FY-{w} column but prints no {r['data_point']} line for it")
        r['flags'] = ';'.join(x for x in dict.fromkeys(((r.get('flags') or '').replace('before_first_10k', 'line_not_printed')).split(';')) if x)
    # Dhairya ruling 2026-11-16: a combined cell no note splits is hidden with evidence 'reported only combined: <line>'; the whole row
    # when the company never reports the pure figure (no value in any year), else only those years
    pure = collections.defaultdict(bool)
    for r in rows:
        if r['status'] in ('mapped', 'component_sum', 'derived'): pure[(r.get('cik'), r['data_point'])] = True
    for r in rows:
        if r['status'] != 'combined': continue
        p0 = _split_parts(r.get('nodes') or '')[0] if r.get('nodes') else ''
        line = re.match(r'^-?(\w+)', p0).group(1) if re.match(r'^-?(\w+)', p0) else (r.get('tags') or '')
        r['why'] = (r.get('why') or '') + f" | reported only combined: {line}"
        r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'only_combined', 'only_combined_years' if pure[(r.get('cik'), r['data_point'])] else 'only_combined_row') if x)
    seen = collections.defaultdict(bool)
    for r in rows:
        if r['status'] in VALUED: seen[(r.get('cik'), r['data_point'])] = True
    for r in rows:
        if r['status'] == 'not_presented' and not seen[(r.get('cik'), r['data_point'])]:
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'never_reported') if x)
    return rows


# Dhairya 2026-11-16 (second filing-checked sample: 8 of 20 face hides wrong). A face line whose own LABEL names a data point maps to it
# whatever its element (AT&T 'Inventories' under PrepaidExpenseCurrent from FY2021), flag label_overrides_element.
FACE_LABEL = {'inventory': re.compile(r'(?i)^(total )?inventor(y|ies)(,? net)?$'),
              'accounts_receivable': re.compile(r'(?i)^(trade )?(accounts )?receivables?(,? (net|trade))?$|^accounts receivable,? net\b|^accounts receivable,? less allowance'),
              'accounts_payable': re.compile(r'(?i)^(trade )?accounts payable(,? trade)?$'),
              'goodwill': re.compile(r'(?i)^goodwill(,? net)?$')}
TRADE_AR_NOTE = re.compile(r'^(TradeReceivables\w*|AccountsReceivableTrade\w*)$')
PPE_CUSTOM = re.compile(r'(?i)^PropertyPlants?AndEquipment\w*Net$')
SBC_PART = re.compile(r'(?i)^(StockOptionPlanExpense|CompensationExpenseFor\w*(Restricted|Stock|Unit|Award|Option|Performance)\w*)$')


def learned_labels(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'library', 'learned_labels.csv'), min_companies=2):
    """data_point -> normalised face labels the resolver served for it at min_companies or more companies (data-team/tags/library,
    learn_from_filings.py). Used only to BLOCK an absence hide (a line the label names exists), never to serve a value."""
    out, dps = collections.defaultdict(set), collections.defaultdict(set)
    if os.path.exists(path):
        rows = list(csv.DictReader(open(path)))
        for r in rows: dps[r['label']].add(r['data_point'])
        for r in rows:   # a label that served more than one data point ('interest income': banks and industrials) proves nothing
            if int(r['companies'] or 0) >= min_companies and len(dps[r['label']]) == 1: out[r['data_point']].add(r['label'])
    return out


LEARNED = learned_labels()


def norm_label(lb):
    lb = re.sub(r'\(.*?\)', '', lb or '').lower()
    lb = re.sub(r'[^a-z ,&]', ' ', lb)
    return re.sub(r'\s+', ' ', lb).strip(' ,')


def apply_face_label_overrides(rows, filings, notefacts):
    """Dhairya 2026-11-16, four fixes on not_presented own cells:
    (1) a balance-sheet face line whose own label names the data point maps to it whatever its element (flag label_overrides_element);
    (2) accounts_receivable for an insurer: the face 'Premiums receivable' (PremiumsReceivableAtCarryingValue), net of allowance (ruling;
        flag insurer_premiums_receivable);
    (3) accounts_receivable from a composition note: one undimensioned trade-receivables fact (NFLX 'Other current assets' note,
        TradeReceivablesHeldForSaleAmount 988.9M; flag from_composition_note);
    (4) sbc = the sum of two or more award-type components when no total is printed (CVX: restricted stock/units 1,013 + options 60;
        after-tax and tax-benefit amounts never count; flag award_type_sum)."""
    F_ = {f['a']: f for f in filings}
    for r in rows:
        if r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or r['accession'] not in F_: continue
        dp, f = r['data_point'], F_[r['accession']]
        L = [x.split('|') for x in (f.get('lines') or '').split('~')]
        hit = None
        if dp in FACE_LABEL:
            hit = next((p for p in L if len(p) > 8 and p[0] == 'BS' and p[8] and FACE_LABEL[dp].search(p[7].strip())), None)
            flag, why = 'label_overrides_element', "the balance-sheet face line's own label '{lb}' names the data point (element {t})"
        if not hit and dp == 'accounts_receivable':
            hit = next((p for p in L if len(p) > 8 and p[0] == 'BS' and p[8] and p[3] == 'PremiumsReceivableAtCarryingValue'), None)
            flag, why = 'insurer_premiums_receivable', "insurer: 'Premiums receivable' ({t}) is the customer receivable, net of allowance (ruling 2026-11-16)"
        if hit:
            r.update(status='mapped', value=D(hit[8]), tags=hit[3], r_page=f"R{hit[1]}.htm", nodes=f"{hit[3]}={D(hit[8])} [R{hit[1]}.htm:{hit[2]}]",
                     why=why.format(lb=hit[7].strip(), t=hit[3]))
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), flag) if x)
            continue
        nf = note_facts(notefacts.get(r['accession']))
        if dp == 'ppe_net':
            # verifier round 4 (GS FY2014-22): no PP&E line on the face; the Other Assets composition note prints 'Property, leasehold
            # improvements and equipment, net' as the filer's own element gs:PropertyPlantsAndEquipmentNet (9,344 ... 23,147M). One custom
            # element named for PP&E net with no qualifier (UNH '...ExcludingCapitalizedComputerSoftwareNet' is a component: refused)
            pp = [(t, v) for (t, q), v in nf.items() if q == 0 and PPE_CUSTOM.match(t) and not NOTE_NAME_NOT.search(t)]
            if len(pp) == 1:
                t, v = pp[0]
                r.update(status='mapped', value=v, tags=t, r_page='NOTE', nodes=f"{t}={v} [NOTE]",
                         why=f"no PP&E line on the balance-sheet face; the filer's own note element {t} (a composition note of another face line) is PP&E, net")
                r['flags'] = ';'.join(x for x in ((r.get('flags') or '').replace('absent_in_own_filing', '').replace('never_reported', ''), 'custom_note_element') if x).replace(';;', ';').strip(';')
                continue
        if dp == 'accounts_receivable':
            ar = [(t, v) for (t, q), v in nf.items() if q == 0 and TRADE_AR_NOTE.match(t)]
            if len(ar) == 1:
                t, v = ar[0]
                r.update(status='mapped', value=v, tags=t, r_page='NOTE', nodes=f"{t}={v} [NOTE]",
                         why=f"no receivables line on the face; the composition note of another face line reports trade receivables {t}")
                r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'from_composition_note') if x)
        if dp == 'sbc':
            parts = sorted((t, v) for (t, q), v in nf.items() if q == 4 and SBC_PART.match(t))   # the name pattern excludes after-tax and tax-benefit amounts (they do not start with the expense name)
            if len(parts) >= 2:
                r.update(status='component_sum', value=sum(v for _, v in parts), tags='+'.join(t for t, _ in parts), r_page='NOTE',
                         nodes='; '.join(f"{t}={v} [NOTE]" for t, v in parts),
                         why='no share-based compensation total is printed; the sum of the award-type components the filing reports')
                r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'award_type_sum') if x)
    return rows


WEIGHTED_CLASS = {'weighted_basic_shares': 'WeightedAverageNumberOfSharesOutstandingBasic', 'weighted_diluted_shares': 'WeightedAverageNumberOfDilutedSharesOutstanding'}


def _diluted_class_total(diluted, facts):
    """X139: (total, kept classes, dropped classes) for weighted diluted shares reported only by class, or None. Every class with a
    diluted count needs one basic count; a class X is a converting class when another class Y's diluted count exceeds its basic count
    by basic(X) to 1.05 x basic(X) (Y's diluted count includes X's one-for-one conversion). At least two classes must remain and at least one is dropped."""
    basic = collections.defaultdict(set)
    for x in facts:
        q = x.split('|')
        if len(q) == 4 and q[0] == WEIGHTED_CLASS['weighted_basic_shares'] and q[1] == '4':
            m = re.fullmatch(r'(\w*ClassOfStock)=([^;=]+);', q[3])
            if m: basic[m.group(2)].add(D(q[2]))
    if set(basic) != set(diluted) or any(len(v) != 1 for v in basic.values()): return None
    b = {k: next(iter(v)) for k, v in basic.items()}
    # the converting class converts one-for-one: Y's increment over its basic count is X's basic count plus at most 5% (Y's own
    # dilutive awards); a class converting at another ratio (V Class B/C into Class A) proves nothing and the cell stays open
    dropped = sorted(x for x in diluted if any(y != x and b[x] > 0 and b[x] <= diluted[y] - b[y] <= b[x] * D('1.05') for y in diluted))
    kept = sorted(k for k in diluted if k not in dropped)
    if not dropped or len(kept) < 2 or any(diluted[k] < b[k] for k in kept): return None
    return sum(diluted[k] for k in kept), kept, dropped


def apply_weighted_class(rows, memberfacts):
    """Dhairya ruling 2026-11-16 (GOOG): weighted shares reported ONLY by share class (EPS note, no undimensioned fact).
    Basic: the classes are disjoint, so the class sum is the total (flag class_sum; the 11-13 multi-class ruling (c)). FY2019 A 299,402,000
    + B 46,527,000 + C 346,667,000 = 692,596,000. Diluted (X139, .94): a class converting into another class (Class B into Class A)
    is left out and the other classes' diluted counts are summed (Class A diluted + Class C diluted); otherwise open, flag
    reported_per_class, never absent (Class A diluted includes the conversion of Class B, so classes are not additive)."""
    for r in rows:
        dp = r['data_point']
        if dp not in WEIGHTED_CLASS or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own': continue
        vals = collections.defaultdict(set)
        for x in (memberfacts.get(r['accession']) or '').split('~'):
            q = x.split('|')
            if len(q) == 4 and q[0] == WEIGHTED_CLASS[dp] and q[1] == '4':
                m = re.fullmatch(r'(\w*ClassOfStock)=([^;=]+);', q[3])
                if m: vals[m.group(2)].add(D(q[2]))
        if len(vals) < 2 or any(len(v) > 1 for v in vals.values()): continue   # one class, or a class with two different values: no sum
        mem = {k: next(iter(v)) for k, v in vals.items()}
        if dp == 'weighted_basic_shares':
            parts = [(f'{WEIGHTED_CLASS[dp]}[ClassOfStock={k}]', v) for k, v in sorted(mem.items())]
            r.update(status='component_sum', value=sum(v for _, v in parts), tags='+'.join(p for p, _ in parts), r_page='NOTE',
                     nodes='; '.join(f'{p}={standard_inputs._plain(v)} [NOTE]' for p, v in parts),
                     why='weighted basic shares are reported only by share class; the classes are disjoint, so their sum is the total (ruling 2026-11-16)')
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'class_sum') if x)
        elif (conv := _diluted_class_total(mem, (memberfacts.get(r['accession']) or '').split('~'))) is not None:
            # X139 (.94, GOOG ruling: multi-class diluted = Class A diluted + Class C diluted): a class whose basic count sits inside
            # another class's diluted count (diluted(Y) - basic(Y) >= basic(X): Class B converts into Class A) is left out; the
            # other classes' diluted counts are disjoint, so their sum is the total. FY2019 A 346,342,000 + C 352,214,000 = 698,556,000.
            total, kept, dropped = conv
            parts = [(f'{WEIGHTED_CLASS[dp]}[ClassOfStock={k}]', mem[k]) for k in kept]
            r.update(status='component_sum', value=total, tags='+'.join(p for p, _ in parts), r_page='NOTE',
                     nodes='; '.join(f'{p}={standard_inputs._plain(v)} [NOTE]' for p, v in parts),
                     why=('weighted diluted shares are reported only by share class; ' + ', '.join(dropped)
                          + ' converts into another class whose diluted count includes it, so the total is the sum of the other classes (X139)'))
            r['flags'] = ';'.join(x for x in ((r.get('flags') or '').replace('never_reported', ''), 'class_sum', 'converted_class_excluded') if x).replace(';;', ';').strip(';')
        else:
            r['why'] = ('reported per class (' + ', '.join(f'{k} {standard_inputs._plain(v)}' for k, v in sorted(mem.items()))
                        + '); Class A diluted includes conversion of Class B, so classes are not additive')
            r['flags'] = ';'.join(x for x in ((r.get('flags') or '').replace('never_reported', ''), 'reported_per_class') if x).replace(';;', ';').strip(';')
    return rows


SBC_MEMBER_TAGS = ('AllocatedShareBasedCompensationExpense', 'ShareBasedCompensation')
SBC_SE_TAG = 'AdjustmentsToAdditionalPaidInCapitalSharebasedCompensationRequisiteServicePeriodRecognitionValue'


SPLIT_SHARE_DPS = ('weighted_basic_shares', 'weighted_diluted_shares', 'shares_outstanding')   # X142: the share counts re-based (EPS and DPS are never scaled; decision 2026-12-22 adds shares_outstanding)
SPLIT_PAIR_DPS = ('weighted_basic_shares', 'weighted_diluted_shares', 'shares_outstanding')   # a filed pair on a share count proves an event
SPLIT_RATIO_TAGS = ('StockholdersEquityNoteStockSplitConversionRatio1', 'StockholdersEquityNoteStockSplitConversionRatio')
SPLITS_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'stock_splits.csv')


def _clean_factor(q):
    """A whole split ratio n (or 3-for-2) as new/old, or its inverse for a reverse split; None otherwise."""
    if q <= 0: return None
    inv = q < 1
    x = 1 / q if inv else q
    n = x.to_integral_value()
    # X236: above 100 it is a filer units error (WRB 1,000x / 1.5 = 667), not a split
    if n > 100: return None
    if n >= 2 and abs(x - n) <= n * D('0.02'): f = n
    elif abs(x - D('1.5')) <= D('0.03'): f = D('1.5')
    else: return None
    return 1 / f if inv else f


def split_events(rows, filings, notefacts=None, compfacts=None, table=None):
    """X142 (.95, GOOG ruling generalised): the stock splits of each company, from the filings only. {cik: [event]}, event =
    dict(factor, lo, hi, evidence): every value a filing FILED on or before `lo` carries is on the pre-split basis, a filing filed
    on or after `hi` is on the post-split basis (share_basis.py principle: the basis belongs to the source filing, not the period).
    Evidence, merged per (cik, factor) where the windows overlap (the intersection):
      pair:  a latest-print share-count cell flagged split_adjusted (X92): the own filing (pre) and the later print (post) of one
             period differ by the clean ratio;
      fact:  StockholdersEquityNoteStockSplitConversionRatio(1) in a filing: hi = the first filing of a run of annual filings
             reporting that ratio, lo = the company's previous annual filing;
      table: rules/stock_splits.csv (ratio, effective date, the citing 10-K / 8-K accession).
    Overlapping windows that do not intersect are a conflict: no event."""
    fd = {f['a']: f['fd'] for f in filings}
    own = {(f['cik'], str(f['p'])): f['a'] for f in filings}
    raw = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] not in SPLIT_PAIR_DPS or 'split_adjusted' not in (r.get('flags') or ''): continue
        m = re.search(r'own filing (-?[\d.]+)\)', r.get('why') or '')
        a, b = own.get((r['cik'], str(r['period_end']))), r.get('accession')
        if not m or a not in fd or b not in fd or D(m.group(1)) == 0 or r.get('value') in (None, ''): continue
        f = _clean_factor(D(str(r['value'])) / D(m.group(1)))
        if f: raw[r['cik']].append(dict(factor=f, lo=fd[a], hi=fd[b], evidence={f"pair:{r['data_point']}:{a}>{b}"}))
    by_cik = collections.defaultdict(list)
    for f in filings: by_cik[f['cik']].append(f)
    for cik, fs in by_cik.items():
        fs.sort(key=lambda f: f['fd'])
        prev_ratio = None
        for i, f in enumerate(fs):
            rs = set()
            for src in ((notefacts or {}).get(f['a']), (compfacts or {}).get(f['a'])):
                for x in (src or '').split('~'):
                    q = x.split('|')
                    if len(q) >= 3 and q[0] in SPLIT_RATIO_TAGS:
                        try: rs.add(D(q[2]))
                        except Exception: pass
            ratio = next(iter(rs)) if len(rs) == 1 else None
            if ratio and ratio != prev_ratio and i > 0 and (fac := _clean_factor(ratio)):
                raw[cik].append(dict(factor=fac, lo=fs[i - 1]['fd'], hi=f['fd'], evidence={f"fact:{f['a']}"}))
            prev_ratio = ratio
    for t in (table if table is not None else (list(csv.DictReader(open(SPLITS_CSV))) if os.path.exists(SPLITS_CSV) else [])):
        e = date.fromisoformat(t['effective_date'])
        raw[t['cik']].append(dict(factor=D(t['ratio']), lo=str(date.fromordinal(e.toordinal() - 1)), hi=t['effective_date'], evidence={f"table:{t['accession']}"}))
    out = {}
    for cik, evs in raw.items():
        merged = []
        for e in sorted(evs, key=lambda e: (e['factor'], e['lo'])):
            m = next((x for x in merged if x['factor'] == e['factor'] and e['lo'] < x['hi'] and x['lo'] < e['hi']), None)
            if m is None:
                merged.append(dict(e, evidence=set(e['evidence'])))
            else:
                m.update(lo=max(m['lo'], e['lo']), hi=min(m['hi'], e['hi'])); m['evidence'] |= e['evidence']
        out[cik] = [e for e in merged if e['lo'] < e['hi']]
    return out


def apply_split_basis(rows, filings, events):
    """X142 (.95, Stage 3 Resolve / M1; Dhairya GOOG ruling: share counts before the 2022 20-for-1 split are served as derived
    values, the class sums x 20, on the post-split basis; EPS never scaled): a weighted basic / diluted share count whose SOURCE
    filing was filed before a split (split_events) is multiplied by the product of the ratios of every later split, status
    derived, flag split_basis_derived (the share count is no printed figure on that basis). A row filed inside an event's
    window (between the last pre-split and the first post-split evidence) is left as printed, flag split_basis_open."""
    fd = {f['a']: f['fd'] for f in filings}
    for r in rows:
        if r['data_point'] not in SPLIT_SHARE_DPS or r['status'] not in ('mapped', 'component_sum', 'derived') or r.get('value') in (None, ''): continue
        evs, F = events.get(r['cik']), fd.get(r.get('accession'))
        if not evs or not F: continue
        if any(e['lo'] < F < e['hi'] for e in evs):
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'split_basis_open') if x); continue
        later = [e for e in evs if F <= e['lo']]
        if not later: continue
        fac = D(1)
        for e in later: fac *= e['factor']
        if fac == 1: continue
        old = D(str(r['value']))
        new = old * fac
        if new != new.to_integral_value(): new = new.to_integral_value()
        was = r['status']
        r.update(status='derived', value=new,
                 why=(r.get('why') or '') + f"; split basis (X142): filed {F} before {len(later)} stock split(s) ("
                     + ', '.join(f"{e['factor']}-for-1 between {e['lo']} and {e['hi']} [{'; '.join(sorted(e['evidence']))}]" for e in later)
                     + f"): the {was} value {standard_inputs._plain(old)} x {standard_inputs._plain(fac)} = {standard_inputs._plain(new)} on the post-split basis (derived; EPS is never scaled)")
        r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'split_basis_derived') if x)
    return rows


def apply_sbc_equity_statement(rows, memberfacts):
    """X122 (.89; registry data_points.csv sbc fallback 2, ruling 2026-11-21 (a)): sbc is the cash-flow add-back; a filing that
    prints no add-back (the cell is not_presented, or only a note award-type sum, which is no registry step) takes the equity
    statement's share-based compensation line of the SAME filing: the APIC column fact (EquityComponents=AdditionalPaidInCapital)
    of AdjustmentsToAdditionalPaidInCapitalSharebasedCompensationRequisiteServicePeriodRecognitionValue, exactly one twelve-month
    value. One source per row: the equity-statement fact replaces the award-type sum, never adds to it (CB FY2014-20 and 2025:
    'Share-based compensation expense' 400 vs note options 91 + restricted 308 = 399). A row served from the CF add-back is never
    touched."""
    for r in rows:
        if r['data_point'] != 'sbc' or (r.get('column') or 'own') != 'own': continue
        if not (r['status'] == 'not_presented' or (r['status'] == 'component_sum' and 'award_type_member_sum' in (r.get('flags') or ''))): continue
        vals = {D(q[2]) for q in (x.split('|') for x in (memberfacts.get(r['accession']) or '').split('~'))
                if len(q) == 4 and q[0] == SBC_SE_TAG and q[1] == '4' and q[3].rstrip(';') == 'EquityComponents=AdditionalPaidInCapital'}
        if len(vals) != 1: continue
        v = vals.pop()
        was = f"{r['status']}={r.get('value')}" if r['status'] == 'component_sum' else r['status']
        r.update(status='mapped', value=v, tags=SBC_SE_TAG, r_page='',
                 nodes=f"{SBC_SE_TAG}[EquityComponents=AdditionalPaidInCapital]={standard_inputs._plain(v)} [SE]",
                 why=f"no cash-flow share-based compensation add-back: the equity statement's APIC line of the same filing (registry sbc fallback 2; replaces {was})")
        r['flags'] = ';'.join(x for x in ((r.get('flags') or '').replace('award_type_member_sum', ''), 'sbc_equity_statement') if x).replace(';;', ';').strip(';')
    return rows


def apply_sbc_award_members(rows, memberfacts):
    """Open-shown queue 2026-11-16 (MO, PM, VZ were 'never reported'): a filing that reports share-based compensation expense ONLY by
    award type (AllocatedShareBasedCompensationExpense / ShareBasedCompensation on the single AwardType axis, no undimensioned total)
    does report the data point. Two or more distinct award types -> sbc is their sum (flag award_type_member_sum; MO FY2019 PSU 4 +
    restricted stock and RSUs 28 = 32, as the note text states). One award type cannot prove a total: the cell stays open but is never an
    absence (flag reported_by_award_type). Members whose names contain one another (a combined member beside its parts) are not summed."""
    for r in rows:
        if r['data_point'] != 'sbc' or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own': continue
        by = collections.defaultdict(dict)   # (element, axis) -> member -> value; one axis at a time, never mixed
        for x in (memberfacts.get(r['accession']) or '').split('~'):
            q = x.split('|')
            if len(q) == 4 and q[0] in SBC_MEMBER_TAGS and q[1] == '4':
                m = re.fullmatch(r'(AwardType|PlanName)=([^;=]+);', q[3])   # Dhairya 2026-11-16: a plan split counts like an award split (SCCO)
                if m: by[(q[0], m.group(1))][m.group(2)] = D(q[2])
        if not by: continue
        key = next((k for k in sorted(by) if len(by[k]) >= 2), None) or sorted(by)[0]
        t, axis = key
        mem = by[key]
        names = sorted(mem)
        overlap = any(a != b and a.lower() in b.lower() for a in names for b in names)
        if len(mem) >= 2 and not overlap and all(v > 0 for v in mem.values()):
            parts = [(f'{t}[{axis}={m}]', mem[m]) for m in names]
            r.update(status='component_sum', value=sum(v for _, v in parts), tags='+'.join(p for p, _ in parts), r_page='NOTE',
                     nodes='; '.join(f'{p}={standard_inputs._plain(v)} [NOTE]' for p, v in parts),
                     why='share-based compensation expense is reported only by award type: the sum of the award types')
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'award_type_member_sum') if x)
        else:
            r['why'] = f"share-based compensation expense is reported only by award type ({', '.join(f'{m} {standard_inputs._plain(v)}' for m, v in mem.items())}); one award type does not prove the total"
            r['flags'] = ';'.join(x for x in ((r.get('flags') or '').replace('never_reported', ''), 'reported_by_award_type') if x).replace(';;', ';').strip(';')
    return rows


def apply_sbc_note_expense(rows):
    """X127 (.90; registry data_points.csv sbc fallback 3, Dhairya 2026-11-23, MO): a company that prints no cash-flow add-back and
    no gross equity-statement line in ANY year (its equity line is net of withholding, 'Stock award activity') reports sbc only as
    the note's stated pre-tax compensation expense (AllocatedShareBasedCompensationExpense by award type). That note expense serves
    the WHOLE row, one source per row (run after the filing reads): a year with one award type (MO FY2015-16, restricted stock and RSUs only; PSUs start in
    FY2017) takes that stated expense, the award-type sums keep theirs; every such row carries the badge flag as_printed:note.
    A company with any CF add-back or equity-statement sbc row is never touched (the award sum is then not the row's source)."""
    by = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] == 'sbc': by[r.get('cik')].append(r)
    for ck, rs in by.items():
        note = [r for r in rs if 'award_type_member_sum' in (r.get('flags') or '') or 'reported_by_award_type' in (r.get('flags') or '')]
        # another source in the row: an XBRL add-back / equity line (a valued row the resolver made itself), or a filing read
        # that REPLACED an award-type sum with a different figure (CB FY2021-25: the equity statement's 'Share-based
        # compensation expense'); a read that fills a blank year (MO FY2015-16, replaces:not_presented) is no other source
        other = [r for r in rs if r not in note and r['status'] in ('mapped', 'component_sum', 'derived')
                 and ('filing_read' not in (r.get('flags') or '') or 'replaces:component_sum' in (r.get('flags') or '')
                      or 'replaces:mapped' in (r.get('flags') or ''))]
        note += [r for r in rs if r not in note and r not in other and r['status'] == 'mapped']
        if not note or other or not any('award_type_member_sum' in (r.get('flags') or '') for r in note): continue
        for r in note:
            if 'reported_by_award_type' in (r.get('flags') or '') and r['status'] == 'not_presented':
                m = re.search(r'reported only by award type \((\w+) (-?[\d.]+)\)', r.get('why') or '')
                if not m or D(m.group(2)) <= 0: continue
                r.update(status='mapped', value=D(m.group(2)), tags=f"AllocatedShareBasedCompensationExpense[AwardType={m.group(1)}]", r_page='NOTE',
                         nodes=f"AllocatedShareBasedCompensationExpense[AwardType={m.group(1)}]={m.group(2)} [NOTE]",
                         why=f"the note's stated pre-tax share-based compensation expense ({m.group(1)}, the only award type of the year); the company prints "
                             "no cash-flow add-back and no gross equity-statement line in any year (registry sbc fallback 3, Dhairya 2026-11-23)")
                r['flags'] = ';'.join(x for x in (r.get('flags') or '').split(';') if x and x not in ('reported_by_award_type', 'never_reported'))
            if r['status'] in ('mapped', 'component_sum'):
                r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'as_printed:note') if x)
    return rows


NET_INTEREST_EXPENSE_TAGS = ('InterestIncomeExpenseNet', 'InterestIncomeExpenseNonoperatingNet', 'InterestRevenueExpenseNet')
INTEREST_EXPENSE_NET_LABEL = re.compile(r"^interest expense\s*[-,–—]?\s*net\b(?!\s+of\s+capitali[sz]ed)", re.I)   # 'net of capitalized interest' is no combined line
INTEREST_DIVIDEND_LABEL = re.compile(r"^interest and dividend income\b", re.I)


def _combined_line_label(r):
    m = re.search(r"'([^']+)'", r.get('why') or '') or re.search(r"'([^']+)'", r.get('nodes') or '')
    return m.group(1).strip() if m else ''


def apply_combined_interest_lines(rows, filings):
    """X125 (.90; registry data_points.csv fallback 2 of interest_expense and interest_income, founder standard 2026-11-22: a
    printed combined line is a VALUE with a badge; reverses the X17 only_combined hide for these two lines): a cell whose only
    printed line is
      interest_expense: 'Interest expense - net' / 'Interest expense, net' (InterestIncomeExpenseNet and its nonoperating /
                        revenue variants, an income-minus-expense element): value = minus the stored fact (expense positive);
      interest_income:  InvestmentIncomeInterestAndDividend labelled 'Interest and dividend income' or unlabelled (a note fact;
                        ruling 3: interest-and-dividend income counts as interest income);
    is served as that line (mapped), flag combined:<printed label> (ETN FY2014-18/2022-23, QCOM FY2017-26). A wider label
    ('Investment and other income', 'Interest and other income, net') or a non-positive result stays combined."""
    F = {f['a']: f for f in filings}
    for r in rows:
        dp = r['data_point']
        if r['status'] != 'combined' or dp not in ('interest_expense', 'interest_income') or (r.get('column') or 'own') != 'own': continue
        m = re.match(r'^-?(\w+)(?:\[[^\]]*\])?(?:=(-?[\d.]+))?', r.get('nodes') or '')
        if not m: continue
        tag, label = m.group(1), _combined_line_label(r)
        if dp == 'interest_expense':
            if tag not in NET_INTEREST_EXPENSE_TAGS or not INTEREST_EXPENSE_NET_LABEL.match(label): continue
        elif tag != 'InvestmentIncomeInterestAndDividend' or (label and not INTEREST_DIVIDEND_LABEL.match(label)):
            continue
        v = D(m.group(2)) if m.group(2) else None
        loc = re.search(r'\[(R\d+\.htm)(?::(\d+))?\]', r.get('nodes') or '')
        if v is None and F.get(r['accession']):
            vs = [l['val'] for l in face(parse(F[r['accession']])[0], 'IS') if l['tag'] == tag and l['val'] is not None]
            v = vs[0] if len(set(vs)) == 1 else None
        if v is None: continue
        val = -v if dp == 'interest_expense' else v
        if val <= 0: continue
        lab = label or ('Interest and dividend income' if dp == 'interest_income' else 'Interest expense, net')
        badge = 'combined:' + lab.replace('%', '%25').replace(';', '%3B').replace(',', '%2C')
        where = f"[{loc.group(1)}{':' + loc.group(2) if loc and loc.group(2) else ''}]" if loc else '[NOTE]'
        r.update(status='mapped', value=val, tags=tag, nodes=f"{'-' if dp == 'interest_expense' else ''}{tag}={standard_inputs._plain(v)} {where}",
                 why=f"the only printed line holding {dp} is the combined line '{lab}' ({tag}); served as that line with the badge "
                     f"{badge} (registry {dp} fallback 2, founder standard 2026-11-22)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')] + [badge])
    return rows


LOAN_AXIS = re.compile(r'^\w*FinancingReceivable\w*=([^;=]+);$')


def apply_member_loans(rows, filings, memberfacts):
    """Dhairya ruling 2026-11-16 (AXP): Card Member loans are loans; Card Member RECEIVABLES (charge balances due in full) are not.
    When the balance-sheet loans line ('Financing receivables, net', NotesReceivableNet) prints no consolidated value and its facts
    carry financing-receivable class members only, loans_net = the loan members (every member not named a receivable), net, flag
    member_sum, and only when ALL the line's members plus the other calc children of Assets tie to the printed total assets
    (AXP FY2022: 228,354 - 61,396 other assets = 104,217 + 57,384 + 5,357). Without the tie the cell stays open."""
    F_ = {f['a']: f for f in filings}
    alts = [t for R in ROLES if R['data_point'] == 'loans_net' for a in R['alternatives'].split('|') for t in a.split('+') if t]
    for r in rows:
        if r['data_point'] != 'loans_net' or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or r['accession'] not in F_: continue
        f = F_[r['accession']]
        L, arcs = parse(f)
        bs = {l['tag']: l for l in face(L, 'BS')}
        line = next((bs[t] for t in alts if t in bs and bs[t]['val'] is None), None)
        if not line or 'Assets' not in bs or bs['Assets']['val'] is None: continue
        mem = {}
        for x in (memberfacts.get(r['accession']) or '').split('~'):
            p = x.split('|')
            if len(p) == 4 and p[0] == line['tag'] and p[1] == '0' and LOAN_AXIS.match(p[3]): mem[LOAN_AXIS.match(p[3]).group(1)] = D(p[2])
        loans = {m: v for m, v in mem.items() if not re.search(r'(?i)receivable', m)}
        if not loans or len(loans) == len(mem): continue
        kids = [c for c, w in (children(arcs, 'Assets', {t: l for t, l in bs.items() if l['val'] is not None}) or []) if c != line['tag']]
        if not kids or any(bs.get(c) is None or bs[c]['val'] is None for c in kids): continue
        tot = sum(bs[c]['val'] for c in kids) + sum(mem.values())
        if abs(tot - bs['Assets']['val']) > tol(bs['Assets']['val']): continue
        r.update(status='component_sum', value=sum(loans.values()), tags='+'.join(f"{line['tag']}[{m}]" for m in loans),
                 nodes='; '.join(f"{line['tag']}[FinancingReceivableClass={m}]={v} [R{line['rep']}.htm:{line['ln']}]" for m, v in loans.items()),
                 why=f"'{line['lb']}' prints its classes only; loans = {', '.join(loans)} (receivable classes {', '.join(m for m in mem if m not in loans)} excluded); all classes with the other assets tie to total assets {bs['Assets']['val']} (ruling 2026-11-16)")
        r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'member_sum') if x)
    return rows


EPS_TAGS = {'basic_eps': ('EarningsPerShareBasic', 'IncomeLossFromContinuingOperationsPerBasicShare', 'EarningsPerShareBasicAndDiluted'),
            'diluted_eps': ('EarningsPerShareDiluted', 'IncomeLossFromContinuingOperationsPerDilutedShare', 'EarningsPerShareBasicAndDiluted')}


def apply_eps_per_class(rows, filings):
    """A per-share line the income statement prints with no consolidated value (its facts carry ClassOfStock members only: DELL FY2017-19
    DHI Group / Class V, GOOG FY2015 Class A and B / Class C) is no single EPS: combined, flag eps_per_class, so the year hides as
    'reported only per class' instead of reading as a missing line. Own 10-K cells still not_presented only."""
    F_ = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] not in EPS_TAGS or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or r['accession'] not in F_: continue
        L = [x.split('|') for x in (F_[r['accession']].get('lines') or '').split('~')]
        hit = next((p for p in L if len(p) > 8 and p[0] == 'IS' and (p[3] in EPS_TAGS[r['data_point']] or p[3] == ('EarningsPerShareBasicAbstract' if r['data_point'] == 'basic_eps' else 'EarningsPerShareDilutedAbstract'))
                    and p[8] in ('', None)), None)
        if not hit: continue
        r.update(status='combined', tags=hit[3], value=None, r_page=f"R{hit[1]}.htm", nodes=f"{hit[3]} [R{hit[1]}.htm:{hit[2]}]",
                 why=f"the income statement prints '{hit[7]}' per class of stock only (no consolidated per-share fact): no single {r['data_point']}")
        r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'eps_per_class') if x)
    return rows


def dp_elements(dp):
    """Every element the resolver reads for a data point: the role alternatives and combined lines (rules/roles.csv), plus the CF family
    lists (resolve_cf). Empty when the data point has no element list: absence is then never claimed."""
    out = set()
    for R in ROLES:
        if R['data_point'] == dp:
            for alt in (R.get('alternatives') or '').split('|') + (R.get('combined_if') or '').split('|'):
                out |= {t for t in alt.split('+') if t}
    cf = {'capex': resolve_cf.CAPEX,
          'share_buybacks': ['PaymentsForRepurchaseOfCommonStock', 'PaymentsForRepurchaseOfEquity', 'PaymentsRelatedToCommonStockRepurchaseAndTaxWithholdingForShareBasedCompensation'],
          'dividends_paid': ['PaymentsOfDividendsCommonStock', 'PaymentsOfOrdinaryDividends', 'PaymentsOfDividends', 'PaymentsOfCapitalDistribution', 'CashDistributionsToStockholders'],
          'sbc': ['ShareBasedCompensation', 'AllocatedShareBasedCompensationExpense']}
    out |= set(cf.get(dp, []))
    if dp in resolve_cf.WC: out |= set(resolve_cf.WC[dp]['fam']) | set(resolve_cf.WC[dp]['comb'])
    out |= set(NARROW.get(dp, []))
    return out


NOTE_NAME_RX = {'cash_paid_for_interest': re.compile(r'(?i)^interestpaid\w*$|^\w*paidforinterest$'),
                'amortization_of_intangibles': re.compile(r'(?i)^amortizationof\w*intangible\w*$')}   # a filer's own element named for a note data point (QCOM, CRM)
# a qualifier in the name makes it a component, never the whole figure (ANET lease-financing interest, PANW contractual interest, STX 'excluding
# amount included in cost of revenue')
NOTE_NAME_NOT = re.compile(r'(?i)lease|contractual|notes|loan|payable|capitaliz|excluding|exclusive|portion|component|convertible|debt|financing|discontinued|foreign|domestic|segment')
ABSENT_RX = {'total_debt': total_debt.DEBT, 'gross_profit': re.compile(r'^GrossProfit$'), 'current_assets': re.compile(r'^AssetsCurrent$'), 'current_liabilities': re.compile(r'^LiabilitiesCurrent$')}   # data points read by pattern (total_debt.py) or by the core statement tree
ABSENT_STMT = {'total_debt': 'BS'}
# a line the family itself excludes never blocks absence (BA 'Treasury shares issued for 401(k) contribution', AMD 'Issuance of treasury stock
# to partially settle debt', PM 'Sale (purchase) of subsidiary shares to/(from) noncontrolling interests')
ABSENT_NOT = {'share_buybacks': re.compile(resolve_cf.BUY_NOT.pattern + r'|issued|contribution|non-?cash'), 'dividends_paid': resolve_cf.DIV_NOT}
ABSENT_LABEL = {'total_debt': total_debt.LABEL_DEBT, 'share_buybacks': resolve_cf.BUY_LABEL, 'dividends_paid': resolve_cf.DIV_LABEL, 'sbc': resolve_cf.SBC_LABEL, 'capex': resolve_cf.CAPEX_LABEL}


def _absence_blocked():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'absence_blocked.csv')
    return {(r['accession'], r['data_point']) for r in csv.DictReader(open(p))} if os.path.exists(p) else set()


ABSENCE_BLOCKED = _absence_blocked()


def apply_absent_in_own_filing(rows, filings, notefacts, compfacts):
    """Dhairya ruling 2026-11-16 (the 706 gap years): a not_presented cell of the own 10-K is flagged absent_in_own_filing only when the
    resolver proves absence from that filing: no face line on ANY statement under the data point's elements (valued or not), no custom
    face line whose label names it (CF families), no undimensioned fact of those elements in the filing, and no later 10-K holding a
    fact of those elements for the year (that year is filled or replayed instead, never hidden). The display hides such a cell as
    HIDDEN_YEAR with the 10-K's accession as evidence; buybacks and dividends are never shown as 0 without a printed dash."""
    F_ = {f['a']: f for f in filings}
    later = collections.defaultdict(list)
    for f in filings: later[f['cik']].append(f)
    cor_valued = {r['accession']: True for r in rows if r['data_point'] == 'cost_of_revenue' and r['status'] in VALUED and (r.get('column') or 'own') == 'own'}
    for r in rows:
        if r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own' or r['accession'] not in F_: continue
        if any(x in (r.get('flags') or '') for x in ('before_first_10k', 'line_not_printed', 'reported_by_award_type', 'reported_per_class')): continue
        if (r['accession'], r['data_point']) in ABSENCE_BLOCKED: continue   # a verifier found the figure printed (a part, or untagged): open, never hidden
        E = dp_elements(r['data_point'])
        rx = ABSENT_RX.get(r['data_point'])
        if not E and not rx: continue
        inE = (lambda t: t in E or bool(rx and rx.match(t)))
        if r['data_point'] == 'gross_profit' and cor_valued.get(r['accession']): continue   # derivable from revenue and cost of revenue
        f = F_[r['accession']]
        L = [x.split('|') for x in (f.get('lines') or '').split('~')]
        if any(len(p) > 3 and inE(p[3]) for p in L): continue
        if r['data_point'] in FACE_LABEL and any(len(p) > 7 and p[0] in ('BS', 'IS', 'CF') and FACE_LABEL[r['data_point']].search(p[7].strip()) for p in L): continue   # label names it (AT&T)
        if LEARNED.get(r['data_point']) and any(len(p) > 7 and p[0] in ('BS', 'IS', 'CF') and norm_label(p[7]) in LEARNED[r['data_point']] for p in L): continue   # a label that served it at other companies (library)
        lab = ABSENT_LABEL.get(r['data_point'])
        if lab and any(len(p) > 7 and p[0] == ABSENT_STMT.get(r['data_point'], 'CF') and lab.search(p[7]) and not (ABSENT_NOT.get(r['data_point']) and ABSENT_NOT[r['data_point']].search(p[7])) and not p[3].endswith('Shares') and not (r['data_point'] == 'total_debt' and total_debt.NOTDEBT.search(p[7])) for p in L): continue   # a share-count line is not the money line (DHR 'Shares held as Treasury shares')
        nf = note_facts(notefacts.get(r['accession']))
        if any(inE(t) for t, _q in nf): continue
        if (r['data_point'] == 'accounts_receivable' and any(TRADE_AR_NOTE.match(t) or t.startswith('PremiumsReceivable') for t, _q in nf)) or (r['data_point'] == 'sbc' and any(SBC_PART.match(t) for t, _q in nf)): continue
        if r['data_point'] in NOTE_NAME_RX and any(NOTE_NAME_RX[r['data_point']].match(t) for t, _q in nf): continue   # any element named for it, component or not, blocks a hide   # a custom element named for it (QCOM)
        pe = str(r['period_end'])
        if any(g['a'] != f['a'] and g['p'] > f['p'] and any(len(x) == 4 and inE(x[0]) and x[3] == pe for x in (y.split('|') for y in (compfacts.get(g['a']) or '').split('~')))
               for g in later[f['cik']]): continue
        r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'absent_in_own_filing') if x)
        r['why'] = (r.get('why') or '') + f" | absent in own filing {r['accession']}: no face line on any statement, no undimensioned fact of {len(E)} element(s), no later 10-K fact for the year"
    return rows


# founder decision 2026-11-16 (split combined lines from the note): a combined face line beside an undimensioned note fact of the data
# point's own narrow element; the role stops at the combined line before it reads the notes, so the narrow fact was never served
NARROW = {'depreciation_and_amortization': ['DepreciationDepletionAndAmortization', 'DepreciationAndAmortization'],
          'amortization_of_intangibles': ['AmortizationOfIntangibleAssets'],
          'dividends_paid': ['PaymentsOfDividendsCommonStock'],
          'share_buybacks': ['PaymentsForRepurchaseOfCommonStock'],
          'capex': ['PaymentsToAcquirePropertyPlantAndEquipment'],
          'cf_ap_change': ['IncreaseDecreaseInAccountsPayable', 'IncreaseDecreaseInAccountsPayableTrade'],
          'cf_ar_change': ['IncreaseDecreaseInAccountsReceivable'],
          'accounts_payable': ['AccountsPayableCurrent', 'AccountsPayableTradeCurrent'],
          'cash_and_equivalents': ['CashAndCashEquivalentsAtCarryingValue'],
          'interest_expense': ['InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt'],
          'interest_income': ['InvestmentIncomeInterest', 'InterestIncomeOther', 'InterestIncomeNonoperating'],
          'operating_expenses': ['OperatingExpenses'],
          'sga_expense': ['SellingGeneralAndAdministrativeExpense']}


def apply_note_split(rows, notefacts, compfacts=None):
    """A combined own cell whose filing reports the data point's own narrow element as an undimensioned fact (§AG) serves that fact:
    the part of the combined line the note names (WFC 'Depreciation, amortization and accretion' -> DepreciationAndAmortization;
    WELL 'Cash distributions to stockholders' -> PaymentsOfDividendsCommonStock). The part never exceeds the line it sits in."""
    own = collections.defaultdict(list)
    for x in rows:
        if (x.get('column') or 'own') == 'own' and x.get('cik'): own[(x['cik'], x['data_point'])].append(x)
    nxt_of = {}
    for (cik, dp_), lst in own.items():
        lst = sorted(lst, key=lambda x: str(x['period_end']))
        for a_, b_ in zip(lst, lst[1:]):
            if 330 <= (date.fromisoformat(str(b_['period_end'])) - date.fromisoformat(str(a_['period_end']))).days <= 400: nxt_of[(cik, dp_, str(a_['period_end']))] = b_
    for r in rows:
        dp = r['data_point']
        if r['status'] != 'combined' or dp not in NARROW or (r.get('column') or 'own') != 'own': continue
        notes = note_facts(notefacts.get(r['accession']))
        q = 0 if dp in INSTANT_DPS else 4
        line = re.match(r'^-?(\w+)(?:=(-?[\d.]+))?', _split_parts(r.get('nodes') or '')[0]) if r.get('nodes') else None
        lt, lv = (line.group(1), D(line.group(2)) if line.group(2) else None) if line else (None, None)
        hit = next(((t, notes[(t, q)]) for t in NARROW[dp] if t != lt and notes.get((t, q)) is not None), None)
        src = None
        if hit is None and compfacts is not None:
            # GEV FY2024 AP: the next 10-K's note prints the narrow element in its FY-1 column (AccountsPayableTradeCurrent 2024-12-31)
            nxt = nxt_of.get((r.get('cik'), dp, str(r['period_end'])))
            if nxt is not None:
                vals = {t: {D(v_) for t_, qq, v_, dd in standard_inputs._facts(compfacts.get(nxt['accession']), 4) if t_ == t and int(qq) == q and dd == str(r['period_end'])} for t in NARROW[dp] if t != lt}
                hit = next(((t, vs.pop()) for t, vs in vals.items() if len(vs) == 1), None)
                src = nxt['accession'] if hit else None
        if hit is None: continue
        t, v = hit
        if lv is not None and abs(v) > abs(lv): continue   # a part is never larger than the line that holds it
        from resolve import unit
        if lv is not None and lv != 0 and unit(v) > unit(lv): continue   # a rounded narrative figure is not a table part (WFC premises depreciation '$1.2 billion')
        if dp == 'depreciation_and_amortization' and lv is not None and abs(v) < abs(lv) / 2: continue   # D&A is the bulk of a 'D&A and other' line (VLO FY2025 63 of 2,6xx)
        r.update(status='mapped', value=v, tags=t, nodes=f"{t}={v} [NOTE{'@' + src if src else ''}]",
                 **({'accession': src, 'column': 'comparative'} if src else {}),
                 why=f"the face prints only the combined line {lt or ''}; the filing reports {t} as an undimensioned fact: the data point's part of that line (founder decision 2026-11-16: combined lines split)")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'note_split') if x)
    return rows


def apply_non_trade_ar_change(rows, filings):
    """X242: the last guard for cf_ar_change. resolve_cf drops a line labelled as a non-trade receivable, but the combined-line
    steps (X133/X137/X143) and the later-filing fills can serve its element again: a cell whose element every CF line of the
    cited filing labels non-trade (brokerage, income tax ...) is held, with the label as the reason."""
    barred = resolve_cf._cell_rules().non_trade_ar_change
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'cf_ar_change' or r.get('value') in (None, '') or r.get('accession') not in F: continue
        m = re.match(r'-?(IncreaseDecreaseIn\w+)', r.get('nodes') or '')
        labels = [l['lb'] for l in resolve_cf.parse(F[r['accession']])[0] if m and l['st'] == 'CF' and l['tag'] == m.group(1)]
        if not labels or not all(barred(x) for x in labels): continue
        r.update(status='no_role', value=None, why=f"CF prints '{labels[0]}' ({m.group(1)}): a non-trade receivable never serves cf_ar_change (X242)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and not x.startswith('combined:')] + ['non_trade_receivable'])
    return rows


def da_coverage_reads(path=None):
    """{(cik10, period_end): row} of rules/da_note_excludes_intangibles.csv: filing reads of a D&A note line that names its asset
    classes without intangibles."""
    p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'da_note_excludes_intangibles.csv')
    if not os.path.exists(p): return {}
    return {(r['cik'].zfill(10), r['period_end']): r for r in csv.DictReader(open(p, newline=''))}


DDA, AM = 'DepreciationDepletionAndAmortization', 'AmortizationOfIntangibleAssets'


def is_face_da_total(f):
    """The one D&A total printed on the income-statement face (the line's (tag, value, report, line)), or None. Impure lines
    (accretion, impairment and the other resolve_is.NOT_DA words) and two different figures are no total."""
    hit = [l for l in resolve_cf.face(resolve_cf.parse(f)[0], 'IS') if l['val'] is not None and not l['custom']
           and (resolve_is.DA_TOT.match(l['tag']) or resolve_is.DA_TOT_LB.search(l['lb'] or ''))
           and not resolve_is.NOT_DA.search(l['lb'] or '') and not resolve_is.ACC.search(l['tag'])
           and not re.search(r'(?i)excluding', l['tag'] + ' ' + (l['lb'] or ''))]
    return hit[0] if len({l['val'] for l in hit}) == 1 else None


def _year_facts(acc, period, F, notefacts, compfacts):
    """{tag: value} of a filing's undimensioned annual facts for `period`: its own note facts, else its comparative columns."""
    if acc in F and str(F[acc]['p']) == period: return {t: v for (t, q), v in note_facts(notefacts.get(acc)).items() if q == 4}
    return {t: D(v) for t, q, v, d in standard_inputs._facts((compfacts or {}).get(acc), 4) if int(q) == 4 and d == period}


def da_note_covers(evidence, facts):
    """True when the filing shows its D&A note fact holds the intangible amortization: a calculation tree puts it under the fact,
    the filer's label of the fact names intangibles, or the depreciation and intangible-amortization facts add up to it."""
    e = evidence or {}
    if AM in e.get('dda_calc', ()) or any(re.search(r'(?i)intangible', x) for x in e.get('dda_labels', ())): return True
    dep = facts.get('Depreciation')
    return dep is not None and abs(dep + facts[AM] - facts[DDA]) <= max(D(1000000), abs(facts[DDA]) * D('0.005'))   # each figure is rounded, and a small other amortization may sit in the total (CE FY2023 706 = 540 + 164 + 2)


_CF_DA_WORD = re.compile(r'(?i)depreciation|depletion|amorti[sz]ation')
_CF_DA_REFUSED = re.compile(r'(?i)and other|accretion|debt (discount and )?issu|deferred (financing|debt)|right[- ]of[- ]use')
_CF_DA_PART = re.compile(r'^Depreciation(?!.*(Accretion|Impairment))|AmortizationOf(Acquired)?IntangibleAssets')


_CF_IMPAIR = re.compile(r'(?i)impair|write[- ]?(down|off)')
# a long-lived asset impairment or write-down element (not inventory, receivables, investments, securities or debt costs)
_IMPAIR_ASSET = re.compile(r'(?i)^(?!.*(Inventory|Receivable|Investment|Securit|Allowance|Debt|DoubtfulAccounts)).*(Impair|Write-?Down)')
# the zero of a narrower class (intangibles, assets to be disposed of) shows nothing about plant in use
_IMPAIR_ZERO = re.compile(r'^(AssetImpairmentCharges|TangibleAssetImpairmentCharges|ImpairmentOfLongLivedAssetsHeldForUse)$')
_GOODWILL_ONLY = re.compile(r'^GoodwillImpairmentLoss$')
DA_IMPAIRMENT_READS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'da_impairment_reads.csv')


def da_impairment_reads(path=None):
    """{(cik, period_end): row} of the filing reads on D&A lines that name impairment: kind 'nil' (the filing states no long-lived
    impairment) or 'total' (it prints the D&A total without it)."""
    path = path or DA_IMPAIRMENT_READS
    return {(x['cik'].zfill(10), x['period_end']): x for x in csv.DictReader(open(path))} if os.path.exists(path) else {}


def impairment_zero_tagged(impairments, f, period, F):
    """True when the cited filing `f` tags a zero long-lived impairment for `period` and no filing of the company (`f` and its
    others in F) a non-zero one. Only the cited filing's own loaded facts can show the zero, and not one whose element a statement
    line of that filing prints: that line is another component than the D&A line's (OPTU FY2018: 'Impairment of assets included in
    restructuring charges' is zero). impairments = rules/cf_line_impairment.jsonl, [tag, end, value, dim]. A goodwill impairment does not count
    when the cash-flow statement prints it on a line of its own. The tagged amounts are never used as figures: they are wrong in
    size and year too often (.runs/2026-12-26-da-impairment-verify.md)."""
    own_goodwill = any(re.search(r'(?i)goodwill', l['lb'] or '') and not _CF_DA_WORD.search(l['lb'] or '') for l in _cf_operating(f)[0] or ())
    facts = [x for a, g in F.items() if a == f['a'] or g.get('cik') == f.get('cik') for x in impairments.get(a) or ()]
    for tag, end, v, dim in facts:
        if str(end) != period or not _IMPAIR_ASSET.search(tag): continue
        if D(v) and not (own_goodwill and _GOODWILL_ONLY.match(tag)): return False
    printed = {l['tag'] for l in resolve_cf.parse(f)[0] if l['st'] in ('CF', 'IS')}
    return any(str(end) == period and not D(v) and not int(dim) and _IMPAIR_ZERO.match(tag) and tag not in printed
               for tag, end, v, dim in impairments.get(f['a']) or ())


def face_total_without_impairment(f, claim, year):
    """(line, value) of the D&A total the income statement prints beside its own impairment lines, when that total plus those
    lines is exactly the claimed cash-flow figure (RRC FY2018: 635,467 + 22,614 = 658,081); else None. `year` = line -> figure
    in the cell's column."""
    face_is = [l for l in resolve_cf.face(resolve_cf.parse(f)[0], 'IS') if l['val'] is not None]
    # the reconciliation is the proof, so any D&A-and-amortization label will do (RRC starts 'Depletion, ...')
    totals = {year(l): l for l in face_is if not l['custom'] and re.search(r'(?i)depreciation|depletion', l['lb'] or '')
              and re.search(r'(?i)amorti[sz]ation', l['lb'] or '') and not resolve_is.NOT_DA.search(l['lb'] or '')}
    if len(totals) != 1: return None
    (total, line), = totals.items()
    if total is None or total >= claim: return None
    parts = [v for v in (year(l) for l in face_is if _CF_IMPAIR.search(l['lb'] or '') and not _CF_DA_WORD.search(l['lb'] or '')) if v]
    return (line, total) if claim - total in parts or (parts and claim - total == sum(set(parts))) else None


def _cf_operating(f):
    """(cash-flow face lines above the operating total, calc arcs); lines None without that total."""
    L, arcs = resolve_cf.parse(f)
    cf = resolve_cf.face(L, 'CF')
    # the operating section ends at its total; the section's abstract heading carries the same name
    end = next((l['ln'] for l in cf if re.match(r'^NetCashProvidedByUsedInOperatingActivities(ContinuingOperations)?$', l['tag'])), None)
    return (None if end is None else [l for l in cf if l['ln'] < end]), arcs


def cf_da_impairment(f, period, claim, column_facts):
    """The cited filing's cash-flow statement against a D&A figure. None: it names impairment on no D&A line. 'equal': the claim is
    such a line's figure in the cell's year. 'unverified': it cannot be told (no cited filing, no operating cash-flow total, no
    figure for the year, or another figure than the line's)."""
    lines = _cf_operating(f)[0] if f else None
    if lines is None: return 'unverified'
    hits = [l for l in lines if resolve_cf._cell_rules().da_line_names_impairment(l['lb'], l['tag'])]
    if not hits: return None
    figures = [l['val'] if str(f['p']) == period else column_facts.get(l['tag']) for l in hits]
    return 'equal' if claim in figures else 'unverified'


_FACE_NODE_REF = re.compile(r'(\w+)=-?[\d.]+ \[R(\d+)\.htm(?::(\d+))?')


def face_da_impairment(r, f, value, period, column_facts):
    """The same for a D&A cell read off a statement line: its own line (by node, else by tag) names impairment, or its figure is
    that of a cash-flow line that does. 'unverified' when neither the filing nor the line is there to read."""
    names = resolve_cf._cell_rules().da_line_names_impairment
    bare = lambda x: re.sub(r'\[[A-Za-z]+=\w+\]', '', x or '')   # a member qualifier (KHC '[Scenario=Successor]')
    refs = _FACE_NODE_REF.findall(bare(r.get('nodes'))) or [(t, '0', '0') for t in bare(r.get('tags')).split('+') if t]
    combined = [x.replace('%2C', ',') for x in re.findall(r'combined:([^;]*)', r.get('flags') or '')]
    if any(names('', t) for t, _, _ in refs) or any(names(x, '') for x in combined): return 'equal'
    if not f: return 'unverified'
    L = resolve_cf.parse(f)[0]
    found = False
    for tag, rep, ln in refs:
        own = [l for l in L if l['tag'] == tag and (l['rep'], l['ln']) == (int(rep), int(ln or 0))] or [l for l in L if l['tag'] == tag]
        found = found or bool(own)
        if any(names(l['lb'], l['tag']) for l in own): return 'equal'
    if not found: return 'unverified'
    return 'equal' if cf_da_impairment(f, period, value, column_facts) == 'equal' else None


def _guard_impairment(r, value, state, f, period, column_facts, impairments, F, read):
    """Settle a D&A cell that may hold an impairment (state from cf_da_impairment / face_da_impairment): serve the printed D&A
    total without it, keep the cell on a shown zero, else hold it. True when the cell is settled (served total or held)."""
    if read and D(read['claim']) != value: read = None   # the read holds only for the figure it read
    if read and read['kind'] == 'total':
        _da_total(r, D(read['total']), DDA, '[NOTE]', f"filing read {read['accession']}: {read['quote']}")
        return True
    year = lambda l: l['val'] if str(f['p']) == period else column_facts.get(l['tag'])
    total = face_total_without_impairment(f, value, year) if f and state == 'equal' and not read else None
    if total:
        line, figure = total
        _da_total(r, figure, line['tag'], f"[R{line['rep']}.htm:{line['ln']}]", f"IS face: '{line['lb']}' plus the impairment line makes the cash-flow figure {standard_inputs._plain(value)}")
        return True
    if read and read['kind'] == 'nil': return False
    C = resolve_cf._cell_rules()
    if state == 'unverified':
        _x243_hold(r, value, C.X243_UNVERIFIED, 'it cannot be told whether the figure holds an impairment or write-down')
        return True
    if impairment_zero_tagged(impairments, f, period, F): return False
    _x243_hold(r, value, C.X243_IMPAIRMENT, 'the D&A line names impairment or a write-down and no filing shows it was zero')
    return True


def cf_da_line_covers(f, period, claim, column_facts):
    """X243 third route (Dhairya 2026-12-26): the cited filing's own cash-flow statement prints ONE depreciation and
    amortization line in the operating section, its label names nothing else refused (_CF_DA_REFUSED), any calc children are
    depreciation or intangible amortization, and its figure in the cell's year is the claimed value. Equality is exact:
    X237's rounding allowance needs XBRL decimals, which this extract does not carry. A line naming impairment is judged
    before this (apply_da_note_check)."""
    cf, arcs = _cf_operating(f)
    if cf is None: return False
    da = {}   # one printed line can come once per stored value of it
    for l in cf:
        lb = l['lb'] or ''
        words = lb + ' ' + l['tag']
        if not _CF_DA_WORD.search(words): continue
        # an amortization of debt costs, premiums and the like is not a D&A line; one that names intangibles always is
        if not re.search(r'(?i)depreciation|depletion|intangible', words) and resolve_is.NOT_DA.search(lb): continue
        da.setdefault((l['ln'], l['tag']), []).append(l)
    if len(da) != 1: return False
    rows = next(iter(da.values()))
    if len({l['val'] for l in rows}) != 1: return False
    line = rows[0]
    lb = line['lb'] or ''
    if not (re.search(r'(?i)depreciation|depletion', lb) and re.search(r'(?i)amorti[sz]ation', lb)) or _CF_DA_REFUSED.search(lb): return False
    if not all(_CF_DA_PART.search(c) for kids in arcs.get(line['tag'], {}).values() for c, _ in kids): return False
    value = line['val'] if str(f['p']) == period else column_facts.get(line['tag'])
    return value == claim


def apply_da_note_check(rows, filings, notefacts, compfacts=None, evidence=None, reads=None, impairments=None, impairment_reads=None):
    """X243 (Dhairya rulings 2026-12-26, doc 02 'D&A split across two notes' and 'Which amortization is D&A'), over the served D&A
    cells where the DepreciationDepletionAndAmortization note fact replaced a combined line (2-4; a filing read applies to any):
    1. a filing read that says the fact leaves intangibles out: the derived sum (AMP FY2024 = 142 + 56);
    2. a total D&A printed on the income-statement face of the cited filing, in the cell's year, wins (EVR FY2019 31,023, not the note's 22,946);
       a face line smaller than the note fact is a part and does not;
    2b. any valued D&A cell, note or statement line, whose figure may hold an impairment the label names is held
       (cell_rules.X243_IMPAIRMENT, or X243_UNVERIFIED when that cannot be told) unless a filing shows the D&A without it: a
       filing read of the printed total or of the nil statement (rules/da_impairment_reads.csv), an income-statement total that
       reconciles to the line, or a tagged zero;
    3. with no separate intangible amortization the fact stands; smaller than that amortization it cannot hold it: the sum;
    4. otherwise it stands only when the filing shows it covers intangibles (da_note_covers, or its single cash-flow D&A
    line, cf_da_line_covers), else the cell is held as not yet verified (cell_rules.X243_HOLD)."""
    reads = da_coverage_reads() if reads is None else reads
    if evidence is None:
        import da_note_evidence
        evidence = da_note_evidence.load()
    if impairments is None:
        import da_note_evidence
        impairments = da_note_evidence.load_impairments()
    impairment_reads = da_impairment_reads() if impairment_reads is None else impairment_reads
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'depreciation_and_amortization': continue
        served = (r.get('nodes') or '').startswith(DDA + '=') and '[NOTE' in r['nodes'] and r.get('value') not in (None, '')
        shown = r.get('value') not in (None, '')
        if not shown and r['status'] != 'combined': continue
        cik, period = str(r.get('cik') or '').zfill(10), str(r['period_end'])
        read = reads.get((cik, period))
        if read and (served or r['status'] == 'combined'):
            dda, am = D(read['dda']), D(read['intangibles'])
            # the read holds only for the figure it read: a restated fact goes back to the reader
            if (D(r['value']) if served else note_facts(notefacts.get(r.get('accession'))).get((DDA, 4))) == dda:
                _da_sum(r, dda, am, f"filing read {read['accession']}: {read['evidence']}")
                continue
        if not shown: continue
        f = F.get(r.get('accession'))
        column_facts = _year_facts(f['a'], period, F, notefacts, compfacts) if f else {}
        if not served:   # a statement line, or a note fact under another element
            value = D(r['value'])
            noted = '[NOTE' in (r.get('nodes') or '')
            state = cf_da_impairment(f, period, value, column_facts) if noted else face_da_impairment(r, f, value, period, column_facts)
            if state: _guard_impairment(r, value, state, f, period, column_facts, impairments, F, impairment_reads.get((cik, period)))
            continue
        split = bool({'note_split', 'da_split_from_combined'} & set((r.get('flags') or '').split(';')))
        dda = D(r['value'])
        facts = _year_facts(r.get('accession'), period, F, notefacts, compfacts)
        line = is_face_da_total(f) if f else None
        # the line's figure in the column the cell is read from: the cell's own filing, never another vintage (EXC FY2020 restated)
        total = None if not (split and line) else line['val'] if str(f['p']) == period else column_facts.get(line['tag'])
        state = cf_da_impairment(f, period, dda, column_facts)
        # the same figure printed on the income statement is no proof that the impairment the cash-flow label names is outside it
        if total is not None and total >= dda * D('0.999') and (total > dda * D('1.001') or not state):
            if total > dda * D('1.001'):
                node = f"R{line['rep']}.htm:{line['ln']}" if str(f['p']) == period else f"R{line['rep']}.htm:{line['ln']}, {period} column"
                r.update(status='mapped', value=total, tags=line['tag'], r_page=f"R{line['rep']}.htm",
                         nodes=f"{line['tag']}={standard_inputs._plain(total)} [{node}]",
                         why=f"IS face: the printed D&A total '{line['lb']}' wins over the note fact {standard_inputs._plain(dda)} (X243)")
                r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('note_split', 'note_only', 'latest_print')] + ['face', 'da_is_total'])
            continue
        if state and _guard_impairment(r, dda, state, f, period, column_facts, impairments, F, impairment_reads.get((cik, period))): continue
        if not split: continue   # what follows judges the combined-line split only
        am = facts.get(AM)
        if am is None or am <= 0: continue
        if am > dda:
            _da_sum(r, dda, am, 'the fact is smaller than the intangible amortization, so it cannot hold it')
        elif not da_note_covers(evidence.get(r.get('accession')), dict(facts, **{DDA: dda})):
            if f and cf_da_line_covers(f, period, dda, column_facts): continue
            _x243_hold(r, dda, resolve_cf._cell_rules().X243_HOLD,
                       f"beside intangible amortization {standard_inputs._plain(am)}: the filing does not show the fact covers it")
    return rows


def _da_total(r, value, tag, node, cite):
    r.update(status='mapped', value=value, tags=tag, nodes=f"{tag}={standard_inputs._plain(value)} {node}",
             why=f"D&A = the printed total without the impairment the cash-flow line includes (X243); {cite}")
    r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('note_split', 'da_split_from_combined', 'note_only', 'latest_print')] + ['da_is_total'])


def _x243_hold(r, dda, code, why):
    r.update(status='no_role', value=None, why=f"D&A {standard_inputs._plain(dda)}: {why} (X243)")
    r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), code) if x)


def _da_sum(r, dda, am, cite):
    r.update(status='component_sum', value=dda + am, tags=f'{DDA}+{AM}',
             nodes=f"{DDA}={standard_inputs._plain(dda)} [NOTE]; {AM}={standard_inputs._plain(am)} [NOTE]",
             why=f"D&A = the depreciation and amortization note fact plus the separately printed intangible amortization; the fact leaves intangibles out (X243); {cite}")
    r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('only_combined', 'only_combined_years', 'only_combined_row')] + ['derived:depreciation+amortization'])


_DA_NODE = re.compile(r'(-?)(\w+)(?:\[[\w;=-]+\])?=(-?[\d.]+) \[(R(\d+)\.htm(?::(\d+))?|NOTE)(?:@(\d{10}-\d{2}-\d{6}))?\]')


_DEBT_BALANCE = ('UnamortizedDebtIssuanceExpense', 'DeferredFinanceCostsNet', 'DeferredFinanceCostsGross', 'DebtInstrumentUnamortizedDiscount',
                 'PaymentsOfDebtIssuanceCosts', 'PaymentsOfFinancingCosts')


def apply_debt_cost_not_da(rows, filings, notefacts, compfacts=None):
    """X260 (Dhairya ruling 2026-12-26): amortization of debt-issuance cost and of debt discount is interest, never D&A. Over every
    D&A cell, whichever path built it (resolve_da, roles, badged lines, fills, latest print, note): an addend that is debt cost
    (cell_rules.da_debt_cost of its element and printed label) is taken out. The cell is held, never served short, when an addend
    mixes debt cost with anything else, when nothing is left, when the remainder does not hold what the filing reports as D&A or
    intangible amortization, when a line mixing debt cost with D&A is left outside a sum of parts, or when the figure is a note
    fact equal to a debt-cost line. An element alone removes nothing: where the label does not name the debt cost, the filing
    must disclose debt cost elsewhere, and a D&A line beside a debt-cost line of its own is clean (DLHC FY2017). Before a hold,
    a D&A total note fact of another element that leaves the debt cost out is served (CPRT FY2017 57,000 of 57,441)."""
    cr = resolve_cf._cell_rules()
    F = {f['a']: f for f in filings}
    parsed = {}
    def lines(acc):
        if acc not in parsed: parsed[acc] = resolve_cf.parse(F[acc])[0] if acc in F else []
        return parsed[acc]
    def states_debt_cost(acc, but=None):
        """The filing itself shows debt cost: a cash-flow line whose label names it, or a debt-cost balance or payment fact."""
        return any(v and t in _DEBT_BALANCE for (t, _q), v in note_facts(notefacts.get(acc)).items()) or any(
            l['st'] == 'CF' and l['val'] and (l['rep'], l['ln']) != but and (cr.da_debt_cost_label(l['lb']) or l['tag'] in _DEBT_BALANCE) for l in lines(acc))
    def company_shows_debt_cost(f, at):
        """The company has debt with its cost disclosed, in the cited 10-K or the one a year before or after it (a filing may
        tag none in one year: CSW FY2024). Years further off say nothing about this one."""
        if not f: return False
        day = lambda x: date.fromisoformat(str(x)[:10])
        return states_debt_cost(f['a'], at) or any(states_debt_cost(a) for a, g in F.items()
                                                   if a != f['a'] and g.get('cik') == f.get('cik') and abs((day(g['p']) - day(f['p'])).days) <= 400)
    for r in rows:
        if r['data_point'] != 'depreciation_and_amortization': continue
        value = None if r.get('value') in (None, '') else D(r['value'])
        if value is None and r['status'] != 'combined': continue
        acc, period = r.get('accession'), str(r['period_end'])
        f = F.get(acc)
        facts = _year_facts(acc, period, F, notefacts, compfacts) if f else {}
        cfo = (_cf_operating(f)[0] or []) if f else []
        flow = [l for l in lines(acc) if l['st'] == 'CF']
        def beside(label, val, at):
            """A D&A line whose debt cost the cash-flow statement prints on a line of its own."""
            return bool(val and re.search(r'(?i)depreciation|depletion', label) and any(
                (l['rep'], l['ln']) != at and cr.da_debt_cost_label(l['lb']) and re.search(r'(?i)amorti[sz]', l['lb']) for l in flow))
        def kind(label, tag, val, at):
            k = cr.da_debt_cost(label, tag)
            if not k or cr.da_debt_cost_label(label): return k
            if beside(label, val, at): return None
            return k if company_shows_debt_cost(f, at) else None
        parts = []
        for m in _DA_NODE.finditer((r.get('nodes') or '').split(' | ')[0]):
            neg, tag, fig, loc, rep, ln, other = m.groups()
            own = [l for l in lines(other or acc) if l['tag'] == tag and rep and (l['rep'], l['ln']) == (int(rep), int(ln or 0))] if rep else []
            label = own[0]['lb'] if own else ''
            parts.append(dict(tag=tag, val=-D(fig) if neg else D(fig), label=label, kind=kind(label, tag, D(fig), (int(rep), int(ln or 0)) if rep else None), ln=(int(rep), int(ln or 0)) if rep else None, text=m.group(0)))
        if not parts:   # a cell with no printed node: its elements
            parts = [dict(tag=t, val=value, label='', kind=kind('', t, value, None), ln=None, text='') for t in (r.get('tags') or '').split('+') if t]
        year = lambda l: l['val'] if str(f['p']) == period else facts.get(l['tag'])
        total = lambda p: bool(resolve_is.DA_TOT_LB.search(p['label'] or '') or (resolve_is.DA_TOT.match(p['tag']) and 'Excluding' not in p['tag']))
        debt = [p for p in parts if p['kind']]
        kept = [p for p in parts if not p['kind']]
        why, code = None, cr.X260_HOLD
        if any(p['kind'] != 'debt' for p in debt):
            why = 'its line mixes debt cost with other amortization and cannot be split'
        elif debt and not kept:
            why = 'its only line is debt cost'
        elif any(p['ln'] is None and not p['label'] for p in parts) and value is not None and any(
                year(l) == value and value and kind(l['lb'], l['tag'], year(l), (l['rep'], l['ln'])) for l in cfo):
            why = 'it equals the cash-flow line of debt cost'
        removed = sum((p['val'] for p in debt), D(0))
        if value is not None and any(cr.da_prepaid(p['label'], p['tag']) and p['val'] for p in parts):   # never serve the remainder: it may be short
            why, code = 'it holds amortization of prepaid expenses', cr.DA_PREPAID
        # never release a figure known to be short: depreciation alone, in a filing with a financing-cost line (cited, its own
        # column), that reports amortization outside it
        if not why and value is not None and kept and all(resolve_is.DEP_TAG.match(p['tag']) and not re.search(r'(?i)amorti[sz]', p['label']) for p in kept) and any(
                year(l) and not resolve_is.NOT_DA.search(l['lb'] or '') and cr.da_debt_cost(l['lb'], l['tag']) == 'debt' for l in cfo):
            used = {(p['ln'], p['tag']) for p in parts}
            rest = sum((p['val'] for p in kept), D(0))
            if (any(facts.get(t) for t in resolve_is.NOTE_AMORT)
                    or any(facts.get(t) and facts[t] - rest > max(D(1000), rest * D('0.005')) for t in resolve_is.NOTE_DA)
                    or any(year(l) and ((l['rep'], l['ln']), l['tag']) not in used and not cr.da_debt_cost(l['lb'], l['tag'])
                           and (resolve_is.INT_LB.search(l['lb'] or '') or 'Amortizationofintangible' in l['tag']
                                or 'AmortizationOfIntangible' in l['tag'] or 'AmortizationOfAcquiredIntangible' in l['tag'])
                           and not re.search(r'(?i)impair|gain|loss|payment|purchas', l['lb'] or '') for l in cfo)):
                why, code = 'it is depreciation only and the filing reports amortization outside it', cr.DA_INCOMPLETE
        # no release without proof: a figure the debt-cost test names (element or label) and the rules above let stand is kept only
        # when the filing proves it: the debt cost on its own line, or the filing's D&A total under another element equals it
        if not why and value is not None:
            let = [p for p in parts if not p['kind'] and cr.da_debt_cost(p['label'], p['tag'])]
            tags = {p['tag'] for p in parts}
            if let and not all(beside(p['label'], p['val'], p['ln']) for p in let) and not (
                    value and any(facts.get(t) == value for t in resolve_is.NOTE_DA if t not in tags)):
                why = 'the filing does not prove that it holds no debt cost'
        if not why:
            if debt and not removed: continue
            # lines the label test alone would not have refused: a sum made without one of them was made by this rule too
            newly = any(year(l) and not resolve_is.NOT_DA.search(l['lb'] or '') and kind(l['lb'], l['tag'], year(l), (l['rep'], l['ln'])) == 'debt' for l in cfo)
            sum_of_parts = bool(kept) and not any(total(p) for p in kept)
            have = {(p['ln'], p['tag']) for p in parts} | {(None, p['tag']) for p in parts}
            left = [l for l in cfo if (( l['rep'], l['ln']), l['tag']) not in have and (None, l['tag']) not in have and year(l)]
            if sum_of_parts and any(kind(l['lb'], l['tag'], year(l), (l['rep'], l['ln'])) == 'mixed_da' for l in left):
                why = 'a line mixing debt cost with D&A is left outside the sum'
            elif (debt or newly) and sum_of_parts:
                rest = sum((p['val'] for p in kept), D(0))
                amort = any(re.search(r'(?i)amorti[sz]', p['label'] + ' ' + p['tag']) for p in kept)
                noted = [facts.get(t) for t in resolve_is.NOTE_DA if facts.get(t)]
                if any(v - rest > max(D(1000), v * D('0.005')) and not resolve_is.note_close(rest, v) and v != value for v in noted):
                    why = 'the filing reports a larger D&A total than what is left'
                elif not amort and (any(facts.get(t) for t in resolve_is.NOTE_AMORT) or any(
                        (resolve_is.INT_LB.search(l['lb'] or '') or 'IntangibleAssets' in l['tag']) and not kind(l['lb'], l['tag'], year(l), (l['rep'], l['ln']))
                        and not re.search(r'(?i)impair|gain|loss|payment|purchas|acqui[rs]\w* of', l['lb'] or '') for l in left)):
                    why = 'the filing reports intangible amortization that what is left does not hold'
        # the filing's own D&A total without the debt cost, under another element, before a hold
        pure = None
        dep, am = facts.get('Depreciation'), facts.get('AmortizationOfIntangibleAssets') or D(0)
        # only for a line that names no other content: an 'and other assets' line may hold non-D&A the total repeats (CSW FY2022 step-up)
        if why and value and code != cr.DA_INCOMPLETE and not any(re.search(r'(?i)\bother\b', p['label']) for p in parts):
            # a difference of a rounding unit or two takes nothing out (CSW FY2020 14,844 beside 14,845)
            unit = D(1000000 if value % 1000000 == 0 else 1000 if value % 1000 == 0 else 1)
            printed = {(l['tag'], year(l)) for l in resolve_cf.face(resolve_cf.parse(f)[0], 'IS')} if f else set()
            # not below depreciation plus intangible amortization; without a depreciation fact the income statement must print it
            fits = {(t, facts[t]) for t in resolve_is.NOTE_DA if facts.get(t) and t not in {p['tag'] for p in parts}
                    and value * D('0.9') <= facts[t] < value - 2 * unit and (facts[t] >= (dep + am) * D('0.995') if dep else (t, facts[t]) in printed)}
            if len({v for _, v in fits}) == 1: pure = min(fits)
        # a zero D&A line beside a nonzero D&A total fact is a mis-rendered row, not a zero: the fact stands when the statement
        # prints the debt cost on a line of its own (CORT FY2019: the R page is shifted, the instance says 703)
        if why and value == 0 and len(parts) == 1 and re.search(r'(?i)depreciation', parts[0]['label']) and any(
                (l['rep'], l['ln']) != parts[0]['ln'] and cr.da_debt_cost_label(l['lb']) and re.search(r'(?i)amorti[sz]', l['lb']) for l in flow):
            said = {(t, facts[t]) for t in resolve_is.NOTE_DA if facts.get(t)}
            if len({v for _, v in said}) == 1 and min(said)[1] >= (facts.get('Depreciation') or 0): pure = min(said)
        if pure:
            t, v = pure
            r.update(status='mapped', value=v, tags=t, nodes=f'{t}={standard_inputs._plain(v)} [NOTE]',
                     why=f"the filing's own D&A total without debt cost; the line figure {standard_inputs._plain(value)} holds debt cost, which is interest (X260)")
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'x260_debt_cost_removed') if x)
        elif why:
            shown = '' if value is None else f' {standard_inputs._plain(value)}'
            r.update(status='no_role', value=None, why=f"D&A{shown} not served: {why} (X260)")
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), code) if x)
        elif debt and value is not None:
            rest = value - removed
            r.update(status='mapped' if len(kept) == 1 else 'component_sum', value=rest, tags='+'.join(p['tag'] for p in kept),
                     nodes='; '.join(p['text'] for p in kept),
                     why=f"D&A without the debt-cost amortization {', '.join(p['tag'] + ' ' + standard_inputs._plain(p['val']) for p in debt)}, which is interest (X260)")
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'x260_debt_cost_removed') if x)
    return rows


MEZZ = re.compile(r'^(TemporaryEquity\w*|RedeemableNoncontrollingInterest\w*|MinorityInterest)$')


def apply_tl_corroboration(rows, notefacts, filings):
    """Dhairya 2026-11-16 (Engineering loader round dd7995b5; the gross-profit corroboration rule applied to total liabilities): a
    total_liabilities cell derived from the balance sheet beside an undimensioned Liabilities fact of the same filing. Equal: the fact
    is served (a reported value), the derivation recorded as its corroboration. Different: the difference is explained when it equals
    a printed mezzanine / redeemable or noncontrolling-interest line (scope), else the cell is flagged DISAGREE for a reader."""
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'total_liabilities' or r['status'] != 'derived' or (r.get('column') or 'own') != 'own' or r.get('value') in (None, ''): continue
        v = note_facts(notefacts.get(r['accession'])).get(('Liabilities', 0))
        if v is None: continue
        d = D(r['value'])
        if abs(v - d) <= tol(v, d):
            r['calc_check'] = ';'.join(x for x in (r.get('calc_check', ''), f"total liabilities derived {d} from the balance sheet corroborates the filing's Liabilities fact {v}") if x)
            r.update(status='mapped', value=v, tags='Liabilities', nodes=f"Liabilities={v} [NOTE]",
                     why="undimensioned Liabilities fact of the filing, equal to the total derived from its balance sheet (corroborated)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'tl_corroborated') if x)
            continue
        bs = {l['tag']: l['val'] for l in face(parse(F[r['accession']])[0], 'BS') if l['val'] is not None} if r['accession'] in F else {}
        why = next((f"explained: the Liabilities fact differs by {t} {x} (scope)" for t, x in bs.items() if MEZZ.match(t) and abs(abs(v - d) - abs(x)) <= tol(v, d, x)), None)
        r['calc_check'] = ';'.join(y for y in (r.get('calc_check', ''), f"Liabilities fact {v} vs derived {d}: " + (why or 'DISAGREE')) if y)
        if not why: r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'tl_corroboration_disagree') if y)
    return rows


def apply_alt(rows):
    """Last-resort values a family module offered (class-member sums), only where no fill served the year."""
    for r in rows:
        a_ = r.pop('alt', None)
        if a_ and r['status'] == 'not_presented': r.update(a_)
    return rows


def apply_cost_and_opex(rows, filings):
    """(1) cost_of_revenue printed as product and service lines that carry only ProductOrServiceAxis member facts (DIS, GE,
    TMUS, VZ): the sum of the members (EXT['cor'] = standard_inputs.product_service_cor). (2) operating_expenses with no node in the tree: from the printed
    totals, gross profit - operating income (PEP: OI's calc tree skips GP) or total costs and expenses - cost of revenue (QCOM:
    the itemized lines do not tie because 'Other' is filed with the wrong sign). Both are the lines between the top line and OI."""
    split = EXT.get('cor', {})
    F = {f['a']: f for f in filings}
    by = {(r['accession'], r['data_point']): r for r in rows}
    for r in rows:
        if r['data_point'] == 'cost_of_revenue' and r['status'] in ('not_presented', 'no_role') and r['accession'] in split:
            x = split[r['accession']]; p, sv = D(x['product']), D(x['service'])
            t = x.get('tag') or 'CostOfGoodsAndServicesSold'
            pos = face_positions(F.get(r['accession']), t)   # the product and service lines in face order; the service line by its label
            sl = next((l for l in pos if re.search(r'(?i)service', l['lb'] or '')), None); pl = next((l for l in pos if l is not sl), None)
            if len(pos) == 1: pl = sl = pos[0]   # the FSN keeps the element's one face line; both members are its rows (TMUS R4:15)
            loc = lambda l: f"R{l['rep']}.htm:{l['ln']}" if l else 'NOTE'
            r.update(status='component_sum', value=p + sv, tags=f'{t}+{t}',
                     nodes=f"{t}[ProductOrService={x.get('product_member', 'Product')}]={p} [{loc(pl)}]; {t}[ProductOrService={x.get('service_member', 'Service')}]={sv} [{loc(sl)}]",
                     why='the income statement prints the cost of products and the cost of services as separate lines carrying ProductOrServiceAxis members only: sum')
            r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'cor_member_sum') if y)
    for r in rows:   # a matrix income statement (MAR): the cost line carries ProductOrService column members only (ruling 2026-11-14)
        x = EXT.get('cor_mx', {}).get(r['accession'])
        if r['data_point'] != 'cost_of_revenue' or r['status'] not in ('not_presented', 'no_role') or not x or r['accession'] not in F: continue
        L, _ = parse(F[r['accession']]); isf = face(L, 'IS')
        cl = next((l for l in isf if l['tag'] == x['tag']), None)
        ce = next((l for l in isf if l['tag'] in ('CostsAndExpenses', 'OperatingCostsAndExpenses', 'OperatingExpenses') and l['val'] is not None and cl and l['ln'] > cl['ln']), None)
        rv = max((l['ln'] for l in isf if l['val'] is not None and cl and l['ln'] < cl['ln'] and re.match(r'^Revenue', l['tag'])), default=None)
        if not (cl and ce and rv is not None): continue
        # the members are columns of one cost-of-revenue line (MAR), not rows of different costs filed under one element: the line's own
        # label names cost of revenue (DE 'Costs and expenses' = cost of sales + other operating expenses, NEM 'Costs applicable to sales'
        # = + reclamation + exploration are rows) and no other face line names a cost of revenue (AT&T 'Other cost of revenues')
        if not COR_MX_LB.match((cl['lb'] or '').strip()) or any(l is not cl and COR_ANY_LB.search(l['lb'] or '') for l in isf if not l['tag'].endswith('Abstract')): continue
        others = [l for l in isf if rv < l['ln'] < ce['ln'] and l is not cl and l['val'] is not None and not l['tag'].endswith('Abstract')]
        tot = D(x['total']); chk = tot + sum((l['val'] for l in others), D(0))
        if abs(chk - ce['val']) > tol(ce['val'], tot, *[l['val'] for l in others]): continue
        r.update(status='component_sum', value=tot, tags='+'.join([x['tag']] * len(x['members'])),
                 nodes='; '.join(f"{x['tag']}[ProductOrService={k}]={v} [R{cl['rep']}.htm:{cl['ln']}]" for k, v in x['members'].items()),
                 why=f"the income statement is a matrix: '{cl['lb']}' carries only ProductOrService column members; their sum, which with the other cost lines ties to '{ce['lb']}' {ce['val']} (ruling 2026-11-14)")
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'cor_member_sum') if y)
    # (not 'Total costs and expenses': QCOM's includes cost of revenue)
    for r in rows:   # PLD 2024-25: a printed 'Total expenses' line between the top line and an operating-income line is the opex (false 'no node' reason)
        if r['data_point'] != 'operating_expenses' or r['status'] not in ('not_presented', 'no_role') or r['accession'] not in F: continue
        isf_ = [l for l in face(parse(F[r['accession']])[0], 'IS') if l['val'] is not None]
        te = next((l for l in isf_ if re.match(r'(?i)^total (operating )?expenses$', (l['lb'] or '').strip())), None)
        oi_ = next((l for l in isf_ if te and l['ln'] > te['ln'] and re.match(r'(?i)^operating (income|loss|profit)', l['lb'] or '')), None)
        rv_ = next((l for l in isf_ if te and l['ln'] < te['ln'] and re.match(r'(?i)^total revenues?$', (l['lb'] or '').strip())), None)
        if te and oi_ and rv_:
            r.update(status='mapped', value=te['val'], tags=te['tag'], nodes=f"{te['tag']}={te['val']} [R{te['rep']}.htm:{te['ln']}]",
                     why=f"IS prints '{te['lb']}' between '{rv_['lb']}' and '{oi_['lb']}'")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'printed_total_expenses') if x)
    for r in rows:
        # also the 'a line between the top line and OI has no consolidated value' combined reason (ABBV, ACN, CAT, GLW, RTX 2015, SCCO):
        # the printed totals hold the valueless line, so they need no component sum (false-reason sweep 2026-11-14)
        nocv = r['status'] == 'combined' and (r.get('why') or '').startswith('a line between the top line and OI has no consolidated value')
        if r['data_point'] != 'operating_expenses' or (r['status'] not in ('not_presented', 'no_role') and not nocv) or r['accession'] not in F: continue
        if 'no expense line between' in (r.get('why') or ''): continue   # LMT: only other income sits between GP and OI; GP - OI is not an expense
        L, _ = parse(F[r['accession']])
        isf = {l['tag']: l for l in face(L, 'IS') if l['val'] is not None}
        gp, oi = isf.get('GrossProfit'), isf.get('OperatingIncomeLoss')
        ce = isf.get('CostsAndExpenses') or isf.get('CostsAndExpensesAbstract')
        cor = by.get((r['accession'], 'cost_of_revenue'))
        if gp and oi:
            v = gp['val'] - oi['val']; nodes = f"GrossProfit={gp['val']} [R{gp['rep']}.htm:{gp['ln']}]; -OperatingIncomeLoss={oi['val']} [R{oi['rep']}.htm:{oi['ln']}]"; how = 'gross profit - operating income (both printed)'
        elif ce and cor and cor['status'] in ('mapped', 'component_sum') and cor['value'] is not None and oi:
            v = ce['val'] - D(cor['value']); nodes = f"CostsAndExpenses={ce['val']} [R{ce['rep']}.htm:{ce['ln']}]; -cost_of_revenue={cor['value']}"; how = 'total costs and expenses - cost of revenue (both printed)'
        else:
            continue
        r.update(status='component_sum', value=v, tags='printed totals', nodes=nodes, why=f'operating expenses = the lines between the top line and operating income, from {how}')
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'opex_from_printed_totals', OPEX_BADGE_GPOI if how.startswith('gross profit') else OPEX_BADGE_TC) if y)
    for r in rows:   # false-reason sweep 2026-11-14: a 'no node' reason where the filing prints opex lines or a wider costs total
        if r['data_point'] != 'operating_expenses' or r['status'] not in ('not_presented', 'no_role') or r['accession'] not in F: continue
        isf = [l for l in face(parse(F[r['accession']])[0], 'IS') if l['val'] is not None]
        cor = by.get((r['accession'], 'cost_of_revenue'))
        tot = next((l for l in isf if l['tag'] in ('CostsAndExpenses', 'BenefitsLossesAndExpenses') or re.match(r'(?i)^total (costs|expenses|costs and (other )?(expenses|deductions))$', (l['lb'] or '').strip())), None)
        cl = next((l for l in isf if cor and cor['status'] == 'mapped' and l['tag'] == cor.get('tags')), None)
        if tot is None and cl is not None:
            # KLAC: no costs total; the operating lines printed after cost of revenue, up to the first
            # nonoperating line (interest, debt extinguishment, other income/expense), are the operating expenses
            ops = []
            for l in (x for x in isf if x['ln'] > cl['ln']):
                if OPEX_LINE.match(l['tag']) or resolve_is.OPER_TAG.match(l['tag']): ops.append(l); continue
                break
            nxt = next((l for l in isf if l['ln'] > (ops[-1]['ln'] if ops else 10**9)), None)
            # with no operating-income line printed, the filing's own pretax calc must tie through the printed lines (Dhairya wave 2A
            # opex_without_oi_line: ETN FY2015-21 S&A + R&D, e.g. FY2018 3,548 + 584 = 4,132)
            if not any(l['tag'] == 'OperatingIncomeLoss' for l in isf) and not _pretax_ties(F[r['accession']], isf): continue
            if len(ops) >= 2 and nxt is not None and NONOP_NEXT.search(nxt['tag'] + ' ' + (nxt['lb'] or '')):
                r.update(status='component_sum', value=sum((l['val'] for l in ops), D(0)), tags='+'.join(l['tag'] for l in ops),
                         nodes='; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in ops),
                         why=f"no operating-income line and no costs total: the operating lines printed after '{cl['lb']}' up to '{nxt['lb']}' (the first nonoperating line)")
                r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'opex_component_lines', OPEX_BADGE_SUM) if y)
                continue
        if tot is not None:
            isf_all = [l for l in face(parse(F[r['accession']])[0], 'IS') if not l['tag'].endswith(('Abstract', 'Axis', 'Domain', 'Table', 'LineItems'))]   # DIS: cost rows carry members only
            inside = [l for l in isf_all if l['ln'] < tot['ln'] and l['ln'] > max((x['ln'] for x in isf if x['ln'] < tot['ln'] and re.match(r'^(Revenues|RevenuesAndOtherIncome|SalesRevenueNet)$', x['tag'])), default=0)]
            wider = [l['lb'] for l in inside if (cl is not None and l is cl) or COSTLIKE.search(l['tag'] + ' ' + (l['lb'] or ''))]
            if not wider: continue
            got = _opex_from_costs_block(rows, r, F[r['accession']], tot, isf, cor)
            if got:
                r.update(**got); r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'opex_from_costs_block', OPEX_BADGE_SUM) if y); continue
            r.update(status='combined', value=None, tags=tot['tag'], nodes=f"{tot['tag']}={tot['val']} [R{tot['rep']}.htm:{tot['ln']}]",
                     why=f"the only expense total printed, '{tot['lb']}', also holds " + ', '.join(f"'{w}'" for w in wider[:3]) + " (cost of revenue or nonoperating items); no operating-expense total is printed")
    return rows


def _pretax_ties(f, isf):
    """The filing's own calc for its pretax line adds up exactly from the printed lines (weights from the calc)."""
    L, arcs = parse(f)
    pt = next((l for l in isf if l['tag'].startswith('IncomeLossFromContinuingOperationsBefore')), None)
    if pt is None: return False
    val = {l['tag']: l['val'] for l in isf}
    # one calc group at a time: a filing's pretax element also has children in segment and tax notes (TJX, KLAC, MRK)
    return any(sum(1 for c, _ in g if c in val) >= 2 and abs(sum((w * val.get(c, D(0)) for c, w in g), D(0)) - pt['val']) <= tol(pt['val'], *[val[c] for c, _ in g if c in val])
               for g in arcs.get(pt['tag'], {}).values())   # within the rounding of the printed lines (ETN FY2025: 4,931 vs 4,932)


NONOP_CLAIM = ('interest_expense', 'interest_income', 'other_income_expense_net')
NONOP_EL = re.compile(r'Nonoperating|ForeignCurrencyTransaction|^Interest|InterestExpense|InterestAndDebtExpense|InvestmentIncome|IncomeLossFromEquityMethod')


def _opex_from_costs_block(rows, r, f, tot, isf, cor):
    """Dhairya wave 3C opex_split_from_combined_costs_total (exact tie only), wave 2A opex_without_oi_line, I09: the only printed costs
    total holds cost of revenue and nonoperating lines. When the total is EXACTLY its own calc children (weights from the filing), the
    operating expenses are the children that are neither cost of revenue nor a line the resolver serves on a nonoperating data point of
    the same filing (interest expense / income, other income). BMY FY2018 16,593 - 6,467 - (-854) = 10,980; COP FY2019 14,395 (interest
    and debt expense out); MPC FY2016 60,978 - 56,676 = 4,302."""
    if cor is None or cor['status'] not in ('mapped', 'component_sum'): return None
    L, arcs = parse(f)
    val = {l['tag']: l for l in isf}
    kids = next((list(g) for g in arcs.get(tot['tag'], {}).values() if len(g) >= 3 and all(c in val for c, _ in g)
                 and sum((w * val[c]['val'] for c, w in g), D(0)) == tot['val']), None)   # one calc group, every line printed, exact tie only
    if kids is None: return None
    node_tags = lambda x: set(re.findall(r'(?:^|; )-?(\w+)(?:\[[^\]]*\])?=', (x.get('nodes') or '').split(' | ')[0]))
    cor_t = node_tags(cor) | set((cor.get('tags') or '').split('+'))
    claimed = set()
    for x in rows:
        if x['accession'] == r['accession'] and x['data_point'] in NONOP_CLAIM and x['status'] in ('mapped', 'component_sum') and (x.get('column') or 'own') == 'own':
            claimed |= node_tags(x)
    if not cor_t & {c for c, _ in kids}: return None   # cost of revenue must be one of the block's lines
    ops = [(c, w) for c, w in kids if c not in cor_t and c not in claimed and not NONOP_EL.search(c)]   # COP: OtherNonoperatingExpense, foreign-currency lines
    if not ops: return None
    v = sum((w * val[c]['val'] for c, w in ops), D(0))
    nodes = '; '.join(f"{'-' if w < 0 else ''}{c}={val[c]['val']} [R{val[c]['rep']}.htm:{val[c]['ln']}]" for c, w in ops)
    out = [c for c, _ in kids if c in claimed or NONOP_EL.search(c)]
    return dict(status='component_sum', value=v, tags='+'.join(c for c, _ in ops), nodes=nodes,
                why=f"the only costs total printed, '{tot['lb']}' {tot['val']}, is exactly its calc lines; operating expenses = its lines less cost of revenue"
                    + (f" and the nonoperating line(s) served elsewhere ({', '.join(out)})" if out else '') + ' (rulings 2026-11-17: opex split from a combined costs total, exact tie)')


OPEX_LINE = re.compile(r'^(SellingGeneralAndAdministrativeExpense|ResearchAndDevelopmentExpense\w*|GeneralAndAdministrativeExpense|SellingAndMarketingExpense|MarketingAndAdvertisingExpense|AmortizationOfIntangibleAssets|GoodwillImpairmentLoss)$')
NONOP_NEXT = re.compile(r'(?i)InterestExpense|InterestIncomeExpense|ExtinguishmentOfDebt|OtherNonoperating|InterestAndOtherIncome|OtherExpenseIncome|other (expense|income)|interest (expense|income)')   # ETN 'Interest expense - net' (InterestIncomeExpenseNet)
COSTLIKE = re.compile(r'(?i)^(CostOf\w*|CostOfPurchased\w*|\w*Costs\b|RefiningAndMarketingCosts|MineralExtraction\w*|CostOfGoods\w*|InterestExpense\w*|InterestAndDebtExpense|InterestAndOtherFinancialCharges|OtherNonoperating\w*|CostOfServices\w*)\b|cost of (sales|revenues?|products|goods|services)|costs applicable to sales|purchased (crude|commodities)|interest expense|interest and debt|other \(income\)')
def derive_gross_profit(rows):
    """Ruling C1 (Dhairya 2026-11-14): gross profit not printed, revenue and cost of revenue printed and resolved in the same
    filing -> DERIVED revenue - cost of revenue (derived_not_printed). Also when both come from the same later filing's column
    (COP 2016-17: cost of revenue is not in the own 10-K; the later 10-K prints revenue and cost of revenue for the year): cite that
    filing, column comparative, when that column's revenue ties to the own revenue cell. An unpresented GrossProfit fact of the same filing (EXT['gp']) is recorded in calc_check; equal to
    revenue - cost of revenue - D&A is an explained difference (gp_filer_fact_excludes_da: SCCO's cost of sales excludes D&A, SAB 11.B),
    any other difference makes the cell DISAGREE until a reader looks. Cost of revenue not resolvable (ORCL) -> not_presented."""
    corr = EXT.get('gp', {}); comp = EXT.get('comp', {})
    co = lambda r: r.get('cik') or r.get('ticker')
    by = {(co(r), r['period_end'], r['data_point']): r for r in rows}
    own_by_acc = {(r['accession'], r['data_point']): r for r in rows if (r.get('column') or 'own') == 'own'}
    ok_st = ('mapped', 'component_sum')
    for r in rows:
        if r['data_point'] != 'gross_profit' or r['status'] != 'not_presented' or (r.get('column') or 'own') != 'own': continue
        rev, cor = by.get((co(r), r['period_end'], 'revenue')), by.get((co(r), r['period_end'], 'cost_of_revenue'))
        if not (rev and cor and rev['status'] in ok_st and cor['status'] in ok_st and rev['value'] is not None and cor['value'] is not None): continue
        ct = [t for t in (cor.get('tags') or '').split('+') if t]
        if ct and all(_X151_DA.search(t) and 'Excluding' not in t for t in ct): continue   # X274: X151 rejects this cost of revenue later (MPLX: only its depreciation line)
        rc, cc = rev.get('column') or 'own', cor.get('column') or 'own'
        if rc == cc == 'own' and rev['accession'] == cor['accession'] == r['accession']:
            v = D(rev['value']) - D(cor['value']); src = None
            nodes = f"revenue={rev['value']}; -cost_of_revenue={cor['value']}"
            why = 'the income statement prints no gross profit; revenue and cost of revenue are printed in the same filing: revenue - cost of revenue (ruling C1)'
        elif cc == 'comparative':
            x = cor['accession']; xr = own_by_acc.get((x, 'revenue'))
            ts = ([standard_inputs._one_element(xr)] if xr['status'] == 'mapped' else (xr.get('tags') or '').split('+')) if xr and xr['status'] in ok_st else []
            if not ts or not all(ts): continue
            rv = D(0); ok_ = True
            for t_ in ts:   # each revenue element of the later filing's cell at this year's column (MPC: sales + sales to related parties)
                # MPC FY2018 10-K: the FY2017 column of the 'Sales and other operating revenues' row is filed under the row's
                # IncludingAssessedTax twin (both elements are face lines of that row); the revenue tie below still guards it
                twin = {t_, re.sub(r'(Ex|In)cludingAssessedTax$', lambda m_: 'IncludingAssessedTax' if m_.group(1) == 'Ex' else 'ExcludingAssessedTax', t_)}
                vals = {D(vv) for tt, q, vv, dd in standard_inputs._facts(comp.get(x), 4) if tt in twin and int(q) == 4 and dd == str(r['period_end'])}
                if len(vals) != 1: ok_ = False; break
                rv += vals.pop()
            if not ok_: continue
            t = '+'.join(ts)
            if abs(rv - D(rev['value'])) > tol(rv, D(rev['value'])): continue   # one revenue definition: the later column ties to the own revenue cell (not MPC, NEM)
            v = rv - D(cor['value']); src = x
            nodes = f"revenue {t}={rv}; -cost_of_revenue={cor['value']} [comparative column of {x}]"
            why = f'the own filing prints no cost of revenue; the later 10-K {x} prints revenue and cost of revenue for the year: revenue - cost of revenue from that one column (ruling C1, 2026-11-14)'
        else:
            continue
        r.update(status='derived', value=v, tags='revenue-cost_of_revenue', nodes=nodes, why=why)
        if src: r.update(accession=src, column='comparative')
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'derived_not_printed', 'comparative_fill' if src else '') if y)
        g = corr.get(r['accession'])
        if g is not None and not src:
            da = by.get((co(r), r['period_end'], 'depreciation_and_amortization'))
            if abs(g - v) <= tol(g, v): verdict = 'ok'
            elif da and da.get('value') is not None and abs(g - (v - D(da['value']))) <= tol(g, v, D(da['value'])): verdict = 'explained: the filer fact deducts D&A, which its cost of revenue excludes (gp_filer_fact_excludes_da)'
            else: verdict = 'DISAGREE'
            r['calc_check'] = ';'.join(y for y in (r.get('calc_check', ''), f"GP corroboration: unpresented GrossProfit fact {g} {verdict}") if y)
            if verdict == 'DISAGREE': r['flags'] += ';gp_corroboration_disagree'
            elif verdict != 'ok': r['flags'] += ';gp_filer_fact_excludes_da'
    return rows
def _label_rule():
    """The label-beyond rule lives once, in the pipeline registry (metrics/registry.OTHER_BEYOND / WITHIN); the badge path
    reads the same copy (M1 review 2026-11-29)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.metrics import registry
    return registry.OTHER_BEYOND, registry.WITHIN
OTHER_BEYOND, WITHIN = _label_rule()
II_BEYOND_TAG = re.compile(r'^(InvestmentIncomeNet|InvestmentIncomeInterestAndDividend|InterestAndDividendIncome\w*|InvestmentIncomeNonoperating)$')
def sales_lines_above(isf, ln, total):
    """The revenue lines printed above 'Total revenues and other income' at line `ln` -> (lines with a value, whole). A line is
    revenue by its caption or, for rent under a lease standard, by its element (MPLX 'Rental income' is
    OperatingLeasesIncomeStatementLeaseRevenue). whole = no revenue line lacks a value, or the valued lines above add to the
    total (X274: MPLX FY2023 served 636M, two lease lines, of 'Total revenues and other income' 11,281M)."""
    above = [l for l in isf if l['ln'] < ln and not l['tag'].endswith(('Abstract', 'Axis', 'Domain', 'Member', 'LineItems', 'Table'))]
    rv = [l for l in above if (re.search(r'(?i)sales|revenues?', l['lb'] or '') or re.search(r'LeaseRevenue|LeaseLeaseIncome|LeaseIncome', l['tag']))
          and not re.search(r'(?i)other income|equity|gain|interest', l['lb'] or '') and not re.search(r'(?i)^total', l['lb'] or '')]
    sl = [l for l in rv if l['val'] is not None]
    valued = [l['val'] for l in above if l['val'] is not None]
    whole = len(sl) == len(rv) or (total is not None and abs(sum(valued, D(0)) - D(total)) <= tol(D(total), *valued))
    return sl, whole
def apply_label_beyond(rows, filings, only=None):
    """Ruling 2026-11-14 (Dhairya; MSFT certified by Ritwik): a line whose label (or, for a note fact, whose element) names
    items beyond the data point is combined: 'Depreciation, amortization, and other' (D&A), 'Interest and dividends income' /
    'Investment income' (interest income), 'Receivables - trade and other', 'Repurchase of ... shares and other', 'Total
    revenues and other income'. 'Other X' where X is the data point itself is within it ('Sales and other operating revenues',
    'Trademarks and other intangible assets', 'Parks, resorts and other property', 'other amortization')."""
    F = {f['a']: f for f in filings}
    cache = {}
    for r in rows:
        dp = r['data_point']
        if only is not None and dp not in only: continue
        if r['status'] != 'mapped' or (r.get('column') or 'own') != 'own' or dp in ('other_income_expense_net', 'comprehensive_income'): continue
        nodes = r.get('nodes') or ''
        m = re.match(r'-?(\w+)=[-\d.]+ \[R(\d+)(?:\.htm)?:(\d+)\]', nodes)
        lb = None
        if m and r['accession'] in F:
            if r['accession'] not in cache: cache[r['accession']] = parse(F[r['accession']])[0]
            lb = next((l['lb'] or '' for l in cache[r['accession']] if l['tag'] == m.group(1) and l['ln'] == int(m.group(3))), None)
        beyond = None
        if lb is not None:
            if OTHER_BEYOND.search(lb) and not (dp in WITHIN and re.search(WITHIN[dp], lb, re.I)): beyond = f"its label '{lb}' names other items"
            elif dp == 'interest_income' and re.search(r'(?i)dividend|investment(?! income, interest)|and other', lb): beyond = f"its label '{lb}' names more than interest"
        elif dp == 'interest_income':
            t = re.match(r'-?(\w+)=', nodes)
            if t and II_BEYOND_TAG.match(t.group(1)): beyond = f"the element {t.group(1)} reports investment income (interest with dividends and other items)"
        if beyond and dp in ('accounts_receivable', 'cf_ar_change'):
            # AR single-line ruling wins: 'trade and other' is combined only when the face also prints a separate trade line
            L = cache.get(r['accession']) or (parse(F[r['accession']])[0] if r['accession'] in F else [])
            bs = [l for l in face(L, 'BS') if l['val'] is not None]
            trade = [l for l in bs if re.search(r'(?i)^(trade |customer )?(accounts )?receivables?\b|accounts receivable|trade receivables?', l['lb'] or '')
                     and not re.search(r'(?i)\bother\b|related|affiliate|financ|notes?\b|unbilled|income tax', l['lb'] or '')]
            if not trade: beyond = None
        if beyond and dp == 'income_before_tax' and m:
            # NEM 'Income (loss) before income and mining tax and other items': the 'other items' are the lines printed after it
            # (income tax, equity income of affiliates) before the continuing-operations result; it is the pretax line itself
            L = cache.get(r['accession']) or parse(F[r['accession']])[0]
            after = []
            for l in (x for x in face(L, 'IS') if x['val'] is not None and x['ln'] > int(m.group(3))):
                if re.match(r'^(ProfitLoss|NetIncomeLoss|IncomeLossFromContinuingOperations\w*)$', l['tag']): break
                after.append(l)
            if after and all(re.search(r'IncomeTax|EquityMethod', l['tag']) for l in after) and any('EquityMethod' in l['tag'] for l in after): beyond = None
        if beyond and dp == 'revenue':
            # ruling 3: the sales / operating-revenue lines printed above 'Total revenues and other income' are revenue
            L = cache.get(r['accession']) or parse(F[r['accession']])[0]
            isf = face(L, 'IS'); ln = int(m.group(3)) if m else 10 ** 6
            sl, whole = sales_lines_above(isf, ln, r['value'])
            if sl and not whole:
                r.update(status='combined', value=None, why="the face prints 'Total revenues and other income' and at least one revenue line above it has no "
                         "undimensioned value (it is filed by product or party): the lines that have one are only a part of revenue (X274)")
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'revenue_lines_incomplete') if x)
                continue
            if sl:
                r.update(status='mapped' if len(sl) == 1 else 'component_sum', value=sum(l['val'] for l in sl), tags='+'.join(l['tag'] for l in sl),
                         nodes='; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in sl),
                         why="the face prints sales / operating-revenue lines above 'Total revenues and other income': those lines are revenue (ruling 3)")
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'revenue_above_other_income') if x)
                continue
        if beyond:
            r.update(status='combined', value=None, why=f"the line holding the role is wider than {dp}: {beyond} (ruling 2026-11-14: a line whose label names items beyond the data point is combined)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'label_beyond') if x)
    return rows
def apply_ap_related(rows, filings):
    """Ruling 2026-11-14 (Dhairya): accounts_payable is the sum of every accounts-payable line on the face, third-party and
    related-party (component_sum). A separate current line whose own label names a payable to related parties
    (AccountsPayableRelatedPartiesCurrent / DueToRelatedPartiesCurrent: AMD, WDC, COP, PSX) is added; a face split by the
    RelatedPartyTransactionsByRelatedPartyAxis members (COP 2023-24, PSX 2023-25, SNDK) is summed (EXT['ap'] = standard_inputs.related_splits).
    'Due to related party' without 'payable' (DELL) and a line already 'including related parties' (SCCO) are not added."""
    split = dict(EXT.get('ap', {}))
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'accounts_payable': continue
        a = r['accession']
        if a in split and r['status'] in ('mapped', 'not_presented', 'component_sum'):
            s = split[a]; n, rel = D(s['nonrelated']), D(s['related'])
            r.update(status='component_sum', value=n + rel, tags='AccountsPayableCurrent+AccountsPayableCurrent',
                     nodes=f"AccountsPayableCurrent[RelatedPartyTransactionsByRelatedParty=NonrelatedParty]={n} [face line]; AccountsPayableCurrent[RelatedPartyTransactionsByRelatedParty=RelatedParty]={rel} [face line]",
                     why='the face prints accounts payable to third parties and to related parties on two lines (members of RelatedPartyTransactionsByRelatedPartyAxis): sum (ruling 2026-11-14)')
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'ap_related_sum') if x)
            continue
        if r['status'] != 'mapped' or a not in F: continue
        L, _ = parse(F[a])
        rel = [l for l in face(L, 'BS') if l['val'] and AP_RELATED.match(l['tag']) and re.search(r'(?i)payable', l['lb'] or '') and re.search(r'(?i)related part', l['lb'] or '')]
        if rel and not re.search(r'(?i)including related', r.get('nodes', '')):
            l = rel[0]
            r['nodes'] = (r.get('nodes') or '').split(' | why')[0] + f"; {l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]"
            r.update(status='component_sum', value=D(r['value']) + l['val'], tags=(r.get('tags') or '') + '+' + l['tag'],
                     why=f"accounts payable = every accounts-payable line on the face: the trade line plus '{l['lb']}' (ruling 2026-11-14)")
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'ap_related_sum') if x)
    return rows
def family_rows(f, notes, raw):
    """Family modules (tools/resolve_bs.py, tools/resolve_cf.py): position logic per family; rows replace the role rows of their data points."""
    out = {}
    bsraw = '~'.join(x for x in (raw or '').split('~') if x.count('|') == 2 and x.split('|')[1] == '0')
    for dp, r in resolve_bs.resolve_family(f, resolve_bs.notes_for(bsraw)).items():
        out[dp] = dict(status=r['status'], tags=r.get('tags', ''), value=r['value'], r_page='', nodes=r.get('nodes', ''), why=r['why'], source='bs_family', flags=';'.join(x for x in (r.get('rule', ''), r.get('flags', '')) if x))
    for dp, r in resolve_cf.resolve_cf(f, notes).items():
        out[dp] = dict(status=r['status'], tags=r.get('tags', ''), value=r['value'], r_page='', nodes=r.get('nodes', ''), why=r['why'], source='cf_family', flags=r.get('flags', ''), alt=r.get('alt'))
    return out
def descendants(arcs, root, onface):
    out, stack = set(), [root]
    while stack:
        p = stack.pop()
        for c, w in (children(arcs, p, onface) or []):
            if c not in out: out.add(c); stack.append(c)
    return out
# Ruling 2026-11-14 (Dhairya): the note-only rule (§AG) serves provision_for_credit_losses and loans_net from undimensioned note facts.
# They are bank data points: a trade element (ProvisionForDoubtfulAccounts, NotesReceivableNet) is served from a note only on a bank
# income statement (net interest income printed: MS loans as NotesReceivableNet); CVS / VZ bad-debt provisions are not bank provisions
BANK_NOTE = {'provision_for_credit_losses': re.compile(r'^(ProvisionForLoan\w*|ProvisionForCreditLosses|FinancingReceivableCreditLoss\w*)$'),
             'loans_net': re.compile(r'^(LoansAndLeases\w*|FinancingReceivable\w*)$')}


def bank_face(L):
    return any(l['st'] == 'IS' and (l['tag'] == 'InterestIncomeExpenseAfterProvisionForLoanLoss' or re.match(r'(?i)^net interest( income| revenue)?$', (l['lb'] or '').strip())) for l in L)


BANK_ONLY = {'net_interest_income', 'total_interest_income', 'noninterest_income', 'noninterest_expense', 'deposits'}   # bank template data points
BANK_TEMPLATE_DPS = BANK_ONLY | {'provision_for_credit_losses', 'loans_net'}




SCALE_FIXED = {}


def apply_scale_flags(rows, fixed=None):
    """A cell served from a per-share fact the filer stored 10^3 or 10^6 too large (standard_inputs.per_share_scale_errors) is flagged
    filer_scale_error and its reason names the stored and the printed-scale value (STX FY2022-24 DPS, Ritwik draw 2026-11-16)."""
    fixed = SCALE_FIXED if fixed is None else fixed
    by = collections.defaultdict(list)
    for (a, t, d), (v, nv) in fixed.items(): by[(a, str(d))].append((t, v, nv))
    for r in rows:
        if r.get('status') not in ('mapped', 'component_sum', 'derived'): continue
        for t, v, nv in by.get((r.get('accession'), str(r['period_end'])), []):
            if t in (r.get('nodes') or '') or t in (r.get('tags') or ''):
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'filer_scale_error') if x)
                r['why'] = ((r.get('why') or '') + f"; filer scale error: {t} stored {standard_inputs._plain(v)}, served {standard_inputs._plain(nv)} (the filing prints per-share amounts)").lstrip('; ')
                break
    return rows

TEXT_OK = ('not_presented', 'no_role', 'open', 'no_value', 'missing')


def _net_ie_not_income():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'net_interest_line_not_of_income.csv')
    return {r['cik'].zfill(10): r for r in csv.DictReader(open(p))} if os.path.exists(p) else {}


NET_IE_NOT_INCOME = _net_ie_not_income()


def apply_net_ie_not_of_income(rows, rules=None):
    """A face 'Interest expense, net' whose filer states what it nets (AMGN: hedging, not interest income; rules/net_interest_line_not_of_income.csv).
    The label and the note decide, never the word 'net' (Dhairya wave 4B, 2026-11-20): interest income is not inside the expense line but
    inside the filer's other-income line, so a combined interest_income cell points at that line and, once interest income is served,
    other_income_expense_net is that line less interest income (flag interest_split)."""
    rules = NET_IE_NOT_INCOME if rules is None else rules
    if not rules: return rows
    by = {}
    for r in rows:
        if str(r.get('cik', '')).zfill(10) in rules: by[(str(r['cik']).zfill(10), str(r['period_end']), r['data_point'])] = r
    for (cik, pe, dp), r in list(by.items()):
        if dp != 'interest_expense': continue
        rule = rules[cik]; ie = r; ii = by.get((cik, pe, 'interest_income')); oi = by.get((cik, pe, 'other_income_expense_net'))
        if f"'{rule['ie_line_label']}'" not in (ie.get('why') or ''): continue
        ie['why'] = f"{ie['why']} | the filer's '{rule['ie_line_label']}' nets {rule['ie_line_nets']}, not interest income ({rule['locator']})"
        ie['flags'] = ';'.join(x for x in (ie.get('flags', ''), 'net_of_hedging') if x)
        oit = rule['other_line_tag']
        if not ii or not oi or not str(oi.get('nodes', '')).startswith(f'{oit}='): continue
        if ii.get('status') == 'combined' and oi.get('status') == 'mapped':
            ii.update(nodes=oi['nodes'].split(' | ')[0], tags=oit,
                      why=f"interest income is reported only inside '{rule['other_line_label']}' ({rule['why']})")
            oi.update(status='combined', value='', why=f"{oi['why']} | '{rule['other_line_label']}' holds interest income, which this filing does not report on its own ({rule['why']})")
            oi['flags'] = ';'.join(x for x in (oi.get('flags', ''), 'interest_inside') if x)
        elif ii.get('status') == 'mapped' and ii.get('value') not in (None, '') and oi.get('status') == 'mapped' and 'interest_split' not in (oi.get('flags') or ''):
            if 'note_split' in (ii.get('flags') or ''):
                ii['why'] = re.sub(r'the face prints only the combined line \w+', f"interest income sits inside '{rule['other_line_label']}' ({oit}), not '{rule['ie_line_label']}'", ii['why'])
            v = D(oi['value']) - D(ii['value'])
            iin = _split_parts(ii.get('nodes') or '')
            if 'text_stated' in (ii.get('flags') or '') or len(iin) != 1:
                # the interest figure is stated only in text (AMGN 2023: 1,225 printed, the XBRL fact is the rounded 1,200): the loader checks
                # parts against SEC facts, so the line less a text part cannot be served yet; the line holds interest: combined, never served whole
                oi.update(status='combined', value='', why=f"{oi['why']} | '{rule['other_line_label']}' holds interest income {D(ii['value'])} (stated in text); "
                          f"other income without interest is {v}, served once a text-stated part is accepted ({rule['why']})")
                oi['flags'] = ';'.join(x for x in (oi.get('flags', ''), 'interest_inside', 'text_part_pending') if x)
                continue
            oi['why'] = f"{oi['why']} | less interest income {D(ii['value'])} inside '{rule['other_line_label']}' ({rule['why']})"
            oi.update(value=v, nodes=f"{_split_parts(oi['nodes'])[0]}; -{iin[0].lstrip('-')}", status='component_sum', tags=f"{oit}+{ii.get('tags') or ''}")
            oi['flags'] = ';'.join(x for x in (oi.get('flags', ''), 'interest_split') if x)
    return rows


FL_PARTS = ('FinanceLeaseLiabilityCurrent', 'FinanceLeaseLiabilityNoncurrent')


def apply_lease_latest_print(rows, compfacts, filings):
    """COST FY2024 (Dhairya wave 4B, 2026-11-20): a total_debt cell with no lease part, of a company whose total_debt carries finance leases
    (FinanceLeaseLiability node) in other years, takes the finance-lease parts the latest later 10-K prints for the date (its comparative
    FinanceLeaseLiabilityCurrent + Noncurrent): the own filing has no undimensioned finance-lease fact at the date. Flag lease_latest_print."""
    later = collections.defaultdict(list)
    for f in filings: later[f['cik'].zfill(10)].append(f)
    has_fl = {str(r['cik']).zfill(10) for r in rows if r['data_point'] == 'total_debt' and 'FinanceLeaseLiability' in str(r.get('nodes', ''))}
    for r in rows:
        ck = str(r['cik']).zfill(10)
        if r['data_point'] != 'total_debt' or ck not in has_fl or r['status'] not in ('mapped', 'component_sum') or r.get('value') in (None, ''): continue
        if re.search(r'Lease', str(r.get('nodes', ''))) or (r.get('column') or 'own') != 'own': continue
        pe = str(r['period_end'])
        for g in sorted(later[ck], key=lambda g: g['p'], reverse=True):
            if g['p'] <= pe: break
            got = {t: D(v) for t, q, v, dd in standard_inputs._facts(compfacts.get(g['a']), 4) if t in FL_PARTS and q == '0' and dd == pe}
            if len(got) == 2:
                add = sum(got.values(), D(0))
                r['nodes'] = '; '.join([str(r['nodes']).split(' | ')[0]] + [f"{t}={got[t]} [NOTE@{g['a']}]" for t in FL_PARTS])
                r.update(value=D(r['value']) + add, status='component_sum',
                         why=f"{r.get('why') or ''}; finance leases {add} added as the latest 10-K {g['a']} prints them for {pe} (the own filing has no undimensioned finance-lease fact at the date; Dhairya 2026-11-20)")
                r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x] + ['lease_latest_print'])
                break
    return rows


CONT_TAG = {'cash_paid_for_interest': re.compile(r'InterestPaid'), 'cash_paid_for_income_taxes': re.compile(r'IncomeTaxesPaid')}


def apply_line_continuity(rows, notefacts, compfacts):
    """era_by_line_continuity (Dhairya wave 4B, 2026-11-20; AMZN cash paid for interest FY2017-22): a not_presented cell whose filing
    re-tags the line the company served before: the filing's element (custom included, amzn:InterestPaidOnLongTermDebt) reports, for
    the prior year, exactly the value served then (InterestPaid 290 for 2016) and no other such element does; its own-year undimensioned
    fact is the cell. Years in order, so the continuity carries forward (2018 matches the 2017 cell it served)."""
    by = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] in CONT_TAG and (r.get('column') or 'own') == 'own': by[(str(r['cik']).zfill(10), r['data_point'])].append(r)
    for (ck, dp), lst in by.items():
        lst.sort(key=lambda r: str(r['period_end']))
        for i, r in enumerate(lst):
            if r['status'] != 'not_presented' or i == 0: continue
            prev = lst[i - 1]
            if prev['status'] not in ('mapped', 'component_sum') or prev.get('value') in (None, ''): continue
            pv, ppe = D(prev['value']), str(prev['period_end'])
            same = {t for t, q, v, dd in standard_inputs._facts(compfacts.get(r['accession']), 4) if q == '4' and dd == ppe and CONT_TAG[dp].search(t) and D(v) == pv}
            own = {t: D(v) for t, q, v in standard_inputs._facts(notefacts.get(r['accession']), 3) if q == '4' and t in same}
            if len(same) != 1 or len(own) != 1: continue
            (t, v), = own.items()
            r.update(status='mapped', value=v, tags=t, nodes=f"{t}={v} [NOTE]",
                     why=f"the filing re-tags the line: {t} reports {pv} for {ppe}, exactly the value served then ({prev.get('tags') or ''}); its own-year fact is the cell (era_by_line_continuity, Dhairya 2026-11-20)")
            r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x] + ['line_continuity'])
    return rows


TXT_NUM = re.compile(r'(?<![\w.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w,]*\d)')


def expand_text_years(T, rows):
    """X126 (.90): a stated note sentence or table row that states SEVERAL years fills every stated year, each at its latest print
    (the cell takes its own 10-K's statement, else the latest later 10-K stating the year, as before). Two shapes, nothing else:
      'N amounts ... N years' (XOM 'was $ 648 million, $ 612 million, and $ 672 million for 2022, 2021, and 2020') -> paired in order;
      a table row with 2-3 amounts and no year (IBM 'Interest income (108 ) (72 )', VZ 'Interest income $ 115 $ 108 $ 64') -> the
      10-K column order, the row's own year first, then FY-1, FY-2.
    The amount paired with the row's own year must equal the row's value (that fixes the unit); otherwise nothing is added. An added
    row is a comparative statement (own=0) of the same filing, quote_period = the resolver period of that year."""
    pes = collections.defaultdict(list)
    for r in rows: pes[(str(r.get('cik') or '').lstrip('0'), r['data_point'])].append(str(r['period_end']))
    add = []
    for key, ts in list(T.items()):
        for t in ts:
            if t.get('value_source') != 'text_stated' or not t.get('quote') or str(t.get('own', '1')) != '1': continue
            nums = TXT_NUM.findall(t['quote'])
            years = [n for n in nums if re.fullmatch(r'(19|20)\d\d', n)]
            amts = [D(n.replace(',', '')) for n in nums if n not in years]
            y0 = int(t['period_end'][:4])
            if years:
                if len(years) != len(amts) or str(y0) not in years: continue
                pairs = list(zip((int(y) for y in years), amts))
            else:
                if not 2 <= len(amts) <= 3: continue
                pairs = [(y0 - i, a) for i, a in enumerate(amts)]
            own = [a for y, a in pairs if y == y0]
            v = abs(D(t['value']))
            if len(own) != 1 or own[0] == 0 or v % own[0] != 0: continue
            unit = v / own[0]
            if unit not in (1, 1000, 10 ** 6, 10 ** 9): continue
            sign = -1 if D(t['value']) < 0 else 1
            d0 = date.fromisoformat(t['period_end'])
            for y, a in pairs:
                if y == y0 or a == 0: continue
                cand = [pe for pe in pes.get((key[0], key[1]), []) if abs((d0 - date.fromisoformat(pe)).days - 365 * (y0 - y)) <= 20]
                if len(cand) != 1: continue
                add.append(dict(t, period_end=cand[0], quote_period=cand[0], own='0', value=str(sign * a * unit)))
    for t in add:
        k = (str(t['cik']).lstrip('0'), t['data_point'], t['period_end'])
        if not any(x['accession'] == t['accession'] for x in T.get(k, [])): T[k].append(t)
    return T


def _custom_successor_rule(path=None):
    """The shared rule store's body for X144 (data-team/tags/rules/structure.csv): its parameters, or None when the row is absent."""
    p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'rules', 'structure.csv')
    if not os.path.exists(p): return None
    for r in csv.DictReader(open(p, newline='')):
        if r['rule_id'] == 'structure.custom_successor.same_line' and r['kind'] == 'procedure': return json.loads(r['when'] or '{}')
    return None


_LB_NORM = lambda s: re.sub(r'[^a-z0-9]+', ' ', (s or '').lower()).strip()
_SUCC_NODE = re.compile(r'^(\w+)=(-?[\d.]+) \[R(\d+)\.htm:(\d+)(?:@(\d{10}-\d{2}-\d{6}))?\]$')


def apply_custom_successor(rows, filings, compfacts, rule=None):
    """X144 (Tag Expert ruling 2026-12-04, WELL FY2025 income_before_tax): a filer that swaps a standard element for its own
    extension on the SAME printed face line keeps the line's role. The prior year's cell is one face line (element E, label L);
    the new filing prints no E, prints exactly one line of the same statement whose label normalizes to L under another element
    E', and E' reports for every prior year the new filing presents the value served for that year (at least one). Then the
    cell is E' on that line, flag custom_successor. A changed label, a coexisting E, two candidates or any differing year (a
    recast) leaves the cell as it was."""
    rule = _custom_successor_rule() if rule is None else rule
    if not rule: return rows
    statuses = set(rule.get('statuses') or ('no_role', 'not_presented'))
    F = {f['a']: f for f in filings}
    lines = lambda a: [x.split('|') for x in ((F.get(a) or {}).get('lines') or '').split('~') if x.count('|') >= 8]
    by = collections.defaultdict(list)
    for r in rows:
        if (r.get('column') or 'own') == 'own': by[(str(r['cik']), r['data_point'])].append(r)
    for (ck, dp), lst in by.items():
        lst.sort(key=lambda r: str(r['period_end']))
        served = {str(r['period_end']): r for r in lst if r['status'] == 'mapped' and r.get('value') not in (None, '')}
        for i, r in enumerate(lst):
            if r['status'] not in statuses or i == 0 or r['accession'] not in F: continue
            prev = lst[i - 1]
            if prev['status'] != 'mapped' or prev.get('value') in (None, ''): continue
            if re.search(r'fallback', (prev.get('flags') or '') + ' ' + (prev.get('source') or '')): continue   # only a proven role carries forward (C FY2020 'cost of revenue' was a fallback on a provisions line)
            m = _SUCC_NODE.match(str(prev.get('nodes') or '').split(' | ')[0])
            if not m: continue
            old, rep, ln, at = m.group(1), m.group(3), m.group(4), m.group(5) or prev['accession']
            src = next((x for x in lines(at) if x[1] == rep and x[2] == ln and x[3] == old), None)
            if src is None: continue
            st, label = src[0], _LB_NORM(src[7])
            new_face = [x for x in lines(r['accession']) if x[0] == st]
            if any(x[3] == old for x in new_face): continue   # the old element still prints: no swap
            cand = [x for x in new_face if x[3] != old and _LB_NORM(x[7]) == label and x[8] not in ('', None)]
            if rule.get('new_element_custom', True) and not (len(cand) == 1 and cand[0][4] == '1'): continue   # a filer extension only: a standard-to-standard swap is another element's meaning
            if len(cand) != 1: continue
            c = cand[0]; q = '0' if st == 'BS' else '4'
            cols = collections.defaultdict(set)
            for t, qq, v, dd in standard_inputs._facts(compfacts.get(r['accession']), 4):
                if t == c[3] and qq == q and dd < str(r['period_end']): cols[dd].add(D(v))
            bridge = [(dd, vs) for dd, vs in cols.items() if dd in served]
            if len(bridge) < int(rule.get('min_bridge_years', 1)) or any(vs != {D(served[dd]['value'])} for dd, vs in bridge): continue
            if not any(served[dd] is prev for dd, _ in bridge): continue   # the bridge must reach the year just before
            v = D(c[8])
            r.update(status='mapped', value=v, tags=c[3], r_page=f'R{c[1]}.htm', nodes=f'{c[3]}={v} [R{c[1]}.htm:{c[2]}]',
                     why=f"X144 custom successor: the filing prints '{src[7]}' (R{c[1]}.htm:{c[2]}) under {c[3]}, replacing {old} on the same line; "
                         f"{c[3]} reports " + ', '.join(f'{dd} = {standard_inputs._plain(D(served[dd]["value"]))}' for dd, _ in sorted(bridge)) + ", the values served for those years")
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'custom_successor') if x)
    return rows


def apply_text_disclosures(rows, path=None):
    """Amounts and explicit zeros the filing states only in prose (text_disclosure.py read -> rules/text_disclosures.csv, reviewed).
    Fills a cell only when it has no XBRL fact and no face line (status in TEXT_OK, never mapped/component_sum/combined/not_in_template)
    and the row's accession is the cell's own filing. XBRL always wins. Dhairya direction 2026-11-16."""
    path = path or os.environ.get('TEXT_DISCLOSURES', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'text_disclosures.csv'))
    if not os.path.exists(path):
        return rows
    T = collections.defaultdict(list)
    for t in csv.DictReader(open(path)):
        if t['decision'] == 'mapped': T[(str(t['cik']).lstrip('0'), t['data_point'], t['period_end'])].append(t)
    T = expand_text_years(T, rows)   # X126
    yy = lambda acc: (acc[11:13], acc)   # the filing year inside the accession number
    for r in rows:
        cand = T.get((str(r.get('cik') or '').lstrip('0'), r['data_point'], str(r['period_end'])), [])
        # finest precision (Dhairya Group B rounding ruling; 4B segment_reconciliation_interest_income): a served value that is a coarser
        # rounding of a quoted figure for the same cell yields to it (AMGN FY2023 interest income: the '$ 1.2 billion' sentence fact vs
        # the segment reconciliation's 1,225)
        if cand and r.get('status') == 'mapped' and r.get('value') not in (None, ''):
            sv = D(r['value'])
            fine = [t for t in cand if t['quote'] and t['locator'] and t['quote_period'] == str(r['period_end']) and D(t['value']) != sv
                    and _unit(sv) > _unit(D(t['value'])) and abs(sv - D(t['value'])) <= _unit(sv) / 2]
            if fine:
                t = max(fine, key=lambda t: yy(t['accession']))
                r.update(value=D(t['value']), tags='', r_page='', nodes='', column='own' if t['accession'] == r.get('accession') else 'comparative', accession=t['accession'],
                         why=f"text_stated: the filing prints the precise figure ({t['locator']}); the served {sv} is its rounding (finest precision)",
                         quote=t['quote'], locator=t['locator'], quote_period=t['quote_period'])
                r['flags'] = 'text_stated;finer_precision'
                continue
        if not cand or r.get('status') not in TEXT_OK:
            continue
        # the cell's own 10-K wins; else the LATEST later 10-K that states the year explicitly (Dhairya 2026-11-16, as comparative fill)
        own = [t for t in cand if t['accession'] == r.get('accession')]
        later = [t for t in cand if t['accession'] != r.get('accession') and str(t.get('own', '0')) == '0' and yy(t['accession']) > yy(r.get('accession') or '')]
        t = own[0] if own else (max(later, key=lambda t: yy(t['accession'])) if later else None)
        if t is None:
            continue
        ev = dict(quote=t['quote'], locator=t['locator'], quote_period=t['quote_period'])
        if t['quote_period'] != str(r['period_end']) or not t['quote'] or not t['locator']:
            continue
        # contracts RESOLVER-OUTPUT-FORMAT.md 'Stated zero' and 'Text stated': mapped, nodes empty, quote + locator + quote_period;
        # a zero is stated_zero, a nonzero amount (filer units) is text_stated
        v = D(t['value'])
        if (t['value_source'] == 'stated_zero') != (v == 0):
            continue
        # the reason rides after '| why:' (the loader's nodes part stays empty); a preferred-only financing line the row had excluded
        # stays named so the hide and value checks see it (BA FY2025 'Dividends paid on Mandatory convertible preferred stock')
        excl = 'dividends_preferred_only' in (r.get('flags') or '')
        why = f"{t['value_source']}: the filing states it in prose ({t['locator']})" + (f"; excluded: {r.get('why')}" if excl and r.get('why') else '')
        r.update(status='mapped', value=v, tags='', r_page='', column='own' if own else 'comparative', nodes='', why=why, accession=t['accession'], **ev)
        r['flags'] = ('stated_zero' if v == 0 else 'text_stated') + ('' if own else ';stated_in_later_filing') + (';dividends_preferred_only' if excl else '')
    return rows

def apply_bank_template(rows, filings):
    """Dhairya ruling 2026-11-16: bank data points (BANK_TEMPLATE_DPS) belong to the bank template only. A company is in the bank template
    when most of its annual reports print a bank income statement (bank_face: AXP, BAC, C, COF, GS, JPM, MS, SCHW, WFC). For every other
    company (captive-finance industrials CAT/DE/GE, telecoms, tech, REITs, insurers) these cells are not_in_template, never served: a captive
    finance arm's figures are its own business lines, not the bank definition."""
    n, bank = collections.Counter(), collections.Counter()
    for f in filings:
        L, _ = parse(f)
        n[f['cik'].zfill(10)] += 1
        if bank_face(L): bank[f['cik'].zfill(10)] += 1
    for r in rows:
        k = str(r.get('cik') or '').zfill(10)
        if r['data_point'] in BANK_TEMPLATE_DPS and n[k] and bank[k] * 2 <= n[k] and not str(r.get('accession') or '').startswith('BEFORE:'):   # a year before the first 10-K keeps before_first_10k (the loader needs a real accession)
            r.update(status='not_in_template', value=None, tags='', nodes='', r_page='', column='own',
                     why=f"{r['data_point']} belongs to the bank template; this company's income statement is not a bank's (ruling 2026-11-16)")
            r['flags'] = 'not_in_template'
        elif r['data_point'] in NONBANK_DPS and n[k] and bank[k] * 2 > n[k] and not str(r.get('accession') or '').startswith('BEFORE:'):
            # Dhairya ruling 2026-11-16 (a): banks carry loans, not trade receivables; the bank's own receivables line stays as evidence
            ev = (r.get('nodes') or '').split(' | why')[0] if r.get('status') in ('mapped', 'component_sum') else ''
            r.update(status='not_in_template', value=None, tags='', nodes='', r_page='', column='own',
                     why=f"{r['data_point']} is outside the bank template: banks carry loans, not trade receivables (ruling 2026-11-16)"
                         + (f"; the filing's receivables line, kept as evidence: {ev}" if ev else ''))
            r['flags'] = 'not_in_template'
    return rows


NONBANK_DPS = {'accounts_receivable'}   # Dhairya 2026-11-16, confirmed (a) after the ~60 served values (AXP card receivables, C, GS, JPM, SCHW, WFC) were shown: comparability


def fallback_label_misfit(R, L, r):
    """X145 (Stage 3 Resolve, 2026-12-05; Tag Expert ruling X144 finding: C FY2017-20 cost_of_revenue). A roles.csv fallback=Y row serves
    the element a filer tagged for the role, by element name alone; a filer's mistag (C tags its face line 'Total provisions for credit
    losses and for benefits and claims' CostOfRevenue) then serves another line's value. The fallback line's own normalized label must
    fit the role: it matches roles.csv `fallback_label` and does not match `fallback_label_not` (both blank = no label check, the other
    fallback roles until a ruling adds theirs). Returns the reason text when the printed line does not fit, else None. A fallback read
    from a note fact has no printed label and is not judged here."""
    fit, notfit = (R.get('fallback_label') or '').strip(), (R.get('fallback_label_not') or '').strip()
    if not (fit or notfit) or r.get('r_page') == 'NOTE': return None
    from scrooner_pipeline.common import role_label   # the ONE label-fit function, shared with the cell proof (proof/prove.py)
    locs = set(re.findall(r'\[R(\d+)\.htm:(\d+)\]', r.get('nodes') or ''))
    for l in face(L, R['stmt']):
        if (str(l['rep']), str(l['ln'])) not in locs: continue
        if role_label.misfit(fit, notfit, l['lb']):
            return f"the line '{l['lb']}' (R{l['rep']}.htm:{l['ln']}, {l['tag']}) does not fit the {R['data_point']} role (rules/roles.csv fallback_label); the element name alone does not make it the role"
    return None


def role(f, L, arcs, notes, R):
    dp, stmt = R['data_point'], R['stmt']
    if dp in BANK_ONLY and not bank_face(L):
        # found by the library's learned labels (2026-11-16): an industrial's 'Interest expense, net' (InterestIncomeExpenseNet) was served as
        # net interest income at CVS, WMT, RTX, ETN, V, VRTX, LIN, PM. A bank data point is read only from a bank's income statement.
        return dict(status='not_presented', tags='', value=None, r_page='', why=f"{dp} is a bank data point and this income statement is not a bank's (no net interest income line)")
    alts = [a.split('+') for a in R['alternatives'].split('|') if a]
    comb = [t for t in R['combined_if'].split('|') if t]
    if stmt != 'NOTE':
        fl = face(L, stmt)
        by = {}
        for l in fl:
            if l['val'] is not None: by.setdefault(l['tag'], l)
        scope = None
        if R['parent'] and R['parent'] in by and R['parent'] in arcs:
            scope = descendants(arcs, R['parent'], by)
        def ok(t): return t in by and (scope is None or t in scope or not scope)
        for parts in alts:
            if all(ok(t) for t in parts):
                ls = [by[t] for t in parts]
                return dict(status='mapped' if len(ls) == 1 else 'component_sum', tags='+'.join(parts), value=sum(l['val'] for l in ls), nodes='; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in ls),
                            r_page='+'.join(sorted({f"R{l['rep']}.htm" for l in ls})), why=f"{stmt} face {'+'.join(parts)}" + (f" under {R['parent']}" if scope else ''))
        for t in comb:
            if ok(t):
                if dp in ('interest_income', 'interest_expense') and R['note_ok'] == 'Y':   # per-series ruling: the gross note fact beside a combined face line (KLAC)
                    n = next(((p, notes.get((p, 4))) for parts in alts for p in parts if len(parts) == 1 and notes.get((p, 4)) is not None), None)
                    if n:
                        return dict(status='mapped', tags=n[0], value=n[1], r_page='NOTE', nodes=f"{n[0]}={n[1]} [NOTE]",
                                    why=f"{stmt} face prints only the combined line {t} '{by[t]['lb']}'; the gross figure is the undimensioned note fact {n[0]} (per-series ruling)")
                return dict(status='combined', tags=t, value=by[t]['val'], r_page=f"R{by[t]['rep']}.htm", why=f"{stmt} face prints only the combined line {t} '{by[t]['lb']}'")
        if R['custom_label']:
            cl = [l for l in fl if l['custom'] and l['val'] is not None and re.search(R['custom_label'], l['lb'], re.I) and (scope is None or l['tag'] in scope or not scope)]
            if len(cl) == 1:
                l = cl[0]
                return dict(status='mapped', tags=l['tag'], value=l['val'], r_page=f"R{l['rep']}.htm", why=f"{stmt} face custom line whose own label names the role: '{l['lb']}'")
    if R['note_ok'] == 'Y' or stmt == 'NOTE':
        # instants (balance-sheet items) read the note fact at qtrs 0; durations at qtrs 4
        q = 0 if (stmt == 'BS' or dp in INSTANT_DPS) else 4
        for parts in alts:
            if dp in BANK_NOTE and any(not BANK_NOTE[dp].match(t) for t in parts) and not bank_face(L): continue
            if dp == 'sga_expense' and list(parts) == ['GeneralAndAdministrativeExpense']: continue
            if list(parts) == ['ComprehensiveIncomeFromContinuingOperations'] and any('DiscontinuedOperation' in t and v for (t, _q), v in notes.items()): continue   # continuing-operations CI is the total only with no discontinued operations   # a lone G&A note fact is a component, never SG&A (PM FY2014 165M beside 'Marketing, administration and research costs' 6.7B)
            vs = [notes.get((t, q)) for t in parts]
            if all(v is not None for v in vs):
                hit = dict(status='mapped' if len(parts) == 1 else 'component_sum', tags='+'.join(parts), value=sum(vs), r_page='NOTE', nodes='; '.join(f"{t}={v} [NOTE]" for t, v in zip(parts, vs)),
                           why=f"undimensioned consolidated fact {'+'.join(parts)} at the filing's own column (§AG)")
                if dp in BANK_NOTE:   # after a later 10-K's printed line for the year (GS 2016: face 182, note -138; C 2023: face 1,762, note 7,786)
                    return dict(status='not_presented', tags='', value=None, r_page='', why=f"no {dp} line on the {stmt} of this filing", alt=hit)
                return hit
    if (R['note_ok'] == 'Y' or stmt == 'NOTE') and dp in NOTE_NAME_RX:
        # Dhairya 2026-11-16: a filer's own note element whose name names the data point (QCOM qcom:Interestpaidnetofinterestreceived)
        q = 0 if (stmt == 'BS' or dp in INSTANT_DPS) else 4
        hits = sorted((t, v) for (t, qq), v in notes.items() if qq == q and NOTE_NAME_RX[dp].match(t) and not NOTE_NAME_NOT.search(t) and t not in {x for a in alts for x in a})
        if len(hits) == 1:
            t, v = hits[0]
            return dict(status='mapped', tags=t, value=v, r_page='NOTE', nodes=f"{t}={v} [NOTE]",
                        why=f"the filing's own note element {t} names the data point (undimensioned, own column)",
                        flags='custom_note_element' + (';net_of_interest_received' if dp == 'cash_paid_for_interest' and re.search(r'(?i)received', t) else ''))
    return dict(status='not_presented', tags='', value=None, r_page='',
                why=f"no {dp} line on the {stmt if stmt != 'NOTE' else 'statements'} of this filing" + (' nor an undimensioned note fact' if R['note_ok'] == 'Y' or stmt == 'NOTE' else ''))
PER_SHARE_DPS = ('dividends_per_share', 'basic_eps', 'diluted_eps')


P07_NODE = re.compile(r'(?:^|; )(-?)(\w+)(\[[^\]]*\])?=(-?[\d.]+) \[(R\d+\.htm:\d+)[^\]]*\]')
OPEX_FIRST_LABEL = re.compile(r'^\s*operating\b', re.I)   # 'Operating, selling, general and administrative expenses' (WMT)
SGA_ONLY_LABEL = re.compile(r'^\s*selling,? general,? and administrative( expenses?)?\s*$', re.I)


def apply_one_line_one_data_point(rows, filings=()):
    """X130 (.91; tag-expert pattern P07, card pattern-line-double-count): one printed line serves one data point. A face whose only
    operating line between cost of revenue and operating income is the SG&A line (WMT 'Operating, selling, general and administrative
    expenses', COST, PG, ADP 'Selling, general and administrative expenses') served that one line twice, as sga_expense and as
    operating_expenses (the same printed number counted in two data points that are neither the same figure nor a sum and its part).
    The line serves sga_expense (its own role); operating_expenses becomes `combined`, state included_in:sga_expense (registry: a cell
    in state included_in:<dp> is excluded from the data point's filters with that reason, never blank or zero). A label naming more than
    SG&A (WMT 'Operating, ...') gives sga_expense the badge combined:<label> (registry sga_expense fallback 2).
    .92 (Dhairya ruling 2026-11-22, founder standard: data in the filing is SHOWN with a badge): the line serves the data point its
    label names FIRST, as a value with badge combined:<label> when the label names more; the other cell is included_in:<first>.
    WMT 'Operating, selling, general and administrative expenses' -> operating_expenses (combined:<label>), sga_expense
    included_in:operating_expenses; a pure SG&A label (ADP, COST, PG) -> sga_expense, operating_expenses included_in:sga_expense.
    The included_in cell is never an open combined-reason cell: it carries the X17 only_combined flags (whole row when the company
    reports the data point in no other year) and the evidence 'reported only combined: <tag> included_in:<first>'."""
    lab = {}
    for f in filings:
        for x in (f.get('lines') or '').split('~'):
            q = x.split('|')
            if len(q) >= 9 and q[0] == 'IS': lab[(f['a'], q[3], f"R{q[1]}.htm:{q[2]}")] = q[7]
    def one(r):
        ns = P07_NODE.findall((r.get('nodes') or '').split(' | why')[0])
        return (ns[0][1], ns[0][2], ns[0][4]) if len(ns) == 1 and not ns[0][0] else None
    col = lambda r: r.get('column') or 'own'
    enc = lambda t: t.replace('%', '%25').replace(';', '%3B').replace(',', '%2C')
    sga = {(r['accession'], r['period_end'], col(r)): r for r in rows if r['data_point'] == 'sga_expense' and r['status'] in ('mapped', 'component_sum')}
    moved = []
    for r in rows:
        if r['data_point'] != 'operating_expenses' or r['status'] not in ('mapped', 'component_sum'): continue
        s_ = sga.get((r['accession'], r['period_end'], col(r)))
        n = one(r)
        if s_ is None or n is None or one(s_) != n or D(r['value']) != D(s_['value']): continue
        tag, dims, loc = n
        label = lab.get((r['accession'], tag, loc), '')
        # .92 (Dhairya 2026-11-22): the line serves the data point its label names FIRST; the other is included_in:<first>
        first, other = (r, s_) if OPEX_FIRST_LABEL.match(label) else (s_, r)
        fdp = first['data_point']
        other.update(status='combined', value=None,
                     why=f"the only printed operating line is {(repr(label) + ' ') if label else ''}({tag} at {loc}), served as {fdp} "
                         f"(its label names {fdp} first); {other['data_point']} is included_in:{fdp}: one printed line serves one data point "
                         f"(X130, pattern P07) | reported only combined: {tag} included_in:{fdp}")
        other['flags'] = ';'.join([x for x in (other.get('flags') or '').split(';') if x and not x.startswith(('derived:', 'combined:', 'included_in:'))]
                                  + [f'included_in:{fdp}'])
        if label and not SGA_ONLY_LABEL.match(label):
            badge = 'combined:' + enc(label)
            first['flags'] = ';'.join([x for x in (first.get('flags') or '').split(';') if x and x != badge and not x.startswith('derived:')] + [badge])
        moved.append(other)
    # an included_in cell is never an open 'combined reason' cell: hidden as reported only combined (X17 form), the whole row when the
    # company reports the data point in no other year, else those years
    valued = {(r.get('cik'), r['data_point']) for r in rows if r['status'] in ('mapped', 'component_sum', 'derived')}
    for o in moved:
        kind = 'only_combined_years' if (o.get('cik'), o['data_point']) in valued else 'only_combined_row'
        o['flags'] = ';'.join([x for x in o['flags'].split(';') if x and x not in ('only_combined', 'only_combined_years', 'only_combined_row')]
                              + ['only_combined', kind])
    return rows


AP_COMBINED_LABEL = re.compile(r'(?i)\b(?:accounts?|trade accounts|customer and other)?\s*payables?\b.*\b(?:accru\w*|other|deferred)\b|\bpayables and accruals\b')


def apply_combined_ap_change(rows):
    """X133 (.92; registry data_points.csv cf_ap_change fallback 2 'printed change line also holding accrued or other liabilities',
    badge combined:<items named in the label>; Dhairya ruling 2026-11-22: a cell whose data is printed is never a combined-reason open
    cell, MU named): a cf_ap_change cell whose only printed CF line is an accounts-payable change line that also holds accrued or other
    liabilities ('Accounts payable and accrued expenses', MU FY2014-22/FY2026) is served as that line (mapped, the stored fact's raw
    sign, rules/polarity.csv), flag combined:<printed label>; reverses the X17 only_combined hide for this data point. A label that
    does not name payables first-hand ('Current liabilities and other current assets') stays combined."""
    for r in rows:
        if r['data_point'] != 'cf_ap_change' or r['status'] != 'combined': continue
        m = re.match(r'^(-?)(\w+)(?:\[[^\]]*\])?=(-?[\d.]+) \[(R\d+\.htm(?::\d+)?)', r.get('nodes') or '')
        label = _combined_line_label(r)
        if not m or m.group(1) or not label or not AP_COMBINED_LABEL.search(label) or re.match(r'(?i)\s*current liabilities', label): continue
        tag, v = m.group(2), D(m.group(3))
        badge = 'combined:' + label.replace('%', '%25').replace(';', '%3B').replace(',', '%2C')
        r.update(status='mapped', value=v, tags=tag, nodes=f"{tag}={standard_inputs._plain(v)} [{m.group(4)}]",
                 why=f"the only printed line holding cf_ap_change is the combined line '{label}' ({tag}); served as that line with the badge "
                     f"{badge} (registry cf_ap_change fallback 2, founder standard 2026-11-22, X133)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')] + [badge])
    return rows


# X137 (.94; registry data_points.csv fallback 2 'combined:<items named in the label>' of cf_ap_change, cf_ar_change and
# cf_inventory_change; founder standard 2026-11-22: a printed combined line is a VALUE with a badge; Dhairya ruling 2026-11-22, X133:
# a cell whose data is printed is never a combined-reason open cell): X133 for every working-capital change line. The line's own
# label must name the data point's item FIRST (after an optional '(increase) decrease in' / 'change in' lead), then other items:
#   cf_ap_change        'Accounts and other payables', 'Accounts payable and accrued expenses', 'Increase/(reduction) - Accounts and
#                       other payables' (XOM FY2015-25), 'Increase (decrease) in accounts payable and equipment project deposits' (GEV)
#   cf_ar_change        'Customer and other receivables' (NEE), 'Accounts receivable, net and other' (AMZN)
#   cf_inventory_change 'Inventories, prepaid expenses and other current assets' (MCD, T), 'Inventories and operating lease vehicles'
# A label led by another item ('Current liabilities and other current assets', MPC) or naming both sides of working capital
# ('Receivables and payables, net', GS) stays combined; so does a signed node (a computed figure, not one printed line).
WC_LEAD = r'(?i)^\s*(?:(?:\(?increase\)?|\(?decrease\)?|\(?reduction\)?|change)\s*(?:[/-]|and|or)?\s*)*(?:\s*[-\u2013\u2014]\s*)?(?:in\s+)?'
WC_ITEM = {
    'cf_ap_change': re.compile(WC_LEAD + r'(?:trade\s+)?(?:accounts?\s+(?:and\s+other\s+)?)?payables?\b'),
    'cf_ar_change': re.compile(WC_LEAD + r'(?:trade\s+|customer\s+|accounts?\s+)?(?:and\s+other\s+)?receivables?\b'),
    'cf_inventory_change': re.compile(WC_LEAD + r'inventor(?:y|ies)\b'),
}
WC_OTHER_SIDE = {'cf_ap_change': re.compile(r'(?i)\breceivable'), 'cf_ar_change': re.compile(r'(?i)\bpayable'),
                 'cf_inventory_change': re.compile(r'(?i)\bpayable|\breceivable')}


def apply_combined_working_capital_change(rows):
    """X137 (.94): a cf_ap_change / cf_ar_change / cf_inventory_change cell whose only printed CF line is a combined line led by the data
    point's own item (WC_ITEM) is served as that line (mapped, the stored fact's raw sign, rules/polarity.csv), flag combined:<printed
    label>; the only_combined flags are dropped. Runs after X133 (its narrower payables form)."""
    for r in rows:
        dp = r['data_point']
        if dp not in WC_ITEM or r['status'] != 'combined': continue
        m = re.match(r'^(-?)(\w+)(?:\[[^\]]*\])?=(-?[\d.]+) \[(R\d+\.htm(?::\d+)?)\]\s*(?:\||$)', r.get('nodes') or '')
        label = _combined_line_label(r)
        if not m or m.group(1) or not label or not WC_ITEM[dp].match(label) or WC_OTHER_SIDE[dp].search(label): continue
        tag, v = m.group(2), D(m.group(3))
        badge = 'combined:' + label.replace('%', '%25').replace(';', '%3B').replace(',', '%2C')
        r.update(status='mapped', value=v, tags=tag, nodes=f"{tag}={standard_inputs._plain(v)} [{m.group(4)}]",
                 why=f"the only printed line holding {dp} is the combined line '{label}' ({tag}), led by the data point's own item; served as "
                     f"that line with the badge {badge} (registry {dp} fallback 2, founder standard 2026-11-22, X137)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')] + [badge])
    return rows


# X141 (Stage 3 Resolve, 2026-11-29; registry data_points.csv other_income_expense_net fallback 3 and dividends_paid fallback 2,
# founder standard 2026-11-22: a printed combined line is a VALUE with a badge). The reviewed full-10-K reads served these lines
# year by year (AMAT-2026-11-22 other income FY2017-20, SCHW-2026-11-22 dividends FY2022-24); the same printed line in the other
# years stayed a combined-reason open cell (AMAT FY2015-16/2021-25, SCHW FY2015-21/2025, NFLX, NOW, MRVL). Read 2026-11-29:
# AMAT FY2023 10-K R3 'Interest and other income (expense), net' 300 is the only band line besides 'Interest expense'; NFLX
# FY2019 10-K R2 'Interest and other income (expense)' 84,000 likewise; SCHW FY2019 10-K R6 one financing line 'Dividends paid'
# (1,060) while the IS reports preferred dividends of 178.
#   other_income_expense_net: a combined row whose ONLY node is the band line (one element, one R page) and whose label names
#     both interest and other items is served as that line, raw sign (other income positive). One printed line, one data point
#     (X130): never when the same filing's interest_income row serves that element.
#   dividends_paid: a combined row flagged dividends_incl_preferred whose first node is the printed PaymentsOfDividends financing
#     line is served as that line (the preferred node is evidence only).
# The only_combined flags are dropped and the registry's combined step is the flag (other income: 'combined:includes interest income';
# dividends: combined:<printed label>).
_OI_BAND_LB = re.compile(r'\binterest\b.*\bother\b|\bother\b.*\binterest\b', re.I)
_ONE_LINE = re.compile(r'^(-?)(\w+)=(-?[\d.]+) \[(R\d+\.htm(?::\d+)?)\]$')


def _combined_badge(dp, label):
    """The registry's combined step of `dp` (general template): a fixed step ('combined:interest income') is the badge itself; a
    step with a <placeholder> is filled with the printed label (encoded as the flag grammar needs)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.metrics import registry
    # X253: the interest + equity-method pair is chosen by apply_interest_basis_step alone, never as the generic combined step
    steps = [b for b in registry.load_data_points()[(dp, 'general')].badges if b.startswith('combined:') and b != registry.COMBINED_INTEREST_EQUITY_BADGE]
    if len(steps) != 1: raise ValueError(f"registry: {dp} has {len(steps)} combined steps")
    if '<' not in steps[0]: return steps[0]
    return 'combined:' + label.replace('%', '%25').replace(';', '%3B').replace(',', '%2C')


def band_line_sign(f, tag):
    """X205 (population audit 2026-12-21, SITE FY2019: 'Interest and other non-operating expenses' 33,400, an expense, served
    as +33,400 other income): the sign of a band line served whole is its effect on pretax, proven by operating income + the
    signed band = pretax (cell_rules.band_signs). None when the filing cannot prove it and the element names an expense."""
    from scrooner_pipeline.mapper import cell_rules
    expense = bool(re.search(r'Expenses?$', tag) and 'Income' not in tag)
    if f is not None:
        L, arcs = parse(f)
        b = resolve_is.band(L, arcs)
        if b:
            oi, pt, keep, _ = b
            if any(l['tag'] == tag for l in keep):
                wt = resolve_is.weights(arcs, pt['tag'], {l['tag']: l for l in face(L, 'IS') if l['val'] is not None})
                bl = [cell_rules.BandLine(l['tag'], 'other', l['val'], wt.get(l['tag'])) for l in keep]
                t = tol(oi['val'], pt['val'], *[l['val'] for l in keep])
                signs, _n = cell_rules.band_signs(oi['val'], pt['val'], bl, t)
                if abs(oi['val'] + sum(sg * l.value for sg, l in zip(signs, bl)) - pt['val']) <= t:
                    return next(sg for sg, l in zip(signs, bl) if l.tag == tag)
                if tag in wt: return wt[tag]
    return None if expense else D(1)


def apply_combined_band_and_dividends(rows, filings=()):
    F = {f['a']: f for f in filings}
    served_ii = {(r['accession'], r.get('column') or 'own', t) for r in rows
                 if r['data_point'] == 'interest_income' and r.get('status') in ('mapped', 'component_sum')
                 for t in re.findall(r'(?:^|; )-?(\w+)(?:\[[^\]]*\])?=', (r.get('nodes') or '').split(' | why')[0])}
    for r in rows:
        dp = r['data_point']
        if r.get('status') != 'combined' or dp not in ('other_income_expense_net', 'dividends_paid'): continue
        left = (r.get('nodes') or '').split(' | why')[0].strip()
        nodes = [n.strip() for n in left.split('; ') if n.strip()]
        label = _combined_line_label(r)
        if not nodes or not label: continue
        m = _ONE_LINE.match(nodes[0])
        if not m or m.group(1): continue
        tag, v, page = m.group(2), D(m.group(3)), m.group(4)
        if dp == 'other_income_expense_net':
            if len(nodes) != 1 or not _OI_BAND_LB.search(label) or (r['accession'], r.get('column') or 'own', tag) in served_ii: continue
            step = 'other_income_expense_net fallback 3'
        else:
            flags = (r.get('flags') or '').split(';')
            if 'dividends_incl_preferred' not in flags or tag != 'PaymentsOfDividends' or len(nodes) > 2: continue
            step = 'dividends_paid fallback 2'
        sign = band_line_sign(F.get(r['accession']), tag) if dp == 'other_income_expense_net' else D(1)
        if sign is None: continue   # an expense line whose effect on pretax the filing cannot prove stays combined (open)
        badge = _combined_badge(dp, label)
        r.update(status='mapped', value=sign * v, tags=tag, nodes=f"{'-' if sign < 0 else ''}{tag}={standard_inputs._plain(v)} [{page}]",
                 why=f"the only printed line holding {dp} is the combined line '{label}' ({tag}); served as that line with the badge "
                     f"{badge} (registry {step}, founder standard 2026-11-22, X141)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';')
                               if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')] + [badge])
    return rows


# X143 (.96, family REASON:line_presented_combined, founder standard 2026-11-22 "the printed combined line, badged
# combined:<what it includes>"; reverses the X17 only_combined hide for every data point whose registry general template has a
# <placeholder> combined step). A cell still `combined` after every split rule (note facts, calc children, narrow elements: X16,
# X125, X130, X133, X137, X141) whose ONLY printed line is one face node with a stated value is served as that line (mapped),
# flag combined:<the full printed label read from the filing's own line, never the 60-character why excerpt>. The cell is a valid
# badged display: the proof checks it against the printed line (a resolver-written concept row beats the company map's old
# 'combined' veto, proof/shown.resolver_decision_beats_combined). Never on: a data point whose combined step is a fixed label
# (interest_expense, capex: those labels are rulings of their own) or that has its own rule (other_income_expense_net, dividends_paid:
# X141), a line that already serves another data point of the same filing and column (one line, one data point: X130), a column
# other than own, a missing label, a non-positive balance or flow (a *_change data point keeps its printed sign).
# .98 (family 'reported only combined', top-1000 2026-12-21): (a) a line is TAKEN only by a row it serves whole (a one-node row, X130's
# own test); a line that is one summand of another data point's printed sum (operating_expenses = the printed operating lines,
# other_income_expense_net = the band) is "a sum and its part", which X130 allows (GSAT D&A, HST/F SG&A, MKSI/DDOG interest income);
# (b) a combined decision that recorded its line without the stated value ('InterestAndOtherIncome [R4.htm]', a BS line
# 'AccountsPayableAndOtherAccruedLiabilities [R2.htm:23]') is located on the filing face: the one valued face line of that element on
# that report (and line, when recorded) is the line, its stated value the value (BXP interest income, AIG D&A, DHI/YUM payables).
_NODE_ONE = re.compile(r'^(-?)(\w+)=(-?[\d.]+) \[R(\d+)\.htm:(\d+)\]$')
_NODE_NOVAL = re.compile(r'^(\w+) \[R(\d+)\.htm(?::(\d+))?\]$')
_NODE_TAGS = re.compile(r'(?:^|; )-?(\w+)(?:\[[^\]]*\])?=')


def _whole_line_tags(r):
    """The element a row serves WHOLE (its only node), or no element: a summed row's parts are parts, never the row's data point."""
    ts = _NODE_TAGS.findall((r.get('nodes') or '').split(' | why')[0])
    return ts if len(ts) == 1 else []


def _combined_line(r, f):
    """(neg, tag, stated number, report, line) of a still-combined row's one printed face line, or None. A node with its value is
    read as written; a node recorded without the value is located on the face: exactly one valued face line of the element on the
    named report (and line). Pure."""
    left = (r.get('nodes') or '').split(' | why')[0].strip()
    m = _NODE_ONE.match(left)
    if m:
        return m.group(1), m.group(2), D(m.group(3)), int(m.group(4)), int(m.group(5))
    m = _NODE_NOVAL.match(left)
    if not m: return None
    tag, rep, ln = m.group(1), int(m.group(2)), m.group(3)
    ls = [l for l in face_positions(f, tag) if l['rep'] == rep and l['val'] is not None and (ln is None or l['ln'] == int(ln))]
    if len(ls) != 1: return None
    v = ls[0]['val']
    return ('-' if v < 0 else ''), tag, abs(v), rep, ls[0]['ln']
# .99 (coordinator review 2026-12-22, D FY2014 cost_of_revenue 'Electric fuel and other energy-related purchases' beside 'Purchased
# electric capacity' and 'Purchased gas', no cost total): one line serves the data point with a combined badge only when it is the
# ONLY line of that role on the face or the filing's own total for it. A calc sibling (another valued child of the line's calc parent on
# the same report) that fits the same role means the line is a part: the cell stays combined (OPEN) with that reason. A line that has
# calc children of its own is a total and is never a part. Role fit of a sibling: its element or label names the data point's own items.
ROLE_SIBLING = {
    'cost_of_revenue': r'(?i)\bcosts? of\b|\bpurchased\b|\bpurchases\b|\bfuel\b|^CostOf|^Purchased|^Fuel',
    'sga_expense': r'(?i)\bselling\b|\bgeneral and administrative\b|\bgeneral, administrative\b|\bmarketing\b|^SellingGeneral|^GeneralAndAdministrative|^SellingAndMarketing|^MarketingExpense',
    'depreciation_and_amortization': r'(?i)^depreciation\b|^Depreciation',
    'interest_income': r'(?i)^interest income\b|^interest and dividend income\b|^InvestmentIncomeInterest|^InterestIncome(Other|Operating)?$',
    'accounts_payable': r'(?i)^(trade )?accounts payable\b|^trade payables?\b|^AccountsPayable(Current|TradeCurrent)$',
    'accounts_receivable': r'(?i)^(trade )?accounts receivable\b|^trade receivables?\b|^AccountsReceivableNetCurrent$',
}


def role_siblings(f, dp, tag, rep, ln):
    """The valued face lines on report `rep` that are calc siblings of the line (tag at ln) and fit dp's role, or [] when the line is
    a total (it has calc children) or the role has no sibling test. Pure."""
    pat = ROLE_SIBLING.get(dp)
    if not pat or not f: return []
    L, arcs = parse(f)
    if tag in arcs and any(arcs[tag].values()): return []
    parents = {p for p, g in arcs.items() for ch in g.values() for c, _ in ch if c == tag}
    sib = {c for p in parents for ch in arcs[p].values() if any(c0 == tag for c0, _ in ch) for c, _ in ch if c != tag}
    return [l for l in L if l['rep'] == rep and l['ln'] != ln and l['tag'] in sib and l['val'] is not None and l['val'] != 0
            and (re.search(pat, l['lb'] or '') or re.search(pat, l['tag']))]


# X153 (.102, population audit 2026-12-21, EPD FY2022-23 D&A 'Depreciation and accretion' beside separately printed 'Amortization of
# intangible assets' and 'Other amortization'): extends X143. A depreciation line served as D&A whose label names no amortization is
# one of several printed add-backs of the role: the other amortization add-backs of the same operating section are part of D&A. They are
# summed with it (status component_sum, the combined badge names every printed line). An amortization line is never added when its
# label names debt, lease, financing, deferred, contract-cost, premium or stock items, or capitalized software (resolve_is.NOT_DA, CAPSW:
# the same perimeter resolve_is.resolve_da uses), nor when its element is a calc child of the served line. Dry-dock amortization is
# NOT added: that definition is a pending proposal (audit 2026-12-21 proposal 3; RULEBOOK has no dry-dock ruling), so HOS stays as is.
_DA_ADDBACK_LB = re.compile(r'(?i)^(other )?amortization( expense)?( of (intangible assets?|acquired intangible assets?|acquisition[- ]related intangibles?|other intangible assets?|customer relationships?))?$')


def da_amort_addbacks(f, tag, rep, ln, label):
    """The other valued amortization add-backs printed on the operating section of the CF report of a served depreciation line; [] when
    the served line's label already names amortization or the data point has no such lines. Pure."""
    if not f or re.search(r'(?i)amortiz', label or ''): return []
    L, arcs = parse(f)
    cf = [l for l in L if l['rep'] == rep]
    top = next((l['ln'] for l in cf if l['tag'] == 'NetCashProvidedByUsedInOperatingActivities'), None)
    if top is None: return []
    inside = {c for g in arcs.get(tag, {}).values() for c, _ in g}
    return [l for l in cf if l['ln'] < top and l['ln'] != ln and l['val'] is not None and l['val'] > 0 and l['tag'] not in inside
            and (_DA_ADDBACK_LB.match((l['lb'] or '').strip()) or re.match(r'^(AmortizationOfIntangibleAssets|AdjustmentForAmortization|Amortization)$', l['tag']))
            and not resolve_is.NOT_DA.search(l['lb'] or '') and not resolve_cf._cell_rules().da_debt_cost_label(l['lb'])
            and not resolve_cf._cell_rules().da_prepaid(l['lb'], l['tag'])
            and not resolve_is.CAPSW.search((l['lb'] or '') + l['tag'])]


_COMBINED_SERVE_SKIP = {'other_income_expense_net', 'dividends_paid', 'operating_expenses', 'comprehensive_income'}


def combined_placeholder_dps():
    """The data points whose registry general template has a combined step with a <placeholder>. Pure over the registry."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.metrics import registry
    return {dp for (dp, sec), d in registry.load_data_points().items()
            if sec == 'general' and d.applies and sum(b.startswith('combined:') for b in d.badges) == 1
            and any(b.startswith('combined:') and '<' in b for b in d.badges)} - _COMBINED_SERVE_SKIP


def _label_direction_rule(path=None):
    """X146 rule body (data-team/tags/rules/structure.csv structure.label_direction.no_income_role_for_expense_line), or None."""
    p = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'rules', 'structure.csv')
    if not os.path.exists(p): return None
    for r in csv.DictReader(open(p, newline='')):
        if r['rule_id'] == 'structure.label_direction.no_income_role_for_expense_line' and r['kind'] == 'procedure': return json.loads(r['when'] or '{}')
    return None


def expense_line_for_income_role(dp, label, rule=None):
    """X146: True when an income data point would be served from a line whose label names only an expense (LIN 'Interest expense -
    net' as interest_income). Such a line is never that income, in sign or meaning."""
    rule = _label_direction_rule() if rule is None else rule
    if not rule or dp not in set(rule.get('income_roles') or ()): return False
    return bool(re.search(rule['expense_label'], label or '')) and not re.search(rule['income_label'], label or '')


# X151 (.100, identity-break family, structural): operating_expenses is the operating EXPENSE lines between the top line and
# operating income other than cost of revenue. A served opex cell whose own printed lines (its positive-signed nodes, read by element)
# (a) are only gain or loss lines (PEG FY2019 '(Gain) loss on disposition' left over after a costs total less cost of revenue: no
# expense line at all), (b) are exactly the cost-of-revenue cell's lines of the same filing and column (cost and opex served as the
# same line), or (c) include a line the cost-of-revenue cell serves (opex holding cost of revenue) is not operating expenses: it
# becomes combined (OPEN) with the reason, never a value. Lines are compared by element on the cell's own filing and column.
_X151_GAINLOSS = re.compile(r'(Gain|Loss)')
_X151_EXPENSE = re.compile(r'Expense|Cost|Charge|Depreciation|Amortization|Impairment|Restructuring|Tax|Salar|Compensation|Rent|Occupancy|'
                           r'Maintenance|Fuel|Purchase|Provision|Benefit|Selling|Administrative|Research|Marketing|Advertising|Operations|Fees')


def _x148_lines(r):
    """(element, subtracted) of a row's printed nodes; references to other cells ('cost_of_revenue=') are skipped."""
    out = []
    for neg, t in re.findall(r'(?:^|; )(-?)(\w+)(?:\[[^\]]*\])?=', (r.get('nodes') or '').split(' | ')[0]):
        if t[:1].islower(): continue
        out.append((t, neg == '-'))
    return out


def _x148_gain_only(tags):
    return bool(tags) and all(_X151_GAINLOSS.search(t) and not _X151_EXPENSE.search(re.sub(r'GainLoss|Gains?|Loss(es)?', '', t)) for t in tags)


# X151 .101 (identity-wrong-parts list 2026-12-22, class B): three more shapes of the same rule, read from the filing's own tree.
# (d) opex served as ONE printed costs total whose calc descendants (or, without a calc tree, a 'Total ...' line printed below them)
#     include the cost-of-revenue lines of the same filing (NOC 'Total operating costs and expenses', PEG FY2018 OperatingExpenses):
#     the total holds cost of revenue, so it is not opex; (e) opex that holds a line the same filing serves whole as a nonoperating
#     data point (interest expense / income, other income: EPRT InterestExpense inside the sum); (f) cost_of_revenue served only from
#     depreciation / amortization lines (EXC, NE CostOfGoodsAndServicesSoldDepreciationAndAmortization): a part, not cost of revenue
#     ('...ExcludingDepreciation...' elements are the cost itself and never count); X143 never re-serves a row X151 opened.
_X151_POS = re.compile(r'(?:^|; )-?(\w+)(?:\[[^\]]*\])?=-?[\d.]+ \[R(\d+)\.htm:(\d+)\]')
_X151_DA = re.compile(r'Depreciation|Amortization|Depletion')
_X151_NONOP = ('interest_expense', 'interest_income', 'other_income_expense_net')
_X151_OPNAMED = re.compile(r'(?<!Non)(?<!non)[Oo]perating')   # an operating-named element served as nonoperating is that mapping's error, not opex's


def _x151_desc(arcs, parent):
    out, todo = set(), [parent]
    while todo:
        p_ = todo.pop()
        for ch in arcs.get(p_, {}).values():
            for c, _ in ch:
                if c not in out: out.add(c); todo.append(c)
    return out


def _x151_total_holds_cor(r, c, f):
    """True when opex `r` is one printed total line whose calc descendants hold a cost-of-revenue line of `c` (same filing), or,
    with no calc tree under it, a 'Total ...' line printed below every cost-of-revenue line on the same report."""
    if not f or not c: return False
    left = (r.get('nodes') or '').split(' | ')[0]
    if '@' in left or '@' in (c.get('nodes') or '').split(' | ')[0]: return False
    ps = _X151_POS.findall(left)
    if len(ps) != 1 or len(_x148_lines(r)) != 1: return False
    t, rep, ln = ps[0][0], int(ps[0][1]), int(ps[0][2])
    cps = [(x, int(a), int(b)) for x, a, b in _X151_POS.findall((c.get('nodes') or '').split(' | ')[0])]
    if not cps or t in {x for x, _, _ in cps}: return False
    L, arcs = parse(f)
    d = _x151_desc(arcs, t)
    if d: return any(x in d for x, _, _ in cps)
    lb = next((l['lb'] for l in L if l['tag'] == t and l['rep'] == rep and l['ln'] == ln), '') or ''
    return bool(re.match(r'(?i)^total\b', lb.strip())) and all(a == rep and b < ln for _, a, b in cps)


# X162 (.104, identity re-prove 2026-12-22, gross_profit class): cost of revenue by FACE STRUCTURE. When the income statement prints
# a revenue line and a gross-profit line, revenue - gross profit as printed is the cost of revenue, and it is the sum of every valued
# line printed between the two (a calc parent of other lines in the set counts once, never parent + children; a 'Total ...' line
# equal to the lines above it is that parent). A served cost_of_revenue that does not tie to revenue - gross profit is re-served
# from those lines only when their sum DOES tie (exact identity, or no change). Never when the lines are only D&A (X151 f) and
# never a line whose own label misfits the role (X145, common/role_label.py, applied to the lines the serving did not hold).
_X162_SKIP_TAG = re.compile(r'Abstract$|Member$|^GrossProfit$')


def _x162_candidates(L, arcs, rl, gl):
    raw = [l for l in L if l['rep'] == rl['rep'] and rl['ln'] < l['ln'] < gl['ln'] and l['val'] is not None and not _X162_SKIP_TAG.search(l['tag'])]
    by = {l['tag']: l for l in raw}
    drop = set()
    for i, l in enumerate(raw):
        kids = [c for c, _ in (children(arcs, l['tag'], by) or []) if c in by and c != l['tag']]
        if len(kids) >= 2: drop.add(l['tag']); continue
        prev = [p for p in raw[:i] if p['tag'] not in drop]
        if len(prev) >= 2 and re.match(r'(?i)total\b', l['lb'] or ''):
            for k in range(len(prev) - 1):
                s = sum((p['val'] for p in prev[k:]), D(0))
                if abs(s - l['val']) <= tol(s, l['val']): drop.add(l['tag']); break
    return [l for l in raw if l['tag'] not in drop]


def apply_cor_face_structure(rows, filings=()):
    from scrooner_pipeline.common import role_label
    F = {f['a']: f for f in filings}
    rev = {(r['accession'], r['period_end']): r for r in rows if r['data_point'] == 'revenue' and (r.get('column') or 'own') == 'own' and r.get('status') in ('mapped', 'component_sum') and r.get('value') is not None}
    parsed = {}
    for r in rows:
        if r['data_point'] != 'cost_of_revenue' or (r.get('column') or 'own') != 'own' or r.get('status') not in ('mapped', 'component_sum') or r.get('value') is None: continue
        f, rv = F.get(r['accession']), rev.get((r['accession'], r['period_end']))
        if not f or not rv: continue
        if r['accession'] not in parsed:
            L, arcs = parse(f); parsed[r['accession']] = (face(L, 'IS'), arcs)
        fl, arcs = parsed[r['accession']]
        gl = next((l for l in fl if l['val'] is not None and l['tag'] == 'GrossProfit'), None)
        if gl is None: continue
        rl = [l for l in fl if l['val'] is not None and l['ln'] < gl['ln'] and l['val'] == D(rv['value'])]
        if not rl: continue
        rl = rl[-1]
        want = rl['val'] - gl['val']
        if want <= 0 or abs(D(r['value']) - want) <= tol(r['value'], want): continue
        cand = _x162_candidates(fl, arcs, rl, gl)
        if not cand or abs(sum((l['val'] for l in cand), D(0)) - want) > tol(want, *[l['val'] for l in cand]): continue
        if all(_X151_DA.search(l['tag']) and 'Excluding' not in l['tag'] for l in cand): continue
        held = {t for t, _ in _x148_lines(r)}
        if any(l['tag'] not in held and role_label.label_misfit('cost_of_revenue', l['lb']) for l in cand): continue
        old = (r.get('why') or '')[:100]
        r.update(status='mapped' if len(cand) == 1 else 'component_sum', value=want, tags='+'.join(l['tag'] for l in cand),
                 r_page='+'.join(sorted({f"R{l['rep']}.htm" for l in cand})),
                 nodes='; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in cand)
                 + f" | why: X162: revenue {rl['val']} - printed gross profit {gl['val']} = {want} = every line printed between them (was {old})",
                 why=f"X162: cost of revenue is every line printed between revenue (R{rl['rep']}:{rl['ln']}) and gross profit (R{gl['rep']}:{gl['ln']})")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and not x.startswith(('derived:', 'combined:', 'as_printed'))] + ['cor_face_structure'])
    return rows


def apply_opex_structure_guard(rows, filings=()):
    col = lambda r: r.get('column') or 'own'
    F = {f['a']: f for f in filings}
    for r in rows:   # (f) cost of revenue made only of depreciation / amortization lines is a part
        if r['data_point'] != 'cost_of_revenue' or r.get('status') not in ('mapped', 'component_sum'): continue
        own = [t for t, sub in _x148_lines(r) if not sub]
        if own and all(_X151_DA.search(t) and 'Excluding' not in t for t in own):
            r.update(status='combined', value=None,
                     why=f"X151: cost of revenue not served: its only printed line(s) {', '.join(own)} are depreciation / amortization, a part of the cost (was {(r.get('why') or '')[:120]})")
            r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and not x.startswith(('derived:', 'combined:', 'as_printed'))] + ['cor_structure'])
    cor = {(r['accession'], col(r), r['period_end']): r for r in rows
           if r['data_point'] == 'cost_of_revenue' and r.get('status') in ('mapped', 'component_sum')}
    nonop = collections.defaultdict(set)
    for r in rows:
        if r['data_point'] in _X151_NONOP and r.get('status') in ('mapped', 'component_sum'):
            ls = _x148_lines(r)
            if len(ls) == 1 and not _X151_OPNAMED.search(ls[0][0]): nonop[(r['accession'], col(r))].add(ls[0][0])
    for r in rows:
        if r['data_point'] != 'operating_expenses' or r.get('status') not in ('mapped', 'component_sum'): continue
        lines = _x148_lines(r)
        if not lines: continue
        own = [t for t, sub in lines if not sub]
        c = cor.get((r['accession'], col(r), r['period_end']))
        ct = {t for t, sub in _x148_lines(c) if not sub} if c else set()
        why = None
        if _x148_gain_only(own or [t for t, _ in lines]):
            why = f"its only printed line(s) {', '.join(own or [t for t, _ in lines])} are gains or losses, not operating expenses"
        elif ct and set(own) == ct:
            why = f"it is served from the same printed line(s) as cost of revenue ({', '.join(sorted(ct))})"
        elif ct and set(own) & ct:
            why = f"it holds the cost-of-revenue line(s) {', '.join(sorted(set(own) & ct))}"
        elif _x151_total_holds_cor(r, c, F.get(r['accession'])):
            why = f"its one printed total {own[0]} holds the cost-of-revenue line(s) {', '.join(sorted(ct))} in the filing's own tree"
        elif set(own) & nonop.get((r['accession'], col(r)), set()):
            why = f"it holds {', '.join(sorted(set(own) & nonop[(r['accession'], col(r))]))}, served as a nonoperating data point of the same filing"
        if why is None: continue
        r.update(status='combined', value=None,
                 why=f"X151: operating expenses not served: {why} (was {(r.get('why') or '')[:120]})")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';') if x and not x.startswith(('derived:', 'combined:', 'as_printed'))] + ['opex_structure'])
    return rows


def apply_combined_badged_lines(rows, filings):
    eligible = combined_placeholder_dps()
    F = {f['a']: f for f in filings}
    taken = {(r['accession'], r.get('column') or 'own', t): r['data_point'] for r in rows if r.get('status') in ('mapped', 'component_sum')
             for t in _whole_line_tags(r)}
    from scrooner_pipeline.mapper import cell_rules
    band = {(r.get('cik'), str(r.get('period_end'))): set(_NODE_TAGS.findall((r.get('nodes') or '').split(' | why')[0])) for r in rows
            if r['data_point'] == 'other_income_expense_net' and r.get('status') in ('mapped', 'component_sum')}
    for r in rows:
        dp = r['data_point']
        if r.get('status') != 'combined' or dp not in eligible or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        if {'cor_structure', 'opex_structure'} & set((r.get('flags') or '').split(';')): continue   # X151 opened it on structure
        got = _combined_line(r, F[r['accession']])
        if not got: continue
        neg, tag, num, rep, ln = got
        if taken.get((r['accession'], 'own', tag), dp) != dp: continue
        line = next((l for l in face_positions(F[r['accession']], tag) if l['rep'] == rep and l['ln'] == ln), None)
        label = ((line or {}).get('lb') or '').strip()
        if not label: continue
        v = -num if neg else num
        if not dp.endswith('_change') and v <= 0: continue
        if dp == 'interest_income' and cell_rules.interest_income_held_by_band(label, tag, band.get((r.get('cik'), str(r.get('period_end'))), ())):
            r['why'] = (r.get('why') or '') + f" | X231: '{label}' does not say interest and other_income_expense_net counts it; it is not served twice"
            continue
        if expense_line_for_income_role(dp, label):   # X146: 'Interest expense - net' is no interest income (LIN FY2014-18)
            r['why'] = (r.get('why') or '') + f" | X146: '{label}' names an expense only; it never serves {dp}"
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'label_direction') if x)
            continue
        blabel = label   # X214: a D&A badge names what the line holds when its label does not
        if dp == 'depreciation_and_amortization' and 'da_incl_accretion' in (r.get('flags') or '').split(';') and not re.search(r'(?i)accret|impair', label):
            blabel = label + (' (includes impairments)' if re.search('Impairment', tag) else ' (includes accretion)')
        badge = _combined_badge(dp, blabel)
        if not badge.startswith('combined:'): continue
        extra = da_amort_addbacks(F[r['accession']], tag, rep, ln, label) if dp == 'depreciation_and_amortization' else []   # X153
        if extra:
            r.update(status='component_sum', value=v + sum(l['val'] for l in extra), tags='+'.join([tag] + [l['tag'] for l in extra]),
                     nodes='; '.join([f"{tag}={standard_inputs._plain(num)} [R{rep}.htm:{ln}]"] + [f"{l['tag']}={standard_inputs._plain(l['val'])} [R{l['rep']}.htm:{l['ln']}]" for l in extra]),
                     why=f"D&A = the printed depreciation line '{label}' plus the amortization add-back(s) of the same operating section "
                         + ', '.join(f"'{l['lb']}'" for l in extra) + " (X153, extends X143: one line of several printed lines of the role)")
            r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';')
                                   if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')]
                                  + [_combined_badge(dp, ' plus '.join([blabel] + [(l['lb'] or '').strip() for l in extra]))])
            continue
        sibs = role_siblings(F[r['accession']], dp, tag, rep, ln)
        if sibs:   # .99: one of several printed lines of the role and no total: a part, never the data point
            r['why'] = (r.get('why') or '') + (f" | X143: '{label}' is one of several printed {dp} lines (also "
                                               + ', '.join(f"'{l['lb']}'" for l in sibs[:3]) + ") and the filing prints no total for them: open")
            r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'role_siblings') if x)
            continue
        r.update(status='mapped', value=v, tags=tag, nodes=f"{'-' if neg else ''}{tag}={standard_inputs._plain(num)} [R{rep}.htm:{ln}]",
                 why=f"the only printed line holding {dp} is the combined line '{label}' ({tag}); served as that line with the badge "
                     f"{badge} (registry {dp} combined step, founder standard 2026-11-22, X143)")
        r['flags'] = ';'.join([x for x in (r.get('flags') or '').split(';')
                               if x and x not in ('label_beyond', 'only_combined', 'only_combined_years', 'only_combined_row')] + [badge])
    return rows


# X134 (.93, Dhairya ruling 2026-11-21 (d), confirmed by the draw-check reads cbe7a9da1): other_income_expense_net = every printed
# income-statement line between operating income and pretax that is not interest income or interest expense (equity-method income,
# debt extinguishment, pension, FX, gains included). Computed as pretax - operating income - the effect of the printed interest lines
# of the band (registry other_income_expense_net fallback 4, all printed in one filing). Interest income the band does not print
# is never guessed out of an 'Other income' line (CVS investment income sits in revenue). A band line that combines interest with other items ('Interest and other
# income, net') cannot be split: the cell is left as the earlier steps decided. Never on a split (interest_split) or filing-read row.
OI_BADGE_IDENTITY = registry_badge('other_income_expense_net', 'income_before_tax-operating_income')
_BAND_INT_LB = re.compile(r'interest|investment (and other )?income')
_NET_INT_LB = re.compile(r'^(net interest|total interest|interest( expense| income)?( income| expense)? net)')
# a band line counts as an interest line only when its ELEMENT is interest (a label alone misleads: NEE 'differential membership
# interests'); its effect comes from the label, and a label naming neither income nor expense ('Capitalized interest', SCCO) must
# be a net element, else the band is not split
_BAND_INT_EL = re.compile(r'^(InterestExpense\w*|InterestAndDebtExpense|InterestIncomeExpense\w*Net|InterestRevenueExpenseNet|InvestmentIncomeInterest|InterestIncomeOther|InterestIncome|InvestmentIncomeInterestAndDividend|InterestIncomeNonoperating|InterestExpenseNonoperating)$')
# ... or when its label is only interest ('Interest expense' on InterestCostsIncurred, 'Interest income' on InvestmentIncomeNet); a header
# (an Abstract element) is no line
_PURE_INT_LB = re.compile(r'^(net )?interest (income|expense)( net)?$')
_ONE_NODE = re.compile(r'^(\w+)=(-?[\d.]+) \[R(\d+)\.htm:(\d+)\]$')


def _band_label(s):
    s = re.sub(r'[^a-z0-9 ]+', ' ', (s or '').lower())
    return re.sub(r'\s+', ' ', s).strip().removeprefix('total ').strip()


def _band_interest_effect(label, v, tag=None):
    """The effect on pretax of a printed interest line of the band, from its label; None when the line also holds other items.
    X169: a combined net line ('Interest income (expense)') takes its signed face value through its element's polarity: an expense
    element (InterestExpense, EBF FY2024 -3,973 = interest income 3,973) enters as -v, an income or net-income element as +v."""
    lab = _band_label(label)
    if re.search(r'\b(other|investment|gains?|losses?)\b', lab): return None
    exp, inc = 'expense' in lab, 'income' in lab
    if exp and not inc: return -abs(v)
    if inc and not exp: return abs(v)
    if exp and inc:
        if tag and re.match(r'^(InterestExpense\w*|InterestAndDebtExpense)$', tag): return -v
        return v
    return None


def _net_line_totals_the_lines_above(net, above):
    """X169 (population audit 2026-12-25, FSLR FY2017 'Interest income' 35,704 above 'Interest expense, net' 25,765): a label 'Interest
    expense, net' / 'interest, net' is a net of the interest lines printed above it only when it is their arithmetic total; a line
    that is net of capitalized interest or hedging (not of interest income) leaves the interest income above it a line of its own.
    The lines above count as inside the net line when their effects on pretax add up to the net line's own effect."""
    if not above: return True
    effs = [_band_interest_effect(l['lb'], l['val'], l['tag']) if l['val'] is not None else None for l in above]
    ne = _band_interest_effect(net['lb'], net['val'], net['tag']) if net['val'] is not None else None
    if any(not (_BAND_INT_EL.match(l['tag']) or _PURE_INT_LB.match(_band_label(l['lb']))) for l in above): return True   # a subtotal such as 'Income before interest expense and income taxes' (EOG) is no interest line: the earlier behaviour stands
    if ne is None or any(e is None for e in effs): return True   # cannot judge: the earlier behaviour stands
    t = sum(effs, D(0))
    return abs(t - ne) <= tol(t, ne, *[l['val'] for l in above], net['val'])


def apply_other_income_band(rows, filings, zero_ok=()):
    F = {f['a']: f for f in filings}
    by = {(r['accession'], r['data_point']): r for r in rows if (r.get('column') or 'own') == 'own'}
    for r in rows:
        if r['data_point'] != 'other_income_expense_net' or (r.get('column') or 'own') != 'own' or r['accession'] not in F: continue
        if r.get('status') not in ('mapped', 'component_sum', 'not_presented'): continue
        if re.search(r'(^|;)(interest_split|filing_read)', r.get('flags') or ''): continue
        pt, oi = by.get((r['accession'], 'income_before_tax')), by.get((r['accession'], 'operating_income'))
        if not pt or not oi or pt.get('status') != 'mapped' or oi.get('status') != 'mapped': continue
        mp, mo = (_ONE_NODE.match((x.get('nodes') or '').split(' | ')[0]) for x in (pt, oi))
        if not mp or not mo or mp.group(3) != mo.group(3) or not int(mo.group(4)) < int(mp.group(4)): continue
        rep, lo, hi = int(mo.group(3)), int(mo.group(4)), int(mp.group(4))
        L, _ = parse(F[r['accession']])
        tax_ln = min((l['ln'] for l in L if l['st'] == 'IS' and l['rep'] == rep and lo < l['ln'] < hi and re.match(r'^IncomeTaxExpenseBenefit', l['tag'])), default=hi)   # X169: a line printed after the income-tax line is below pretax
        band = sorted((l for l in L if l['st'] == 'IS' and l['rep'] == rep and lo < l['ln'] < min(hi, tax_ln) and not l['tag'].endswith('Abstract') and (_BAND_INT_LB.search(_band_label(l['lb'])) or _BAND_INT_EL.match(l['tag']) or resolve_is.interest_cost_element(l['tag']) or resolve_is.is_discontinued(l))), key=lambda l: l['ln'])
        nets = [l for i, l in enumerate(band) if i > 0 and _NET_INT_LB.search(_band_label(l['lb']))]
        if nets and _net_line_totals_the_lines_above(nets[0], [l for l in band if l['ln'] < nets[0]['ln']]):
            band = [l for l in band if l['ln'] >= nets[0]['ln']]   # X169: only a net line that IS the total of the interest lines above it replaces them
        val = D(mp.group(2)) - D(mo.group(2))
        parts, ok = [], True
        for l in band:
            if l['val'] is not None and resolve_is.is_discontinued(l):
                # X169: a discontinued-operations line printed between operating income and pretax is part of pretax - OI, never other income
                val -= l['val']; parts.append(f"{'-' if l['val'] > 0 else ''}{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]"); continue
            eff = None if l['val'] is None or not (_BAND_INT_EL.match(l['tag']) or _PURE_INT_LB.match(_band_label(l['lb']))) else _band_interest_effect(l['lb'], l['val'], l['tag'])
            # X253: a borrowing-cost element (interest incurred, capitalized interest) is an interest line whatever its label says
            cost = resolve_is.interest_cost_element(l['tag'])
            if eff is None and cost and l['val'] is not None and not re.search(r'\b(other|investment|gains?|losses?)\b', _band_label(l['lb'])):
                eff = abs(l['val']) if cost == 'IEcap' else -abs(l['val'])
            if eff is None: ok = False; break
            val -= eff
            parts.append(f"{'' if eff < 0 else '-'}{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]")
        if not ok: continue
        cur = D(r['value']) if r.get('value') not in (None, '') else None
        if cur == val: continue
        # the filer's own rounding: a band that misses the printed lines by less than their rounding keeps the printed figure
        # (GILD FY2024 691 vs pretax 690, MCD FY2025)
        if cur is not None and abs(cur - val) <= tol(D(mp.group(2)), D(mo.group(2)), cur, *[l['val'] for l in band]): continue
        if val == 0 and cur != 0 and id(r) not in zero_ok: continue   # a band of interest lines only: the line the earlier steps placed (MDT 'presented within expenses') or the reason stands
        nodes = '; '.join([f"{mp.group(1)}={mp.group(2)} [R{rep}.htm:{hi}]", f"-{mo.group(1)}={mo.group(2)} [R{rep}.htm:{lo}]"] + parts)
        was = (r.get('why') or '')[:100]
        r.update(status='component_sum', value=val, tags='printed band', nodes=nodes, r_page=f"R{rep}.htm",
                 why=f"X134: other income = pretax - operating income - the printed interest lines of the band (ruling 2026-11-21 d), all from one filing; was {r['status']} {cur} ({was})")
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'band_identity', OI_BADGE_IDENTITY) if y)
    return rows


# X135 (.93, Dhairya 2026-11-22, draw-check reads cbe7a9da1): cash_and_equivalents excludes restricted cash. A cash cell served from a
# face line that is the cash-and-restricted-cash total (CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents) of a filing that
# states its current (or unqualified) restricted cash = that total - the same filing's restricted cash (registry fallback 3). Noncurrent
# restricted cash is never inside a current cash line, so it is never taken out; a filing without a restricted-cash fact keeps the line.
CASH_BADGE_LESS_RC = registry_badge('cash_and_equivalents', 'cash_restricted_total-restricted_cash')
RC_CURRENT = (('RestrictedCashAndCashEquivalents',), ('RestrictedCash',), ('RestrictedCashAndCashEquivalentsAtCarryingValue',), ('RestrictedCashCurrent',), ('RestrictedCashAndCashEquivalentsCurrent',))


def apply_cash_less_restricted(rows, notefacts, filings):
    F = {f['a']: f for f in filings}
    for r in rows:
        if r['data_point'] != 'cash_and_equivalents' or (r.get('column') or 'own') != 'own' or r.get('status') != 'mapped': continue
        m = re.match(r'^(CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents)=(-?[\d.]+) \[(R\d+\.htm:\d+|NOTE)\]$', (r.get('nodes') or '').split(' | ')[0])
        if not m or r.get('value') in (None, '') or D(r['value']) != D(m.group(2)) or r['accession'] not in F: continue
        nf = note_facts(notefacts.get(r['accession']))
        L, _ = parse(F[r['accession']])
        bs = {l['tag']: l for l in L if l['st'] == 'BS' and l['val'] is not None}
        rc = next(((t[0], nf[(t[0], 0)]) for t in RC_CURRENT if (t[0], 0) in nf and nf[(t[0], 0)] > 0), None)
        if rc is None: continue
        loc = f"[R{bs[rc[0]]['rep']}.htm:{bs[rc[0]]['ln']}]" if rc[0] in bs else '[NOTE]'
        tot = D(m.group(2)); v = tot - rc[1]
        if v <= 0: continue
        r.update(value=v, status='component_sum', tags=f"{m.group(1)}-{rc[0]}", nodes=f"{m.group(1)}={m.group(2)} [{m.group(3)}]; -{rc[0]}={rc[1]} {loc}",
                 why=f"X135: cash excludes restricted cash: the printed cash-and-restricted-cash total {tot} less the same filing's restricted cash {rc[1]} ({rc[0]})")
        r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'less_restricted_cash', CASH_BADGE_LESS_RC) if y)
    return rows


def apply_per_share_scale_guard(rows):
    """X128 (.90; Ritwik draw 2026-11-16, close-out 2026-11-23 STX DPS FY2022 2,770,000 -> 2.77): the last guard on every per-share
    cell, whatever route set it (latest print, comparative fill, member fact). A per-share value |v| >= 1000 whose company's other
    years of the same data point (0 < |x| < 1000, at least two) have a median 10^3 or 10^6 times smaller (within half a decade) is the
    filer's monetary scale: divided by that power of ten, flag filer_scale_error. A genuinely large per-share company (all years
    large) is never touched; standard_inputs.per_share_scale_errors fixes the facts upstream, this catches what still slips."""
    import statistics
    by = collections.defaultdict(list)
    for r in rows:
        if r['data_point'] in PER_SHARE_DPS and r['status'] in ('mapped', 'component_sum', 'derived') and r.get('value') not in (None, ''):
            by[(r.get('cik'), r['data_point'])].append(r)
    for rs in by.values():
        small = [abs(D(r['value'])) for r in rs if 0 < abs(D(r['value'])) < 1000]
        if len(small) < 2: continue
        ref = statistics.median(small)
        for r in rs:
            v = D(r['value'])
            if abs(v) < 1000: continue
            k = next((k for k in (6, 3) if abs((abs(v) / ref).log10() - k) <= D('0.5')), None)
            if k is None: continue
            nv = v / D(10) ** k
            r['why'] = ((r.get('why') or '') + f"; filer scale error: stored {standard_inputs._plain(v)}, the company's other years are "
                        f"10^{k} smaller (median {standard_inputs._plain(ref)}): served {standard_inputs._plain(nv)}").lstrip('; ')
            r['value'] = nv
            r['nodes'] = re.sub(r'=(-?\d+(?:\.\d+)?)', lambda m_: f"={standard_inputs._plain(nv)}" if D(m_.group(1)) == v else m_.group(0), r.get('nodes') or '', count=1)
            if 'filer_scale_error' not in (r.get('flags') or ''):
                r['flags'] = ';'.join(x for x in ((r.get('flags') or ''), 'filer_scale_error') if x)
    return rows


def apply_rounded_share_count(rows, memberfacts):
    """X111 (Dhairya 2026-11-22, DIS FY2023-25): an undimensioned CommonStockSharesOutstanding that is an exact multiple of
    100M (the filer tagged the rounded billions of the cover or a note: DIS 1,800,000,000) loses to the equity statement's
    count of the same filing (CommonStockSharesOutstanding [EquityComponents=CommonStock], less a treasury-stock member)
    when that count is within 10% of it and does not tie to it (DIS FY2024/25 tag 1.9B, the statement counts 1,812M/1,791M). A count the members tie to exactly stays (NEM FY2020: 804 - 4 =
    800, printed in millions). No finer count in the filing: the row stays as it is (CVS FY2022)."""
    for r in rows:
        if r['data_point'] != 'shares_outstanding' or r['status'] != 'mapped' or r.get('value') in (None, ''): continue
        v = D(r['value'])
        if v <= 0 or v % 100000000 or 'CommonStockSharesOutstanding=' not in (r.get('nodes') or ''): continue
        cs, tr = [], []
        for t in (memberfacts.get(r['accession']) or '').split('~'):
            x = t.split('|')
            if len(x) < 4 or x[0] != 'CommonStockSharesOutstanding' or x[1] != '0': continue
            mem = x[3].strip(';')
            if mem == 'EquityComponents=CommonStock': cs.append(D(x[2]))
            elif re.fullmatch(r'EquityComponents=Treasury\w*', mem): tr.append(D(x[2]))
        if len(set(cs)) != 1 or len(set(tr)) > 1: continue
        tot = cs[0] + (-abs(tr[0]) if tr else 0)
        if tot == v or abs(tot - v) > v / 10: continue   # same order of count (DIS FY2025 tags 1.9B for 1,791M); a far count is another thing
        was = r['value']
        nodes = f"CommonStockSharesOutstanding[EquityComponents=CommonStock]={cs[0]} [MEMBER]" + (f"; -CommonStockSharesOutstanding[treasury]={abs(tr[0])} [MEMBER]" if tr else '')
        r.update(value=tot, status='component_sum' if tr else 'mapped', nodes=nodes,
                 why=f"X111: the undimensioned CommonStockSharesOutstanding {was} is a 100M-rounded figure; the equity statement of the same filing counts {tot}")
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'rounded_count_replaced') if x)
    return rows


READ_HEADER = re.compile(r'\(([^()]*?(?:FY)?(?:19|20)\d\d(?:\s*\|\s*(?:[A-Za-z.]+\s*\d{1,2},\s*)?(?:FY)?(?:19|20)\d\d)+)\)')
READ_ROW = re.compile(r'"([^"|]+?)((?:\s*\|\s*[^|"]*)+)"')
READ_CELL = re.compile(r'^\(?\s*\$?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*\)?$')


def _read_columns(quote):
    """(years, [(label, [signed printed figure or None per column])]) of a read quote: the FIRST parenthesised column header of
    2-3 years ('(2024 | 2023 | 2022)', '($ in millions, Dec. 31, 2024 | 2023 | 2022)', '(FY2016 | FY2015 | FY2014)') and every quoted
    table row with exactly that many figure cells (footnote markers '[1]' dropped). Anything else: ([], [])."""
    h = READ_HEADER.search(quote or '')
    if not h: return [], []
    years = [int(y) for y in re.findall(r'(?:FY)?((?:19|20)\d\d)', h.group(1))]
    if not 2 <= len(years) <= 3 or len(set(years)) != len(years): return [], []
    out = []
    for m in READ_ROW.finditer(quote):
        cells = [c.strip() for c in m.group(2).split('|')[1:] if c.strip() and not re.fullmatch(r'\[\d+\]', c.strip())]
        vals = []
        for c in cells:
            if c in ('—', '-', '–'): vals.append(D(0)); continue
            x = READ_CELL.match(c)
            if not x: vals = None; break
            v = D(x.group(1).replace(',', '') + ('.' + x.group(2) if x.group(2) else ''))
            vals.append(-v if c.startswith('(') else v)
        if vals and len(vals) == len(years): out.append((m.group(1).strip(), vals))
    return years, out


def apply_read_stated_years(rows):
    """X132 (.91; tag-expert pattern P01, card pattern-text-stated-years): a filing read's text_stated quote that prints a multi-year
    table row ('Other income (loss) | 2,264 | 6,718 | 811' under '(2024 | 2023 | 2022)') serves every year it prints, as a comparative
    statement of the quoting filing, under the X109 read contract (quote and locator reused, quote_period per year). Only a cell the
    resolver left without a value (not_presented, no_role, or combined when the read itself served the combined line with its badge)
    and that no read decided (filing_read / filing_read_hide) is filled; the quote's row must hold the read's own value in its own
    year's column (that fixes the unit and the sign convention). A stated figure never replaces a served value (X121, ruling c)."""
    by = collections.defaultdict(list)
    for r in rows: by[(r['ticker'], r['data_point'], str(r['period_end'])[:4])].append(r)
    for r in [x for x in rows if 'filing_read' in (x.get('flags') or '').split(';') and 'text_stated' in (x.get('flags') or '').split(';')]:
        if r.get('value') in (None, '') or not r.get('quote'): continue
        years, trows = _read_columns(r['quote'])
        y0 = int(str(r['period_end'])[:4])
        if y0 not in years: continue
        v = D(r['value']); i0 = years.index(y0)
        hit = None
        for _lab, vals in trows:
            a = vals[i0]
            if not a: continue
            for unit in (D(1), D(1000), D(10) ** 6, D(10) ** 9):
                if abs(a) * unit == abs(v): hit = (vals, unit, 1 if (a > 0) == (v > 0) else -1); break
            if hit: break
        if not hit: continue
        vals, unit, k = hit
        badge = [f for f in r['flags'].split(';') if f.startswith('combined:')]
        for j, y in enumerate(years):
            if j == i0: continue
            cand = [t for t in by.get((r['ticker'], r['data_point'], str(y)), []) if (t.get('column') or 'own') == 'own']
            if len(cand) != 1: continue
            t = cand[0]
            fl = (t.get('flags') or '').split(';')
            if 'filing_read' in fl or 'filing_read_hide' in fl: continue   # a read decided the cell
            if not ((t['status'] in ('not_presented', 'no_role') and t.get('value') in (None, '')) or (t['status'] == 'combined' and badge)): continue
            t.update(status='mapped', value=k * vals[j] * unit, tags='', r_page='', nodes='', accession=r['accession'],
                     column='own' if r['accession'] == t.get('accession') else 'comparative',
                     quote=r['quote'], locator=r.get('locator', ''), quote_period=str(t['period_end']),
                     why=f"X132: the filing read of FY{y0} ({r['accession']}) quotes a table row that prints FY{y} as {vals[j]} (x{unit}); a stated "
                         f"year of a read serves every year it prints (was {t['status']})")
            t['flags'] = ';'.join(['read_stated_year', 'text_stated', 'stated_in_later_filing' if t['column'] == 'comparative' else ''] + badge).replace(';;', ';').strip(';')
    return rows


SHARE_DPS = {'weighted_basic_shares': D('0.03'), 'weighted_diluted_shares': D('0.03'), 'shares_outstanding': D('0.15')}
NODE_NUM = re.compile(r'(\w+(?:\[[^\]]*\])?=)(-?\d+(?:\.\d+)?)')


def apply_share_scale(rows):
    """X114 (.88, COP FY2014-21 weighted shares, RTX FY2014-18 issued/treasury, SYK FY2014 outstanding): a share count the filer
    tagged at its printed scale ('Average Common Shares Outstanding (in thousands)' stored as 1,078,030) is scaled by the
    10^3 or 10^6 that makes it agree with the same period's net income / basic EPS (weighted counts within 3%, a year-end
    count within 15%), when the stored value is under 1/100 of that implied count. Every node number of the row is scaled
    with it (issued - treasury derivations stay consistent); flags filer_scale_error;share_scale_x<k>. No net income or EPS
    for the period, or no scale that agrees: the row stays as it is (a split-adjusted count, ISRG 2015, is a 3x gap, not 10^3)."""
    vals = {}
    for r in rows:
        if r['data_point'] in ('net_income', 'basic_eps') and r.get('status') in ('mapped', 'component_sum', 'derived') and r.get('value') not in (None, ''):
            vals[(r.get('cik'), r['period_end'], r['data_point'])] = D(r['value'])
    for r in rows:
        tol = SHARE_DPS.get(r['data_point'])
        if tol is None or r.get('status') not in ('mapped', 'component_sum', 'derived') or r.get('value') in (None, ''): continue
        ni, eps = vals.get((r.get('cik'), r['period_end'], 'net_income')), vals.get((r.get('cik'), r['period_end'], 'basic_eps'))
        v = D(r['value'])
        if not ni or not eps or v <= 0: continue
        imp = abs(ni / eps)
        if v * 100 >= imp: continue
        k = next((k for k in (D(1000), D(10 ** 6)) if abs(v * k / imp - 1) <= tol), None)
        if k is None: continue
        nodes = r.get('nodes') or ''
        head, sep, tail = nodes.partition(' | why')
        r['nodes'] = NODE_NUM.sub(lambda m: m.group(1) + str((D(m.group(2)) * k).to_integral()), head) + sep + tail
        r['value'] = (v * k).to_integral()
        r['why'] = ((r.get('why') or '') + f"; X114 filer scale error: the share count is stored at the printed scale ({standard_inputs._plain(v)}); "
                    f"x{k:f} agrees with net income / basic EPS of the period ({ni:f} / {eps:f} = {imp:.0f})").lstrip('; ')
        r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'filer_scale_error', f'share_scale_x{k:f}') if x)
    return rows


NI_BADGE_LESS_NCI = registry_badge('net_income', 'net_income_incl_nci-nci_net_income')
PREF_LINE = re.compile(r'^(PreferredStockDividends\w*|DividendsPreferredStock\w*|PreferredStockRedemptionPremium\w*)$')
# the parent net income line printed above the preferred lines: ProfitLoss, or the continuing-operations line including NCI
# when the face prints no discontinued operations (ESOA FY2018 labels it 'Net income (loss)'); NCI comes off in the caller
NI_INCL_NCI = ('ProfitLoss', 'IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest')


def preferred_lines(isf):
    """X136: the printed preferred lines of an IS face ({tag: line}): the preferred-dividend elements, or any element naming
    preferred stock or shares whose own label names preferred (ACR FY2024: 'Net income allocated to preferred shares' as
    ComprehensiveIncomeLossNetOfTaxAttributableToPreferredStockholders, CarryingValueInExcessOfConsiderationPaidForPreferredShares)."""
    return [t for t, l in isf.items() if PREF_LINE.match(t) or (re.search(r'Preferred(Stock|Share)', t) and re.search(r'(?i)\bpref', l.get('lb') or ''))]


def parent_ni_before_preferred(isf):
    """X136 (population audit 2026-12-21, ACR, ESOA): the net income line including NCI printed above the first preferred line,
    or None. A continuing-operations line stands for net income only when no discontinued-operations line carries a value."""
    pref = preferred_lines(isf)
    if not pref: return None
    first = min(isf[t]['ln'] for t in pref)
    disc = any('DiscontinuedOperation' in t and l['val'] for t, l in isf.items())
    for t in NI_INCL_NCI[:1] if disc else NI_INCL_NCI:
        if t in isf and isf[t]['ln'] < first: return isf[t], pref
    return None


def run(filings, notefacts, tick, td_rows):
    out = []
    for f in filings:
        tk = tick.get(f['cik'].zfill(10))
        if not tk: continue
        L, arcs = parse(f)
        notes = note_facts(notefacts.get(f['a']))
        core, checks = resolve(f)
        chk = ';'.join(checks)
        for dp in CORE_DPS:
            r = core.get(dp)
            if dp == 'mezzanine_and_nci': continue
            if r: out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point=dp, status=r['status'], tags=r['tags'], value=r['value'], r_page='+'.join(sorted({'R' + x.split(':')[0][1:] + '.htm' for x in r['line'].split(';') if x.startswith('R')})), nodes=r.get('nodes') or ('; '.join(f"{t} [{x}]" for t, x in zip(r['tags'].split('+'), r['line'].split(';'))) if r['tags'] else ''), why=r['path'], source='core', calc_check=chk, flags=r.get('note', '')))
            else: out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point=dp, status='no_role', tags='', value=None, r_page='', nodes='', why='no node holds this role on the face/calc tree', source='core', calc_check=chk, flags=''))
        t = td_rows.get((f['a'], 'own'))
        if t: out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point='total_debt', status=t['status'], tags=t['tags'], value=D(t['value']) if t['value'] else None, r_page=t['r_pages'], nodes=t['parts'], why='total_debt rule (tools/total_debt.py)', source='total_debt', calc_check=chk, flags=t['flags']))
        corestat = {o['data_point']: o for o in out if o['accession'] == f['a'] and o['source'] == 'core'}
        fam = family_rows(f, notes, notefacts.get(f['a']))
        for dp in ('current_assets', 'current_liabilities'):
            if dp in fam and corestat.get(dp, {}).get('status') in ('no_role', None):
                corestat[dp].update(status=fam[dp]['status'], value=None, why=fam[dp]['why'], source='bs_family')
        for R in ROLES:
            if R.get('fallback') == 'Y':
                c = corestat.get(R['data_point'])
                if c is None or c['status'] != 'no_role': continue      # the tree decided; the role rule is only a fallback
                r = role(f, L, arcs, notes, R)
                if r['status'] == 'not_presented': continue
                bad = fallback_label_misfit(R, L, r)
                if bad:   # X145: the fallback line's own label does not fit the role (a filer mistag): the cell stays no_role, with the reason
                    c['flags'] = ';'.join(x for x in (c.get('flags', ''), 'fallback_label_rejected') if x)
                    c['why'] = f"{c['why']}; X145 fallback rejected: {bad}"
                    continue
                c.update(dict(status=r['status'], tags=r['tags'], value=r['value'], r_page=r['r_page'], nodes=r.get('nodes', r['tags']), why='FALLBACK (no calc node): ' + r['why'], source='core_fallback'))
                continue
            if R['data_point'] in fam:
                r = dict(fam.pop(R['data_point'])); src = r.pop('source'); fl_ = r.pop('flags')
                out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point=R['data_point'], source=src, calc_check=chk, flags=fl_, **r))
                continue
            r = role(f, L, arcs, notes, R)
            r.setdefault('nodes', f"{r['tags']} [{r['r_page']}]" if r['tags'] else '')
            fl0 = r.pop('flags', '')
            out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point=R['data_point'], source='roles', calc_check=chk, flags=fl0, **r))
        for dp, r in fam.items():   # family data points with no roles.csv row (e.g. intangible_assets)
            if dp in ('current_assets', 'current_liabilities'): continue
            r = dict(r); src = r.pop('source'); fl_ = r.pop('flags')
            out.append(dict(ticker=tk, cik=f['cik'], accession=f['a'], period_end=f['p'], data_point=dp, source=src, calc_check=chk, flags=fl_, **r))
        # no calc arcs under the balance sheet: total liabilities from the face by position (the printed Liabilities total),
        # else DERIVED = L&SE - equity incl. NCI (or parent equity + NCI) - temporary/redeemable equity, all from this face (C2)
        tl = corestat.get('total_liabilities')
        if tl is not None and tl['status'] == 'no_role':
            bs = face(L, 'BS'); bb = {}
            for l in bs:
                if l['val'] is not None: bb.setdefault(l['tag'], l)
            if 'Liabilities' in bb:
                l = bb['Liabilities']
                tl.update(status='mapped', tags='Liabilities', value=l['val'], r_page=f"R{l['rep']}.htm", nodes=f"Liabilities={l['val']} [R{l['rep']}:{l['ln']}]", why='FALLBACK (no calc arcs): the printed Liabilities total between the asset total and equity', source='core_fallback')
            elif 'LiabilitiesAndStockholdersEquity' in bb:
                lse = bb['LiabilitiesAndStockholdersEquity']
                eq = [bb[t] for t in ('StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest',) if t in bb] or [bb[t] for t in ('StockholdersEquity', 'MinorityInterest') if t in bb]
                mez = [l for t, l in bb.items() if re.match(r'^(TemporaryEquity|RedeemableNoncontrollingInterest)\w*(CarryingAmount|Value)\w*$', t)]
                if eq:
                    v = lse['val'] - sum(l['val'] for l in eq + mez)
                    tl.update(status='derived', tags='+'.join(l['tag'] for l in eq + mez), value=v, r_page=f"R{lse['rep']}.htm",
                              nodes=f"LiabilitiesAndStockholdersEquity={lse['val']} [R{lse['rep']}:{lse['ln']}]; " + '; '.join(f"-{l['tag']}={l['val']} [R{l['rep']}:{l['ln']}]" for l in eq + mez),
                              why='FALLBACK (no calc arcs, total liabilities not printed): L&SE minus the printed equity side (C2)', source='core_fallback')
        ni = corestat.get('net_income')
        if ni is not None and ni['status'] == 'no_role':
            isf = {l['tag']: l for l in face(L, 'IS') if l['val'] is not None}
            if 'ProfitLoss' in isf and not any('Noncontrolling' in t for t in isf):
                l = isf['ProfitLoss']
                ni.update(status='mapped', tags='ProfitLoss', value=l['val'], r_page=f"R{l['rep']}.htm", nodes=f"ProfitLoss={l['val']} [R{l['rep']}:{l['ln']}]", why='FALLBACK: the IS ends at ProfitLoss and prints no NCI line, so ProfitLoss is the parent net income', source='core_fallback')
        if ni is not None and ni.get('tags') == 'NetIncomeLossAvailableToCommonStockholdersBasic':
            isf = {l['tag']: l for l in face(L, 'IS') if l['val'] is not None}
            # X136 (.93, Dhairya 2026-11-22: net income = net income less NCI, never available-to-common): any printed preferred line
            # (PreferredStockDividends*, DividendsPreferredStock, PreferredStockRedemptionPremium: WELL FY2014-18)
            hit = parent_ni_before_preferred(isf)
            if hit:
                # AVGO FY2019-22: 'Net income' (ProfitLoss) - NCI is net income; the line after preferred dividends is income to common
                (l, pref), nci = hit, isf.get('NetIncomeLossAttributableToNoncontrollingInterest')
                if nci is not None and not nci['val']: nci = None   # a printed zero NCI is no part (machine-parseable node: one tag)
                v = l['val'] - (nci['val'] if nci else 0)
                # X136: with an NCI line the cell is the two printed lines of one filing (component_sum: the loader serves it; a
                # derived_not_printed row is never loaded), badge derived:net_income_incl_nci-nci_net_income (registry step 2)
                ni.update(status='component_sum' if nci else 'mapped', tags=l['tag'] + ('-NetIncomeLossAttributableToNoncontrollingInterest' if nci else ''), value=v, r_page=f"R{l['rep']}.htm",
                          nodes=f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" + (f"; -NetIncomeLossAttributableToNoncontrollingInterest={nci['val']} [R{nci['rep']}.htm:{nci['ln']}]" if nci else ''),
                          why=f"FALLBACK: net income is the line before preferred dividends ({pref[0]}); the bottom line is income available to common stock", source='core_fallback')
                if nci: ni['flags'] = ';'.join(y for y in (ni.get('flags', ''), NI_BADGE_LESS_NCI) if y)
        # rule (C1/S12 generalised): a statement role with no node on a filing whose statement was read is a reason,
        # not a gap: gross profit, opex, operating income, cost of revenue not printed -> not_presented
        isread = any(o['data_point'] == 'revenue' and o['status'] in ('mapped', 'component_sum') for o in out if o['accession'] == f['a'])
        for o in out:
            if o['accession'] == f['a'] and o['status'] == 'no_role' and isread and o['data_point'] in ('gross_profit', 'operating_expenses', 'operating_income', 'cost_of_revenue'):
                if 'fallback_label_rejected' in (o.get('flags') or '').split(';'): continue   # X145: the filer DID print a line under the role's element; 'no line holds the role' would be false: the cell stays open with the reason
                o.update(status='not_presented', why=f"the income statement of this filing has no {o['data_point']} node (no line holds the role in the filer's tree; rulings C1/S12)", flags='rule:not_printed_statement_role')
    return out
if __name__ == '__main__':
    filings = json.load(open('filings.json')); notefacts = json.load(open('notefacts.json'))
    tick = {r[1]: r[0] for r in csv.reader(open('tk.csv'))}
    import standard_inputs, total_debt
    filings, _dup = standard_inputs.one_filing_per_period(filings)   # X110: one 10-K per filer and period, the latest filed
    if _dup: print('X110 dropped duplicate-period filings:', [(f['a'], f['p'], f['fd']) for f in _dup], file=sys.stderr)
    def _read(n): p_ = os.environ.get(n.upper().replace('.', '_'), n); return json.load(open(p_)) if os.path.exists(p_) else {}
    memberfacts, compfacts, zlines, clines = _read('memberfacts.json'), _read('compfacts.json'), _read('zlines.json'), _read('clines.json')
    standard_inputs.fsn_dropped_facts(os.environ.get('FSN_DROPPED_FACTS', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'fsn_dropped_facts.csv')), memberfacts, notefacts)
    # total_debt from the standard extract (own + comparative columns) and the committed instance evidence (total_debt.load_evidence)
    td = {(r['accession'], r['column']): r for r in total_debt.total_debt_all(filings, standard_inputs.debt_vals(filings, notefacts, compfacts), tick, os.environ.get('INSTANCE_CACHE', 'instances'))}
    # member-only face facts (_member-face-facts-2026-11-14.csv): a DPS, share count or CI printed on the face whose only own-period
    # fact carries one equity-statement column member (EquityComponents=RetainedEarnings / CommonStock ...) is the consolidated value;
    # share counts equal to shares issued (VZ, C, TMO) were rejected in the file. They enter as note facts, lineage keeps the member
    MF = {}
    resolve_cf.MEMBER_FACTS = memberfacts
    EXT['lt'] = standard_inputs.amortization_location_total(notefacts, memberfacts)
    EXT['qdps'] = standard_inputs.quarterly_dps(notefacts, compfacts, filings)
    EXT['cor'] = standard_inputs.product_service_cor(notefacts, memberfacts)
    EXT['cor_mx'] = {a: x for a, x in standard_inputs.cost_member_sums(notefacts, memberfacts).items() if a not in EXT['cor']}
    EXT['gp'] = standard_inputs.gross_profit_facts(notefacts)
    EXT['comp'] = compfacts
    for m in standard_inputs.member_facts(notefacts, memberfacts, standard_inputs.class_share_filings(filings)):   # the standard extract first
        notefacts[m['accession']] = '~'.join(x for x in (notefacts.get(m['accession']), f"{m['tag']}|{m['qtrs']}|{m['value']}") if x)
        MF[(m['accession'], m['tag'])] = m['member']
    EXT['ap'] = standard_inputs.related_splits(memberfacts, r'AccountsPayable(Current|TradeCurrent|CurrentAndNoncurrent)')   # the AP role elements; payable+accrued (GEV) is combined, not AP
    EXT['ar'] = standard_inputs.related_splits(memberfacts, r'(AccountsAndNotesReceivableNet|AccountsReceivable\w*|Receivables\w*)')
    # a face whose values all carry one LegalEntity member (combined filings, ruling 2026-11-14): the filer's member fills the face;
    # a co-registrant's (CEG FY2021: the predecessor Constellation Energy Generation LLC) or several members is a reason
    LE = standard_inputs.legal_entity_faces(_read('lentity.json'))
    PRED = {}
    for i, f in enumerate(filings):
        if f['a'] not in LE: continue
        x = LE[f['a']]
        if x and not x['coregistrant']: filings[i] = standard_inputs.fill_face_values(f, x['facts'])
        else: PRED[f['a']] = x
    FERR = standard_inputs.filer_xbrl_errors(os.environ.get('FILER_XBRL_ERRORS', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'filer_xbrl_errors.csv')))
    standard_inputs.apply_filer_errors(filings, notefacts, FERR)
    SCALE_FIXED.update(standard_inputs.per_share_scale_errors(filings, notefacts, compfacts))   # filer scale errors on per-share facts (STX FY2024 DPS)
    rows = run(filings, notefacts, tick, td)
    for r in rows:
        if r['accession'] in PRED and r['status'] in ('no_role', 'not_presented'):
            x = PRED[r['accession']]
            r.update(status='not_presented', why=f"statements of a predecessor co-registrant ({'LegalEntity ' + x['member'] if x else 'several LegalEntity members'}): the face carries no value of the filer (ruling 2026-11-14)")
            r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'coregistrant_face') if y)
    import resolve_is
    resolve_is.MEMBER_FACTS = memberfacts
    rows = resolve_is.apply(rows, filings, notefacts, tick)
    rows = apply_complement_interest(rows, filings, memberfacts)
    rows = apply_other_income_split(rows, filings, notefacts)  # IS family (resolve_is.py) replaces its six data points where decisive
    rows = apply_ci_parent(rows, clines, notefacts, memberfacts)
    rows = apply_cost_and_opex(rows, filings)
    rows = apply_expenses_by_nature(rows, filings)
    rows = apply_ap_related(rows, filings)
    rows = apply_ar_related(rows, filings)
    rows += standard_inputs.before_first_10k_rows(rows, filings, compfacts)   # years printed only in the first 10-K's comparative columns
    EXT['cf'] = standard_inputs.comparative_fill(rows, compfacts, INSTANT_DPS, notefacts)
    _roles = {r['data_point']: (r['stmt'], [x for x in (r.get('alternatives') or '').split('|') if x]) for r in ROLES}
    _pz = standard_inputs.printed_zero_inferred(rows, filings, compfacts, memberfacts, _roles)
    _pz.update(standard_inputs.printed_zero(rows, zlines, _roles))   # the extract's zlines win where present
    EXT['pz'] = {k: dict(v, accession=k[0], data_point=k[1]) for k, v in _pz.items()}
    rows = fill_printed_zero_and_comparative(rows, td)
    rows = apply_alt(rows)
    rows = apply_bundled_ap(rows, filings)
    rows = replay_fill(rows, compfacts, INSTANT_DPS)   # before the note split: an earlier year keeps the printed combined line (GEV AP FY2023)
    rows = apply_note_split(rows, notefacts, compfacts)
    rows = apply_cash_paid_taxes(rows, filings, notefacts)
    rows = apply_label_beyond(rows, filings, only={'revenue'})   # MPC: ruling 3 sets revenue before gross profit is derived from it
    rows = derive_gross_profit(rows)
    rows = apply_tl_corroboration(rows, notefacts, filings)
    rows = apply_cf_weight_flip(rows, filings)
    rows = apply_polarity(rows)
    for r in rows:   # cells whose node is a listed filer XBRL error carry the evidence
        for k, e in FERR.items():
            a, tag, q = k[:3]
            m = r['accession'] == a and re.search(r'(?:^|; |-)' + tag + r'=(-?[\d.]+)', r.get('nodes') or '')
            if m and (len([x for x in FERR if x[:3] == k[:3]]) == 1 or D(m.group(1)) == e['printed']):   # several rows per fact: the one served
                r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'filer_xbrl_error') if x)
                r['why'] = (r.get('why') or '') + f" | filer XBRL error: {tag} stored {e['xbrl']}, printed {e['printed']} served ({e['evidence']})"
  # one sign per concept (rules/polarity.csv)
    # a face line that is only part of a total the filing reports by income-statement location (CSCO prints the opex part of
    # intangible amortization; the cost-of-sales part is a member): the location total (standard_inputs.amortization_location_total)
    LT = {}
    for r in rows:   # ruling 2026-11-14 (PM FY2022): no line and no undimensioned fact, but the filing reports the amortization by location: the member sum
        x = EXT.get('lt', {}).get(r['accession'])
        if x and r['data_point'] == 'amortization_of_intangibles' and r['status'] == 'not_presented' and r.get('column', 'own') == 'own':
            parts = [(k, v) for k, v in x['parts'].items()] if not x['total_member'] else [(x['total_member'], x['value'])]
            lt_tag = x.get('tag') or 'AmortizationOfIntangibleAssets'
            r.update(status='component_sum' if len(parts) > 1 else 'mapped', value=D(x['value']), tags='+'.join([lt_tag] * len(parts)),
                     nodes='; '.join(f"{lt_tag}[{x['axis']}={k}]={v} [NOTE]" for k, v in parts),
                     why=f"the filing reports intangible amortization by income-statement location only: the members' sum" + (' (another own-period fact of the element equals it)' if x.get('corroborated') else ''))
            r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'location_total', 'custom_element' if x.get('tag') else '') if y)
    for r in rows:   # Dhairya 2026-11-16 (C, SYK): annual DPS = the four quarterly facts of the same filing when no annual fact exists
        x = EXT.get('qdps', {}).get(r['accession'])
        if x and r['data_point'] == 'dividends_per_share' and r['status'] == 'not_presented' and r.get('column', 'own') == 'own':
            r.update(status='component_sum', value=x['value'], tags='+'.join([x['tag']] * 4),
                     nodes='; '.join(f"{x['tag']}[quarter ending {k}]={v} [NOTE]" for k, v in x['parts'].items()),
                     why=f"no annual per-share fact; the sum of the four quarterly {x['tag']} facts this filing reports for its fiscal year")
            r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'quarterly_sum') if y)
    for a_, x in EXT.get('lt', {}).items():   # served when the mapped face line is smaller than the location total
        fv = next((D(r['value']) for r in rows if r['accession'] == a_ and r['data_point'] == 'amortization_of_intangibles' and r['status'] == 'mapped' and r['value'] is not None), None)
        if fv is not None and x['value'] > fv:
            LT[a_] = dict(value=str(x['value']), axis=x.get('axis'), total_member=x['total_member'], check=' + '.join(f"{k} {v / 10**6:f}".rstrip('0').rstrip('.') for k, v in x['parts'].items()) + (f" = {x['total_member']}" if x['total_member'] else ''))
    for r in rows:
        x = LT.get(r['accession'])
        if x and r['data_point'] == 'amortization_of_intangibles' and r['status'] == 'mapped' and r['value'] is not None and D(x['value']) > D(r['value']):
            face_part = r.get('nodes', '').split(' | why')[0]
            node = f"AmortizationOfIntangibleAssets[{x['axis']}={x['total_member']}]={x['value']} [NOTE]" if x['total_member'] else f"AmortizationOfIntangibleAssets={x['value']} [NOTE]"
            r.update(value=D(x['value']), nodes=node,
                     why=f"the IS face line is the operating-expense part only ({face_part}); the filing reports the total by income-statement location: {x['check']}")
            r['flags'] = ';'.join(y for y in (r.get('flags', ''), 'location_total') if y)
    # a receivable/payable read from a note fact while the face line carries a member-only fact: the face line wins (COP AR)
    for r in rows:
        if r['data_point'] in ('accounts_receivable',) and '[NOTE]' in (r.get('nodes') or '') and r['status'] == 'mapped' and 'note_split' not in (r.get('flags') or '').split(';'):   # a trade-receivable split (resolve_bs._trade_ar) is not the COP case
            mf = [(t, m) for (a_, t), m in MF.items() if a_ == r['accession'] and t in ('AccountsAndNotesReceivableNet', 'AccountsReceivableNetCurrent', 'ReceivablesNetCurrent')]
            if mf:
                t = mf[0][0]; v = note_facts(notefacts[r['accession']])[(t, 0)]
                r.update(value=v, tags=t, nodes=f'{t}={v} [NOTE]', status='mapped')
    rows = apply_label_beyond(rows, filings)
    # the ci_incl_nci point reason cites the own 10-K's CI statement line (standard_inputs.ci_face_lines over the extract's clines:
    # fsn.line stmt CI; the figure itself arrives as a note fact)
    CL = standard_inputs.ci_face_lines(clines)
    for r in rows:
        x = CL.get(r['accession'])
        if x and r['data_point'] == 'comprehensive_income' and r['status'] in ('combined', 'mapped') and 'IncludingPortion' in (r.get('nodes') or '') and '[NOTE]' in (r.get('nodes') or ''):
            r['nodes'] = r['nodes'].replace('[NOTE]', f"[R{x['report']}.htm:{x['line']} '{x['label']}', own 10-K {r['accession']}]")
    F = {f['a']: f for f in filings}
    for r in rows:   # lineage of member-only face facts
        t = (r.get('tags') or '').split('+')[0] or (re.match(r'(\w+)=', r.get('nodes') or '') or [None, ''])[1]
        if (r['accession'], t) in MF and r['status'] == 'mapped' and not re.search(r'\[R\d+', r.get('nodes') or ''):
            mem = MF[(r['accession'], t)]
            ps = face_positions(F.get(r['accession']), t) or [dict(rep=x_[1], ln=x_[2]) for x_ in standard_inputs._facts(clines.get(r['accession']), 4) if x_[0] == t][:1]
            seg = mem.rstrip(';')
            r['nodes'] = member_face_nodes(r.get('nodes') or '', seg, f"R{ps[0]['rep']}.htm:{ps[0]['ln']}" if ps else None)
            r['why'] = f"the face line's only own-period fact carries the equity-statement column member {mem}: the consolidated value (member-only face fact rule)"
            r['flags'] = ';'.join(x for x in (r.get('flags', ''), 'member_face_fact') if x)
    for r in rows: r.setdefault('nodes', '')
    for r in rows: r['calc_check'] = finalize_calc(r.get('calc_check'), r['accession'] if r.get('column', 'own') == 'own' else r.get('own_accession', r['accession']), compfacts) if r.get('calc_check') else r.get('calc_check', '')
    NODE_BAD = normalize_nodes(rows, filings)   # every node in one grammar (ruling 2026-11-14)
    if NODE_BAD: print(f'nodes outside the grammar: {NODE_BAD}', file=sys.stderr)
    rows = apply_face_label_overrides(rows, filings, notefacts)
    rows = apply_sbc_award_members(rows, memberfacts)
    rows = apply_sbc_equity_statement(rows, memberfacts)   # X122
    rows = apply_weighted_class(rows, memberfacts)
    rows = apply_member_loans(rows, filings, memberfacts)
    rows = apply_eps_per_class(rows, filings)
    rows = apply_combined_interest_lines(rows, filings)   # X125
    rows = mark_presented_and_never_reported(rows, filings, compfacts)
    rows = apply_absent_in_own_filing(rows, filings, notefacts, compfacts)
    rows = apply_bank_template(rows, filings)
    rows = apply_line_continuity(rows, notefacts, compfacts)
    rows = apply_custom_successor(rows, filings, compfacts)
    rows = apply_text_disclosures(rows)
    rows = apply_net_ie_not_of_income(rows)
    rows = apply_scale_flags(rows)
    rows = apply_share_scale(rows)   # X114
    rows = apply_opex_costs_total_less_cor(rows, filings)
    rows = apply_opex_combined_total_less_cor(rows, filings)   # X117
    rows = apply_bank_cash(rows, notefacts, compfacts, filings)
    rows = apply_lease_latest_print(rows, compfacts, filings)
    rows = apply_own_section_totals(rows, filings)   # X228
    from scrooner_pipeline.mapper import cell_rules
    own = own_prints(rows)
    before = {id(r): dict(r) for r in rows if r['data_point'] in cell_rules.SECTION_TOTALS}
    rows = apply_latest_print(rows, compfacts, filings)
    rows = apply_one_column_sections(rows, before, compfacts, filings)
    SPLITS = split_events(rows, filings, notefacts, compfacts)   # X142: from the latest-print pairs, before any later pass rewrites them
    rows = apply_amort_finer_print(rows, compfacts)   # X116
    rows = apply_rounded_share_count(rows, memberfacts)   # X111
    rows = apply_per_share_scale_guard(rows)   # X128
    rows = apply_one_line_one_data_point(rows, filings)   # X130 (P07)
    still_combined = {id(r) for r in rows if r.get('status') == 'combined' and r['data_point'] in CF_WC}
    rows = apply_combined_ap_change(rows)   # X133 (.92)
    rows = apply_combined_working_capital_change(rows)   # X137 (.94)
    rows = apply_other_income_band(rows, filings)   # X134 (.93)
    rows = apply_combined_band_and_dividends(rows, filings)   # X141: after X134 (a band it can split is split first)
    rows = apply_cash_less_restricted(rows, notefacts, filings)   # X135 (.93)
    rows = apply_cor_face_structure(rows, filings)   # X162 (.104): before X151, so the guard sees the corrected cost of revenue
    rows = apply_opex_structure_guard(rows, filings)   # X151 (.100): before X143 and the reads
    rows = apply_combined_badged_lines(rows, filings)   # X143 (.96): before the reads, so a read's old 'HIDE line_presented_combined' is reversed (filing_reads)
    # X87 for the working-capital lines served badged above (X133, X137, X143): still `combined` when the latest print ran (JNJ FY2015 cf_ap_change -3 -> 287)
    rows = apply_badged_latest_print(rows, compfacts, filings, still_combined)
    import filing_reads   # reviewed full-10-K reads (rules/filing_read_cells.csv): last, the resolver's own agreeing XBRL node always stays (X109)
    _frl = []
    rows = filing_reads.apply(rows, log=_frl, memberfacts=memberfacts, notefacts=notefacts)
    print('filing reads:', collections.Counter(x[0] for x in _frl), file=sys.stderr)
    rows = apply_read_stated_years(rows)   # X132 (P01): after the reads, before the sbc note step
    rows = apply_sbc_note_expense(rows)   # X127: after the reads (a read replacing an award sum names another row source)
    rows = apply_split_basis(rows, filings, SPLITS)   # X142: last, over the reads too (a read is on its source filing basis)
    rows = apply_interest_incurred_hold(rows, filings)   # X213 (.113)
    rows = apply_bridge_vintage(rows, filings, compfacts)   # X198 (.113): after every pass that changes a bridge cell
    rows = flag_bridge_mixed_vintage(rows)   # X199
    rows = apply_interest_split_step(rows, filings, notefacts)   # X218: last, over the served cells
    rows = apply_revenue_line_step(rows, filings)   # X250: a revenue line is never other income, whichever pass chose it
    rows = apply_x253_steps(rows, filings, notefacts, compfacts)   # dup-ok: next pass over the served rows (X253, then the latest-print hold)
    rows = apply_non_trade_ar_change(rows, filings)   # X242: after every fill and combined step
    rows = apply_da_note_check(rows, filings, notefacts, compfacts)   # X243: the same, over the served D&A note cells
    rows = apply_debt_cost_not_da(rows, filings, notefacts, compfacts)   # X260: the same, over every D&A cell
    rows = apply_derived_holds(rows, compfacts, filings)   # over the served cells
    rows = mark_restated_years(rows, own)
    for r in rows:
        if str(r.get('accession', '')).startswith('BEFORE:'): r['accession'] = ''   # a year no 10-K covers and no later column printed
    keys = ['ticker', 'cik', 'accession', 'period_end', 'data_point', 'status', 'tags', 'value', 'r_page', 'nodes', 'why', 'source', 'calc_check', 'flags']
    w = csv.DictWriter(open('resolved_all.csv', 'w', newline=''), fieldnames=keys, extrasaction='ignore'); w.writeheader(); w.writerows(rows)
    INSTANT = {'total_assets', 'total_liabilities', 'stockholders_equity', 'current_assets', 'current_liabilities', 'total_debt', 'cash_and_equivalents', 'accounts_receivable',
               'accounts_payable', 'inventory', 'goodwill', 'ppe_net', 'shares_outstanding', 'deposits', 'loans_net'}
    DEC = {'mapped': 'mapped', 'component_sum': 'component_sum', 'derived': 'derived_not_printed', 'combined': 'combined', 'not_presented': 'not_presented', 'no_role': 'no_role'}
    spec = []
    for r in rows:
        v = r['value']
        spec.append(dict(cik=r['cik'], ticker=r['ticker'], data_point=r['data_point'], period_end=r['period_end'], grain='I' if r['data_point'] in INSTANT else 'FY',
                         decision=DEC.get(r['status'], r['status']), nodes=(r.get('nodes') or '') + (' | why: ' + r['why'] if r.get('why') else ''),
                         value='' if v is None or r['status'] in ('combined', 'not_presented', 'no_role') else str(D(v).normalize() if D(v) != D(v).to_integral() else D(v).to_integral()),
                         accession=r['accession'], column=r.get('column') or 'own', calc_check=r.get('calc_check', ''), flags=';'.join(x for x in (r['source'], r.get('flags', '')) if x),
                         quote=r.get('quote') or '', locator=r.get('locator') or '', quote_period=r.get('quote_period') or '',
                         resolver_version=sys.argv[1] if len(sys.argv) > 1 else 'dev'))
    import os
    name = sys.argv[2] if len(sys.argv) > 2 else 'resolver-all110.csv'
    w = csv.DictWriter(open(name, 'w', newline=''), fieldnames=list(spec[0].keys())); w.writeheader(); w.writerows(spec)
    print(len(rows), collections.Counter(r['status'] for r in rows))
