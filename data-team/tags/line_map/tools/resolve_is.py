"""Income-statement family resolver (read-only): other income, interest expense/income, comprehensive income, D&A, amortization.
Position decides, the tag only ranks: the lines between operating income and pretax on the face are classified by their own
tag/label as interest expense (IE), interest income (II), mixed (a line that holds interest and something else) or other.
apply(rows, filings, notefacts, tick) replaces the rows of these data points from resolve_all.run() with the structural result,
keeping the resolve_all row when the family has no decisive evidence. Rulings (Dhairya 2026-11-14):
  other_income_expense_net: the lines printed between OI and pretax, excluding interest expense and interest income printed
    separately; a single nonoperating total that includes interest is combined.
  comprehensive_income: parent ComprehensiveIncomeNetOfTax; a figure including NCI is a point reason (ci_incl_nci).
  D&A including accretion or impairment is combined. Amortization = intangible amortization only (capitalized software out, S5/TXN).
  interest_expense gross; a net line is combined, note-only InterestExpenseDebt takes the NOTE role."""
import csv, re, sys, os, collections
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from resolve import parse, face, children, tol, note_facts

MINE = ('other_income_expense_net', 'interest_expense', 'interest_income', 'comprehensive_income', 'depreciation_and_amortization', 'amortization_of_intangibles')
PRETAX = re.compile(r'^(?!\w*(ComprehensiveIncome|NetPeriodicBenefit))(?=\w*(BeforeIncomeTax|IncomeLossFromContinuingOperationsBefore|PretaxIncome|(Income|Earnings)\w*BeforeTax))')
PRETAX_LB = re.compile(r'(?i)before (provision for |benefit from )?(income )?tax|pre-?tax')
OI_TAG = re.compile(r'^OperatingIncomeLoss$')
OI_LB = re.compile(r'(?i)^(total )?(operating (income|profit|loss|earnings)\b(?!es)|income from operations|(profit|earnings) from operations|\((loss|income)\)\s+(income\s+)?from (continuing )?operations$)')   # IONI 2015 '(Loss) from continuing operations' above the band (population audit 2026-12-21)
IE_TAG = re.compile(r'^(InterestExpense\w*|FinanceLeaseAndFinancingObligationInterestExpense|InterestAndDebtExpense|FinanceLeaseInterestExpense\w*|InterestExpenseLesseeAssetsUnderCapitalLease|InterestIncurred\w*|InterestExpenseDebt)$')
IE_LB = re.compile(r'(?i)^(total )?(interest expense|interest and debt expense|interest on|finance lease interest|interest cost)|^interest( and amortization of debt)?$|^(debt|capital leases?|finance leases?|long-term debt)$')
II_TAG = re.compile(r'^(InvestmentIncomeInterest|InterestIncomeOther|InterestAndDividendIncomeOperating|InvestmentIncomeInterestAndDividend|InterestIncomeOperating|InterestIncomeNonoperating|InterestAndOtherIncomeAbstract|InterestIncome\w*|InvestmentIncomeDividend|InvestmentIncomeNet)$')
II_LB = re.compile(r'(?i)^(?!investment income and other)(interest income|investment income|interest and dividend income|dividend and interest income|interest and investment income)')
GROSS_IE_FAMILY = ('InterestExpense', 'InterestExpenseNonoperating', 'InterestExpenseDebt', 'InterestAndDebtExpense', 'InterestExpenseOperating', 'InterestExpenseBorrowings')
NET_TAG = re.compile(r'^(InterestIncomeExpenseNet|InterestIncomeExpenseNonoperatingNet|InterestAndOtherIncome|InterestIncomeExpenseAfterProvisionForLoanLoss|InvestmentIncomeInterestAndDebtExpense)$')
NET_LB = re.compile(r'(?i)interest.*(and other|net)|net.*interest|interest and other|other.*interest')


# X218 LSTR: 'Interest and debt (income) expense' (FY2025 'expense (income)') is the net interest and debt line: never other
# income, never gross interest expense. It never serves interest_income either: LSTR prints its 'Investment income' as revenue
DEBT_NET_LB = re.compile(r'(?i)^interest and debt (\(income\) expense|expense \(income\))')
NETINT_LB = re.compile(r'(?i)(interest[^,]*,\s*net\b|interest (income|expense)[^,]*\b(and|\(|/)\s*(interest )?(income|expense)|net interest|interest, net|interest (expense|income)?\W+net\b|interest (expense|income)?\s*[-–—]\s*net)')
AFFIL_LB = re.compile(r'(?i)affiliat|related part')
NET_BOTH_LB = re.compile(r'(?i)\bincome\b.*\bexpenses?\b|\bexpenses?\b.*\bincome\b')
MIXED_LB = re.compile(r'(?i)interest.*\b(and|&)\b.*\b(other|investment|dividend|gain|nonoperating|non-operating)\b|other.*\binterest\b|(other|non-?operating).*(income|expense).*interest')


II_NOTE = ('InvestmentIncomeInterest', 'InterestIncomeOther', 'InterestAndDividendIncomeOperating', 'InvestmentIncomeInterestAndDividend')


def _cr():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.mapper import cell_rules
    return cell_rules


# X253: the cost of interest as incurred, and the part of it capitalized, are components of interest expense and never other income
INTEREST_COST_NAME = re.compile(r'(Interest(Costs?|Expense)?\w*?(Incurred|Capitali[sz])|Capitali[sz]ed\w*?Interest|BorrowedFunds\w*Construction)')
NOT_BORROWING = re.compile(r'(Noncontrolling|Minority|Equity|Mineral)Interest|Interest\w{0,12}Income')
_ELEMENTS = None


def element_shape(tag):
    """(balance, period_type) of a us-gaap element (taxonomy/elements.csv), or None for a filer extension."""
    global _ELEMENTS
    if _ELEMENTS is None:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'taxonomy', 'elements.csv')) as fh:
            _ELEMENTS = {r['name']: (r['balance'], r['period_type']) for r in csv.DictReader(fh)}
    return _ELEMENTS.get(tag)


def interest_cost_element(tag):
    """'IE' (interest incurred), 'IEcap' (capitalized interest) or None, from the element: a monetary duration element
    (debit or credit) named for borrowing cost. The balance does not tell incurred from capitalized (the taxonomy marks
    InterestCostsCapitalized debit), so the element's own name does."""
    t = tag.split('[')[0]
    if not INTEREST_COST_NAME.search(t) or NOT_BORROWING.search(t): return None
    shape = element_shape(t)
    if shape is not None and (shape[1] != 'duration' or not shape[0]): return None
    if re.search(r'NetOf\w*Capitali|Incurred(?!Capitali)', t) and 'IncurredCapitali' not in t: return 'IE'
    return 'IEcap' if re.search(r'Capitali|BorrowedFunds', t) else 'IE'


def kind(l):
    t, lb = l['tag'], l['lb'] or ''
    if t.startswith('InterestCostsCapitalized') or re.search(r'(?i)^(less:? )?(capitalized interest|interest capitalized)', lb): return 'IEcap'  # SCCO: an offset to gross interest; neither other income nor gross IE
    # AZTA FY2019 (population audit 2026-12-21): InterestAndOtherIncome labelled plainly 'Interest income' is interest income, not a
    # mixed line; the element name alone never makes it mixed (it would pull the band down to the labelled other line, dropping
    # 'Loss on extinguishment of debt')
    if t in ('InterestAndOtherIncome', 'InterestAndOtherNet') and re.match(r'(?i)^(total )?interest income\s*$', lb.strip()): return 'II'
    # X253 (KNTK FY2020 'Income from equity method interests, net' 58,739 read as net interest by its label and dropped): an
    # equity-method line is other income; 'interests' there are ownership interests
    if (t.startswith('IncomeLossFromEquityMethodInvestments') or re.search(r'(?i)equity[- ]method (interests|investments|investees)', lb)) and not re.search(r'(?i)interest (income|expense)', lb): return 'other'
    if MIXED_LB.search(lb) or t in ('InterestAndOtherIncome', 'InterestAndOtherNet', 'InterestAndOtherFinancialCharges', 'InterestAndOtherIncomeExpenseNet'): return 'mixed'
    if DEBT_NET_LB.search(lb.strip()) or NETINT_LB.search(lb) or (NET_TAG.match(t) and not IE_LB.search(lb) and not II_LB.search(lb)): return 'netint'
    # X147 (approver FAIL ETS FY2025, b742be713): a NET interest element whose label names both income and expense ('Interest
    # income (expense)', InterestIncomeExpenseNonoperatingNet) is the net line, never gross interest income or expense: the II/IE
    # label tests below must not claim it, so it serves interest_income/interest_expense only as combined (or their note facts)
    if NET_TAG.match(t) and NET_BOTH_LB.search(lb): return 'netint'
    if re.search(r'(?i)\b(and|&)\s+other', lb) or t in ('OtherNonoperatingIncomeExpense', 'NonoperatingIncomeExpense', 'OtherNonoperatingIncome'): return 'other'
    if IE_LB.search(lb) or IE_TAG.match(t): return 'IE'
    if re.search(r'(?i)\b(and|&)\s+other', lb) or t in ('OtherNonoperatingIncomeExpense', 'NonoperatingIncomeExpense', 'OtherNonoperatingIncome'): return 'other'
    # X253 (WMB FY2021 'Interest incurred' served inside other income, -569 where the face prints 621): a line on a borrowing-cost
    # element that no label test claimed is never other income. It is not fed to interest_expense either (gross vs net of capitalization)
    if interest_cost_element(t): return 'IEcost'
    if II_LB.search(lb) or II_TAG.match(t):
        # Dhairya ruling 2026-12-25 (doc 02; AP FY2016, GCMG): only a line whose label says interest is interest; 'Investment-related
        # income' stays inside the other-income band (cell_rules.names_interest)
        return 'II' if not lb.strip() or _cr().names_interest(lb) else 'other'
    return 'other'


def fmt(l, st='IS'): return f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]"


OTHER_IE_LB = re.compile(r'(?i)^other\s+(\(income\)|income|\(expense\)|expenses?)(\s*(/|and|\(|,)?\s*\(?(income|expense|loss)\)?)?(\s*\(net\)|,\s*net|\s+net)?(\s*\(notes? [\d, and]+\))?$')  # never 'other operating ...'; GE 'Other income (Note 17)'
OPER_TAG = re.compile(r'^(Restructuring\w*|\w*Impairment\w*|AssetImpairmentCharges|OtherOperatingIncomeExpenseNet|LitigationSettlement\w*|GainLossRelatedToLitigationSettlement|BusinessCombinationAcquisitionRelatedCosts|SeveranceCosts1)$')
OPER_LB = re.compile(r'(?i)^(restructuring|impairment|asset impairment|litigation|severance|acquisition[- ]related)')


DISC_TAG = re.compile(r'^IncomeLossFromDiscontinuedOperations\w*$|^DiscontinuedOperation\w*$')
DISC_LB = re.compile(r'(?i)\bdiscontinued operations?\b')
CONT_SUBTOTAL_TAG = re.compile(r'^IncomeLossFromContinuingOperations(IncludingPortionAttributableToNoncontrollingInterest)?$')


REV_END_TAG = re.compile(r'^(CostsAndExpenses|CostOf(Revenue|GoodsAndService|GoodsSold)|OperatingExpenses|OperatingCostsAndExpenses|BenefitsLossesAndExpenses|NoninterestExpense|OperatingIncomeLoss|IncomeLossFromContinuingOperationsBeforeIncomeTaxes)')
# a profit or expense element is no revenue total whatever its label says (NXDT FY2024 labels ProfitLoss -56,573 'Total Revenues')
NOT_REV_TOTAL_TAG = re.compile(r'ProfitLoss|NetIncome|IncomeLoss|CostsAndExpenses|OperatingExpenses')
PURE_REV_LB = re.compile(r'(?i)^total (operating |net )?revenues?(, net)?$')


def revenue_lines(L, arcs):
    """X250: {(report, line)} of income-statement lines that are revenue: printed above a pure total-revenue line (the revenue
    section), or added into one by the filer's calc (at any depth). A total that says it holds other income (CVX 'Total revenues
    and other income') is no revenue total."""
    fl = face(L, 'IS')
    totals = [l for l in fl if l['val'] is not None and (PURE_REV_LB.match((l['lb'] or '').strip())
              or (l['tag'] == 'Revenues' and re.match(r'(?i)^total\b', l['lb'] or '') and not re.search(r'(?i)\bother\b', l['lb'])))]
    totals = [t for t in totals if not NOT_REV_TOTAL_TAG.search(t['tag'])]
    if not totals: return set()
    onf = {l['tag']: l for l in fl if l['val'] is not None}
    under, todo = set(), [t['tag'] for t in totals]
    while todo:
        for c, w in (children(arcs, todo.pop(), onf) or []):
            if w > 0 and c not in under: under.add(c); todo.append(c)
    names = {t['tag'] for t in totals}
    # the revenue section ends at the first cost, operating-income or pretax line: a total reprinted below the expenses (ACIC
    # FY2023) does not make the expense lines above it revenue
    end = min((l['ln'] for l in fl if REV_END_TAG.match(l['tag'])), default=10**9)
    return {(l['rep'], l['ln']) for l in fl if l['tag'] not in names and (l['tag'] in under or any(l['ln'] < min(t['ln'], end) for t in totals))}


def is_discontinued(l):
    """X169: a discontinued-operations line (element or label) is never other income (CUEN FY2017 'Loss from discontinued operations')."""
    if re.search(r'PerBasic|PerDiluted|PerShare|Shares', l['tag']): return False   # per-share and share-count lines of the continuing/discontinued split are no amounts of the band
    return bool(DISC_TAG.match(l['tag']) or DISC_LB.search(l['lb'] or ''))


def band(L, arcs):
    """The valued face lines between operating income and pretax, subtotals removed (a line whose calc children, or whose
    preceding band lines, sum to it is a subtotal of lines already in the band)."""
    fl = face(L, 'IS')
    if not fl: return None
    oi = next((l for l in fl if l['val'] is not None and OI_TAG.match(l['tag'])), None) or next((l for l in fl if l['val'] is not None and OI_LB.search(l['lb'] or '')), None)
    if oi is None:
        # no operating-income line (NEM): the band starts after the printed operating-costs total
        oi = next((l for l in reversed(fl) if l['val'] is not None and l['tag'] in ('CostsAndExpenses', 'OperatingExpenses', 'BenefitsLossesAndExpenses')), None)
        if oi is None: return None
        # ruling 2026-11-14 (a), DIS: operating items printed after the costs total (restructuring and impairment charges) are
        # never other income; the band starts after the last such line
        for l in fl:
            if l['ln'] <= oi['ln'] or l['val'] is None: continue
            if OPER_TAG.search(l['tag']) or OPER_LB.search(l['lb'] or ''): oi = l
            else: break
    pt = next((l for l in fl if l['val'] is not None and l['ln'] > oi['ln'] and (PRETAX.search(l['tag']) or PRETAX_LB.search(l['lb'] or ''))), None)
    if pt is None: return None
    raw = [l for l in fl if oi['ln'] < l['ln'] < pt['ln'] and l['val'] is not None]
    by = {l['tag']: l for l in raw}
    pw = weights(arcs, pt['tag'], {l['tag']: l for l in fl if l['val'] is not None})
    sgn = lambda p: pw[p['tag']] * p['val'] if p['tag'] in pw else (-p['val'] if p['neg'] else p['val'])
    drop = set()
    for i, l in enumerate(raw):
        kids = [c for c, w in (children(arcs, l['tag'], by) or []) if c in by and c != l['tag']]
        if len(kids) >= 2: drop.add(l['tag']); continue
        # no calc: a total line equal to the sum of the lines above it within the band
        prev = raw[:i]
        if len(prev) >= 2 and ('total' in (l['prole'] or '').lower() or re.match(r'(?i)total\b', l['lb'] or '')):  # RTX 'Total non-operating expense, net' (terseLabel)
            for k in range(len(prev) - 1):
                s = sum(sgn(p) for p in prev[k:])
                if min(abs(s - l['val']), abs(s + l['val'])) <= tol(s, l['val']): drop.add(l['tag']); break
    # X169: discontinued-operations lines and the after-tax continuing-operations subtotal are never band lines (they stay in `dropped`)
    drop |= {l['tag'] for l in raw if is_discontinued(l) or CONT_SUBTOTAL_TAG.match(l['tag'])}
    keep = [l for l in raw if l['tag'] not in drop]
    return oi, pt, keep, [l for l in raw if l['tag'] in drop]


def weights(arcs, root, onface, w=D(1), seen=None):
    """{tag: signed weight toward `root`} through the face calc tree (the group children() picks at each level)."""
    out = {}; seen = seen or set()
    if root in seen: return out
    seen.add(root)
    for c, cw in (children(arcs, root, onface) or []):
        out.setdefault(c, w * cw)
        for k, v in weights(arcs, c, onface, w * cw, seen).items(): out.setdefault(k, v)
    return out


def mk(dp, status, lines, why, flags='', value=None, tags=None, note=False):
    if value is None and lines: value = sum((l['val'] for l in lines), D(0))
    return dict(data_point=dp, status=status, tags='+'.join(l['tag'] for l in lines) if tags is None else tags, value=value if status in ('mapped', 'component_sum', 'derived') else None,
                r_page='+'.join(sorted({f"R{l['rep']}.htm" for l in lines})) if lines else '', nodes='; '.join(fmt(l) for l in lines), why=why, flags=flags)


MEMBER_FACTS = {}   # accession -> 'tag|qtrs|value|Axis=Member;' (the standard extract's member facts plus rules/fsn_dropped_facts.csv)
REV_TAG = re.compile(r'^(Revenues|RevenueFromContractWithCustomer\w*|SalesRevenueNet)$')


def member_row_value(l, acc):
    """A face row that is a revenue-table member (DE 'Other income' = ProductOrService=Other, WELL ProductAndServiceOther) takes its
    revenue fact for that member, the twelve-month own-period one, when exactly one exists; the node keeps tag and member."""
    if l['val'] is not None or not l['tag'].endswith('Member') or not acc: return l
    m = l['tag'][:-6]
    vals = {D(x[2]): x[0] for x in (e.split('|') for e in (MEMBER_FACTS.get(acc) or '').split('~')) if len(x) >= 4 and x[1] == '4' and REV_TAG.match(x[0]) and x[3].rstrip(';') == f'ProductOrService={m}'}
    if len(vals) != 1: return l
    (v, t), = vals.items()
    return dict(l, tag=f'{t}[ProductOrService={m}]', val=v)


def resolve_band(L, arcs, notes, acc=None):
    out = {}
    b = band(L, arcs)
    if b is None: return out
    oi, pt, keep, dropped = b
    # X253 (PNW: borrowed-funds AFUDC on ...ConstructionAdditions, a calc child of InterestExpense): what the filer's calc adds
    # into an interest-expense line is part of interest expense, whatever its element is named
    under, todo = set(), [l['tag'] for l in keep + dropped if IE_TAG.match(l['tag']) and kind(l) == 'IE']
    while todo:
        for c, _ in (c for grp in arcs.get(todo.pop(), {}).values() for c in grp):
            if c not in under: under.add(c); todo.append(c)
    ks = [('IEcost' if kind(l) == 'other' and l['tag'] in under else kind(l), l) for l in keep]
    ie = [l for k, l in ks if k == 'IE']; ii = [l for k, l in ks if k == 'II']; mx = [l for k, l in ks if k == 'mixed']
    nt = [l for k, l in ks if k == 'netint']; ot = [l for k, l in ks if k == 'other']
    inv = [l for k, l in ks if k == 'other' and (II_LB.search(l['lb'] or '') or II_TAG.match(l['tag']))]   # investment income without 'interest' (ruling 2026-12-25)
    where = f"IS lines between {oi['tag']} (R{oi['rep']}:{oi['ln']}) and pretax (R{pt['rep']}:{pt['ln']})"
    # polarity: a band line enters with its calc weight toward pretax (AVGO 'Impairment on investment' 106 is weight -1), the
    # fact's own sign otherwise; a negated label only flips the display, never the fact (ruling 2026-11-14, resolver-vs-served)
    onf = {l['tag']: l for l in face(L, 'IS') if l['val'] is not None}
    wt = weights(arcs, pt['tag'], onf)
    sv = lambda ls: sum((wt.get(l['tag'], D(1)) * l['val'] for l in ls), D(0))
    if wt and oi['tag'] in wt and wt[oi['tag']] == 1:
        # identity guard: operating income + the signed band must equal pretax, or the band is not the face's own (WFC bank face)
        disc = [l for l in dropped if is_discontinued(l)]   # X169: a discontinued-operations line printed in the band still sits inside pretax - OI
        s = oi['val'] + sv(keep) + sv(disc)
        brk = abs(s - pt['val']) > tol(s, pt['val'], *[l['val'] for l in keep + disc])
    else: brk = False
    idf = ',identity_break' if brk else ''   # T 2019: equity income tagged -6 where the printed total needs +6 (filer sign)
    lab = [l for l in ot if OTHER_IE_LB.match((l['lb'] or '').strip())]
    rule = None
    if (mx or ot) and not (len(ot) == 1 and not (ie or ii or nt or mx) and ot[0]['tag'] == 'NonoperatingIncomeExpense'):
        # ONE band rule, shared (mapper.cell_rules.other_income_band; population audit 2026-12-21 SSRM, SMR, SITE): every
        # other line, signed by its effect on pretax; a mixed interest line makes it combined unless a labelled other line is printed
        from scrooner_pipeline.mapper import cell_rules
        bl = [cell_rules.BandLine(l['tag'], k, l['val'], wt.get(l['tag']), bool(OTHER_IE_LB.match((l['lb'] or '').strip()))) for k, l in ks]
        rule = cell_rules.other_income_band(oi['val'], pt['val'], bl, tol(oi['val'], pt['val'], *[l['val'] for l in keep]))
    if rule is not None:
        status, val, used, note = rule
        lines_used = [l for l in keep if l['tag'] in {b.tag for b in used}]
        if status == 'combined':
            why = f"{where}: '{mx[0]['lb']}' holds interest together with other items; no separate other-income line"
        elif mx:
            why = f"{where}: the filer's own line '{lab[0]['lb']}' (beside the mixed '{mx[0]['lb']}')"
        else:
            why = f"{where}: the line(s) that are not interest expense or interest income"
        if note: why += f" ({note})"
        hold = ''
        if status == 'mapped' and len(lines_used) == 1 and not (ii or nt or mx):
            # WHR FY2021 'Interest and sundry (income) expense', SHAK FY2017 'Other income, net' (InvestmentIncomeInterest 77): the one
            # line holds interest income -> the registry's combined step (cell_rules.band_line_holds_interest; population audit 2026-12-21)
            inote = next((notes.get((t, 4)) for t in II_NOTE if notes.get((t, 4)) is not None), None)
            # X253 (RPT FY2019): interest printed on a line of its own anywhere on the statement is not inside this line,
            # whatever note fact of interest the filing also tags (accretion inside that line)
            own_line = any(l['val'] is not None and l['tag'] != lines_used[0]['tag']
                           and l['tag'].startswith(('InterestIncome', 'InterestAndDividendIncome', 'InvestmentIncomeInterest', 'InterestAndFeeIncome'))
                           for l in face(L, 'IS'))
            if _cr().band_line_holds_interest(lines_used[0]['lb'], inote, own_line):
                hold = ';' + _cr().COMBINED_INTEREST_BADGE
                why += f"; '{lines_used[0]['lb']}' holds interest income" + (f" (the filing reports interest income {inote} on no face line of its own)" if inote and not _cr().names_interest(lines_used[0]['lb']) else '')
        out['other_income_expense_net'] = mk('other_income_expense_net', status, lines_used, why,
                                             flags='band' + (';labelled_other_line' if mx and status != 'combined' else '') + idf + hold, value=val)
    elif len(ot) == 1 and not (ie or ii or nt) and ot[0]['tag'] == 'NonoperatingIncomeExpense':
        out['other_income_expense_net'] = mk('other_income_expense_net', 'combined', ot, f"{where}: a single nonoperating total ('{ot[0]['lb']}') is printed; it holds interest and other items together")
    else:
        # ruling 2026-11-14 (BMY, supersedes 'inside operating costs -> not_presented'): a line labelled other income/expense is the
        # data point wherever the filer prints it (BMY inside total expenses, CVX inside revenues and other income, MDT above
        # operating income); income convention through its calc weight toward pretax; OI stays as printed
        oth = [l for l in face(L, 'IS') if l['ln'] < pt['ln'] and OTHER_IE_LB.match((l['lb'] or '').strip()) and not any(c in onf for c, _ in (children(arcs, l['tag'], onf) or []))]  # a face total, not a note breakdown (BMY)
        # the alternate-sign twin of a valued line (RTX 2015 'Other (expense) income, net' as OtherExpenses 211 and OtherIncome) is the same line
        oth = [l for l in oth if l['val'] is not None or not any(o['val'] is not None and o['lb'] == l['lb'] for o in oth)]
        # a printed dash in the band (LMT 2016 'Other non-operating income, net') is the band's own other line: the printed-zero rule serves it
        if any(l['val'] is None and kind(l) == 'other' and not l['tag'].endswith(('Abstract', 'Member')) for l in face(L, 'IS') if oi['ln'] < l['ln'] < pt['ln']): oth = []
        oth = [member_row_value(l, acc) for l in oth]
        # X123 (.89, Dhairya 2026-11-21 'ProductOrService members are revenue'): a revenue-table row (a ProductOrService member
        # of the revenue line, DE 'Other income' = Revenues[ProductOrService=Other], WELL ProductAndServiceOther) is revenue,
        # never an other-income part; a filing whose only other line is such a row prints no other income
        rev_rows = [l for l in oth if '[ProductOrService=' in l['tag'] or l['tag'].endswith('Member')]
        if rev_rows:
            oth = [l for l in oth if l not in rev_rows]
            if not oth:
                out['other_income_expense_net'] = mk('other_income_expense_net', 'not_presented', [], f"{where} holds only interest lines; "
                    + ', '.join(f"'{l['lb']}' (R{l['rep']}:{l['ln']})" for l in rev_rows) + " is a row of the revenue table (ProductOrService member): revenue, not other income", flags='revenue_table_member')
        # X204 (population audit 2026-12-21, EQH FY2016: insurer 'Other income' 402,000 inside 'Total revenues', no operating-income
        # line): a line the filer's calc adds into a total printed as revenue only, on a statement with no operating income line,
        # is operating revenue and never other nonoperating income. A total that says it holds other income (CVX 'Total revenues
        # and other income') stays under the BMY ruling.
        if oth and oi['tag'] in ('BenefitsLossesAndExpenses', 'CostsAndExpenses', 'OperatingExpenses'):
            inrev = [l for l in oth if any(PURE_REV_LB.match((p['lb'] or '').strip()) and any(c == l['tag'] and w > 0 for c, w in (children(arcs, p['tag'], onf) or []))
                                           for p in onf.values())]
            if inrev:
                oth = [l for l in oth if l not in inrev]
                if not oth:
                    out['other_income_expense_net'] = mk('other_income_expense_net', 'not_presented', [], f"{where} holds only interest lines; "
                        + ', '.join(f"'{l['lb']}' (R{l['rep']}:{l['ln']})" for l in inrev) + " is added into total revenues: operating revenue, not other income", flags='inside_total_revenues')
        if oth and all(l['val'] is not None for l in oth):
            sg = lambda l: wt[l['tag']] if l['tag'] in wt else (D(-1) if re.search(r'Expenses?$', l['tag']) and 'IncomeExpense' not in l['tag'] else D(1))
            out['other_income_expense_net'] = mk('other_income_expense_net', 'mapped' if len(oth) == 1 else 'component_sum', oth,
                f"{where} holds only interest lines; the filer prints other income/expense outside it ('{oth[0]['lb']}'), served in the income convention",
                flags='presented_within_expenses', value=sum((sg(l) * l['val'] for l in oth), D(0)))
        elif oth:
            out['other_income_expense_net'] = mk('other_income_expense_net', 'not_presented', [], f"{where} holds only interest lines; other income/expense lines " + ', '.join(f"'{l['lb']}' (R{l['rep']}:{l['ln']})" for l in oth) + " are printed but " + ', '.join(f"'{l['lb']}'" for l in oth if l['val'] is None) + " has no consolidated fact; an incomplete group is never summed", flags='other_part_no_fact')
        elif 'other_income_expense_net' not in out:
            out['other_income_expense_net'] = mk('other_income_expense_net', 'not_presented', [], f"{where} holds only interest lines; no other nonoperating line")
    if ie and (nt or mx) and all(AFFIL_LB.search(l['lb'] or '') or l['tag'].startswith('RelatedParty') for l in ie):
        ie = []   # CEG: 'Interest expense to affiliates' beside 'Interest expense, net' is a part, not the data point: the net-line path below
    if ie:
        out['interest_expense'] = mk('interest_expense', 'mapped' if len(ie) == 1 else 'component_sum', ie, f"{where}: interest expense line(s), gross", flags='band')
    elif nt or mx:
        src = next((l for l in nt + mx if re.search(r'(?i)\bexpense\b', l['lb'] or '')), (nt + mx)[0])   # the expense line, not 'interest and other income'
        cands = [t for t in GROSS_IE_FAMILY if notes.get((t, 4)) is not None]   # X153: the whole gross interest-expense family of roles.csv, not four elements (AGCO FY2025 InterestExpenseOperating)
        own = {l['tag'] for l in nt + mx}
        note_ie = next((t for t in cands if t not in own), None) or next(iter(cands), None)   # LIN: a gross tag other than the net line's own tag wins; MCD 'net of capitalized interest' keeps its own
        if note_ie:
            v = notes[(note_ie, 4)]
            out['interest_expense'] = dict(data_point='interest_expense', status='mapped', tags=note_ie, value=v, r_page='NOTE', nodes=f'{note_ie}={v} [NOTE]',
                                           why=f"{where} prints only '{src['lb']}' (net); gross interest expense is the undimensioned note fact {note_ie} (per-series ruling)", flags='note_only')
        else:
            out['interest_expense'] = mk('interest_expense', 'combined', [src], f"{where}: only '{src['lb']}'; gross interest expense is not printed")
    if ii:
        out['interest_income'] = mk('interest_income', 'mapped' if len(ii) == 1 else 'component_sum', ii, f"{where}: interest income line(s)", flags='band')
    elif (nt or mx) and any(notes.get((t, 4)) is not None for t in II_NOTE):
        t = next(t for t in II_NOTE if notes.get((t, 4)) is not None); v = notes[(t, 4)]; src = (nt + mx)[0]
        out['interest_income'] = dict(data_point='interest_income', status='mapped', tags=t, value=v, r_page='NOTE', nodes=f'{t}={v} [NOTE]',
                                      why=f"{where} prints only '{src['lb']}'; interest income is the undimensioned note fact {t}", flags='note_only')
    elif inv and any(notes.get((t, 4)) is not None for t in II_NOTE):
        t = next(t for t in II_NOTE if notes.get((t, 4)) is not None); v = notes[(t, 4)]
        out['interest_income'] = dict(data_point='interest_income', status='mapped', tags=t, value=v, r_page='NOTE', nodes=f'{t}={v} [NOTE]',
                                      why=f"{where} prints interest only inside '{inv[0]['lb']}' (an other-income line, ruling 2026-12-25); interest income is the undimensioned note fact {t}", flags='note_only')
    elif inv:
        out['interest_income'] = mk('interest_income', 'combined', [inv[0]], f"{where}: interest income only inside '{inv[0]['lb']}', which the other-income band holds (ruling 2026-12-25)")
    elif mx or any(not DEBT_NET_LB.search((l['lb'] or '').strip()) for l in nt):
        # AMGN FY2016: 'Interest expense, net' beside 'Interest and other income, net': interest income sits in the line whose label
        # names income, never in the expense line (map reconcile 2026-11-16)
        src = next((l for l in mx + nt if re.search(r'(?i)\bincome\b', l['lb'] or '')), (nt + mx)[0])
        out['interest_income'] = mk('interest_income', 'combined', [src], f"{where}: interest income only inside '{src['lb']}'")
    return out


INCL = 'ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest'
NCI_TAG = re.compile(r'^(?!\w*(IncludingPortion|BeforeIncomeTax|Abstract|IncomeLossFromContinuingOperations))\w*(Noncontrolling|Minority)\w*$')  # any NCI element except totals that include it and pretax totals named after it


def resolve_ci(L, notes):
    allv = [l for l in L if l['val'] is not None and l['st'] in ('CI', 'IS')]
    def line(tag): return next((l for l in allv if l['tag'] == tag), None)
    p = line('ComprehensiveIncomeNetOfTax')
    if p is not None: return mk('comprehensive_income', 'mapped', [p], f"CI statement: parent {p['tag']} (R{p['rep']}:{p['ln']})")
    inc = line(INCL)
    if inc is not None or notes.get((INCL, 4)) is not None:
        # an NCI line is an attribution or balance element; a pretax total whose name merely mentions MinorityInterest (UNP, V) is not
        nci_line = any(NCI_TAG.search(l['tag']) and l['val'] for l in L if l['st'] in ('CI', 'IS', 'BS', 'EQ'))
        # ruling 2026-11-14 (Dhairya): with no NCI element (or NCI zero) the NCI-inclusive figure equals the parent's: mapped.
        # The label rule applies to printed labels, not to an element name whose scope is empty for this filer
        if not nci_line and not any(NCI_TAG.search(t) and v for (t, q), v in notes.items()):
            if inc is not None:
                return mk('comprehensive_income', 'mapped', [inc], f"CI statement prints {INCL} and the statements carry no noncontrolling-interest line: the figure is the parent's", flags='ci_no_nci_line')
            v = notes[(INCL, 4)]
            return dict(data_point='comprehensive_income', status='mapped', tags=INCL, value=v, r_page='NOTE', nodes=f'{INCL}={v} [NOTE]',
                        why='only the figure including noncontrolling interest is reported, and the filing has no noncontrolling interest: it is the parent figure', flags='ci_no_nci_line')
        return dict(data_point='comprehensive_income', status='combined', tags=INCL, value=None, r_page=f"R{inc['rep']}.htm" if inc else 'NOTE', nodes=fmt(inc) if inc else f'{INCL} [NOTE]',
                    why='only the figure including noncontrolling interest is printed; the parent figure is not (ruling: point reason)', flags='ci_incl_nci')
    pn = notes.get(('ComprehensiveIncomeNetOfTax', 4))
    if pn is not None: return dict(data_point='comprehensive_income', status='mapped', tags='ComprehensiveIncomeNetOfTax', value=pn, r_page='NOTE', nodes=f'ComprehensiveIncomeNetOfTax={pn} [NOTE]', why='undimensioned consolidated note fact', flags='')
    return None


DA_TOT = re.compile(r'^(DepreciationDepletionAndAmortization|DepreciationAndAmortization|DepreciationAmortizationAndOther|DepreciationAndAmortizationExcludingIntangibleAssetsAndDeferredContractAcquisitionCosts|DepreciationAndAmortizationExcludingAmortizationOfIntangibleAssets|OtherDepreciationAndAmortization|DepreciationAndDepletion|DepreciationAmortizationAndAccretionNet)$')
DA_TOT_LB = re.compile(r'(?i)^(total )?depreciation[,]? (expense )?(depletion )?(and|&) amortization|^depreciation(, depletion)?(,)? (and|&) (amortization|depletion)|^depreciation, amortization|^depreciation and depletion')
DEP_TAG = re.compile(r'^(Depreciation|DepreciationNonproduction|DepreciationDepletionAndAmortizationPropertyPlantAndEquipment|DepreciationOfPropertyPlantAndEquipment|DepreciationExpense)$')
DEP_LB = re.compile(r'(?i)^depreciation( expense)?( and depletion)?$|^depreciation of')
AMORT_TAG = re.compile(r'^(AmortizationOfIntangibleAssets|AmortizationOfAcquiredIntangibleAssets|AdjustmentForAmortization|CapitalizedComputerSoftwareAmortization1?|AmortizationOfDeferredCharges|Amortization)$')
AMORT_LB = re.compile(r'(?i)^amortization( expense)?( of (acquisition-related |purchased |acquired |other |intangible |capitalized |developed )?(intangible|software|assets|technology|customer|contract))?')
NOT_DA = re.compile(r'(?i)accretion|impairment|debt (discount|issuance)|deferred (financing|loan|compensation|income|tax|policy|acquisition)|right-of-use|above|below|premium|investments?\b|securities|bond|discount|contract cost|lease|financing cost|stock|share')
INT_LB = re.compile(r'(?i)^(?!.*inventory)(amortization.*intangible|intangible.*amortization|amortization of (acquired|purchased|acquisition|customer|developed|other acquired)|acquired intangible)')
ACC = re.compile(r'Accretion|Impairment')
ACC_LB = re.compile(r'(?i)accretion|impairment')
# accretion the filing itself reports (rulings 2026-11-14, DUK): liability (ARO) accretion expense and CF accretion lines; discount
# accretion only as a CF line. Acquired-loan accretable yield is interest income, equity accretion is not an IS item: neither counts
ACC_EVID = re.compile(r'^(AssetRetirementObligationAccretionExpense|AccretionExpense\w*)$')
ACC_EVID_CF = re.compile(r'^AccretionAmortizationOfDiscountsAndPremiums\w*$')  # discount accretion counts only as a CF line


def accretion_reported(L, notes):
    """The filing reports accretion for its own period: a nonzero fact or line of an accretion element (ACC_EVID)."""
    if any(ACC_EVID.match(t) and q == 4 and v for (t, q), v in notes.items()): return True
    return any(l['val'] and (ACC_EVID.match(l['tag']) or (l['st'] == 'CF' and ACC_EVID_CF.match(l['tag']))) for l in L)
CAPSW = re.compile(r'(?i)software|CapitalizedComputer')
NOTE_AMORT = ('AmortizationOfIntangibleAssets', 'FiniteLivedIntangibleAssetsAmortizationExpense', 'AmortizationOfAcquiredIntangibleAssets')
NOTE_DA = ('DepreciationDepletionAndAmortization', 'DepreciationAndAmortization', 'DepreciationAmortizationAndOther')


def cfo_lines(L):
    cf = [l for l in face(L, 'CF') if l['val'] is not None]
    end = next((l['ln'] for l in cf if re.match(r'^NetCashProvidedByUsedInOperatingActivities', l['tag'])), 10 ** 6)
    return [l for l in cf if l['ln'] < end], cf


def note_close(v, n):
    """v equals the note fact n within n's own rounding (a note printed as $2.4 billion is rounded to its last nonzero digit)."""
    if n is None or v is None or n == 0: return False
    k = int(abs(n)); z = 0
    while k and k % 10 == 0 and z < 12: k //= 10; z += 1
    step = D(10) ** z
    return step <= abs(n) * D('0.1') and abs(abs(v) - abs(n)) <= step / 2


def dup_labels(lines):
    """Labels carried by two or more face lines with different tags: such a label identifies neither line (AMD 2024 FSN
    labels AdjustmentForAmortization 'Amortization of operating lease right-of-use assets', the label of the next line)."""
    c = collections.Counter((l['lb'] or '').strip().lower() for l in lines)
    return {k for k, n in c.items() if n > 1 and k}


def proven_amort(cfo, notes):
    """A generic amortization CF line (AdjustmentForAmortization, or 'Amortization (expense)', or a line whose label is a
    duplicate) is intangible amortization when its value equals the filing's own intangible-amortization note fact."""
    dl = dup_labels(cfo)
    for t in NOTE_AMORT:
        n = notes.get((t, 4))
        if n is None: continue
        for l in cfo:
            lb = (l['lb'] or '').strip().lower()
            generic = l['tag'] == 'AdjustmentForAmortization' or re.match(r'(?i)^amortization( expense)?$', lb) or lb in dl
            if generic and not CAPSW.search(l['tag']) and l['tag'] not in ('OperatingLeaseRightOfUseAssetAmortizationExpense', 'AmortizationOfFinancingCostsAndDiscounts') and note_close(l['val'], n):
                return l, t, n
    return None


PLAIN_DA_LB = re.compile(r'(?i)^\s*depreciation(,| and) amortization\s*$')
WIDER_DA = re.compile(r'Including\w*(OtherIncome|Nonoperating|OtherExpense)')


def resolve_da(L, notes):
    cfo, cf = cfo_lines(L)
    isf = [l for l in face(L, 'IS') if l['val'] is not None]
    for src, lines in (('CF', cfo), ('IS', isf)):
        tot = [l for l in lines if (DA_TOT.match(l['tag']) or DA_TOT_LB.search(l['lb'] or '')) and not NOT_DA.search(l['lb'] or '') and not l['custom'] or (DA_TOT_LB.search(l['lb'] or '') and l['custom'] and not NOT_DA.search(l['lb'] or ''))]
        # an accretion/impairment tag is the filer's element choice; the printed label says what the line holds. A line tagged
        # DepreciationAmortizationAndAccretionNet but printed 'Depreciation and amortization' (AAPL, JPM, WMT, RTX, GE ...) is the
        # D&A line; only a label that names accretion or impairment makes it combined (WFC, TSLA, GOOG)
        # ruling 2026-11-14: label plus evidence. The accretion-tagged line is the D&A line only when its label names D&A and not
        # accretion AND the filing reports no accretion of its own (no ARO accretion fact, no accretion line); otherwise combined (DUK)
        acc_rep = accretion_reported(L, notes)
        tot = [l for l in tot if not (l['tag'] == 'DepreciationAmortizationAndAccretionNet' or ACC.search(l['tag'])) or (DA_TOT_LB.search(l['lb'] or '') and not ACC_LB.search(l['lb'] or '') and not acc_rep)]
        # a wider custom CF element yields to the IS D&A only when its printed label says it is wider; a CF add-back printed
        # 'Depreciation and amortization' is the D&A line whatever its element (Dhairya Group C 1, 2026-11-17: UBER FY2024-25 737M / 747M
        # from the CF; supersedes ruling 2026-11-14 e, which took the IS line 711M / 719M)
        if src == 'CF' and tot and all(WIDER_DA.search(l['tag']) and not PLAIN_DA_LB.match(l['lb'] or '') for l in tot) and any((DA_TOT.match(l['tag']) or DA_TOT_LB.search(l['lb'] or '')) and not NOT_DA.search(l['lb'] or '') for l in isf):
            continue
        if len(tot) >= 1:
            tot.sort(key=lambda l: (not DA_TOT_LB.search(l['lb'] or ''), l['tag'] not in ('DepreciationDepletionAndAmortization', 'DepreciationAndAmortization'), l['ln']))
            t0 = tot[0]
            # X207 (population audit 2026-12-21, HOS FY2024: 'Depreciation and amortization, excluding amortization of deferred
            # certification and dry dock costs' 137,202 served beside that amortization 36,090): a line whose element says it
            # excludes an amortization is the total only with that line added, proven by the filing's own total fact
            total = notes.get(('DepreciationDepletionAndAmortization', 4))
            if src == 'CF' and total is not None and re.search(r'Excluding\w*Amortization', t0['tag']):
                ex = [l for l in lines if l is not t0 and l['tag'].startswith('Amortization') and abs(t0['val'] + l['val'] - total) <= tol(total, t0['val'], l['val'])]
                if len(ex) == 1:
                    return mk('depreciation_and_amortization', 'component_sum', [t0, ex[0]], f"CF face: {t0['lb']} (R{t0['rep']}:{t0['ln']}) plus '{ex[0]['lb']}' (R{ex[0]['rep']}:{ex[0]['ln']}), together the filing's DepreciationDepletionAndAmortization {total}", flags='face;excluded_amort_added')
            partial = t0['tag'] in ('Depreciation', 'OtherDepreciationAndAmortization') or re.search(r'Excluding', t0['tag']) or re.search(r'(?i)property|equipment|plant|excluding', t0['lb'] or '')
            ia = [l for l in lines if src == 'CF' and l is not t0 and INT_LB.search(l['lb'] or '') and not re.match(r'(?i)depreciation', l['lb'] or '') and not CAPSW.search(l['lb'] + l['tag']) and not re.search(r'(?i)inventory|above|below|lease|debt|financing', l['lb'] or '')]
            if src == 'CF' and not ia and (partial or t0['tag'] == 'OtherDepreciationAndAmortization'):
                pa = proven_amort(lines, notes)
                if pa and pa[0] is not t0:
                    return mk('depreciation_and_amortization', 'component_sum', [t0, pa[0]], f"CF face: {t0['lb']} (R{t0['rep']}:{t0['ln']}) plus the amortization line {pa[0]['tag']} (R{pa[0]['rep']}:{pa[0]['ln']}) that equals the intangible-amortization note fact {pa[1]}={pa[2]}", flags='face;amort_by_note_equality')
            if partial and ia:
                ls = [t0] + ia
                return mk('depreciation_and_amortization', 'component_sum', ls, f"CF face: {t0['lb']} excludes intangibles; plus the intangible amortization line(s)", flags='face')
            return mk('depreciation_and_amortization', 'mapped', [t0], f"{src} face: the depreciation and amortization line (R{t0['rep']}:{t0['ln']})", flags='face')
        accl = [l for l in lines if (re.match(r'^DepreciationAmortizationAndAccretion', l['tag']) or (ACC.search(l['tag']) and re.search(r'Depreciation', l['tag'])) or (DA_TOT.match(l['tag']) and ACC_LB.search(l['lb'] or ''))) and (ACC_LB.search(l['lb'] or '') or accretion_reported(L, notes))]   # X172: a D&A-total element whose printed label names accretion/impairment (DUK 'Depreciation, amortization and accretion') is the combined line, never replaced by the narrower IS D&A line
        if src == 'CF' and accl:
            # X214 (Dhairya ruling 2026-12-25, option c): a D&A line that also holds accretion or impairments yields to a pure D&A source: the
            # D&A printed on the IS face (DUK FY2024 5,793M beside the CF 6,419M incl. accretion and nuclear fuel), else (label naming accretion /
            # impairment only) an undimensioned D&A note fact of another element; otherwise it stays combined and is served with the badge naming
            # what it includes (founder standard 2026-11-22, X143)
            a0 = accl[0]
            what = ' and '.join(w for w, rx in (('accretion', r'(?i)accret'), ('impairments', r'(?i)impair')) if re.search(rx, (a0['lb'] or '') + ' ' + a0['tag'])) or 'accretion'
            pure = [l for l in isf if (DA_TOT.match(l['tag']) or DA_TOT_LB.search(l['lb'] or '')) and not NOT_DA.search(l['lb'] or '') and not ACC.search(l['tag']) and not l['custom']]
            if pure:
                return mk('depreciation_and_amortization', 'mapped', pure[:1], f"IS face: the pure depreciation and amortization line (R{pure[0]['rep']}:{pure[0]['ln']}); the CF line '{a0['lb']}' (R{a0['rep']}:{a0['ln']}) also holds {what} (X214)", flags='face;da_split_from_combined')
            for t in NOTE_DA if ACC_LB.search(a0['lb'] or '') else ():   # a note fact replaces only a line whose label names what it includes (VLY keeps 43.437M)
                v = notes.get((t, 4))
                if v is not None and t != a0['tag'] and v != a0['val']:
                    return dict(data_point='depreciation_and_amortization', status='mapped', tags=t, value=v, r_page='NOTE', nodes=f'{t}={v} [NOTE]', why=f"undimensioned consolidated D&A note fact; the CF line '{a0['lb']}' also holds {what} (X214)", flags='note_only;da_split_from_combined')
            return mk('depreciation_and_amortization', 'combined', accl[:1], f"combined line: D&A includes {what} (CF R{a0['rep']}:{a0['ln']} '{a0['lb']}'); no pure D&A line in the filing, served with the combined badge (X214)", flags='da_incl_accretion')
        dep = [l for l in lines if (DEP_TAG.match(l['tag']) or DEP_LB.search(l['lb'] or '')) and not NOT_DA.search(l['lb'] or '')]
        am = [l for l in lines if (AMORT_TAG.match(l['tag']) or INT_LB.search(l['lb'] or '') or re.match(r'(?i)^amortization( expense)?$', l['lb'] or '')) and not NOT_DA.search(l['lb'] or '') and l not in dep]
        if src == 'CF' and dep and am:
            ls = dep + am
            return mk('depreciation_and_amortization', 'component_sum', ls, f"CF face prints depreciation and amortization on separate lines; sum of them", flags='face')
        if src == 'CF' and dep and not am:
            # depreciation only: amortization is not on the face; D&A total only from a note total
            pass
    for t in NOTE_DA:
        v = notes.get((t, 4))
        if v is not None: return dict(data_point='depreciation_and_amortization', status='mapped', tags=t, value=v, r_page='NOTE', nodes=f'{t}={v} [NOTE]', why='no D&A total on the CF/IS face; undimensioned consolidated note fact', flags='note_only')
    return None


def resolve_amort(L, notes):
    cfo, cf = cfo_lines(L)
    isf = [l for l in face(L, 'IS') if l['val'] is not None]
    pa = proven_amort(cfo, notes)
    if pa:
        l, t, n = pa
        return mk('amortization_of_intangibles', 'mapped', [l], f"CF face line {l['tag']} (R{l['rep']}:{l['ln']}) equals the filing's intangible-amortization note fact {t}={n} within the note's rounding; the face value is the precise one", flags='face;amort_by_note_equality')
    for src, lines in (('CF', cfo), ('IS', isf)):
        dl = dup_labels(lines) if src == 'CF' else set()  # the IS legitimately repeats a caption in the cost and opex sections
        ls = [l for l in lines if (l['lb'] or '').strip().lower() not in dl and INT_LB.search(l['lb'] or '') and not re.match(r'(?i)depreciation', l['lb'] or '') and not CAPSW.search(l['lb'] or '') and not CAPSW.search(l['tag']) and not re.search(r'(?i)above|below|lease|debt|financing|incentive|right[- ]of[- ]use', l['lb'] or '') and not re.search(r'(?i)incentive|rightofuse|excluding\w*cost', l['tag'])]
        if ls:
            tagrank = [l for l in ls if l['tag'] in NOTE_AMORT or AMORT_TAG.match(l['tag']) or l['tag'] == 'CostOfGoodsSoldAmortization'] or ls   # AVGO FY2015: the cost-of-sales intangible line too
            return mk('amortization_of_intangibles', 'mapped' if len(tagrank) == 1 else 'component_sum', tagrank, f"{src} face line(s) naming intangible amortization", flags='face')
    for t in NOTE_AMORT:
        v = notes.get((t, 4))
        if v is not None: return dict(data_point='amortization_of_intangibles', status='mapped', tags=t, value=v, r_page='NOTE', nodes=f'{t}={v} [NOTE]', why="undimensioned consolidated note fact (§AG); capitalized software excluded (S5)", flags='note_only')
    gen = [l for l in cfo if (l['tag'] == 'AdjustmentForAmortization' or re.match(r'(?i)^amortization( expense)?$', l['lb'] or '')) and not CAPSW.search(l['tag'])]
    if gen:
        return dict(data_point='amortization_of_intangibles', status='no_role', tags=gen[0]['tag'], value=None, r_page=f"R{gen[0]['rep']}.htm", nodes=fmt(gen[0]), why=f"CF prints a generic '{gen[0]['lb']}' line; the filing does not name it intangible amortization here (reader check)", flags='generic_amortization')
    return None


def resolve(f, notes):
    L, arcs = parse(f)
    out = {}
    out.update(resolve_band(L, arcs, notes, f.get('a')))
    ci = resolve_ci(L, notes)
    if ci: out['comprehensive_income'] = ci
    for fn in (resolve_da, resolve_amort):
        r = fn(L, notes)
        if r: out[r['data_point']] = r
    return out




def apply(rows, filings, notefacts, tick):
    """Replace this family's rows with the structural result where it is decisive."""
    F = {f['a']: f for f in filings}
    cache = {}
    new = []
    for r in rows:
        if r['data_point'] not in MINE: new.append(r); continue
        a = r['accession']
        if a not in cache:
            notes = note_facts(notefacts.get(a))
            cache[a] = resolve(F[a], notes)
        m = cache[a].get(r['data_point'])
        if m is None: new.append(r); continue
        n = dict(r); n.update({k: v for k, v in m.items() if k != 'flags'})
        n['source'] = 'roles'; n['flags'] = m.get('flags', '')
        new.append(n)
    return new


def spec_rows(rows, version):
    DEC = {'mapped': 'mapped', 'component_sum': 'component_sum', 'derived': 'derived_not_printed', 'combined': 'combined', 'not_presented': 'not_presented', 'no_role': 'no_role'}
    out = []
    for r in rows:
        if r['data_point'] not in MINE: continue
        v = r.get('value')
        val = '' if v is None or r['status'] in ('combined', 'not_presented', 'no_role') else str(D(v).normalize() if D(v) != D(v).to_integral() else D(v).to_integral())
        out.append(dict(cik=r['cik'], ticker=r['ticker'], data_point=r['data_point'], period_end=r['period_end'], grain='FY', decision=DEC.get(r['status'], r['status']),
                        nodes=(r.get('nodes') or '') + (' | why: ' + r['why'] if r.get('why') else ''), value=val, accession=r['accession'], column='own',
                        calc_check=r.get('calc_check', ''), flags=';'.join(x for x in (r.get('source'), r.get('flags', '')) if x), resolver_version=version))
    return out


if __name__ == '__main__':
    import json, csv
    import resolve_all
    filings = json.load(open(sys.argv[1])); nf = json.load(open(sys.argv[2])); tick = {r[1]: r[0] for r in csv.reader(open(sys.argv[3]))}
    rows = apply(resolve_all.run(filings, nf, tick, {}), filings, nf, tick)
    spec = spec_rows(rows, sys.argv[4])
    w = csv.DictWriter(open(sys.argv[5], 'w', newline=''), fieldnames=list(spec[0].keys())); w.writeheader(); w.writerows(spec)
    print(len(spec), collections.Counter((s['data_point'], s['decision']) for s in spec))
