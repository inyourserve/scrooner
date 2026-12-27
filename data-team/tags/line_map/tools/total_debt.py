"""Structural total_debt (read-only). total_debt = every debt-role node under the filing's liabilities on the BS face
(deduplicated through the filer's calc tree: a node whose calc parent is also a debt node is inside it), plus the
finance/capital lease nodes the filing locates outside those debt lines:
  - a lease line on the BS face is a debt-role node itself;
  - a note FinanceLeaseLiability(+Current/Noncurrent) is added when the filing's FinanceLeaseLiability*StatementOfFinancialPositionExtensibleList
    places it outside the debt lines (fl_loc 'out'), skipped when 'in' (already inside a debt line), flagged when unknown;
  - a pre-842 CapitalLeaseObligations* note fact is added when its calc parent on the face is not a debt node, skipped when it is.
Per filing, both BS columns: own (period) and comparative (prior year end). Founder perimeter: total_debt includes finance and capital leases."""
import json, os, re, csv, sys, collections, gzip
from decimal import Decimal as D
from datetime import date
sys.path.insert(0, '.')
sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
from scrooner_pipeline.common import debt_perimeter as dp   # ONE perimeter decision with the proof
import caption_store
from resolve import parse, face, children, tol
DEBT = re.compile(r'^(ShortTermBorrowings|OtherShortTermBorrowings|CommercialPaper|DebtCurrent|LongTermDebtCurrent|LongTermDebtNoncurrent|LongTermDebt|'
                  r'LongTermDebtAndCapitalLeaseObligations\w*|DebtAndCapitalLeaseObligations|DebtCurrentAndFinanceLease\w*|LongTermDebtAndFinanceLease\w*|'
                  r'ShortTermBankLoansAndNotesPayable|NotesPayable\w*|LongTermNotesPayable\w*|LinesOfCreditCurrent|LineOfCredit|LongTermLineOfCredit\w*|LoansPayable\w*|'
                  r'SeniorNotes\w*|ConvertibleNotesPayable\w*|ConvertibleDebt\w*|ConvertibleLongTermNotesPayable|SecuredDebt\w*|UnsecuredDebt\w*|OtherLongTermDebt\w*|'
                  r'SubordinatedDebt\w*|OtherSecuredFinancings|JuniorSubordinated\w*|DebtLongtermAndShorttermCombinedAmount|UnsecuredLongTermDebt|SecuredLongTermDebt|LongTermNotesAndLoans|LongTermLoansPayable|ShortTermNonBankLoansAndNotesPayable|OtherBorrowings|BankBorrowings|FederalHomeLoanBankAdvances\w*|AdvancesFromFederalHomeLoanBanks|AdvancesFederalHomeLoanBank|LongTermFederalHomeLoanBankAdvances\w*|WarehouseAgreementBorrowings|'
                  r'FinanceLeaseLiability\w*|CapitalLeaseObligations\w*|DebtInstrumentCarryingAmount|LongTermDebtFairValue|'
                  r'SaleLeasebackTransactionAmountDueUnderFinancingArrangement)$')   # population audit 2026-12-21: FDBC 'FHLB advances' (AdvancesFederalHomeLoanBank), CPSS 'Warehouse lines of credit'; ASC 840 failed sale-leaseback financing (TMUS 'Tower obligations'; perimeter definition 2026-11-17)
CURRENT_DEBT = {'ShortTermBorrowings', 'OtherShortTermBorrowings', 'CommercialPaper', 'DebtCurrent', 'LongTermDebtCurrent', 'LongTermDebtAndCapitalLeaseObligationsCurrent',
                'ShortTermBankLoansAndNotesPayable', 'LinesOfCreditCurrent', 'NotesPayableCurrent', 'LongTermNotesPayableCurrent', 'ConvertibleDebtCurrent',
                'DebtCurrentAndFinanceLeaseLiability', 'LongTermDebtCurrentAndFinanceLeaseLiability', 'SecuredDebtCurrent', 'UnsecuredDebtCurrent', 'ConvertibleNotesPayableCurrent', 'OtherLongTermDebtCurrent', 'LoansPayableCurrent'}
DEBT_MEMBER = re.compile(r'(?i)(Debt|Borrowing|NotesPayable|CommercialPaper|LineOfCredit|Bonds)')
LEASES = {}
def _lease_text():
    import os
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'lease_location_text.csv')
    return {(r['accession'], r['family']): r for r in csv.DictReader(open(p)) if r['location'] == 'outside_debt'} if os.path.exists(p) else {}


def _lease_inside_text():
    """{(accession, family)}: the filing's own words place the lease inside a line or debt total that is claimed (AHR 'finance lease
    liabilities are included within financing obligations'; LFCR's debt table lists 'Finance lease liability')."""
    import os
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'lease_location_text.csv')
    return {(r['accession'], r['family']): r for r in csv.DictReader(open(p)) if r['location'] == 'inside_debt'} if os.path.exists(p) else {}
LEASE_TEXT = _lease_text()   # location stated in the filing's own words (COST 'included in other current liabilities and other liabilities')
LEASE_INSIDE_TEXT = _lease_inside_text()
def _printed_dashes():
    """(accession, period_end, tag) whose 10-K face literally prints a dash (rules/face_dash.csv, written by face_dash.py; the
    R viewer shows an untagged dash as an empty cell, so the extract alone cannot tell)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'face_dash.csv')
    if not os.path.exists(p): return frozenset()
    with open(p) as fh:
        return frozenset((r['accession'], r['period_end'], r['tag']) for r in csv.DictReader(fh))


PRINTED_DASH = _printed_dashes()


def _printed_signs():
    """{(accession, period_end, tag, member): the figure as the debt note prints it} where the XBRL fact carries another sign
    (rules/note_sign.csv, each row read on the R page: Peoples 'Other (4)' tagged +4,000)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'note_sign.csv')
    if not os.path.exists(p): return {}
    with open(p) as fh:
        return {(r['accession'], r['period_end'], r['tag'], r['member']): D(r['printed_value']) for r in csv.DictReader(fh)}


PRINTED_SIGN = _printed_signs()


PRINTED_NUMBER = re.compile(r'^\d{1,3}(,\d{3})*(\.\d+)?$|^\d+(\.\d+)?$')


def _printed_captions():
    """{(accession, tag): the balance sheet rows the 10-K's primary document prints for the line} (rules/printed_caption.csv,
    written by face_caption.py; the XBRL label and the R viewer can say 'Long-term debt' where the face prints accrued insurance)."""
    rules = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules')
    out = collections.defaultdict(list)
    p = os.path.join(rules, 'printed_caption.csv')
    if os.path.exists(p):
        with open(p) as fh:
            for r in csv.DictReader(fh): out[r['accession'], r['tag']].append(r)
    # the machine-read captions (import_captions.py, gzipped); a reviewed row above always wins
    p = os.path.join(rules, 'printed_caption_read.csv.gz')
    if os.path.exists(p):
        published = caption_store.read_manifest()
        if published: caption_store.verify(p, published)   # the rows come from Storage: only the published bytes are read
        reviewed = set(out)
        with gzip.open(p, 'rt', newline='') as fh:
            for r in csv.DictReader(fh):
                if (r['accession'], r['tag']) not in reviewed: out[r['accession'], r['tag']].append(dict(r, machine=True))
    return dict(out)


PRINTED_CAPTION = _printed_captions()


def _payables_loans():
    """{(accession, period_end, tag): the reviewed note reading of a loan inside a line whose printed caption is not a borrowing}
    (rules/payables_loans.csv): verdict loan (amount), unsplit (a loan named with no amount) or none (a payable)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'payables_loans.csv')
    if not os.path.exists(p): return {}
    with open(p) as fh: return {(r['accession'], r['period_end'], r['tag']): r for r in csv.DictReader(fh)}


PAYABLES_LOANS = _payables_loans()
# what makes an item a loan: the words loan / note / borrowing / credit facility, an interest rate, or a repayment term.
# 'Payable on demand' alone is none of them (Dhairya 2026-12-27)
LOAN_BASIS = {'loan_wording', 'rate', 'term'}
BALANCE_SOURCES = {'face', 'note'}   # a period-end balance; a cash-flow amount is a movement, never the balance


def carried_loan(reading):
    """Dhairya 2026-12-27 (TGLS): an earlier filing's loan wording carries over to a line this filing describes without it, when
    all four hold: the same counterparty, the same face line (this filing's own earlier-year figure of the line is the balance
    the earlier filing called a loan), adjacent fiscal years, and this filing does not call it a trade payable or an advance.
    The amount is always the current filing's (checked by loan_verdict)."""
    try:
        gap = (date.fromisoformat(reading['period_end']) - date.fromisoformat(reading['prior_period_end'])).days
    except (KeyError, ValueError):
        return False
    return bool(reading.get('counterparty') and reading['counterparty'] == reading.get('prior_counterparty')
                and reading.get('prior_balance') and reading['prior_balance'] == reading.get('prior_balance_as_restated')
                and 350 <= gap <= 380 and not reading.get('contradicted_by') and LOAN_BASIS & set(reading.get('prior_basis', '').split('+')))


def loan_verdict(reading, face_value):
    """'loan', 'unsplit' or 'none' for a reading: an item with no loan basis is a payable; a loan whose amount is not a
    period-end balance of the face or a note has no amount."""
    if reading['verdict'] == 'carried':
        if not carried_loan(reading):
            return 'none'
    elif reading['verdict'] == 'none' or not LOAN_BASIS & set(reading['basis'].split('+')):
        return 'none'
    if (reading['verdict'] not in ('loan', 'carried') or reading['amount_source'] not in BALANCE_SOURCES
            or (reading['amount_source'] == 'face' and D(reading['amount']) != face_value)):
        return 'unsplit'
    return 'loan'


def _interbank_lines():
    """{(accession, period_end, tag): amount} of face borrowings the note states are overnight interbank borrowings or repurchase
    agreements although the caption does not say so (rules/interbank_lines.csv, each quoted from the note: DCOM 'outstanding
    through the AFX', GABC 'Repurchase Agreements 52,905' inside 'FHLB Advances and Other Borrowings'), and the kinds taken out."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'interbank_lines.csv')
    out, kinds = collections.defaultdict(D), collections.defaultdict(set)
    if os.path.exists(p):
        with open(p) as fh:
            for r in csv.DictReader(fh):
                key = r['accession'], r['period_end'], r['tag']
                out[key] += D(r['amount'])
                kinds[key].add(r.get('excluded') or 'fed')
    return dict(out), dict(kinds)


INTERBANK_LINES, INTERBANK_KINDS = _interbank_lines()


def _lease_class():
    """{(accession, period_end or '', tag): 'finance' or 'operating'}: what the filing's own lease note calls the face line
    (rules/lease_class.csv, each quoted). It beats the XBRL element: a note calling the line a capital or finance lease makes it
    debt (BLTH Note 5), one listing it in the operating lease table takes it out (BCRX 'Lease financing obligation')."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'lease_class.csv')
    if not os.path.exists(p): return {}
    with open(p) as fh:
        return {(r['accession'], r['period_end'], r['tag']): r['class'] for r in csv.DictReader(fh)}


LEASE_CLASS = _lease_class()


INTANGIBLE_LEASE_LB = re.compile(r'(?i)\bintangible lease (liabilit|obligation)|\bbelow[- ]market leases?\b')


def _mixed_repo_lines():
    """{(accession, period_end, tag)} of borrowing lines the filing says hold a repurchase program beside other borrowings, with no
    exact amount for either (rules/mixed_repo_lines.csv, each quoted): the column is held (D05)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'mixed_repo_lines.csv')
    if not os.path.exists(p): return frozenset()
    with open(p) as fh:
        return frozenset((r['accession'], r['period_end'], r['tag']) for r in csv.DictReader(fh))


MIXED_REPO_LINES = _mixed_repo_lines()


MANDATORY_PREFERRED_LB = re.compile(r'(?i)mandatorily redeemable[\w \-,]*preferred|preferred[\w \-,]*subject to mandatory redemption')


VIE_ASSET_HEADER = re.compile(r'(?i)^(consolidated )?(variable interest entit\w+|vies?)\b[\w ()]*\bassets\b|^assets of (the )?consolidated (variable interest|investment|vie)')


def without_vie_asset_block(region):
    """A combined statement prints its consolidated VIEs' assets after total 'Assets' (Ambac 'Variable interest entity assets:' over
    'Loans, at fair value'): those are assets, never an unclaimed debt line."""
    out, inside = [], False
    for l in region:
        if VIE_ASSET_HEADER.search(l['lb']): inside = True; continue
        if inside and re.search(r'(?i)liabilit|equity', l['lb']): inside = False
        if not inside: out.append(l)
    return out


def vie_debt_in_gap(lines, a_ln, total_ln, nodes, values, dimensioned, col, total):
    """(tag, amount) of the VIE block's debt: the statement shows a VIE asset block, the filing states the claimed debt element for
    the consolidated VIEs alone, and the listed liabilities lines fall short of total liabilities by at least that amount (the VIE
    block repeats the element, so the line list carries it once)."""
    if total_ln is None or not total or not any(VIE_ASSET_HEADER.search(l['lb']) for l in lines if l['ln'] > a_ln): return []
    counted = {loc_: v for _, v, loc_, _ in nodes}   # a line counted by its members has no figure of its own
    listed = sum((counted.get(f"BS R{l['rep']}:{l['ln']}", values(l) or D(0)) for l in lines if a_ln < l['ln'] < total_ln and l['prole'] != 'totalLabel'), D(0))
    out = []
    for t, v, loc_, _ in nodes:
        if '[' in t: continue
        got = {x for _, seg, x in dimensioned.get((t, col), ()) if VIE_ONLY.match(seg)}
        if len(got) == 1 and 0 < (x := next(iter(got))) <= total - listed and x != v: out.append((t, x))
    return out


VIE_ONLY = re.compile(r'^(ConsolidatedEntities|VariableInterestEntitiesByClassificationOfEntity)=VariableInterestEntityPrimaryBeneficiary\w*;$')


CONTRA_DEBT_TAG = re.compile(r'^(DebtInstrumentUnamortizedDiscount\w*|DeferredFinanceCosts\w*|UnamortizedDebtIssuanceExpense)$')


def lease_class(accession, period_end, tag):
    return LEASE_CLASS.get((accession, period_end, tag)) or LEASE_CLASS.get((accession, '', tag))
# Dhairya 2026-12-27: overnight unsecured interbank borrowing is out of debt like fed funds, whatever the venue is called
INTERBANK_CAPTION = re.compile(r'(?i)^(federal funds purchased|overnight( unsecured)? (interbank|bank[- ]to[- ]bank) (borrowings?|funds)|'
                               r'(american financial exchange|afx)( \(afx\))?( overnight)? (borrowings?|funds))$')
# what a printed balance sheet caption says when the line is a borrowing
BORROWING_PRINT = re.compile(r'(?i)(debt|borrow|\bloans?\b|\bnotes?\b|credit (facilit|agreement|line)|lines? of credit|revolv|\badvances?\b|\bbonds?\b|'
                             r'debenture|commercial paper|financing|\bfunding\b|(finance|capital(ized)?) lease|lease financ|obligations? under (capital|finance)|'
                             r'mortgage|securiti[sz]ation|convertible|overdraft|warehouse|term (loan|facility)|\bfhlb\b|federal home loan|'
                             r'trust preferred|preferred securities|subordinated|secured|long[- ]term obligations|royalt|future (revenue|royalt)|securities due within|'
                             r'tower obligation|sale[- ]leaseback|revenue (participation|interest liabilit)|participations? sold|capital facility|collaterali[sz]ed|build[- ]to[- ]suit|'
                             r'leases?[\w \-]{0,30}financ|financial leases?)')
# under a borrowing header ('Long-term debt (Note 13)' over 'Automotive', 'Subordinated debt' over 'Principal amount $10,000') a
# row is a borrowing unless its own words name another kind of line
NOT_UNDER_DEBT_PRINT = re.compile(r'(?i)(liabilit|payable|accrued|deferred|revenue|insurance|receivable|deposit|equity|share|expense|asset|reserve|tax)')


# what a caption says when the line is something else. A caption in neither list says nothing either way: the column holds, a line
# is never dropped on a word the lists do not know
OTHER_LINE_PRINT = re.compile(r'(?i)(accrued|insurance|payables?\b|deferred|\brevenue\b|^other( long[- ]?term| non[- ]?current| current)?$|'
                              r'^(?!.*lease[\w ]{0,3}liabilit).*liabilit|lease and other)')


def printed_other(caption):
    return bool(OTHER_LINE_PRINT.search(' '.join(PARENS.sub(' ', NOTE_REF_LB.sub(' ', caption)).split()).strip(' :,*')))


def printed_borrowing(caption, header=''):
    lb = ' '.join(PARENS.sub(' ', NOTE_REF_LB.sub(' ', caption)).split()).strip(' :,-\u2013\u2014*')
    if BORROWING_PRINT.search(lb): return True
    return bool(BORROWING_PRINT.search(header) and not NOT_UNDER_DEBT_PRINT.search(lb))


# borrowing words a machine-read caption must itself carry (no header, no 'advance', 'obligation' or 'secured' on its own)
MACHINE_BORROWING = re.compile(r'(?i)\b(debts?|borrowings?|borrowed (funds|money)|loans?|notes?|bonds?|debentures?|credit (facilit\w+|agreements?|lines?)|lines? of credit|'
                               r'revolv\w+|commercial paper|mortgages?|(finance|capital(ized)?)\b[\w \-]{0,20}\bleases?|financ(e|ing) (obligations?|arrangements?|facilit\w+)|financings?|facilit(y|ies)|'
                               r'advances from (the )?(federal|fhlb)|fhlb\w*|federal home loan|long[- ]term obligations|securiti[sz]ation|warehouse)\b')
MACHINE_NOT_BORROWING = re.compile(r'(?i)^other (long[- ]?term|non[- ]?current) obligations$|\b(receivables?|allowance|loss(es)?|reserves?|commitments?|servicing|held for|'
                                   r'policy loans|performance bonds|asset retirement|^collateralized financings?$|fees?|tax(es)?|deferred|revenue|unearned|accrued interest|interest payable|deposits?|customers?|in advance)\b')
NOTE_REFERENCE = re.compile(r'\bNotes? ([A-Z]|\d+[A-Za-z]?)\b')   # 'Asset retirement obligations Note I'


NET_OF_COSTS_PRINT = re.compile(r'(?i)[,;]?\s*\bnet of\b[\w $.,%-]*\b(deferred|unamortized)\b[\w ]*\b(financing|issuance)\b.*$')


def machine_usable(caption):
    """True when a machine-read caption is a borrowing caption read on its own words, or the one line for both kinds of lease.
    A caption this does not know is unread: it never claims, drops or holds anything."""
    lb = ' '.join(NOTE_REFERENCE.sub(' ', PARENS.sub(' ', NOTE_REF_LB.sub(' ', caption))).split()).strip(' :,-\u2013\u2014*')
    if INTERBANK_CAPTION.match(lb) or MIXED_LEASE_PRINT.match(lb):
        return True
    # deferred financing costs netted off are a contra amount, not what the line is
    return bool(MACHINE_BORROWING.search(lb) and not MACHINE_NOT_BORROWING.search(NET_OF_COSTS_PRINT.sub('', lb)))


def printed_row(accession, tag, label, value):
    """The face row recorded for the line that prints `value` (else its first row, which then fails the figure check), or None
    (unread: the column holds). `label` is the XBRL label, never a substitute; the resolver's own tests replace this function to
    say what their synthetic filings print."""
    rows = PRINTED_CAPTION.get((accession, tag)) or []
    if isinstance(rows, dict): rows = [rows]
    if rows and rows[0].get('machine'):
        # a machine-read row is evidence only when it says borrowing and prints the line's own figure; anything else is unread
        rows = [r for r in rows if machine_usable(r['printed_caption']) and (value is None or carries(row_figures(r.get('face_row') or ''), value))]
    if value is None: return rows[0] if rows else None   # a member part: its line's row, not a row that happens to print the part
    return next((r for r in rows if carries(row_figures(r.get('face_row') or ''), value)), rows[0] if rows else None)


SCALES = (1, 1000, 1000000)


def carries(figures, value):
    """A printed figure equals the value at one scale, or is its rounding to the printed unit (never for a small figure: a per
    share 1.5 is not 1,500,000)."""
    want = abs(D(value))
    return bool(want) and any(f * s == want or (s > 1 and f >= 100 and abs(f * s - want) * 2 < s) for f in figures for s in SCALES)


def row_figures(face_row):
    out = []
    for cell in face_row.split(' | '):
        token = cell.replace('$', '').strip().rstrip(')').lstrip('(').strip()
        if PRINTED_NUMBER.match(token): out.append(D(token.replace(',', '')))
    return out


def prints_dash(face_row, column):
    """The row of a two-column balance sheet prints a dash in this column ('Financing lease liabilities | 38,689 | —')."""
    cells = [c.replace('$', '').strip() for c in face_row.split(' | ')[1:]]
    cells = [c for c in cells if c in DASHES or PRINTED_NUMBER.match(c.rstrip(')').lstrip('(').strip())]
    return len(cells) == 2 and column in ('own', 'comparative') and cells[column == 'comparative'] in DASHES


DASHES = ('—', '–', '-', '―')


def face_gate(nodes, accession, labels, by_segment=(), column=None):
    """ONE rule for every face claim (tag or caption): a face line counts only if its PRINTED caption is a borrowing caption,
    and each printed row counts once, at the figure it prints (EQIX FY2019 prints CapitalLeaseObligationsCurrent 77,844 on the
    row FinanceLeaseLiabilityCurrent 70,795 is also claimed for). A line whose caption is unread is kept, as main counts it.
    Returns (nodes kept, tags whose caption is unread, (tag, what is unclear), excluded interbank nodes)."""
    kept, unread, unclear, interbank, onrow = [], [], [], [], {}   # `kept` holds node ids; the nodes keep their order
    seen = set()
    split = {n[0].split('[')[0] for n in nodes if '[' in n[0]} | set(by_segment)
    for n in nodes:
        t, v, loc_, _ = n
        if not loc_.startswith('BS R') or t.startswith('-') or not v:
            kept.append(id(n)); continue
        base = t.split('[')[0]
        row = printed_row(accession, base, labels.get(base, ''), None if '[' in t else v)
        if row is None:
            unread.append(base)
            if (t, v) in seen:   # one balance claimed on two lines counts once: a departure from main, so the column holds
                continue
            seen.add((t, v)); kept.append(id(n)); continue
        caption = ' '.join(PARENS.sub(' ', row['printed_caption']).split()).strip(' :,*')
        if INTERBANK_CAPTION.match(caption):
            interbank.append(n); continue
        if not row.get('machine') and not printed_borrowing(row['printed_caption'], row.get('header') or ''):
            if not printed_other(row['printed_caption']): unclear.append((base, row['printed_caption']))
            continue
        # a member column or note part of the line, and the consolidated figure of a line printed only by segment (Ford), add up
        # to the printed figures rather than equal one of them
        if base in split: kept.append(id(n))
        else: onrow.setdefault(row['row'], []).append((n, row))
    for claims in onrow.values():
        # a stand-in row (tests) prints nothing to compare with
        figures = row_figures(claims[0][1].get('face_row') or '')
        printed = [n for n, _ in claims if not figures or carries(figures, n[1])]
        if len({n[1] for n in printed}) == 1:
            kept.append(id(printed[0]))
        elif not printed and prints_dash(claims[0][1].get('face_row') or '', column):
            continue   # the face prints a dash in this column: the tagged figure is not the line's (MRNA's ASC 842 adoption figure)
        else:
            unclear.append((claims[0][0][0], f"{claims[0][1]['printed_caption']}: the row does not print one figure for the claim"))
    kept = [n for n in nodes if id(n) in set(kept)]
    return kept, unread, unclear, interbank
# a liability for notes the company issued and owes their holders ('Payable to holders of structured notes', CIK 1848275). Dhairya
# 2026-12-27: follow the filer's own classification, never the label alone. It is debt only when a borrowings caption, a debt
# calculation or the filer's own debt total includes it; otherwise (there the holders bear the portfolio losses) it is held
HOLDERS_OF_NOTES_LB = re.compile(r'(?i)\bpayable to holders of [\w ]{0,30}notes\b')
# any borrowing word on a liability line: beside one that prints a figure, a printed dash elsewhere is not zero debt. Wider than
# BORROWING_WORD_LB (overdraft captions): notes, bonds, debentures, advances from. Read with the '(Note 14)' references stripped
DASH_BLOCKING_WORD_LB = re.compile(r'(?i)\b(debt|borrow\w*|loans?|notes?|credit (facility|line)|lines? of credit|advances from|bonds?|debentures?)\b')
DEBT_PARENT = re.compile(r'Debt|Borrowing|NotesPayable|NotesAndLoans')
MISUSED_DEBT_TAG = {'PrincipalAmountOutstandingOnLoansSecuritized'}   # X161: CPSS 'Securitization trust debt' 2,080,900 (filing 0001683168-17-000507, population audit 2026-12-21): the filer tags a face liability line with the securitized-loan principal element; the label states debt
NOTDEBT = re.compile(r'(?i)interest payable|accrued interest|operating lease|FairValue|DebtInstrumentCarryingAmount')
AFFIL = re.compile(r'^(DueToAffiliate\w*|DueToRelatedParties\w*|NotesPayableRelatedParties\w*|DueToOfficersOrStockholders\w*)$')
REPO = re.compile(r'^(FederalFundsPurchased\w*|SecuritiesSoldUnderAgreementsToRepurchase\w*|SecuritiesLoaned\w*)$')   # secured funding like deposits: never debt (Dhairya ruling 2026-11-14 d)
# Sales of future revenue are IN total_debt, badged with the line (doc 02, Dhairya ruling 2026-12-26; ASC 470-10; replaces the X208
# hold): royalty-sale, revenue-interest and royalty-financing liabilities. The line's label or element names it; a royalty the company
# owes as an expense, a royalty receivable or asset, or a line the filer books as deferred revenue (ASC 606) is not this.
# Only ASC 470-10 liabilities count (Dhairya ruling 2026-12-26): the filer accounts for the sale as debt and accrues imputed interest,
# so the line is worded as a liability, financing, obligation, debt or payable; a deferred gain on a royalty or stream sale is not
# debt (HYMC 'Deferred gain on sale of royalty', a perpetual royalty).
ROYALTY_SALE = re.compile(r'(?i)SaleOfFuture(Royalt|Revenue)|sales? of (the )?(future )?(royalt|revenues?\b)|revenue[- ]?interest[- ]?(financing|liabilit|purchase)|revenue participation right purchase|royalty[- ](interest[- ])?(financing|monetization)')
NOT_ROYALTY_SALE_LB = re.compile(r'(?i)\b(receivables?|assets?|accrued|royalties payable|interest (payable|expense)|expense)\b|^\W*((current|non-?current) (portion of )?)?deferred (\w+ )?(revenue|income)|deferred (\w+ )?gain|gain on (the )?sale')
ASC470_LB = re.compile(r'(?i)liabilit|financ|obligation|debt|borrow|payable')
SALE_WHY = 'sale of future revenue'
# A securitization the filer presents under the secured-borrowing element (KNX FY2020 'Accounts receivable securitization, current
# portion' 213,918): a secured borrowing in the filing's own words (other secured financings are IN). The element alone is not enough:
# banks also put repurchase-like secured borrowings under it.
SECURED_TRANSFER = re.compile(r'^TransfersAccountedForAsSecuredBorrowingsAssociatedLiabilit')



def secured_securitization(l):
    return bool(SECURED_TRANSFER.match(l['tag']) and re.search(r'(?i)securiti[sz]', l['lb']))


def royalty_sale_debt(lb, tag):
    return bool(ROYALTY_SALE.search(tag + ' ' + lb) and ASC470_LB.search(lb)) and not NOT_ROYALTY_SALE_LB.search(lb)
LABEL_DEBT = re.compile(r'(?i)\b(debt|borrowings|notes payable|commercial paper|term loans?|senior notes|bonds payable|finance lease|capital lease)\b')
# a label that names a debt word is a whole debt line ('Long-term debt and lease obligations', ABBV/CAT/BAX), never lease-only
DEBT_WORD_LB = re.compile(r'(?i)\b(debt|notes?|borrowings?|loans?)\b')
# 'Conversion feature derivative, notes payable' is the derivative split off the note, never the note (EMMA)
DERIVATIVE_PART_LB = re.compile(r'(?i)\b(conversion (feature|option)|embedded|bifurcated)\b[\w \-]{0,20}\bderivative|^\W*derivative')
# a footnote reference '(note 7)', '(Notes 7 and 9)' is not a debt word
NOTE_REF_LB = re.compile(r'(?i)\(\s*notes?\s*[\w.,\s&-]*\)')
OP_LEASE_LB = re.compile(r'(?i)\blease (liabilit(y|ies)|obligations?)\b')
FIN_LEASE_LB = re.compile(r'(?i)finance|financing|capital')
FIN_LEASE_FACT = re.compile(r'^(FinanceLease|CapitalLease)')
# D24 (Dhairya 2026-12-25 under delegation; founder perimeter 2026-11-04): a BS liability line whose label names a finance or capital lease
# or a financing obligation (build-to-suit 'Financing obligation, leased facility' CRM FY2018; 'Lease and other financing obligations'
# NEM FY2019) is debt, custom or us-gaap tag; a label that also names an operating lease is excluded and X160 still applies
FIN_OBL_LB = re.compile(r'(?i)\b(financ(e|ing)[- ]lease|capital[- ]lease|financing obligations?|build[- ]to[- ]suit)\b')
NOT_FIN_OBL_LB = re.compile(r'(?i)operating|\btotal\b|accrued|accounts payable|other (current |non-?current |long-term )?liabilit|interest|deferred|right[- ]of[- ]use')
D23_TOTALS = ('LongTermDebt', 'DebtInstrumentCarryingAmount', 'DebtLongtermAndShorttermCombinedAmount', 'LongTermDebtNoncurrent', 'ShortTermBorrowings')
LEASE_TAG = re.compile(r'(?i)lease')
# a maturity schedule or a fair-value / hedge figure is not the note's instrument list (WFC FY2015-17: LongTermDebt = maturities by
# year, and WFC keeps capital leases inside its debt-note total)
NOT_INSTRUMENT = re.compile(r'(?i)Maturit|Repayment|FairValue|Hedg|DueIn|DueAfter')


def d23_tie(arcs, col_vals, claimed):
    """D23 (Dhairya 2026-12-25 under delegation): the debt note's total ties EXACTLY to its listed components and none of them is a
    lease -> a note capital lease is outside that total. Evidence: a calc group of a debt total (D23_TOTALS) whose every child has an
    undimensioned value in the column, at least two children, no child a lease element or a claimed face node (the current/noncurrent
    split of the same total is not an instrument list), the children sum exactly to the total, and the
    total equals the claimed debt (sum of the claimed nodes) or one claimed node. Returns the flag text, or None."""
    for t in D23_TOTALS:
        tv = col_vals.get(t)
        if tv is None or t not in arcs: continue
        if tv != sum(claimed.values(), D(0)) and tv not in claimed.values(): continue
        for grp, ch in arcs[t].items():
            # the note's instrument list, not the face's current/noncurrent split of the same total (a claimed node as a child)
            if len(ch) < 2 or any(LEASE_TAG.search(c) or NOT_INSTRUMENT.search(c) or c in claimed for c, _ in ch) or any(c not in col_vals for c, _ in ch): continue
            if sum((col_vals[c] * w for c, w in ch), D(0)) == tv:
                return f"D23 tie: {t} {tv} = " + ' + '.join(f'{c} {col_vals[c]}' for c, _ in ch) + ' (calc group ' + str(grp) + ', no lease component)'
    return None
# X239, class A of the 2026-12-26 sample (10 of 15 wrong): a us-gaap element outside DEBT on a liability line the filer itself labels a borrowing
# ('Senior Notes, net' SeniorLongTermNotes, 'Term loans, net' MediumtermNotesNoncurrent, 'Loans and notes payable' NotesAndLoansPayable,
# 'Non-recourse debt' NonRecourseDebt, 'Securitized debt obligations' BeneficialInterest). The statement's own label decides, not the
# element. Totals, capitalization captions, interest, derivatives and netted-off issuance costs are not borrowings.
FACE_BORROWING_LB = re.compile(r'(?i)\b(debt|borrowings?|notes? payable|loans? payable|commercial paper|term loans?|senior notes|bonds payable|subordinated (notes|debentures))\b')
LABEL_NOISE = re.compile(r'(?i)\([^)]*\)|,?\s*(net of|less)\b[^,;]*\b(discounts?|premiums?|costs?|fees|portion|maturities)\b')
NOT_BORROWING_LB = re.compile(r'(?i)\b(total|equity|capitali[sz]ation|interest|accrued|derivatives?|swaps?|hedg\w*|receivable|deferred|issuance|extinguishment|doubtful|bad debt|'
                              r'not yet purchased|securities sold|guarantee\w*|commitments?|conversion|warrants?|operating|deposits?|held for sale)\b')
NOT_BORROWING_TAG = re.compile(r'^(AccountsPayable|Accrued|OtherAccrued|OtherLiabilities|Liabilities|Deferred|ContractWithCustomer|Employee|Taxes|Dividends|Interest|AssetRetirement|Derivative|'
                               r'CommitmentsAndContingencies|MinorityInterest|OperatingLease|OffBalanceSheet|Capitalization)|Equity|Receivable|FairValue|Issuance|Securities(Loaned|Sold)|ComprehensiveIncome|DebtSecurities|AvailableForSale|HeldToMaturity|Unamortized|Discount')


def face_borrowing(l):
    """A us-gaap liability line whose own label names a borrowing (the element is outside DEBT)."""
    lb = LABEL_NOISE.sub(' ', l['lb'])
    return bool(not l['custom'] and FACE_BORROWING_LB.search(lb) and not NOT_BORROWING_LB.search(lb) and not NOT_BORROWING_TAG.search(l['tag'])
                and not AFFIL.match(l['tag']) and not REPO.match(l['tag']))


BY_LABEL = 'face liability line the filing labels a borrowing'
BY_PLACE = 'face liability line captioned a borrowing, whatever its element'
BY_TAXONOMY = 'face liability line whose element the FASB calculation linkbase sums into a debt total'


def _taxonomy_debt():
    """X239, the calc-tree half: us-gaap elements that roll up into a debt element (DEBT) on a balance sheet in the FASB calculation
    linkbases (data-team/tags/taxonomy/calc.csv, built from the taxonomy files). The filer's caption may name no debt word and its own
    calc only 'Liabilities' (IONS 'Long-term obligations' LongTermLoansFromBank -> LongTermLoansPayable)."""
    up = collections.defaultdict(set)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'taxonomy', 'calc.csv')
    with open(path) as fh:
        for r in csv.DictReader(fh):
            if r['role'].startswith('StatementOfFinancialPosition') and r['weight'] == '1': up[r['child']].add(r['parent'])
    def debt(c, seen):
        return any(DEBT.match(p) or (p not in seen and debt(p, seen | {p})) for p in up.get(c, ()))
    return frozenset(c for c in up if debt(c, {c}))


TAXONOMY_DEBT = _taxonomy_debt()


def rollup_borrowing(l):
    """A us-gaap liability line the taxonomy sums into a debt total, whatever its caption; the same exclusions as face_borrowing.
    Overdraft lines are not decided here: overdraft_kind takes them first (ruling 2026-12-26)."""
    return bool(not l['custom'] and l['tag'] in TAXONOMY_DEBT and not re.search(r'(?i)overdraft', l['tag'] + ' ' + l['lb']) and not NOT_BORROWING_LB.search(LABEL_NOISE.sub(' ', l['lb']))
                and not NOT_BORROWING_TAG.search(l['tag']) and not AFFIL.match(l['tag']) and not REPO.match(l['tag']))


# X238 (doc 02, Dhairya ruling 2026-12-26): consolidated VIE and securitization non-recourse debt is IN total_debt, with a badge
# naming the line. The line's own label (parentheticals dropped: '(includes VIE $x)' is not a VIE line) names a VIE, securitization,
# CLO, consolidated fund or non-recourse AND a borrowing; it is claimed even where the element says fair value (NREF 'Bonds payable
# held in variable interest entities, at fair value') or the custom line reads 'interest' ('variable interest entities').
VIE_LB = re.compile(r'(?i)(variable[- ]interest entit|\bVIEs?\b|non-?recourse|securiti[sz]|collaterali[sz]\w+ (loan|debt) obligation|\bCLOs?\b|consolidated funds?\b|consolidated investment (products?|entit)|'
                    r'\b(debt|notes|borrowings) of (consolidated )?CIPs?\b|\bCIPs? (debt|notes|borrowings)\b)')
VIE_NOUN_LB = re.compile(r'(?i)\b(debt|bonds?|notes|notes? payable|borrowings?|financing|facilit(y|ies)|(loan|debt|securiti[sz]ation|senior) obligations?)\b')
NOT_VIE_DEBT_LB = re.compile(r'(?i)\b(total|equity|accrued|accounts payable|deferred|derivatives?|swaps?|hedg\w*|receivables?|assets|interest (payable|expense)|servic\w*|regulatory|'
                             r'held for sale|other (current |non-?current |long-term )?liabilit\w*|of which|included (in|above)|fair value of|commitments?|guarantee\w*|warrants?|allowance|reserves?|deposits?)\b')
PARENS = re.compile(r'\([^)]*\)')


def vie_debt(lb):
    """The label of a balance-sheet line that is consolidated VIE or securitization non-recourse borrowing."""
    lb = NET_OF_DEBT_COSTS.sub(' ', PARENS.sub(' ', lb))
    return bool(VIE_LB.search(lb) and VIE_NOUN_LB.search(lb) and not NOT_VIE_DEBT_LB.search(lb))


# X238: a debt line the face tags only with members may carry a plain label ('Long-term debt', AMP FY2021: 2,832 excluding VIEs + 2,164
# of consolidated investment entities): the member of the part says it is VIE debt, so the part is named in the badge.
VIE_PART = re.compile(r'=(?!\w*(?:Excluding|Non(?:Variable|Consolidated)))\w*(?:VariableInterestEntit|ConsolidatedInvestmentEntit)\w*\]')


VIE_WORD = re.compile(r'(?i)variable[- ]interest entit|\bVIEs?\b')
PAREN_NIL = re.compile(r'(?i)^(nil|zero|none|[-\u2013\u2014]+|\$ ?0(\.0+)?|0(\.0+)?)$')


def vie_parenthetical(lb, kind):
    """The line's parenthetical discloses the VIE part of it ('($624 and $396 related to Altus VIE)', APA): True unless the amount it states
    for this column (own first, comparative second) is nil."""
    for text in re.findall(r'\(([^()]*)\)', lb):
        if not VIE_WORD.search(text) or re.search(r'(?i)exclud|other than', text): continue
        amounts = re.findall(r'(?i)\$ ?[\d,.]+|\bnil\b|\bzero\b|\bnone\b|[\u2013\u2014]', text)
        i = 0 if kind == 'own' else 1
        if len(amounts) <= i or not PAREN_NIL.match(amounts[i]): return True
    return False


def badge_name(lb, part_tag, kind='own'):
    """The name a claimed node carries in the badge, else None: its line is VIE, build-to-suit / sale-leaseback, sale-of-future-revenue or
    related-party debt by its label, or the part of the line sits under a variable-interest-entity or related-party member."""
    if vie_debt(lb) or bts_slb_debt(lb) or royalty_sale_debt(lb, part_tag.split('[')[0]):
        return lb
    if VIE_PART.search(part_tag):
        return lb.rstrip(' :,') + ' of consolidated variable interest entities'
    if vie_parenthetical(lb, kind):
        return 'VIE portion of ' + PARENS.sub(' ', lb).strip(' :,')
    return lb if related_party_debt(lb, part_tag) else None


def vie_badge(labels):
    """The resolver flag that badges a total holding VIE / securitization, build-to-suit / failed sale-leaseback or related-party lines (metrics/registry.badge_for reads it)."""
    names = list(dict.fromkeys(' '.join(PARENS.sub(' ', x).split()).rstrip(' :,') for x in labels))
    return 'perimeter:includes ' + ' + '.join(names).replace('%', '%25').replace(';', '%3B').replace(',', '%2C')


# Build-to-suit and failed sale-leaseback financing obligations are IN total_debt, badged with the line (doc 02, Dhairya ruling
# 2026-12-26). The label decides, so X160 must not read 'Build-to-suit lease liability' (ILMN 222.7M) as an operating lease.
BTS_SLB_LB = re.compile(r'(?i)build[- ]to[- ]suit|sale[- ](and[- ])?lease[- ]?back|financing obligations?')


def bts_slb_debt(lb):
    return bool(BTS_SLB_LB.search(lb)) and not NOT_FIN_OBL_LB.search(lb) or failed_sale_financing(lb)


# Dhairya 2026-12-27: a failed sale of ANY asset accounted for as a financing is a financing obligation, IN total_debt and badged with
# the line (VICI FY2017 'Deferred financing liability' 73,600: the failed sale of land). Not securities or client financing, supplier
# finance, or a cost, fee or interest line
FINANCING_LIABILITY_LB = re.compile(r'(?i)\bfinancing liabilit(y|ies)\b')
NOT_FINANCING_LIABILITY_LB = re.compile(r'(?i)operating|\btotal\b|accrued|accounts payable|other (current |non-?current |long-term )?liabilit|interest|'
                                        r'securit|repurchase|client|customer|supplier|supply chain|vendor|cost|fee|right[- ]of[- ]use')


def failed_sale_financing(lb):
    lb = NOTE_REF_LB.sub(' ', lb)
    return bool(FINANCING_LIABILITY_LB.search(lb)) and not NOT_FINANCING_LIABILITY_LB.search(lb)


# X239 (doc 02 perimeter; Dhairya ruling 2026-12-26): a related-party note or loan is debt whether or not it bears interest, SPAC sponsor
# promissory notes and working-capital loans included (GIX 'Related party loan' 100,000; HCIC 'Promissory note - related party' 16,000,
# both non-interest-bearing sponsor notes). Related-party trade payables, accruals and due-to balances with no note or loan stay out. The
# line's own label decides, whatever the element; the total is badged with the line.
RELATED_NOTE_LB = re.compile(r'(?i)\b(notes?|loans?)\b')
PAYABLE_CAPTION_LB = re.compile(r'(?i)\b(payables?|due to|advances?|owed to)\b')
NOT_PAYABLE_CAPTION_LB = re.compile(r'(?i)\b(notes?|loans?|borrowings?|debts?|receivables?|due from|advances to|interest|dividends?|income tax\w*)\b')


def related_payable(l):
    """A related-party line captioned as a payable or an advance: a loan inside it is read from the note (Dhairya 2026-12-27)."""
    lb = FOOTNOTE_LB.sub(' ', NOTE_REF_LB.sub(' ', l['lb']))
    return bool(RELATED_PARTY_LB.search(lb) and PAYABLE_CAPTION_LB.search(lb) and not NOT_PAYABLE_CAPTION_LB.search(lb))


# a face caption that does not say borrowing: payables, amounts due, advances, accrued and other liabilities (Dhairya 2026-12-27:
# a loan inside ANY such line counts, on the same wording test)
NONBORROWING_CAPTION = re.compile(r'(?i)(\bpayables?\b|\bdue to\b|\badvances?\b|\bowed to\b|\bliabilit\w+ (from|to|due to) (a )?related|\baccrued\b|\bother\b[\w ,\-]*\bliabilit|^\W*other long[- ]term\W*$)')
NAMES_BORROWING = re.compile(r'(?i)\b(notes?|loans?|borrowings?|debts?|bonds?|debentures?|mortgages?|financ\w*|leases?|commercial paper|credit|facilit\w+|'
                             r'securiti\w+|warehouse|fhlb\w*|federal home loan|subordinated|repurchase|royalt\w+)\b')
ACQUISITION_PAYABLE = re.compile(r'(?i)\bpayables?\b.*\b(acquisition|acuiqisition|seller|purchase|consideration)\b|\b(acquisition|seller|purchase|consideration)\b.*\bpayables?\b')


def nonborrowing_caption(accession, line, value):
    """The line's printed caption (its label when unread) is a payable or other-liability caption that names no borrowing."""
    row = printed_row(accession, line['tag'], line['lb'], value)
    caption = ' '.join(PARENS.sub(' ', NOTE_REF_LB.sub(' ', row['printed_caption'] if row else line['lb'])).split()).strip(' :,*')
    return bool(NONBORROWING_CAPTION.search(caption) and not NAMES_BORROWING.search(caption))


# a custom line claimed only because of the header above it: these are not borrowings whatever the header says (NDRA 'Warrant Liability'
# under 'Long Term Debt')
NOT_DEBT_UNDER_HEADER_LB = re.compile(r'(?i)\b(warrants?|derivatives?|stock|shares?|earn[- ]?outs?|contingent consideration)\b(?!.*\b(notes?|loans?|borrowings?|debentures?)\b)')
RELATED_PARTY_LB = re.compile(r'(?i)(?<!non)(?<!non-)\b(related[- ]part(y|ies)|affiliates?|stockholders?|shareholders?|officers?|directors?|sponsors?|founders?)\b')
NOT_RELATED_NOTE_LB = re.compile(r'(?i)\b((note|loan) fees?|fees? payable|receivables?|due from|accounts payable|accrued|interest (payable|expense|due|on)|operating|deferred|derivatives?|warrants?|commitments?|guarantee\w*)\b')
NOT_RELATED_NOTE_TAG = re.compile(r'InterestPayable|Accrued|Receivable|AccountsPayable|OperatingLease')
FOOTNOTE_LB = re.compile(r'(?i)\b(see )?notes? \d+\w*')   # 'Due to related party - see Note 4' names a footnote, not a note


def related_note(l):
    """A liability line whose label names a note or loan of a related party."""
    lb = FOOTNOTE_LB.sub(' ', NOTE_REF_LB.sub(' ', l['lb']))
    return bool(RELATED_NOTE_LB.search(lb) and RELATED_PARTY_LB.search(lb) and not NOT_RELATED_NOTE_LB.search(lb)
                and not NOT_RELATED_NOTE_TAG.search(l['tag']))


def related_party_debt(lb, part_tag):
    """A claimed debt node that is related-party: its line label says so, or its value sits under a related-party member."""
    lb = re.sub(r'(?i)\((includ|net of)[^)]*\)', ' ', NOTE_REF_LB.sub(' ', lb))
    return bool(RELATED_PARTY_LB.search(lb) or re.search(r'=(?!\w*Non)\w*RelatedPart', part_tag))


def perimeter_flags(flags):
    """The perimeter badge flags of a row: they travel with the column a later step takes the value from (resolve_all)."""
    return [x.strip() for x in (flags or '').split(';') if x.strip().startswith('perimeter:includes ')]


# A total holding a sale-of-future-revenue liability was never served before 2026-12-26 (X208 held it), so it is served only when
# the face leaves no debt line out; else the cell is held, never served short. A left-out line is debt-captioned by STRUCTURE (its element
# is a debt element or rolls up into one in the FASB calc linkbase, or the filing's own calc sums it into a debt element) or by its
# caption: a debt noun still standing after the phrases that only qualify something else are taken out.
DEBT_NOUN = re.compile(r'(?i)\b(debts?|debentures?|notes?|loans?|borrowings?|bonds?|mortgages?|convertibles?|financings?|credit (facilit(y|ies)|agreements?|lines?)|lines? of credit)\b')
NOT_DEBT_PHRASE = re.compile(r'(?i)\b(see )?notes? \d+([, and]+\d+)*\b|\boperating leases?( (liabilit(y|ies)|obligations?))?|\b(accrued )?interest( payable)?\b|'
                             r'\baccrued (expenses|liabilities|compensation)\b|\bdeferred (financing costs?|income taxes|tax(es)?( liabilit(y|ies))?|revenue|rent|compensation|gains?)\b|'
                             r'\b(derivative|warrant)s?( (liabilit(y|ies)|instruments?))?|\b(convertible )?(redeemable )?preferred (stock|shares|units)\b|'
                             r'\b(notes?|loans?) receivable\b|\b(debt )?issuance costs?\b')
FINANCE_LEASE_LINE = re.compile(r'(?i)OperatingAndFinanceLease|FinanceAndOperatingLease|FinanceLease|CapitalLease|(finance|capital|financing) lease')


def debt_captioned(l, parents):
    """Is this unclaimed balance-sheet line debt by element, calc position or caption."""
    if REPO.match(l['tag']) or overdraft_kind(l) == 'book': return False
    # a line that IS interest, or an operating lease line naming no debt, is not debt whatever sums it (some FASB calc roles sum
    # OperatingLeaseLiability into debt totals)
    if re.match(r'(?i)\W*(accrued )?interest\b', l['lb']) or re.search(r'InterestPayable|AccruedInterest', l['tag']): return False
    lb = NOT_DEBT_PHRASE.sub(' ', LABEL_NOISE.sub(' ', l['lb']))
    named = bool(DEBT_NOUN.search(lb)) and not re.match(r'(?i)\W*total\b', lb)
    if re.search(r'OperatingLease(?!AndFinance)', l['tag']) or re.search(r'(?i)\boperating lease', l['lb']): return named
    if DEBT.match(l['tag']) and not NOTDEBT.search(l['tag'] + ' ' + l['lb']): return True
    return named or rollup_borrowing(l) or any(DEBT.match(p) for p in parents.get(l['tag'], ()))


def descendants(arcs, tags, onbs):
    """The calc descendants of the claimed face lines: already inside the total."""
    seen, todo = set(), list(tags)
    while todo:
        for c, _ in (children(arcs, todo.pop(), onbs) or []):
            if c not in seen: seen.add(c); todo.append(c)
    return seen


def debt_lines_left_out(lines, value_of, nodes, hidden, parents):
    """Labels of the unclaimed liability lines that are debt (debt_captioned), or a finance lease beside none in the total.
    `lines` are the liability lines not considered by any claim; a line with no value counts when it may be hidden (not a printed dash)."""
    has_lease = any('Lease' in t for t, *_ in nodes)
    out = []
    for l in lines:
        v = value_of(l)
        if l['tag'].endswith(('Abstract', 'Member')) or v == 0 or (v is None and not hidden(l)): continue
        if not has_lease and FINANCE_LEASE_LINE.search(l['tag'] + ' ' + l['lb']): out.append(l['lb'])
        elif debt_captioned(l, parents): out.append(l['lb'])
    return out


# 1. A liability line for a royalty financing or a sale of future royalties / revenue that no claim takes holds the column, whether or not
# another royalty line is in the total ('Sale of future royalties, net' has no liability word). 'Royalties payable' and accrued royalties
# are ordinary payables: out, not held. Deferred revenue / gain is not a sale liability.
ROYALTY_NAMED = re.compile(r'(?i)sales? of (\w+ )?(future )?(royalt|revenue)|future (royalt|revenue|sales)|royalt\w*[- ](interest[- ])?(financing|monetization|purchase)|'
                           r'financing\b[^,;]*\broyalt|revenue[- ](interest|participation)|royalty interest (liabilit|obligation)|SaleOfFuture(Royalt|Revenue)|RoyaltyFinancing')
NOT_ROYALTY_HELD = re.compile(r'(?i)deferred (\w+ )?(revenue|income|gain)|deferredrevenue|deferredincome|unearned|contract (with customer )?liabilit|gain on|receivable|'
                              r'\bassets?\b|accrued|accountspayable|royalt(y|ies) payable|payable\W+royalt|expense|interest payable')


def royalty_lines_left_out(lines, value_of, hidden):
    out = []
    for l in lines:
        v = value_of(l)
        if l['tag'].endswith(('Abstract', 'Member')) or v == 0 or (v is None and not hidden(l)) or REPO.match(l['tag']): continue
        text = l['tag'] + ' ' + l['lb']
        if (ROYALTY_NAMED.search(l['lb']) or ROYALTY_NAMED.search(l['tag'])) and not NOT_ROYALTY_HELD.search(text): out.append(l['lb'])
    return out


# Overdrafts (doc 02, Dhairya ruling 2026-12-26; US Foods filing check .runs/2026-12-26-usfd-overdraft.md). The BankOverdrafts element is
# NOT proof of bank borrowing (US Foods tags outstanding checks with it). OUT, a payable: the line's caption or element names a book or
# cash overdraft or checks outstanding, or the filing's cash flow statement groups it with accounts payable. IN, no badge: the filing names a
# bank facility or borrowing for the line ('bank overdraft', 'revolving credit facility and overdrafts'). Anything else is held
# overdraft_type_unknown, never guessed. A payables line that mentions an overdraft stays a payables line. Note text is not in the extract.
OVERDRAFT = re.compile(r'(?i)overdraft|outstanding checks|checks ?outstanding|checks ((issued|written|drawn)[^,;]*)?in excess')
BOOK_OVERDRAFT = re.compile(r'(?i)(book|cash) ?overdraft|outstanding checks|checks ?outstanding|checks ((issued|written|drawn)[^,;]*)?in excess')
BANK_OVERDRAFT_LB = re.compile(r'(?i)\bbank overdrafts?\b')
BORROWING_WORD_LB = re.compile(r'(?i)\b(borrowings?|loans?|debt|notes? payable|credit (facility|line)|lines? of credit)\b')


# Note total beside the face (uniQure FY2025: face 'Liability from royalty financing agreement' 473,199; the note's balance 478,722
# 'includes $5.5 million presented as Accrued expenses'). The royalty liability's own total comes from the same filing and date: a
# single-member fact of the claimed line's element (or its Current/Noncurrent family), or the family total. Only an element that names the
# royalty / future revenue is read, never a generic one (ContractWithCustomerLiability holds real deferred revenue).
ROYALTY_ELEMENT = re.compile(r'(?i)royalt|future(revenue|sales)|revenue(interest|participation)|salesoffuture|saleoffuture')
ACCRUED_ELEMENT = re.compile(r'Accrued|OtherLiabilit|OtherAccountsPayable|AccountsPayable')
NOT_NOTE_AXIS = re.compile(r'FairValue|Measurement|Restatement|Adjustment|Scenario|Range')
FAMILY = re.compile(r'(Noncurrent|NonCurrent|Current)$')


def royalty_note_excess(tags, face_total, vals, members, col):
    """(note total above the face, the accrued/other element that carries the difference or None) for the claimed royalty line elements
    `tags` whose face values sum to `face_total`; None when the filing states nothing larger."""
    family = {FAMILY.sub('', t) for t in tags if ROYALTY_ELEMENT.search(t)}
    if not family: return None
    seen = [v for t, v in vals.items() if t in family and t not in tags]   # the family total, printed in the note
    for (t, d), axes in members.items():
        if d != col or FAMILY.sub('', t) not in family: continue
        for axis, ms in axes.items():
            if NOT_NOTE_AXIS.search(axis): continue
            seen += list(ms.values()) + [sum(ms.values())]
    bigger = sorted({v for v in seen if v > face_total})
    for total in bigger:
        rest = total - face_total
        where = next((t for t, v in sorted(vals.items()) if ACCRUED_ELEMENT.search(t) and v == rest), None)
        if where: return total, where
    return (bigger[0], None) if bigger else None


def overdraft_in_payables(cf_lines):
    """The filing's cash flow statement moves its overdraft / outstanding checks together with accounts payable."""
    return any(OVERDRAFT.search(x['tag'] + ' ' + x['lb']) and re.search(r'(?i)accounts ?payable', x['tag'] + ' ' + x['lb']) for x in cf_lines)


def overdraft_kind(l, in_payables=False):
    """'bank', 'book' or 'unknown' for a balance-sheet overdraft line, None for a line that is not one."""
    lb = PARENS.sub(' ', l['lb'])
    if not OVERDRAFT.search(l['tag'] + ' ' + lb) or re.search(r'AccountsPayable', l['tag']) or re.search(r'(?i)\b(accounts|trade) payables?\b', lb): return None
    borrowing = BORROWING_WORD_LB.search(lb)
    if BOOK_OVERDRAFT.search(l['tag'] + ' ' + lb) or in_payables:   # doc 02 step 1: OUT
        return 'unknown' if borrowing else 'book'                    # one line holding a borrowing and checks cannot be split: held, never short
    return 'bank' if borrowing or BANK_OVERDRAFT_LB.search(lb) else 'unknown'   # step 2: a named bank facility or borrowing; step 3


# X270 (CIK 1848275 'Payable to customers - a related party', tagged NotesPayableCurrent): the element alone is not the filer's
# classification. A face balance that the filer's own cash flow statement carries, under the same caption, as an operating
# payable is a payable (doc 02 l.235), when neither statement words it as a borrowing.
BORROWING_CAPTION = re.compile(r'(?i)debt|borrow|loan|note|advance|bond|debenture|credit|floor|financ|commercial ?paper|overdraft|securit|obligation|lease')


def caption_key(lb):
    """A line caption reduced to its words, so the balance and its cash flow change compare ('Payables to customers related party')."""
    words = re.sub(r'[^a-z0-9]+', ' ', lb.lower()).split()
    return tuple(w.rstrip('s') for w in words if w not in ('a', 'an', 'the', 'in', 'of', 'increase', 'decrease', 'change', 'changes'))


def operating_payable(l, cf_lines):
    """True when the cash flow statement moves this face balance in operating activities as a payable."""
    end = next((x['ln'] for x in cf_lines if x['tag'].startswith('NetCashProvidedByUsedInOperatingActivities') and not x['tag'].endswith('Abstract')), None)
    if end is None or BORROWING_CAPTION.search(l['lb']): return False
    key = caption_key(l['lb'])
    return any(x['ln'] < end and x['tag'].startswith('IncreaseDecreaseIn') and 'Payable' in x['tag']
               and not BORROWING_CAPTION.search(x['tag'] + ' ' + x['lb']) and caption_key(x['lb']) == key for x in cf_lines)


def current_by_label(nodes):
    """A node claimed by its label (face_borrowing) that is a current debt line, by its element or its own words."""
    return any(why.startswith((BY_LABEL, BY_TAXONOMY)) and (re.search(r'Current(?!And)', t) and 'Noncurrent' not in t
               or re.search(r'(?i)(?<!non)(?<!non-)\bcurrent\b|short.term', why) and not re.search(r'(?i)non-?current|(net of|less|excluding) current', why))
               for t, _, _, why in nodes)


def operating_lease_line(lb, facts):
    """X160 (BKTI 2022, population audit 2026-12-21): a face line labelled as a lease liability that names neither finance nor capital, in a
    filing with no finance/capital lease fact in the column, is the operating lease liability; operating leases are not debt (doc 02 perimeter:
    debt includes finance and capital leases only), whatever debt-role tag the filer put on it (OtherShortTermBorrowings,
    LongTermDebtAndCapitalLeaseObligations). A finance/capital lease fact in the column keeps the line (it may hold them)."""
    return bool(OP_LEASE_LB.search(lb)) and not FIN_LEASE_LB.search(lb) and not bts_slb_debt(lb) and not DEBT_WORD_LB.search(NOTE_REF_LB.sub(' ', lb)) and not any(FIN_LEASE_FACT.match(t) for t in facts)
# Other secured financings are IN: Comcast FY2019 face 'Collateralized obligation' 5,166M is a bank term loan secured by collateral
# (Dhairya ruling 2026-12-26). The caption alone is the line; no debt word stands in it.
SECURED_OBLIGATION_LB = re.compile(r'(?i)^\W*collaterali[sz]ed obligations?\W*(\([^)]*\)\W*)?$')
# a custom debt-element 'Loans payable' line is a borrowing even below the equity captions of a capitalization-first utility sheet
# (WTRG FY2019/FY2024: the 364-day revolving credit agreements)
# a filer's own liability line naming convertible notes ('Convertible notes, net', Cytokinetics ConvertibleNotesNet)
CONVERTIBLE_LB = re.compile(r'(?i)\bconvertible (senior |subordinated |promissory )?(notes?|debentures?)\b')


def custom_convertible(l):
    lb = LABEL_NOISE.sub(' ', l['lb'])
    return bool(CONVERTIBLE_LB.search(lb) and not NOT_BORROWING_LB.search(lb) and not NOT_BORROWING_TAG.search(l['tag'])
                and not AFFIL.match(l['tag']) and not REPO.match(l['tag']))


# X270 (MannKind 'Midcap credit facility - long term'): a filer's own balance line whose caption is a credit facility or line of
# credit, ending there but for its current / long-term words, is the drawn balance. Fees, letters or interest on one are not.
FACILITY_LB = re.compile(r'(?i)\b(credit facilit(y|ies)|lines? of credit)\b( payable| borrowings)?[\s,\-\u2013\u2014]*((current|non[- ]?current|long[- ]?term)( portion)?)?[\s,]*(net)?\s*$')


FACILITY_WHY = 'custom line, a credit facility balance'
UNCLAIMED_BORROWING_LB = re.compile(r'(?i)\b(debt|borrow\w*|loans?|notes?|bonds?|debentures?|credit (facility|line)|lines? of credit|advances from)\b')


def custom_facility(l):
    lb = NOTE_REF_LB.sub(' ', LABEL_NOISE.sub(' ', l['lb']))
    return bool(FACILITY_LB.search(lb) and not NOT_BORROWING_LB.search(lb) and not re.search(r'(?i)\bfees?\b|letters?', lb)
                and not NOT_BORROWING_TAG.search(l['tag']) and not AFFIL.match(l['tag']) and not REPO.match(l['tag']))


OPERATING_LEASE_ELEMENT = re.compile(r'^OperatingLeaseLiabilit(y|ies)(Current|Noncurrent)?$')
NAMES_FINANCE_LEASE = re.compile(r'(?i)\b(financ\w*|capital)\b')
OPERATING_AS_FINANCE = 'operating_lease_element_labelled_finance'


def operating_element_lines(region, vals, period):
    """{line number: 'operating' or 'unknown'} for the lines on the us-gaap operating lease liability element whose label names a
    finance or capital lease. One rule for the class: the filing's own facts decide, never the label.
    operating: the filing states a finance lease total the line is not part of (QLYS: total 858 beside a 6,826 line), or its
    operating right-of-use asset equals the sum of the operating element lines (STERIS 155.2 = 35.8 + 119.6 million).
    finance: the line is part of the stated finance lease total. unknown: neither is stated, and the column is held."""
    ops = [l for l in region if not l['custom'] and OPERATING_LEASE_ELEMENT.match(l['tag']) and l['val']]
    named = [l for l in ops if NAMES_FINANCE_LEASE.search(l['lb'])]
    if not named:
        return {}
    fact = {x[0]: D(x[3]) for x in (r.split('|') for r in ((vals or {}).get('vals') or '').split('~')) if len(x) == 4 and x[2] == period}
    total = fact.get('FinanceLeaseLiability')
    on_face = sum((l['val'] for l in region if l['tag'].startswith('FinanceLeaseLiabilit') and l['val']), D(0))
    rou = fact.get('OperatingLeaseRightOfUseAsset')
    rou_ties = bool(rou) and abs(rou - sum(l['val'] for l in ops)) <= rou / 50
    out = {}
    for l in named:
        if total is not None and on_face + l['val'] == total:
            continue
        out[l['ln']] = 'operating' if total is not None or rou_ties else 'unknown'
    return out


PV_MINIMUM_PAYMENTS = 'CapitalLeasesFutureMinimumPaymentsPresentValueOfNetMinimumPayments'
LEASE_TOTAL_NOT_STATED = 'finance_lease_total_not_stated'   # doc 02 finance lease row (c)
LOANS_PAYABLE_LB = re.compile(r'(?i)\bloans? payable\b')
# a loan that pays insurance premiums is a borrowing (TGL 'Insurance loan' 38,371 thousand)
PREMIUM_LOAN_LB = re.compile(r'(?i)\b(insurance (premium )?(finance |financing )?loans?|premium finance (loans?|notes?)|insurance premium financing)\b(?!.*receivable)')
# 'Debt and other liabilities of CIP' (IVZ FY2024/25): only the debt part is IN, from the note's split for the same filing and date;
# the whole line is never claimed; unsplit is held cip_combined_line_unsplit (doc 02, Dhairya ruling 2026-12-26).
CIP_COMBINED_LB = re.compile(r'(?i)\bdebt\b[^,;]*\band other liabilit\w*[^,;]*\b(CIPs?\b|consolidated investment|consolidated variable|VIEs?\b|variable[- ]interest)')
CIP_SPLIT_SEGMENTS = re.compile(r'^ConsolidatedEntities=\w*VariableInterestEntit\w*PrimaryBeneficiary;$')


# X265 (placement of printed debt lines, verifier 0f9d0a165): the filing's structure places the line.
# 'Related-party convertible notes and accrued interest' (ImmunityBio) is a note line carrying its interest, not an interest line.
NOTE_WITH_INTEREST = re.compile(r'(?i)(\b(?:notes?|loans?|debt|borrowings?)\b[^,;]*?)\s+and accrued interest(?: payable)?\b')
# a debt line the balance sheet carries at fair value ('Debt, at fair value' Apollo; '10% senior secured notes - at fair value' CBL;
# 'Related-party convertible note payable, at fair value' ImmunityBio) is the carried amount, not a fair-value disclosure
AT_FAIR_VALUE_LB = re.compile(r'(?i)\bat fair value\b')
FAIR_VALUE_DEBT_NOUN = re.compile(r'(?i)\b(debt|debentures|borrowings?|notes|notes? payable|loans? payable|term loans?)\b')
NOT_NOTE_TOTAL = re.compile(r'FairValue|Securit|Receivable|Face|Gross|Maturit|Repayment')


def carried_at_fair_value(l):
    lb = PARENS.sub(' ', l['lb'])
    return bool(AT_FAIR_VALUE_LB.search(lb) and FAIR_VALUE_DEBT_NOUN.search(lb) and not NOT_BORROWING_LB.search(lb)
                and not AFFIL.match(l['tag']) and not REPO.match(l['tag']))


def cross_axis_members(facts, presented, tag, col):
    """[(axis, member, value)] of a face line whose presented members sit on two or more axes, each member on one only
    (AMH 'Revolving credit facility and Term loan facility, net': CreditFacility=Revolving, DebtInstrument=TermLoan): different
    parts of the line, not two views of it. The caller takes them only when their sum ties to a printed total."""
    hit = [(axis, m, v) for axis, by in sorted((facts.get((tag, col)) or {}).items()) for m, v in sorted(by.items()) if m in presented]
    if len({a for a, _, _ in hit}) < 2 or len({m for _, m, _ in hit}) != len(hit):
        return []
    return hit


def debt_note_total(column_values, target):
    """The debt element the filing reports at exactly `target` in the column: the filer's own debt note total (Pacira FY2014
    'LongTermDebtIncludingRoyaltyInterestObligation' 103,376 = convertible notes 103,100 + royalty obligation 276)."""
    return next((t for t, v in sorted(column_values.items()) if 'Debt' in t and not NOT_NOTE_TOTAL.search(t) and v == target), None)


# a printed 'Total borrowings' closing its own section is the debt figure, not one more part beside its lines (Synchrony FY2014 27,460)
SECTION_TOTAL_LB = re.compile(r'(?i)^total (borrowings|debt)\b(?!.*\b(and|leases?|equity)\b)')
SECTION_HEADER_LB = re.compile(r'(?i)\b(debt|borrowings)\b')


def section_total(region, claimed_tags, value_of, facts, hidden, col):
    """(total line, the lines of its section) when a claimed total line labelled 'Total borrowings / debt' closes a debt section
    whose every line is claimed and the lines tie to it (each its printed value, else its member facts, else a dash), else
    (None, [])."""
    for i, t in enumerate(region):
        total = value_of(t)
        if t['prole'] != 'totalLabel' or t['tag'] not in claimed_tags or not total or not SECTION_TOTAL_LB.match(t['lb']): continue
        start = next((j for j in range(i - 1, -1, -1) if region[j]['tag'].endswith('Abstract')), None)
        if start is None or not SECTION_HEADER_LB.search(region[start]['lb']): continue
        sect = [l for l in region[start + 1:i] if not l['tag'].endswith('Member')]
        if len(sect) < 2 or any(l['tag'] not in claimed_tags for l in sect): continue
        parts = []
        for l in sect:
            v = value_of(l)
            if v is None:
                by = [x for m in (facts.get((l['tag'], col)) or {}).values() for x in m.values()]
                v = sum(by, D(0)) if by else None if hidden(l) else D(0)
            parts.append(v)
        if None not in parts and abs(sum(parts) - total) <= tol(total, *parts):
            return t, sect
    return None, []


# the filing's own VIE disclosure tags the line's element under its consolidated VIEs (Ellington 'Other secured borrowings, at
# fair value' = the securitization trusts' debt; the face label says nothing about VIEs)
VIE_MEMBER = re.compile(r'(?:^|;)(VariableInterestEntitiesByClassificationOfEntity|ConsolidatedEntities|LegalEntity)=VariableInterestEntityPrimaryBeneficiary\w*;')


CONSOLIDATED_MEMBER = re.compile(r'(?:^|;)ConsolidatedEntities=ConsolidatedEntities;')


def vie_member_badge(dimensioned, l, part_tag, value, col, other_col):
    """The badge name of a claimed line that is the consolidated VIEs' debt by the filing's own facts, else None: the line's element
    carries a VIE-member figure EQUAL to the line's value (a different figure can be other debt under the same element: Invesco CIP
    debt beside corporate 'Debt'). A column with no VIE-member fact of its own counts when the other column has one and this column
    states the same figure for consolidated entities."""
    if not value: return None
    def facts(c, member):
        return [v for _, seg, v in dimensioned.get((l['tag'], c), ()) if member.search(seg)]
    same = lambda vs: any(abs(v - value) <= tol(value, v) for v in vs)
    here = facts(col, VIE_MEMBER)
    if not (same(here) if here else bool(other_col and facts(other_col, VIE_MEMBER)) and same(facts(col, CONSOLIDATED_MEMBER))):
        return None
    lb = l['lb'].rstrip(' :,')
    return 'VIE portion of ' + lb if '[' in part_tag else lb + ' of consolidated variable interest entities'


def group_value(dimensioned, tag, col, member):
    """The one figure of `tag` under the face member (a LegalEntityAxis group column), else None."""
    vs = {v for coreg, seg, v in dimensioned.get((tag, col), ()) if coreg == member and seg == f'LegalEntity={member};'}
    return vs.pop() if len(vs) == 1 else None


def face_groups(dimensioned, presented, col, liabilities):
    """The members the statement presents that split the company into columns (Textron Manufacturing and Finance groups): two or
    more whose total liabilities add up to the consolidated total. A co-registrant subsidiary's liabilities do not add up."""
    if not liabilities: return []
    of = {m: group_value(dimensioned, 'Liabilities', col, m) for m in presented}
    members = sorted(m for m, v in of.items() if v is not None)
    if len(members) < 2 or abs(sum(of[m] for m in members) - liabilities) > tol(liabilities, liabilities): return []
    return members


def face_segment_columns(cand, dimensioned, members, col):
    """[(line, why, member, value)] for a balance sheet that prints its debt only in the group columns (no consolidated debt
    figure): each group gives its claimed lines, or its debt total when that is all it prints; [] when a total and its lines
    do not tie."""
    out = []
    for m in members:
        got = list({l['tag']: (l, why, m, group_value(dimensioned, l['tag'], col, m)) for l, why in cand
                    if group_value(dimensioned, l['tag'], col, m) is not None}.values())
        total = [g for g in got if g[0]['tag'] == 'DebtAndCapitalLeaseObligations']
        rest = [g for g in got if g not in total]
        if total and rest:
            if abs(sum(g[3] for g in rest) - total[0][3]) > tol(total[0][3], *[g[3] for g in rest]): return []
            got = rest
        out += got
    return out


def cip_debt_part(dimensioned, col):
    """The debt elements the filing reports at `col` for its consolidated VIEs alone: [(part tag, value)] when they state one figure."""
    hit = sorted((t, seg, v) for (t, d), facts in dimensioned.items() if d == col and DEBT.match(t) and not NOTDEBT.search(t)
                 for coreg, seg, v in facts if not coreg and CIP_SPLIT_SEGMENTS.match(seg))
    if not hit or len({v for _, _, v in hit}) != 1:
        return []
    t, seg, v = hit[0]
    return [(f'{t}[{seg[:-1]}]', v)]


def run(filings, vals, flloc):
    V = {r['a']: r for r in vals}
    out = []
    latest = {}
    for f in filings: latest[f['cik']] = max(latest.get(f['cik'], ''), f['p'] + '|' + f['a'])
    co_loc = collections.defaultdict(set)   # the company's own lease location in its other filings (IBM 2021-23 'in')
    for f in filings:
        if flloc.get(f['a']) in ('in', 'out'): co_loc[f['cik']].add(flloc[f['a']])
    for f in filings:
        L, arcs = parse(f); bs = face(L, 'BS')
        if not bs: continue
        lines = [l for l in bs]
        # liabilities region: after the asset root (the 'Assets' total) and before the equity header / equity totals
        a_ln = next((l['ln'] for l in lines if l['tag'] == 'Assets'), None) or 0
        e_ln = next((l['ln'] for l in lines if l['ln'] > a_ln and (re.match(r'^(StockholdersEquity|CommitmentsAndContingencies|TemporaryEquity|RedeemableNoncontrolling)', l['tag']))), 10 ** 6)
        region = [l for l in lines if a_ln < l['ln'] < e_ln]
        # utilities print a CAPITALIZATION section (equity, then long-term debt) before current liabilities (NEE): a standard
        # debt-role element after the first equity line is still debt; custom lines there are not taken (equity labels)
        region += [l for l in lines if l['ln'] >= e_ln and DEBT.match(l['tag']) and (not l['custom'] or LOANS_PAYABLE_LB.search(l['lb']))]
        # a company's own element printed after the 'Liabilities' total is an equity line, even before the first equity total
        # (NDRA 'Stock payable' under no equity header): never debt
        total_ln = next((l['ln'] for l in lines if l['ln'] > a_ln and l['tag'] == 'Liabilities'), None)
        if total_ln is not None:
            region = [l for l in region if not (l['custom'] and total_ln < l['ln'] < e_ln and not LOANS_PAYABLE_LB.search(l['lb']))]
        region = without_vie_asset_block(region)
        op_element = operating_element_lines(region, V.get(f['a']), f['p'])
        for l in region:   # the lease note's own class of the line beats the element
            said = lease_class(f['a'], f['p'], l['tag'])
            if said == 'operating': op_element[l['ln']] = 'operating'
            elif said == 'finance': op_element.pop(l['ln'], None)
        unproven_lease = {l['ln'] for l in region if op_element.get(l['ln']) == 'unknown'}
        region = [l for l in region if op_element.get(l['ln']) != 'operating' and not INTANGIBLE_LEASE_LB.search(l['lb'])]
        cand = []; cip_lines = []; holder_lines = []; payables = []; header = ''; vie_section = set(); unknown_od = []; unread_place = []; main_skips = set(); od_payable = overdraft_in_payables(face(L, 'CF'))
        for l in region:
            if l['tag'].endswith('Abstract'): header = l['lb']
            elif l['val'] is None and not l['custom']: pass
            if l['val'] is None and l['tag'].endswith('Abstract'): continue
            if VIE_WORD.search(header) and not re.search(r'(?i)exclud|other than|including', header): vie_section.add(l['ln'])
            od = None if l['tag'].endswith(('Abstract', 'Member')) or not a_ln < l['ln'] < e_ln else overdraft_kind(l, od_payable)
            if od:
                if od == 'bank': cand.append((l, f"bank overdraft, a short-term borrowing ('{l['lb']}')"))
                elif od == 'unknown': unknown_od.append(l)
                continue
            if not l['tag'].endswith(('Abstract', 'Member')) and a_ln < l['ln'] < e_ln and CIP_COMBINED_LB.search(l['lb']):
                cip_lines.append(l); continue
            if not l['tag'].endswith(('Abstract', 'Member')) and a_ln < l['ln'] < e_ln and royalty_sale_debt(l['lb'], l['tag']) and not REPO.match(l['tag']):
                cand.append((l, f"{SALE_WHY}: a liability for a sale of future royalties or revenue ('{l['lb']}')")); continue
            if not l['tag'].endswith(('Abstract', 'Member')) and a_ln < l['ln'] < e_ln and carried_at_fair_value(l):
                cand.append((l, f"debt carried at fair value on the balance sheet ('{l['lb']}')")); continue
            noted = NOTE_WITH_INTEREST.sub(r'\1', l['lb'])
            if l['tag'].endswith('Abstract') or NOTDEBT.search(l['tag'] + ' ' + noted): continue
            if operating_payable(l, face(L, 'CF')):
                payables.append(l); continue
            if DEBT.match(l['tag']): cand.append((l, 'debt-role tag'))
            elif secured_securitization(l):
                cand.append((l, f"securitization accounted for as a secured borrowing ('{l['lb']}')"))
            elif l['tag'] in MISUSED_DEBT_TAG and LABEL_DEBT.search(l['lb']):
                cand.append((l, f"X161: face liability line labelled as debt under the asset-side element {l['tag']}"))
            elif AFFIL.match(l['tag']) and LABEL_DEBT.search(l['lb']):
                cand.append((l, 'debt from affiliates/related parties: the own label names debt'))   # TMUS 'Long-term debt to affiliates'
            elif a_ln < l['ln'] < e_ln and SECURED_OBLIGATION_LB.match(l['lb']):
                cand.append((l, f"collateralized obligation: an other secured financing ('{l['lb']}', ruling 2026-12-26)"))
            elif (l['custom'] and (LABEL_DEBT.search(l['lb']) or (LABEL_DEBT.search(header) and not NOT_DEBT_UNDER_HEADER_LB.search(l['lb'])))
                  and not re.search(r'(?i)interest|operating', noted + ' ' + l['tag']) and not DERIVATIVE_PART_LB.search(l['lb'])):
                cand.append((l, 'custom line, debt label' + ('' if LABEL_DEBT.search(l['lb']) else f" (under header '{header}')")))
            elif l['custom'] and HOLDERS_OF_NOTES_LB.search(l['lb']):
                if any(c == l['tag'] and DEBT_PARENT.search(p) for p, g in arcs.items() for grp in g.values() for c, _ in grp):
                    cand.append((l, f"custom line, payable to holders of notes, inside the filer's debt calculation ('{l['lb']}')"))
                else:
                    holder_lines.append(l)
            elif l['custom'] and PREMIUM_LOAN_LB.search(l['lb']):
                cand.append((l, f"custom line, an insurance premium finance loan ('{l['lb']}')"))
            elif l['custom'] and custom_convertible(l):
                cand.append((l, 'custom line, convertible notes'))
            elif a_ln < l['ln'] < e_ln and l['custom'] and custom_facility(l):
                cand.append((l, f"{FACILITY_WHY} ('{l['lb']}')"))
            elif related_note(l):
                cand.append((l, f"X239: note or loan of a related party ('{l['lb']}')"))
            elif FIN_OBL_LB.search(NOTE_REF_LB.sub(' ', l['lb'])) and not NOT_FIN_OBL_LB.search(l['lb']) and l['val'] is not None:
                cand.append((l, f"D24: face liability line labelled as a finance/capital lease or financing obligation ('{l['lb']}')"))
            elif failed_sale_financing(l['lb']) and l['val'] is not None:
                cand.append((l, f"X270: a sale accounted for as a financing: financing liability ('{l['lb']}')"))
                main_skips.add(f"BS R{l['rep']}:{l['ln']}")
            elif a_ln < l['ln'] < e_ln and l['val'] is not None and face_borrowing(l):
                cand.append((l, f"{BY_LABEL} ('{l['lb']}')"))
            elif (a_ln < l['ln'] < e_ln and l['val'] is not None and rollup_borrowing(l)
                  and not (NONBORROWING_CAPTION.search(l['lb']) and not NAMES_BORROWING.search(l['lb']))):
                # claimed by its element alone, so the line's own caption must not say payable or other liability (ELVG crew funds)
                cand.append((l, f"{BY_TAXONOMY} ('{l['lb']}')"))
        # X238: VIE / securitization lines the branches above do not take, before the 'Liabilities' total
        liab_ln = next((l['ln'] for l in lines if l['ln'] > a_ln and l['tag'] == 'Liabilities'), e_ln)
        for l in region:
            if (a_ln < l['ln'] < liab_ln and structural_borrowing(l) and l not in cip_lines and l not in payables and l not in holder_lines
                    and l not in unknown_od and l['ln'] not in {x['ln'] for x, _ in cand}):
                row = printed_row(f['a'], l['tag'], l['lb'], l['val'])
                if row is None:
                    unread_place.append(l)   # main holds the column for such a line
                else:
                    cand.append((l, f"{BY_PLACE} ('{row['printed_caption']}')"))
                    if not borrowing_caption(row['printed_caption']): main_skips.add(f"BS R{l['rep']}:{l['ln']}")
        # X270 verify-2: a line the face PRINTS as a borrowing is claimed whatever its XBRL label says (Banner 'Advances from FHLB at
        # fair value'). Only a read caption claims here; main does not make this claim
        for l in region:
            if (a_ln < l['ln'] < liab_ln and l['val'] is not None and l['prole'] != 'totalLabel' and not l['tag'].endswith(('Abstract', 'Member'))
                    and not REPO.match(l['tag']) and l not in cip_lines and l not in payables and l not in holder_lines and l not in unknown_od
                    and l['ln'] not in {x['ln'] for x, _ in cand}):
                row = printed_row(f['a'], l['tag'], l['lb'], l['val'])
                if row and borrowing_caption(AT_FAIR_VALUE.sub('', row['printed_caption'])):
                    cand.append((l, f"{BY_PLACE} ('{row['printed_caption']}')"))
                    main_skips.add(f"BS R{l['rep']}:{l['ln']}")
        for l in region:
            if (a_ln < l['ln'] < liab_ln and not l['tag'].endswith(('Abstract', 'Member')) and vie_debt(l['lb'])
                    and l not in cip_lines and not REPO.match(l['tag']) and l['tag'] not in {x['tag'] for x, _ in cand}):
                cand.append((l, f"X238: consolidated VIE or securitization borrowing ('{l['lb']}')"))
        considered = {l['ln'] for l, _ in cand} | {l['ln'] for l in cip_lines + payables}
        # a debt total whose calc children include fed funds purchased / repos (COF 'Total other debt'): its other children
        # replace it when every child is printed on the face; when the repo part is not printed separately, the line is combined
        onbs0 = {l['tag']: l for l in lines if l['val'] is not None}
        repo_comb = []
        for l, why in list(cand):
            kids = [c for c, w in (children(arcs, l['tag'], onbs0) or [])]
            if not any(REPO.match(c) for c in kids): continue
            cand.remove((l, why))
            if all(c in onbs0 for c in kids):
                cand += [(onbs0[c], f"part of '{l['lb']}' without fed funds purchased / repos (ruling 2026-11-14 d)") for c in kids if not REPO.match(c) and c not in {x['tag'] for x, _ in cand}]
            else:
                repo_comb.append(l)
        tags = {l['tag'] for l, _ in cand}
        # dedupe through the calc tree: drop a node whose calc parent is also a selected debt node
        onbs = {l['tag']: l for l in lines if l['val'] is not None}
        parent_of = {}
        for p in tags:
            for c, w in (children(arcs, p, onbs) or []): parent_of[c] = p
        cand = [(l, why) for l, why in cand if parent_of.get(l['tag']) not in tags]
        # non-debt face parents of note lease facts
        lease_parent = {}
        for p, g in arcs.items():
            for grp in g.values():
                for c, w in grp:
                    if re.match(r'^(FinanceLeaseLiability|CapitalLeaseObligations)', c): lease_parent.setdefault(c, set()).add(p)
        from resolve import unit
        vv = collections.defaultdict(dict)
        for s in ((V.get(f['a']) or {}).get('vals') or '').split('~'):
            x = s.split('|')
            if len(x) == 4:
                v = D(x[3]); cur = vv[x[2]].get(x[0])
                # several facts under one tag and date (face line + rounded note figure): keep the most precise
                if cur is None or (unit(v) < unit(cur)): vv[x[2]][x[0]] = v
        per = date.fromisoformat(f['p'])
        seen_facts, face_values, taken, dimensioned = all_facts_of(f.get('facts'))
        for (t, d), v in face_values.items():
            if d in vv: vv[d].setdefault(t, v)   # a face line's own value in an earlier column, whatever element family it is
        for (a_, _, t_), said in LEASE_CLASS.items():   # a finance element the lease note calls operating is no lease debt
            if a_ != f['a'] or said != 'operating' or not FIN_LEASE_FACT.match(t_): continue
            family = re.sub('(Current|Noncurrent)$', '', t_)
            for d_ in vv:
                gone = vv[d_].pop(t_, None)
                if gone and t_ != family and family in vv[d_]:
                    vv[d_][family] -= gone
                    if vv[d_][family] <= 0: del vv[d_][family]
        dims = member_facts_of(f.get('dims'))
        presented = {l['tag'][:-len('Member')] for l in lines if l['tag'].endswith('Member')}
        cols = sorted(vv.keys(), reverse=True)
        # the columns closest to the period end and to one year before it (a filing also carries other instants: BAC 2015-01-31 is 334 days back)
        own = min((d for d in cols if abs((date.fromisoformat(d) - per).days) <= 20), key=lambda d: abs((date.fromisoformat(d) - per).days), default=f['p'])
        prior = min((d for d in cols if 330 <= (per - date.fromisoformat(d)).days <= 400), key=lambda d: abs((per - date.fromisoformat(d)).days - 365), default=None)
        loc = flloc.get(f['a']) or (flloc.get('FY0:' + f['cik']) if latest[f['cik']].endswith(f['a']) else None)
        for col, kind in ((own, 'own'), (prior, 'comparative')):
            if col is None: continue
            nodes = []; flags = []; lines_of = []; by_member = set(); dashes = []; untied = []; summed = []; whole = False; entity_named = []
            # no value: a printed dash (no fact of any kind at the date: zero, doc 02 line-level absence) or a hidden one (member-only
            # facts, or an extract that cannot tell)
            liab_now = vv[col].get('Liabilities')
            if kind == 'own' and any(l['tag'] == 'Liabilities' and l['val'] is not None for l in lines):
                liab_now = next(l['val'] for l in lines if l['tag'] == 'Liabilities' and l['val'] is not None)
            groups = face_groups(dimensioned, presented, col, liab_now)
            # a figure in one of the face's group columns is the line's figure: never read as nothing printed
            member_valued = lambda l: any(group_value(dimensioned, l['tag'], col, m) for m in groups)
            hidden = lambda l: 'facts' not in f or (l['tag'], col) in seen_facts or (l['tag'], col) in taken or member_valued(l)
            value_at = lambda l: l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])
            sect_total, sect = section_total(region, tags, value_at, dims, hidden, col)
            if sect_total:
                flags.append(f"printed total '{sect_total['lb']}' ties to the lines of its section: the total is served")
            for l, why in cand:
                if l in sect: continue
                v = l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])
                parts = []
                if v is None and closed_by_tied_total(region, tags, l, value_at): continue
                if v is None and l['ln'] < e_ln and l['tag'] not in by_member and (DEBT.match(l['tag']) or LABEL_DEBT.search(NET_OF_DEBT_COSTS.sub('', l['lb'])) or vie_debt(l['lb']) or related_note(l) or royalty_sale_debt(l['lb'], l['tag']) or secured_securitization(l) or overdraft_kind(l, od_payable) == 'bank'):
                    parts = member_parts(dims, presented, l['tag'], col) or member_parts(single_member_facts(dimensioned, col), presented, l['tag'], col)
                    across = [] if parts else cross_axis_members(dims, presented, l['tag'], col)
                    if across:
                        printed = lambda t: onbs[t]['val'] if kind == 'own' and t in onbs else vv[col].get(t)
                        # a sibling line stated only by member counts in the tie too (AMH FY2016 asset-backed securitizations)
                        union = lambda t: (cross_axis_members(dims, presented, t, col) or [(None, p, x) for p, x in member_parts(dims, presented, t, col)]
                                           or segment_splits(dimensioned, t, col))
                        total_of = segment_tie(arcs, l['tag'], printed, union, lambda t: (t, col) in seen_facts)
                        liab = next((x for x in lines if x['ln'] > a_ln and x['tag'] == 'Liabilities'), None)
                        # member COLUMNS only (a ConsolidatedEntities view), and never beside a claimed total that already holds them
                        if (not total_of and liab and any(a == 'ConsolidatedEntities' for a, _, _ in across)
                                and not any(x['prole'] == 'totalLabel' for x, _ in cand) and members_complete_liabilities(
                                [x for x in region if a_ln < x['ln'] < liab['ln'] and x['prole'] != 'totalLabel' and not x['tag'].endswith(('Abstract', 'Member'))],
                                value_at, single_member_facts(dimensioned, col), presented, value_at(liab), col)):
                            total_of = 'Liabilities (the face member columns)'
                        if total_of:
                            parts = [(f"{l['tag']}[{a}={m}]", x) for a, m, x in across]
                            flags.append(f"members of '{l['lb']}' on two axes tie to {total_of}")
                split = segment_splits(dimensioned, l['tag'], col) if v is None else []
                if any(x for _, _, x in split):
                    # a line the filing states only by segment (Ford): summed when the sum ties to a printed total, else held.
                    # Segment lines the statement itself presents (member_parts: PACCAR, Lennar) stand as printed, unless a consolidated
                    # debt total on the face already holds them (Ford FY2014: the segments beside 'Debt' 119,171)
                    presented_lines = bool(parts) and not any(x['tag'] == 'DebtAndCapitalLeaseObligations' and x['val'] is not None for x, _ in cand)
                    printed = lambda t: onbs[t]['val'] if kind == 'own' and t in onbs else vv[col].get(t)
                    total_of = segment_tie(arcs, l['tag'], printed, lambda t: segment_splits(dimensioned, t, col), lambda t: (t, col) in seen_facts)
                    if total_of is None:
                        if not presented_lines:
                            untied.append(l['lb']); continue
                    else:
                        parts = [(f"{l['tag']}[{a}={m}]", x) for a, m, x in split]
                        summed.append(l['lb']); whole = whole or not presented_lines
                        flags.append(f"sum of segments of '{l['lb']}' ties to {total_of}")
                if v is not None and not parts and any(x for _, _, x in segment_splits(dimensioned, l['tag'], col)):
                    # the line prints a consolidated figure AND segment figures beside it (Ford FY2020 long-term debt 291 beside
                    # Automotive 22,342 and Ford Credit 87,708): both count only when a printed total ties with both and not without
                    by_seg = segment_splits(dimensioned, l['tag'], col)
                    printed = lambda t: onbs[t]['val'] if kind == 'own' and t in onbs else vv[col].get(t)
                    both = lambda t: v + sum((x for _, _, x in by_seg), D(0)) if t == l['tag'] else printed(t)
                    splits = lambda t: segment_splits(dimensioned, t, col)
                    hid = lambda t: (t, col) in seen_facts
                    total_of = None if segment_tie(arcs, l['tag'], printed, splits, hid) else segment_tie(arcs, l['tag'], both, splits, hid)
                    if total_of:
                        parts = [(l['tag'], v)] + [(f"{l['tag']}[{a}={m}]", x) for a, m, x in by_seg]
                        summed.append(l['lb']); whole = True
                        flags.append(f"'{l['lb']}' and its segment figures tie to {total_of}")
                if v is None and not parts:   # a printed line whose figure the filing tags under two dimensions, or for parent and partnership
                    v = taken.get((l['tag'], col))
                if operating_lease_line(l['lb'], vv[col]):
                    flags.append(f"X160: '{l['lb']}' ({l['tag']}) is an operating lease liability, not debt"); continue
                if v is None and not parts and (x := consolidated_entity_value(dimensioned, l['tag'], col)) is not None:
                    # debt of consolidated funds or VIEs is in, badged (doc 02 VIE rule): the statement prints it under their block (ARES)
                    nodes.append((l['tag'], x, f"BS R{l['rep']}:{l['ln']}", why + ', the consolidated entities\' own figure'))
                    lines_of.append(l['ln'])
                    entity_named.append(l['lb'].rstrip(' :,') + ' of consolidated investment entities'); continue
                if v is None and not parts:
                    if not hidden(l):
                        dashes.append((l, why)); continue
                    if l['tag'] not in by_member and (f['a'], col, l['tag']) not in PRINTED_DASH:   # a printed dash is 0
                        flags.append(f"{l['tag']} has no value in this column")
                    continue
                if parts: by_member.add(l['tag'])
                for t, pv in parts or [(l['tag'], v)]:
                    nodes.append((t, pv, f"BS R{l['rep']}:{l['ln']}", why + ('' if not l['custom'] else ', custom')
                                  + (', member-only face line: the members the statement presents' if parts else '')))
                    lines_of.append(l['ln'])
            seg_columns = False
            if not nodes and not untied:
                for l, why, m, v in face_segment_columns(cand, dimensioned, groups, col):
                    seg_columns = True
                    nodes.append((f"{l['tag']}[LegalEntity={m}]", v, f"BS R{l['rep']}:{l['ln']}", why + f", face column {m}"))
                    lines_of.append(l['ln'])
                if seg_columns:
                    used = {n[0].split('[')[0] for n in nodes}
                    flags = [x for x in flags if x.split(' ')[0] not in used or not x.endswith('has no value in this column')]
                    flags.append("sum of the face's group columns, whose total liabilities add up to the consolidated total")
            if whole:
                printed = lambda t: onbs[t]['val'] if kind == 'own' and t in onbs else vv[col].get(t)
                beside = collections.defaultdict(D)
                for tg, pv, *_ in nodes: beside[tg.split('[')[0]] += pv
                both_ = {tg.split('[')[0] for tg, *_ in nodes if '[' not in tg} & {tg.split('[')[0] for tg, *_ in nodes if '[' in tg}
                counted = lambda t: beside[t] if t in both_ else printed(t)
                untied += [f'{t} does not tie' for t in segment_totals_tie(arcs, {t.split('[')[0] for t, *_ in nodes}, counted,
                                                                          lambda t: segment_splits(dimensioned, t, col), lambda t: (t, col) in seen_facts)]
            if untied:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['debt_segment_split_untied: ' + ' | '.join(untied)]), fl_loc=loc or ''))
                continue
            if by_member:
                sub = subtotal_parts(nodes, lines_of)
                if sub:
                    flags.append('parts of a printed debt subtotal not added: ' + '+'.join(nodes[i][0] for i in sorted(sub)))
                    nodes = [n for i, n in enumerate(nodes) if i not in sub]
                liab = onbs['Liabilities']['val'] if kind == 'own' and 'Liabilities' in onbs else vv[col].get('Liabilities')
                if liab is not None and sum((v for _, v, *_ in nodes), D(0)) > liab:
                    flags.append('member-only debt lines exceed total liabilities: not added')
                    nodes = [n for n in nodes if '[' not in n[0]]
            # a face debt line whose tag or label names leases already contains them (e.g. LongTermDebtAndCapitalLeaseObligations)
            # a dashed lease caption holds no lease: the note's lease is still debt (doc 02 item 5; AVAV FY2018 161K)
            dashed = {l['ln'] for l, _ in dashes}
            on_face_lease = any(re.search(r'CapitalLease|FinanceLease|LeaseObligation', t) for t, *_ in nodes) or any(re.search(r'(?i)lease', l['lb']) for l, _ in cand if l['ln'] not in dashed)
            # a face lease line that is one part only (VRTX 2019-24, ANET 2018: FinanceLeaseLiabilityNoncurrent): the other part is added
            # (total minus the face part when the note total exists, else the note part), unless the filing places it inside a debt line
            # (Dhairya 2026-11-14: one figure per location member, Current + Noncurrent)
            def stated_total(p, col=col):
                if p in vv[col]: return {vv[col][p]}
                return {x for coreg, seg, x in dimensioned.get((p, col), ()) if not coreg and seg.startswith('ConsolidatedEntities=')}
            for fam in ('FinanceLeaseLiability', 'CapitalLeaseObligations'):
                face_parts = [t for t, *_ in nodes if t in (fam + 'Current', fam + 'Noncurrent')]
                if len(face_parts) != 1 or loc == 'in': continue
                other = fam + ('Current' if face_parts[0].endswith('Noncurrent') else 'Noncurrent')
                fv = next(v for t, v, *_ in nodes if t == face_parts[0]); tot_ = vv[col].get(fam)
                ov = tot_ - fv if tot_ is not None and tot_ >= fv else vv[col].get(other)
                pars = lease_parent.get(other, set())
                if ov is None and fam == 'CapitalLeaseObligations':
                    # D22 (YUMC FY2016-18): the other part exists only located by a BalanceSheetLocationAxis member (FSN drops it):
                    # outside debt -> added as the instance part, a debt member -> inside, skipped (D12 rule 1, one figure per member)
                    located = sorted({(m, v) for t, m, v in (LEASES.get(f['a']) or {}).get(col, []) if t == other and m and '=' not in m})
                    for m, v in located:
                        name = m.rpartition(':')[2]
                        name = name[:-len('Member')] if name.endswith('Member') and name != 'Member' else name
                        if DEBT_MEMBER.search(name):
                            flags.append(f'{other} located in a debt line ({name}): not added')
                        else:
                            nodes.append((f'{other}[BalanceSheetLocation={name}]', v, 'NOTE',
                                          f"the other part of the face {face_parts[0]}, located in {name} (instance BalanceSheetLocationAxis): outside debt (D22)"))
                    if located: continue
                if ov and fam == 'CapitalLeaseObligations' and not (pars and pars & set(onbs) and not pars & tags):
                    # pre-842: absence is not evidence (CVX keeps current capital leases in short-term debt); a non-debt calc parent is
                    flags.append(f'READER CHECK: {other} {ov} beside the face {face_parts[0]} with no location member or non-debt calc parent: not added')
                elif ov and not (pars & tags) and not any(v == ov and lease_class(f['a'], f['p'], t) == 'finance' for t, v, *_ in nodes):
                    nodes.append((other, ov, 'NOTE', f"the other part of the face {face_parts[0]}" + (f" ({fam} {tot_} - {fv})" if tot_ is not None and tot_ >= fv else '') + ('; ExtensibleList: out' if loc == 'out' else '')))
                elif ov:
                    flags.append(f'{other} inside a debt line (calc parent): not added')
            fl = vv[col].get('FinanceLeaseLiability')
            if fl is None and ('FinanceLeaseLiabilityCurrent' in vv[col] or 'FinanceLeaseLiabilityNoncurrent' in vv[col]):
                fl = vv[col].get('FinanceLeaseLiabilityCurrent', D(0)) + vv[col].get('FinanceLeaseLiabilityNoncurrent', D(0))
            # the element on an acquired-lease intangible is not a finance lease, on the face or in the note (FBRT)
            if fl and not on_face_lease and not any(FIN_LEASE_FACT.match(l['tag']) and INTANGIBLE_LEASE_LB.search(l['lb']) for l in lines):
                # one decision with the proof (scrooner_pipeline.common.debt_perimeter.note_lease_inside; founder 2026-11-04:
                # debt includes note finance leases): added unless the filing places it inside a debt line by its location
                # list, a calc arc, the LTD tie, an equal face debt line or a debt-and-lease total. An unknown location is added.
                pars = lease_parent.get('FinanceLeaseLiability', set()) | lease_parent.get('FinanceLeaseLiabilityCurrent', set()) | lease_parent.get('FinanceLeaseLiabilityNoncurrent', set())
                ltd = vv[col].get('LongTermDebt'); face_ltd = sum((v for t, v, *_ in nodes if t.startswith('LongTermDebt')), D(0))
                eq = next((t for t, v, *_ in nodes if v == fl), None)   # COF 2020/2024: 'Other borrowings' 75 / 29 = the note finance lease
                in_total = set() if loc == 'out' else lease_in_debt_total(arcs, stated_total, nodes, 'FinanceLeaseLiability')
                # a current portion alone inside a total does not place the lease (MERC: a note total of the non-current line)
                if not in_total & {'FinanceLeaseLiability', 'FinanceLeaseLiabilityNoncurrent'}: in_total = set()
                evidence = dict(
                    extensible_list=loc if loc in ('in', 'out') else None, calc_parents=pars, debt_lines=tags,
                    ltd_tie=ltd is not None and bool(face_ltd) and abs(face_ltd - ltd - fl) <= tol(face_ltd, ltd, fl),
                    equals_debt_line=eq is not None, debt_and_lease_total=any(dp.DEBT_AND_LEASE_TOTAL.match(t) for t in vv[col]),
                    company_extensible_list=co_loc.get(f['cik']) == {'in'})
                # the earlier evidence stands where it already places the lease (HXL: under the claimed current debt line)
                held = dp.note_lease_inside(**evidence) or dp.note_lease_inside(**evidence, debt_total=bool(in_total))
                said_inside = LEASE_INSIDE_TEXT.get((f['a'], 'FinanceLeaseLiability'))
                if said_inside:
                    flags.append(f"finance lease inside a debt line, as the filing states ({said_inside['locator']}): not added".replace(';', ','))
                elif held:
                    flags.append(dp.flag(held) + (f' ({eq})' if held == 'equals_debt_line' else ''))
                    # a lease part the calculation lists beside a claimed long-term debt line, under one parent, is not inside
                    # that line (GEO FY2024: the noncurrent lease 219K stands beside 'Long-term debt' in the note's total)
                    for part_tag, line_tag in (('FinanceLeaseLiabilityNoncurrent', 'LongTermDebtNoncurrent'), ('FinanceLeaseLiabilityCurrent', 'LongTermDebtCurrent')):
                        if vv[col].get(part_tag) and any(n[0] == line_tag and n[2].startswith('BS ') for n in nodes) \
                                and any({part_tag, line_tag} <= {c for c, _ in grp} for g in arcs.values() for grp in g.values()) \
                                and not any(n[0] == part_tag for n in nodes):
                            nodes.append((part_tag, vv[col][part_tag], 'NOTE', f"note finance lease the filer's calculation lists beside '{line_tag}', not inside it"))
                    # the debt total holds one part only (GOLF: non-current inside, the current part sits in accrued liabilities)
                    if held == 'debt_total' and in_total == {'FinanceLeaseLiabilityNoncurrent'}:
                        inner, other = 'FinanceLeaseLiabilityNoncurrent', 'FinanceLeaseLiabilityCurrent'
                        part = vv[col].get(other)
                        if part is None and vv[col].get(inner) is not None and fl >= vv[col][inner]: part = fl - vv[col][inner]
                        if part:
                            nodes.append((other, part, 'NOTE', f"the part of the note finance lease the filer's debt total does not hold ({inner} is inside it)"))
                else:
                    why_ = (dp.OUTSIDE_EXTENSIBLE_LIST if loc == 'out' else f"calc parent {'/'.join(sorted(pars))}" if pars
                            else 'no ExtensibleList and no debt line contains it (location by absence)')
                    nodes.append(('FinanceLeaseLiability', fl, 'NOTE', f'note lease outside debt lines ({why_})'))
            # pre-842 capital leases (founder perimeter; Dhairya 2026-11-14 MSFT FY2016): note-only obligations, consolidated,
            # whose location is not inside a debt line. Location evidence, strongest first:
            #   1. the instance's BalanceSheetLocationAxis member on the fact (OtherCurrentLiabilities / OtherNoncurrent
            #      Liabilities -> outside debt, added; a debt member -> inside, skipped)  [FSN drops these dimensioned facts]
            #   2. a calc arc from a face debt line (inside) or from a non-debt face line (outside)
            #   3. a face debt line whose tag/label names leases (inside)
            #   4. none of these: not added, flagged READER CHECK (absence is not evidence: TMUS/WFC/CVS/DIS keep them in debt)
            lf = (LEASES.get(f['a']) or {}).get(col, [])
            if not on_face_lease and not fl:
                cap_loc = [(t, m, v) for t, m, v in lf if t.startswith('CapitalLeaseObligations') and m and '=' not in m]
                cap_und = {t: v for t, m, v in lf if t.startswith('CapitalLeaseObligations') and not m}
                # the balance-sheet amount is the present value split current + noncurrent; a CapitalLeaseObligations total beside
                # both parts can be the gross minimum payments (AMZN 2015: 7,452 gross = 7,239 present value + 213 imputed interest)
                both = all(t in vv[col] or t in cap_und for t in ('CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent'))
                cl = None if both else (vv[col].get('CapitalLeaseObligations') or cap_und.get('CapitalLeaseObligations'))
                if cl is None and any(t in vv[col] or t in cap_und for t in ('CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent')):
                    cl = sum((vv[col].get(t, cap_und.get(t, D(0))) for t in ('CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent')), D(0))
                pars = set().union(*[lease_parent.get(t, set()) for t in ('CapitalLeaseObligations', 'CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent')])
                stated_outside = (f['a'], 'CapitalLeaseObligations') in LEASE_TEXT
                if cl is None and stated_outside:   # the note states the total only as the present value of the minimum payments (CLF)
                    cl = vv[col].get(PV_MINIMUM_PAYMENTS)
                    if cl is None and vv[col].get('CapitalLeasedAssetsGross'):
                        flags.append(LEASE_TOTAL_NOT_STATED)
                # the elements the figure is cited under: the present-value parts when both are tagged or when the
                # figure is their sum (no CapitalLeaseObligations total in the column), else the total. NVDA FY2018:
                # only CapitalLeaseObligationsCurrent 5 is tagged; citing it as CapitalLeaseObligations named a fact
                # the filing does not carry and the serve rejected the sum (no stored fact for the part)
                cl_parts = (['CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent'] if both else
                            [] if (vv[col].get('CapitalLeaseObligations') or cap_und.get('CapitalLeaseObligations')) else
                            [t for t in ('CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent') if t in vv[col] or t in cap_und])
                if stated_outside and cl is not None and cl == vv[col].get(PV_MINIMUM_PAYMENTS) and not cl_parts: cl_parts = [PV_MINIMUM_PAYMENTS]
                if cap_loc:
                    # one figure per location member: Current + Noncurrent when tagged, else the total; duplicates once
                    bym = {}
                    for t, m, v in sorted(set(cap_loc)):
                        bym.setdefault(m, {})[t] = v
                    cap_loc = []
                    for m, d in bym.items():
                        parts = [t for t in ('CapitalLeaseObligationsCurrent', 'CapitalLeaseObligationsNoncurrent') if t in d]
                        cap_loc += [(t, m, d[t]) for t in parts] if parts else [('CapitalLeaseObligations', m, d['CapitalLeaseObligations'])]
                    outs = [(t, m, v) for t, m, v in cap_loc if not DEBT_MEMBER.search(m)]
                    ins = [(t, m, v) for t, m, v in cap_loc if DEBT_MEMBER.search(m)]
                    for t, m, v in outs:
                        nodes.append((t, v, 'NOTE', f"pre-842 capital lease located in {m.split(':')[-1]} (instance BalanceSheetLocationAxis): outside debt"))
                    if ins: flags.append('capital lease located in a debt line (' + ','.join(m.split(':')[-1] for _, m, _ in ins) + '): not added')
                elif cl:
                    in_total = lease_in_debt_total(arcs, stated_total, nodes, 'CapitalLeaseObligations')
                    if pars & tags: flags.append('capital lease inside a debt line (calc parent): not added')
                    elif 'CapitalLeaseObligations' in in_total or len(in_total) == 2:
                        flags.append("capital lease inside the filer's own debt total (calculation): not added")
                    elif pars and pars & set(onbs):
                        why_ = f"pre-842 capital lease, calc parent {'/'.join(sorted(pars))} is not a debt line"
                        if cl_parts:   # cite the present-value parts under their own elements (AMZN 2016: CapitalLeaseObligations is the gross 9,406)
                            nodes += [(t, vv[col].get(t, cap_und.get(t)), 'NOTE', why_) for t in cl_parts]
                        else:
                            nodes.append(('CapitalLeaseObligations', cl, 'NOTE', why_))
                    elif (f['a'], 'CapitalLeaseObligations') in LEASE_TEXT:
                        # location evidence 5: the filing's own sentence places the liabilities outside debt lines (rules/lease_location_text.csv)
                        why_ = f"pre-842 capital lease outside debt lines, as the filing states: '{LEASE_TEXT[(f['a'], 'CapitalLeaseObligations')]['quote'][-80:]}'"
                        if cl_parts:
                            nodes += [(t, vv[col].get(t, cap_und.get(t)), 'NOTE', why_) for t in cl_parts]
                        else:
                            nodes.append(('CapitalLeaseObligations', cl, 'NOTE', why_))
                    elif (tie := d23_tie(arcs, vv[col], {t: v for t, v, *_ in nodes})):
                        # D23: the debt note's total ties exactly to non-lease components, so the capital lease is outside it
                        why_ = f'pre-842 capital lease outside the debt total ({tie})'
                        if cl_parts:
                            nodes += [(t, vv[col].get(t, cap_und.get(t)), 'NOTE', why_) for t in cl_parts]
                        else:
                            nodes.append(('CapitalLeaseObligations', cl, 'NOTE', why_))
                    else:
                        # no location evidence: TMUS, WFC, CVS and DIS keep capital leases inside their debt-note
                        # totals, so absence is not evidence for capital leases; a reader decides (D23 needs an exact tie)
                        flags.append(f'READER CHECK: capital lease {cl} in a note with no location member, calc arc, lease-named debt line or exact debt-note tie: not added')
            if any(n[2] == f"BS R{l['rep']}:{l['ln']}" for n in nodes for l in region if l['ln'] in unproven_lease):
                flags.append(OPERATING_AS_FINANCE)
            if OPERATING_AS_FINANCE in flags or LEASE_TOTAL_NOT_STATED in flags:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='',
                                value='', flags='; '.join(flags), fl_loc=loc or ''))
                continue
            nodes += slb_current(nodes, (LEASES.get(f['a']) or {}), col)
            # Dhairya 2026-11-16 (AMZN): (a) the current portion of long-term debt is debt wherever it is printed: a claim of the
            # noncurrent element with no current debt part takes the note's LongTermDebtCurrent (AMZN prints it inside 'Accrued expenses
            # and other'), unless a calc arc places it inside a claimed line; (b) pre-842 build-to-suit 'finance lease obligations' are
            # financing obligations like capital leases: added when the filing has no ASC 842 finance lease (FinanceLeaseLiability)
            nt = {t.split('[')[0] for t, *_ in nodes}
            # a current debt line claimed by its label ('Current maturities of long-term debt' NotesAndLoansPayableCurrent) already holds the
            # current portion: the note's LongTermDebtCurrent beside it would count it twice
            if 'LongTermDebtNoncurrent' in nt and not nt & CURRENT_DEBT and not current_by_label(nodes) and vv[col].get('LongTermDebtCurrent') and not any(c == 'LongTermDebtCurrent' for p in tags for g in arcs.get(p, {}).values() for c, _ in g):
                nodes.append(('LongTermDebtCurrent', vv[col]['LongTermDebtCurrent'], 'NOTE', 'current portion of long-term debt printed inside a non-debt line: debt wherever it sits (ruling 2026-11-16)'))
            if not any(t.startswith('FinanceLeaseLiability') for t in nt) and not fl and not on_face_lease:
                for t in ('FinanceLeaseObligationsCurrent', 'FinanceLeaseObligationsNoncurrent'):
                    if vv[col].get(t): nodes.append((t, vv[col][t], 'NOTE', 'pre-842 build-to-suit finance lease obligation: a financing obligation (ruling 2026-11-16)'))
            cip_badge, cip_held = [], []
            for l in cip_lines:
                v = l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])
                if v is None: v = taken.get((l['tag'], col))
                if v == 0 or (v is None and not hidden(l)): continue
                part = cip_debt_part(dimensioned, col)
                if part and (v is None or part[0][1] <= v):
                    nodes.append((part[0][0], part[0][1], 'NOTE', f"the debt part of '{l['lb']}', from the filing's split for consolidated variable interest entities"))
                    cip_badge.append(f"debt part of {l['lb']}")
                else:
                    cip_held.append(l['lb'])
            if cip_held:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['cip_combined_line_unsplit: ' + ' | '.join(cip_held)]), fl_loc=loc or ''))
                continue
            held_notes = []
            for l in holder_lines:
                v = value_at(l)
                if v == 0 or (v is None and not hidden(l)): continue
                noted = v is not None and debt_note_total(vv[col], sum((x for _, x, *_ in nodes), D(0)) + v)
                if noted:
                    nodes.append((l['tag'], v, f"BS R{l['rep']}:{l['ln']}", f"payable to holders of notes the filer's debt total includes ({noted})"))
                else:
                    held_notes.append(l['lb'])
            if held_notes:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['structured_note_unclassified: ' + ' | '.join(held_notes)]), fl_loc=loc or ''))
                continue
            if not nodes and dashes:
                # an absent fact is not a printed dash (Dhairya 2026-12-27): without a zero fact, zero is served only when the 10-K
                # face literally prints a dash on every claimed line, no member carries a figure, and no repo line beside it has one
                # (repos are never debt, D05, but a zero next to secured funding stays held: NBHC)
                repo = any(REPO.match(l['tag']) and value_at(l) for l in region)
                # nor beside a liability line that names borrowing and prints a figure no rule claimed (MannKind 'Midcap credit facility')
                unclaimed = any(value_at(l) and DASH_BLOCKING_WORD_LB.search(NOTE_REF_LB.sub(' ', l['lb'])) for l in region
                                if a_ln < l['ln'] < liab_ln and l['ln'] not in considered and not l['tag'].endswith(('Abstract', 'Member')))
                printed_dash = not repo and not unclaimed and all((f['a'], col, l['tag']) in PRINTED_DASH and not any(v for _, _, v in dimensioned.get((l['tag'], col), ()))
                                                for l, _ in dashes)
                if printed_dash:
                    l, why = dashes[0]
                    # every dashed line is cited; one zero part is served, so the others are named beside it
                    also = ', '.join(f"{x['tag']} at R{x['rep']} line {x['ln']}" for x, _ in dashes[1:])
                    nodes = [(l['tag'], D(0), f"BS R{l['rep']}:{l['ln']}", why + ', printed dash on the 10-K face' + (f', also dashed {also}' if also else ''))]
                elif (repo and (liab := next((l for l in lines if l['ln'] > a_ln and l['tag'] == 'Liabilities'), None))
                      and not any(v for l, _ in dashes for _, _, v in dimensioned.get((l['tag'], col), ()))
                      and not any(v and DEBT.match(t) and not NOTDEBT.search(t) and not REPO.match(t) for t, v in vv[col].items())
                      and repo_only_zero([l for l in region if a_ln < l['ln'] < liab['ln'] and not l['tag'].endswith(('Abstract', 'Member'))],
                                         value_at, hidden, value_at(liab))):
                    l, why = dashes[0]
                    nodes = [(l['tag'], D(0), f"BS R{l['rep']}:{l['ln']}",
                              why + ', the liabilities section ties to total liabilities and its only borrowing lines with a figure are repos')]
                    flags.append(REPO_ZERO_BADGE)
                else:
                    flags += [f"{l['tag']} has no value in this column" for l, _ in dashes]
            royal = [(t.split('[')[0], v) for t, v, _, why in nodes if SALE_WHY in why]
            if royal:
                why_not = None
                if 'notes' not in f: why_not = 'royalty_note_total_needs_notes_extract'
                else:
                    more = royalty_note_excess({t for t, _ in royal}, sum((v for _, v in royal), D(0)), vv[col], member_facts_of(f['notes']), col)
                    if more and more[1]:
                        nodes.append((more[1], more[0] - sum((v for _, v in royal), D(0)), 'NOTE',
                                      f"{SALE_WHY}: the note's total of the royalty liability is {more[0]}; the part not on the claimed line is {more[1]}"))
                    elif more: why_not = f'royalty_note_total_exceeds_face: {more[0]}'
                if why_not:
                    out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                    tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                    flags='; '.join(flags + [why_not]), fl_loc=loc or ''))
                    continue
            # a royalty obligation the filer's own debt note totals as debt is debt (ASC 470-10), badged
            royal_lines = [(l, v) for l in region if a_ln < l['ln'] < e_ln and l['ln'] not in considered
                           for v in [l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])]
                           if v and royalty_lines_left_out([l], lambda _l: v, hidden)]
            noted_total = royal_lines and nodes and debt_note_total(vv[col], sum((v for _, v, *_ in nodes), D(0)) + sum((v for _, v in royal_lines), D(0)))
            note_badge = []
            if noted_total:
                for l, v in royal_lines:
                    nodes.append((l['tag'], v, f"BS R{l['rep']}:{l['ln']}", f"royalty obligation the filer's debt note totals as debt ({noted_total} {sum((x for _, x, *_ in nodes), D(0)) + v})"))
                    note_badge.append(l['lb'])
            else:
                royal_lines = []
            with_facility = set()   # this column only: `considered` is the filing's
            face_line_labels = {f"BS R{l['rep']}:{l['ln']}": l['lb'] for l in lines}
            if any(FACILITY_WHY in why for _, _, _, why in nodes):
                # a facility balance never stands alone beside other printed borrowings (MannKind FY2020 'Paycheck Protection Program
                # loan', FY2021 'Promissory notes'): every other borrowing line of the liabilities section is debt with it
                held_by = descendants(arcs, {t.split('[')[0] for t, *_ in nodes}, onbs)
                for l in region:
                    v = l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])
                    if (v and a_ln < l['ln'] < e_ln and l['ln'] not in considered and l['tag'] not in held_by and l['prole'] != 'totalLabel'
                            and not l['tag'].endswith(('Abstract', 'Member')) and l['ln'] not in {x['ln'] for x, _ in royal_lines}
                            and UNCLAIMED_BORROWING_LB.search(NOTE_REF_LB.sub(' ', l['lb'])) and not NOT_BORROWING_LB.search(l['lb'])
                            and not NOT_BORROWING_TAG.search(l['tag']) and not REPO.match(l['tag']) and not AFFIL.match(l['tag'])):
                        nodes.append((l['tag'], v, f"BS R{l['rep']}:{l['ln']}", f"borrowing line beside the credit facility ('{l['lb']}')"))
                        with_facility.add(l['ln'])
            if kind == 'comparative':   # a line the filing prints only for the earlier year (pre-842 'Lease financing obligation')
                held_by = descendants(arcs, {t.split('[')[0] for t, *_ in nodes}, onbs)
                for l in region:
                    v = vv[col].get(l['tag'])
                    if (l['val'] is None and v and a_ln < l['ln'] < e_ln and l['ln'] not in considered and l['tag'] not in held_by
                            and l['prole'] != 'totalLabel' and not l['tag'].endswith(('Abstract', 'Member')) and not REPO.match(l['tag'])
                            and l['tag'] not in {t for t, *_ in nodes} and comparative_only_debt(f['a'], l, v)):
                        nodes = nodes + [(l['tag'], v, f"BS R{l['rep']}:{l['ln']}", f"X270: a debt line the filing prints for the earlier year only ('{l['lb']}')")]
                        main_skips.add(f"BS R{l['rep']}:{l['ln']}")
                        with_facility.add(l['ln'])   # claimed here, so not an unclaimed borrowing below
            # a member-only line whose figure a claimed consolidated line already holds is counted there (Corebridge: the debt total
            # 12,392 includes the 1,938 of consolidated investment entities printed beside it)
            inside_total = parts_inside_totals(nodes, f.get('facts') or '', col)
            if inside_total:
                note_badge += [face_line_labels.get(loc_, t) for t, _, loc_, _ in inside_total]
                nodes = [n for n in nodes if n not in inside_total]
            lease = lease_note_total(nodes, [l for l in region if a_ln < l['ln'] < e_ln], f['a'], vv[col].get('FinanceLeaseLiability'),
                                     lambda l: l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag']))
            if lease:
                nodes, covered = lease
                with_facility |= covered   # the lease lines are inside the note's total: not unclaimed borrowings
                note_badge.append('finance lease total from the lease note')
            # a loan inside a line that is not captioned as borrowing (Dhairya 2026-12-27): the note's reading decides, not the caption
            by_main = {n[2] for n in nodes if n[2] not in main_skips and '[' not in n[0]}
            inside_lines = {f"BS R{l['rep']}:{l['ln']}": l for l in region if a_ln < l['ln'] < e_ln and not l['tag'].endswith(('Abstract', 'Member'))
                            and (v := l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag']))
                            and (related_payable(l) or ACQUISITION_PAYABLE.search(l['lb']) or (f['a'], col, l['tag']) in PAYABLES_LOANS
                                 or (f"BS R{l['rep']}:{l['ln']}" in by_main and nonborrowing_caption(f['a'], l, v)))}
            claimed_inside = {n[2]: n for n in nodes if n[2] in inside_lines}
            nodes = [n for n in nodes if n[2] not in inside_lines]
            by_segment = {t.split('[')[0] for t, *_ in nodes if any('BusinessSegments=' in seg for _, seg, _ in dimensioned.get((t.split('[')[0], col), ()))}
            gated, unread, unsaid, interbank = face_gate(nodes, f['a'], {l['tag']: l['lb'] for l in lines}, by_segment, kind)
            # Dhairya 2026-12-27: until a filing's captions are read the column serves as main does. It holds only when a caption
            # that was read makes the claim depart from main's and another line of the column is unread
            on_main = [n for n in nodes if n[2] not in main_skips]   # main claims a line by place only on its borrowing caption
            skipped = {n[0].split('[')[0] for n in nodes if n[2] in main_skips}
            if unread and (interbank or any(t not in skipped for t, _ in unsaid) or [id(n) for n in gated if n[2] not in main_skips] != [id(n) for n in on_main]
                           or any(n[2] in main_skips for n in gated)):
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}' + (': printed caption not read]' if t.split('[')[0] in unread else ']') for t, v, loc_, why in nodes),
                                r_pages='', value='', flags='caption_unread', fl_loc=loc or ''))
                continue
            if unsaid:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, _ in unsaid), parts='; '.join(f"{t}: printed '{c}'" for t, c in unsaid),
                                r_pages='', value='', flags='face_caption_unclear: ' + ' | '.join(c.replace(';', ',') for _, c in unsaid), fl_loc=loc or ''))
                continue
            nodes = gated
            stated = [n for n in nodes if INTERBANK_LINES.get((f['a'], col, n[0])) == n[1]]
            nodes = [n for n in nodes if n not in stated]
            interbank += stated
            # the filing states overnight interbank borrowing as a PART of a claimed line (BSRR 'Other borrowings' holds 130.0 million
            # of fed funds, itemized in the MD&A): the part is taken out (D05)
            interbank_part = [(t, -INTERBANK_LINES[f['a'], col, t], loc_,
                               f"{' and '.join(EXCLUDED[k] for k in sorted(INTERBANK_KINDS.get((f['a'], col, t)) or {'fed'}))} inside the line, as the filing states")
                              for t, v, loc_, _ in nodes if 0 < INTERBANK_LINES.get((f['a'], col, t), D(0)) < v]
            unsplit = []
            for loc_, l in inside_lines.items():
                reading = PAYABLES_LOANS.get((f['a'], col, l['tag']))
                with_facility.add(l['ln'])
                verdict = reading and loan_verdict(reading, l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag']))
                if reading is None:   # not read: as the prior path has it, and listed
                    if loc_ in claimed_inside and loc_ not in main_skips: nodes.append(claimed_inside[loc_])
                    flags.append('nonborrowing_line_note_unread: ' + l['lb'].replace(';', ','))
                elif verdict == 'loan':
                    nodes.append((l['tag'], D(reading['amount']), 'NOTE', f"a loan inside '{l['lb']}': {reading['cite']}".replace(';', ',')))
                    note_badge.append(reading['wording'])
                elif verdict == 'unsplit':
                    unsplit.append(l['lb'])
            if unsplit:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['borrowing_inside_nonborrowing_line_unsplit: ' + ' | '.join(x.replace(';', ',') for x in unsplit)]), fl_loc=loc or ''))
                continue
            total = sum((v for _, v, *_ in nodes), D(0))
            face_lb = {f"BS R{l['rep']}:{l['ln']}": l['lb'] for l, _ in cand}
            vie_locs = {f"BS R{l['rep']}:{l['ln']}" for l, _ in cand if l['ln'] in vie_section}
            face_line = {f"BS R{l['rep']}:{l['ln']}": l for l, _ in cand}
            other_col = prior if kind == 'own' else own
            badged = [n for t, v, loc_, _ in nodes if loc_ in face_lb
                      and (n := badge_name(face_lb[loc_], t, kind) or (face_lb[loc_].rstrip(' :,') + ' of consolidated variable interest entities' if loc_ in vie_locs else None)
                           or vie_member_badge(dimensioned, face_line[loc_], t, v, col, other_col))]
            badged += [n for l in sect if (n := badge_name(l['lb'], l['tag'], kind))]
            seg_badge = ['sum of segments of ' + ' + '.join(summed)] if summed else []
            if badged or cip_badge or seg_badge or note_badge or entity_named: flags.append(vie_badge(badged + entity_named + cip_badge + seg_badge + note_badge))
            inside = descendants(arcs, {t.split('[')[0] for t, *_ in nodes}, onbs)
            left_lines = [l for l in region if a_ln < l['ln'] < liab_ln and l['ln'] not in considered and l['tag'] not in inside and l['ln'] not in with_facility
                          and l['ln'] not in {x['ln'] for x, _ in royal_lines}]
            value_of = lambda l: l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag'])
            # an intercompany balance with no consolidated figure is a subsidiary's own block, eliminated on consolidation (Omega
            # FY2016 'Intercompany loans payable' of the operating partnership)
            left_lines = [l for l in left_lines if value_of(l) is not None or not re.search(r'(?i)inter-?company', l['tag'] + ' ' + l['lb'])]
            entity_value = {l['ln']: x for l in left_lines if value_of(l) is None
                            and (x := consolidated_entity_value(dimensioned, l['tag'], col)) is not None}
            left, why_left = royalty_lines_left_out(left_lines, value_of, hidden), 'royalty_named_line_not_claimed'
            new_badges = []
            parents = collections.defaultdict(set)
            for p, g in arcs.items():
                for grp in g.values():
                    for c, _ in grp: parents[c].add(p)
            if not left:   # any column: an unclaimed debt line whose value the face does not carry but facts do (member-only) holds
                left = [l['lb'] for l in left_lines if not l['tag'].endswith(('Abstract', 'Member')) and value_of(l) is None
                        and hidden(l) and debt_captioned(l, parents) and (f['a'], col, l['tag']) not in NOT_DEBT_LINES]
                why_left = 'unclaimed_debt_line_without_face_value'
            if not left and any(SALE_WHY in why for _, _, _, why in nodes):
                left, why_left = debt_lines_left_out(left_lines, value_of, nodes, hidden, parents), 'debt_incomplete_beside_royalty_sale'
            if not left:
                # a line whose balance a note reading already counts is not left out (BJ 'Current portion of long-term debt')
                # nor is a second element on a counted line's own printed row (SSB custom debentures element beside OtherBorrowings)
                counted = {(t.split('[')[0], v) for t, v, *_ in nodes}
                face_row_of = lambda tag, v: (printed_row(f['a'], tag, '', v) or {}).get('row')
                counted_rows = {(r, v) for t, v in counted if (r := face_row_of(t, v))}
                found = unclaimed_borrowing_captions([l for l in left_lines if (l['tag'], value_of(l)) not in counted
                                                      and (face_row_of(l['tag'], value_of(l)), value_of(l)) not in counted_rows
                                                      and (f['a'], col, l['tag']) not in NOT_DEBT_LINES],
                                                     lambda l: entity_value.get(l['ln'], value_of(l)), f['a'])
                claimed, left = claim_borrowing_lines(found, lambda l: entity_value.get(l['ln'], value_of(l)), nodes)
                why_left = 'unclaimed_borrowing_caption'
                for l, caption, header in claimed:
                    t, v, loc_ = l['tag'], entity_value.get(l['ln'], value_of(l)), f"BS R{l['rep']}:{l['ln']}"
                    part = INTERBANK_LINES.get((f['a'], col, t), D(0))
                    if part == v: continue   # the whole line is overnight interbank borrowing, as the filing states
                    nodes.append((t, v, loc_, f"face liability line whose printed caption says borrowing ('{caption}')".replace(';', ',')))
                    face_lb[loc_] = caption
                    if 0 < part < v:
                        interbank_part.append((t, -part, loc_, f"{' and '.join(EXCLUDED[k] for k in sorted(INTERBANK_KINDS.get((f['a'], col, t)) or {'fed'}))} inside the line, as the filing states"))
                    name = badge_name(l['lb'], t, kind)
                    if not name and LINE_BADGED.search(caption): name = caption
                    if not name and l['ln'] in vie_section: name = caption + ' of consolidated variable interest entities'
                    if not name and (CONSOLIDATED_HEADER.search(header) or l['ln'] in entity_value): name = caption + ' of consolidated investment entities'
                    if name: new_badges.append(name)
                if any(LEASE_HOLDING_TAG.search(re.sub(r'Excluding[A-Za-z]*', '', l['tag'])) for l, _, _ in claimed):
                    # the claimed line's element says debt and leases: the lease note's figure is already inside it (LKQ)
                    nodes = [n for n in nodes if not (n[2] == 'NOTE' and FIN_LEASE_FACT.match(n[0]))]
                if any(SURPLUS_NOTE.search(t + ' ' + face_lb.get(loc_, '')) for t, _, loc_, _ in nodes if loc_.startswith('BS ')):
                    new_badges.append('surplus notes')   # Dhairya 2026-12-27: a surplus note presented as a GAAP balance sheet liability is in
                if new_badges:
                    named = [x for x in flags if x.startswith('perimeter:includes ')]
                    lines_named = [x for flag in named + [vie_badge(new_badges)] for x in flag[len('perimeter:includes '):].split(' + ')]
                    flags = [x for x in flags if x not in named] + ['perimeter:includes ' + ' + '.join(dict.fromkeys(lines_named))]
                # mandatorily redeemable preferred stock the filer classifies as a liability (ASC 480) is in (Dhairya 2026-12-27);
                # printed after the 'Liabilities' total it is temporary equity and is not
                for l in region:
                    if (total_ln is not None and a_ln < l['ln'] < total_ln and MANDATORY_PREFERRED_LB.search(l['lb'])
                            and not re.search(r'(?i)dividend|interest', l['lb']) and (v := value_of(l)) and v > 0
                            and not any(n[2] == f"BS R{l['rep']}:{l['ln']}" for n in nodes)):
                        nodes.append((l['tag'], v, f"BS R{l['rep']}:{l['ln']}", 'mandatorily redeemable preferred stock classified as a liability (ASC 480)'))
                        named = [x for x in flags if x.startswith('perimeter:includes ')]
                        said = [x for flag in named for x in flag[len('perimeter:includes '):].split(' + ')]
                        flags = [x for x in flags if x not in named] + ['perimeter:includes ' + ' + '.join(dict.fromkeys(said + ['mandatorily redeemable preferred stock']))]
                # a discount printed as its own deducted line is netted: the total is the carrying amount (GTLL 'Debt discounts')
                # not where a counted line says 'net' or is itself the printed total of its block (Southern Company 'Long-term Debt')
                if nodes and total_ln is not None and not any(re.search(r'(?i)\bnet\b', face_line[n[2]]['lb']) or face_line[n[2]]['prole'] == 'totalLabel'
                                                              for n in nodes if n[2] in face_line):
                    counted = {n[0].split('[')[0] for n in nodes}
                    for l in region:
                        if (l['neg'] and l['tag'] not in descendants(arcs, counted, onbs) and any(face_line[n[2]]['ln'] < l['ln'] for n in nodes if n[2] in face_line) and CONTRA_DEBT_TAG.match(l['tag']) and a_ln < l['ln'] < total_ln and l['prole'] != 'totalLabel'
                                and (v := value_of(l)) and v > 0):
                            nodes.append((l['tag'], -v, f"BS R{l['rep']}:{l['ln']}", f"'{l['lb']}' printed as a deduction from the debt lines".replace(';', ',')))
                for t, v in vie_debt_in_gap(lines, a_ln, total_ln, nodes, value_of, dimensioned, col, vv[col].get('Liabilities')):
                    nodes.append((f'{t}[ConsolidatedEntities=VariableInterestEntityPrimaryBeneficiary]', v, 'NOTE', 'debt of the consolidated variable interest entities, printed in their block'))
                    named = [x for x in flags if x.startswith('perimeter:includes ')]
                    said = [x for flag in named for x in flag[len('perimeter:includes '):].split(' + ')]
                    flags = [x for x in flags if x not in named] + ['perimeter:includes ' + ' + '.join(dict.fromkeys(said + ['debt of consolidated variable interest entities']))]
                total = sum((v for _, v, *_ in nodes), D(0))
            if left:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + [why_left + ': ' + ' | '.join(x.replace(';', ',') for x in left)]), fl_loc=loc or ''))
                continue
            # a claimed debt line with no value and no member parts is never dropped: the column is held (IONS FY2025 convertible notes
            # 1,319,325 thousand on an extract without `dims`)
            if any(x.endswith('has no value in this column') for x in flags):
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['debt_line_without_value' + ('' if 'dims' in f else '_needs_dims_extract')]), fl_loc=loc or ''))
                continue
            unsure = [l for l in unknown_od if (l['val'] if kind == 'own' and l['val'] is not None else vv[col].get(l['tag']))]
            if unsure:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(l['tag'] for l in unsure), parts='; '.join(f"{l['tag']} [BS R{l['rep']}:{l['ln']} '{l['lb']}': bank or book overdraft not stated]" for l in unsure),
                                r_pages='', value='', flags='overdraft_type_unknown', fl_loc=loc or ''))
                continue
            unsure = [l for l in unread_place if value_at(l)]
            if unsure:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(l['tag'] for l in unsure), parts='; '.join(f"{l['tag']} [BS R{l['rep']}:{l['ln']} XBRL label '{l['lb']}': printed caption not read]" for l in unsure),
                                r_pages='', value='', flags='face_caption_not_read', fl_loc=loc or ''))
                continue
            if repo_comb:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(l['tag'] for l in repo_comb), parts='; '.join(f"{l['tag']} [BS R{l['rep']}:{l['ln']} holds fed funds purchased / repos with other borrowings]" for l in repo_comb),
                                r_pages='', value='', flags='debt_incl_repos (ruling 2026-11-14 d)', fl_loc=loc or ''))
                continue
            less, unclear = repo_parts(dimensioned, nodes, col, f['a'])
            less += interbank_part
            unclear += [t for t, *_ in nodes if (f['a'], col, t.split('[')[0]) in MIXED_REPO_LINES]
            if unclear:
                out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col, status='combined',
                                tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes), r_pages='', value='',
                                flags='; '.join(flags + ['repos_inside_line_without_one_amount: ' + ' | '.join(unclear)]), fl_loc=loc or ''))
                continue
            if less or interbank:
                nodes += less
                total = sum((v for _, v, *_ in nodes), D(0))
                named = [x for x in flags if x.startswith('perimeter:includes ')]
                out_ = ' and '.join(w for w in EXCLUDED.values() if any(w in why.split(' inside the line')[0] or why.startswith(w) for *_, why in less) or (w == EXCLUDED['fed'] and any(INTERBANK_KINDS.get((f['a'], col, n[0]), {'fed'}) & {'fed'} for n in interbank)))
                flags = [x for x in flags if x not in named] + [REPO_NET_BADGE + out_ + ')' + (' and includes ' + named[0][len('perimeter:includes '):] if named else '')]
            out.append(dict(cik=f['cik'], accession=f['a'], filing_period=f['p'], column=kind, period_end=col,
                            status=('component_sum' if len(nodes) > 1 or seg_columns else 'mapped') if nodes else 'not_presented',
                            tags='+'.join(t for t, *_ in nodes), parts='; '.join(f'{t}={v} [{loc_} {why}]' for t, v, loc_, why in nodes),
                            r_pages='+'.join(loc_ for _, _, loc_, _ in nodes), value=str(total) if nodes else '', flags='; '.join(flags), fl_loc=loc or ''))
    return out
# 'Liabilities from inventory not owned, net of debt issuance costs' (HOV): the debt word names what was netted off, not the line
NET_OF_DEBT_COSTS = re.compile(r'(?i)\bnet of[^,;()]*\b(issuance|financing) costs?\b')


# Dhairya 2026-12-27 (NBHC): 0 beside repos is served only on structural proof that the face carries no other borrowing
REPO_ZERO_BADGE = 'derived:zero_balance:excludes repurchase agreements'
BORROWING_ANY = re.compile(r'(?i)debt|borrow|\bloans?\b|\bnotes?\b|advance|\bbonds?\b|debenture|subordinat|credit|financ|lease|securiti[sz]|'
                           r'commercial paper|overdraft|obligation|home loan|fhlb|preferred')


def repo_only_zero(section, value_of, hidden, total):
    """True when the face liabilities `section` (its lines before the 'Liabilities' total) is fully enumerated, its printed
    lines adding to `total` with every printed subtotal standing for the run it sums, holds a repo line, and no other line
    with a figure is a borrowing by element or wording. A line that may hide a figure fails it."""
    items, repo = [], False
    for l in section:
        v = value_of(l)
        if v is None:
            if hidden(l): return False
            continue
        if REPO.match(l['tag']):
            if re.search(r'(?i)borrow|debt|\bloans?\b|\bnotes?\b|advance', l['lb']): return False   # repos printed with other borrowings
            repo = repo or v != 0
        elif v and (DEBT.match(l['tag']) or BORROWING_ANY.search(re.sub(r'(?i)operating lease', '', l['lb']))):
            return False
        if 'total' in (l.get('prole') or '').lower():
            k = next((k for k in range(1, len(items) + 1) if sum(items[-k:]) == v), 0)
            if k: del items[-k:]
        items.append(v)
    return bool(repo and total and sum(items) == total)


# X270 (Dominion FY2018): 'Long-Term Debt' is blank in the consolidated column (only the co-registrants print it) while the
# claimed 'Total long-term debt' under the same caption ties to the other lines it closes: the blank line holds nothing.
def closed_by_tied_total(region, claimed, line, value_of):
    """The claimed debt total that closes `line`'s captioned block, when the printed lines of the block add exactly to it."""
    after = [x for x in region if x['ln'] > line['ln']]
    total = next((x for x in after if x['prole'] == 'totalLabel' or x['tag'].endswith('Abstract')), None)
    if total is None or total['tag'] not in claimed or total['tag'].endswith('Abstract') or not SECTION_HEADER_LB.search(total['lb']): return None
    head = max((x['ln'] for x in region if x['ln'] < line['ln'] and x['tag'].endswith('Abstract')), default=None)
    if head is None: return None
    block = [value_of(x) for x in region if head < x['ln'] < total['ln']]
    printed = [v for v in block if v is not None]
    return total if printed and sum(printed, D(0)) == value_of(total) else None


# X270 (Ameriprise FY2017): a face with member columns leaves lines blank in the consolidated column. When total liabilities is
# exactly the printed lines plus the presented members' figures of the blank ones, those figures are the lines' values.
def members_complete_liabilities(section, value_of, facts, presented, total, col):
    """True when `section` (the face liability lines before the 'Liabilities' total, subtotals left out) adds to `total`, a blank
    line counting the figures its tag carries under the members the statement presents."""
    s, used = D(0), False
    for l in section:
        v = value_of(l)
        if v is None:
            hit = [(m, x) for by in (facts.get((l['tag'], col)) or {}).values() for m, x in by.items() if m in presented]
            if len({m for m, _ in hit}) != len(hit): return False
            v = sum((x for _, x in hit), D(0)); used = used or bool(hit)
        s += v
    return bool(used and total and s == total)


# X270 (Ameriprise 'Short-term borrowings' holds $50M of repos; Peoples Bancorp the same): repos and fed funds purchased are never
# debt (D05), also when only the debt note itemizes them inside a face borrowings line. The line less that component is served.
REPO_NET_BADGE = 'derived:printed_debt_lines-repurchase_agreements (excludes '   # + what was taken out + ')'
EXCLUDED = {'repo': 'repurchase agreements', 'fed': 'overnight interbank borrowings'}   # Dhairya: fed funds are OUT like repos (D05)
REPO_MEMBER = re.compile(r'^(SecuritiesSoldUnderAgreementsToRepurchase\w*|SecuritiesSoldUnderRepurchaseAgreements|FinancialAssetsSoldUnderAgreementsToRepurchase|'
                         r'FinancialAssetsSoldUnderAgreementToRepurchase|RepurchaseAgreements?(Retail|Wholesale|Customer)?)$')   # warehouse repo lines are loans
FEDFUNDS_MEMBER = re.compile(r'^FederalFundsPurchased\w*$')
DEBT_TYPE_AXES = ('ShortTermDebtType', 'DebtInstrument')


def _absent_components():
    """{(accession, period_end, tag): amount} of a negative 'other' column of a borrowings breakdown where the same filing prints a
    zero, or no, year-end balance for every excluded component it could hold (rules/absent_excluded_components.csv, each quoted)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'absent_excluded_components.csv')
    if not os.path.exists(p): return {}
    with open(p) as fh:
        return {(r['accession'], r['period_end'], r['tag']): D(r['amount']) for r in csv.DictReader(fh)}


ABSENT_COMPONENTS = _absent_components()


def repo_parts(dimensioned, nodes, col, accession):
    """(signed nodes taking out the repos / fed funds the filing itemizes inside claimed lines at `col`, the lines where it cannot).
    A component is netted only when the line's itemized parts of one debt-type breakdown, each with its printed sign, add up to the
    line. A breakdown counts when its only other axes are the consolidated view the line is read in."""
    less, unclear = [], []
    for t, v, loc_, _ in nodes:
        base, _, body = t.partition('[')
        if REPO.match(base) or 'Warehouse' in base: continue
        mine = dict(p.split('=', 1) for p in body.rstrip(']').replace(',', ';').split(';') if '=' in p)
        groups = {}   # (debt axes, view) -> {debt members: (pairs, {values})}
        for coreg, seg, x in dimensioned.get((base, col), ()):
            if coreg: continue
            pairs = [tuple(p.split('=', 1)) for p in seg.split(';') if p]
            debt = tuple((a, m) for a, m in pairs if a in DEBT_TYPE_AXES)
            rest = tuple((a, m) for a, m in pairs if a not in DEBT_TYPE_AXES)
            view = all(mine.get(a) == m or (a in ('ConsolidatedEntities', 'LegalEntity') and m.startswith('ConsolidatedEntit') and not mine) for a, m in rest)
            if not debt or not view: continue
            key = (tuple(a for a, _ in debt), rest)
            groups.setdefault(key, {}).setdefault(debt, (pairs, set()))[1].add(x)
        kind = lambda debt: ('repo' if any(REPO_MEMBER.match(m) for _, m in debt) else 'fed' if any(FEDFUNDS_MEMBER.match(m) for _, m in debt) else None)
        holding = [g for g in groups.values() if any(kind(d) and any(vals) for d, (_, vals) in g.items())]
        if not holding: continue
        answers = []
        for g in holding:
            if any(len(vals) != 1 for _, vals in g.values()): continue
            printed = {d: PRINTED_SIGN.get((accession, col, base, d[0][1]), next(iter(vals))) for d, (_, vals) in g.items()}
            if sum(printed.values(), D(0)) != v: continue
            answers.append({(d, printed[d]): g[d][0] for d in g if kind(d) and printed[d]})
        if not answers:
            for g in holding:
                taken = {d: next(iter(vals)) for d, (_, vals) in g.items() if kind(d) and len(vals) == 1 and next(iter(vals)) > 0}
                others = {x for d, (_, vals) in g.items() if not kind(d) and len(vals) == 1 for x in vals if x > 0}
                out_ = sum(set(taken.values()), D(0))
                if len(set(taken.values())) == 1 and (out_ == v or (v - out_) in others):
                    d = sorted(taken)[0]
                    answers.append({(d, taken[d]): g[d][0]})
        if not answers or len({sum(x for _, x in a) for a in answers}) != 1:
            unclear.append(t); continue
        # a balance cannot be negative: Peoples' 'Other (a)' prints (4) for fed funds, discount window advances AND debt issuance
        # costs, and the note splits none of it, so what is fed funds is not stated (PEBO FY2018)
        # Dhairya 2026-12-27: an 'other' column is left in the line only when the excluded components are printed as zero (or not at
        # all) at that date; then it is issuance cost alone (PEBO FY2018)
        negative = [(k, x) for k, x in answers[0] if x < 0]
        if negative and all(kind(d) == 'fed' and ABSENT_COMPONENTS.get((accession, col, base)) == x for d, x in negative):
            answers[0] = {key: pairs for key, pairs in answers[0].items() if key[1] >= 0}
        if any(x < 0 for _, x in answers[0]):
            unclear.append(f'{t} (the column taken out prints a negative balance: it mixes other items and its fed funds amount is not stated)'); continue
        for (debt, x), pairs in sorted(answers[0].items()):
            less.append((f"{'-' if x > 0 else ''}{base}[{','.join(f'{a}={m}' for a, m in pairs)}]", -x, loc_,
                         f'{EXCLUDED[kind(debt)]} the debt note itemizes inside the line'))
    return less, unclear


# X270 verify-2 (Banner 'Advances from FHLB' tagged FederalHomeLoanBankBorrowingsFairValueDisclosure): a liabilities-section line
# is claimed by its place and caption; a misused element never rejects it.
STRUCT_BORROWING_LB = re.compile(
    r'(?i)^((short[- ]term |long[- ]term |other )*(advances?|borrowings?) from (the )?(federal home loan banks?|fhlb)( of [a-z ]+?| \w+)?'
    r'|(federal home loan bank|fhlb)( of [a-z ]+?)?( \(fhlb\))? (advances|borrowings)( and other borrowings)?'
    r'|((other|short[- ]term|long[- ]term|subordinated|senior|secured|unsecured) )*(borrowings|debt|notes payable))'
    r'([\s,\-\u2013\u2014]*(net( of [\w ]+)?|(current|non[- ]?current|long[- ]?term)( portion)?))?$')


def borrowing_caption(caption):
    lb = ' '.join(PARENS.sub(' ', LABEL_NOISE.sub(' ', NOTE_REF_LB.sub(' ', caption))).split()).strip(' :,-\u2013\u2014')   # ENSG 'Long-term debt—less current maturities'
    return bool(STRUCT_BORROWING_LB.match(lb))


AT_FAIR_VALUE = re.compile(r'(?i),? at (estimated )?fair value')
# printed captions that carry a borrowing word on a line that is not the filer's debt
NOT_UNCLAIMED_PRINT = re.compile(r'(?i)customer|deposit|royalt|operating|supplier|client|securities|repurchase|overdraft|participations? sold')   # overdrafts have their own rule; ARI participations sold are not counted


# Dhairya 2026-12-27: crypto asset borrowings are an obligation to return the asset in kind at fair value, the family of
# securities borrowed and repos (D05): out, with no hold. A dollar loan settled in cash is printed as a loan and is not this.
IN_KIND_PRINT = re.compile(r'(?i)\b(crypto|digital)([- ]assets?)? borrowings?\b|\b(crypto|digital) assets? borrowed\b')


NOTE_NUMBER = re.compile(r'(?i)\bnotes? \d+\b')   # 'Asset retirement obligation  Note 8' is not a note payable


def _not_debt_lines():
    """(accession, column, tag) of liabilities lines the filing's own note shows are not debt (rules/not_debt_lines.csv, cited)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'not_debt_lines.csv')
    with open(p) as fh:
        return {(r['accession'], r['period_end'], r['tag']) for r in csv.DictReader(fh)}


NOT_DEBT_LINES = _not_debt_lines()


NET_OF_PRINT = re.compile(r'(?i)[,;]?\s*\b(net of|less)\b.*$')   # 'Mortgages payable, net of deferred financing costs' is the mortgage


# 'Loan payable, payroll protection program' is the loan, whatever the programme's name says (REBN); so is a mortgage, note or
# bond 'payable', which the word 'payable' alone would read as another kind of line
BORROWING_PAYABLE_PRINT = re.compile(r'(?i)^(?!.*\b(accounts|accrued)\b).*\b(loans?|notes?|bonds?|mortgages?|debentures?|financings?) payable\b')


def unclaimed_borrowing_captions(left_lines, value_of, accession):
    """(line, printed caption, header) of the liabilities-section lines that say borrowing, carry a figure and that no rule
    claimed. A borrowing line is never silently dropped (Dhairya 2026-12-27): claim_borrowing_lines counts it or the column
    holds. A line with no read caption is as on main."""
    out = []
    for l in left_lines:
        v = value_of(l)
        if not v or l['prole'] == 'totalLabel' or l['tag'].endswith(('Abstract', 'Member')) or REPO.match(l['tag']):
            continue
        row = printed_row(accession, l['tag'], l['lb'], v)
        if not row:
            continue
        caption = ' '.join(PARENS.sub(' ', NOTE_NUMBER.sub(' ', NOTE_REF_LB.sub(' ', row['printed_caption']))).split()).strip(' :,*')
        if ((printed_borrowing(caption, row.get('header') or '') or FACILITY_PRINT.search(caption)) and (not printed_other(NET_OF_COSTS_PRINT.sub('', caption)) or BORROWING_PAYABLE_PRINT.match(caption)) and not INTERBANK_CAPTION.match(caption)
                and not NOT_FINANCING_PRINT.search(NET_OF_PRINT.sub('', caption))
                and not NOT_BORROWING_LB.search(NET_OF_COSTS_PRINT.sub('', caption)) and not NOT_UNCLAIMED_PRINT.search(caption) and not IN_KIND_PRINT.search(caption)):
            out.append((l, row['printed_caption'], row.get('header') or ''))
    return out


# the captions that are a borrowing by their own words (the coordinator's list, 2026-12-27): anything looser ('long-term
# obligations', 'financing arrangement obligation') stays held
CLAIM_PRINT = re.compile(r'(?i)\b(notes?|bonds?|debentures?|borrowings?|borrowed (funds|money)|loans?|debt|commercial paper|mortgages?|'
                         r'credit (facilit\w+|agreements?)|lines? of credit|revolv\w+|financing facilit\w+|fhlb\w*|federal home loan|'
                         r'financing( arrangement)? obligations?|financings?|facilit(y|ies)|(finance|capital(ized)?) leases?)\b')
FACILITY_PRINT = re.compile(r'(?i)\bfacilit(y|ies)\b')
# a facility that is a building or an exit reserve, a payable to suppliers, the cost of arranging a financing (a contra amount),
# and equity or derivative 'financing' are not borrowing lines
NOT_FINANCING_PRINT = re.compile(r'(?i)accounts payable|^\s*collateralized financings?\s*$|\b(equity|warrants?|derivatives?)\b|\b(gaming|exit(ed)?|clos\w+|vacated|idle|restructur\w*)\b[\w \-]{0,20}\bfacilit|'
                                 r'\bfacilit\w+[\w \-]{0,15}\b(closing|closure|exit|consolidation|restructur\w*|related|leases?|rent|mandated|relocation|fees?)\b|'
                                 r'\bsale of (the )?facilit|\b(deferred|unamortized)\b[\w \-]*\b(financing|facility|debt)( issuance)? (costs?|fees?)\b|\bfees? payable\b')
# claimed lines a reader of the total must see named: a failed-sale / co-venture financing
LINE_BADGED = re.compile(r'(?i)financing( arrangement)? obligations?')
LEASE_HOLDING_TAG = re.compile(r'(?i)debt\w*(capital|finance)\w*lease')
LEASE_PRINT = re.compile(r'(?i)\b(finance|capital(ized)?) leases?\b')
SURPLUS_NOTE = re.compile(r'(?i)surplus ?(notes?|debentures?)')
CONSOLIDATED_HEADER = re.compile(r'(?i)consolidated (investment |variable interest )?(entit|funds)')
CONSOLIDATED_ONLY = re.compile(r'^(ConsolidatedEntities|LegalEntity|VariableInterestEntitiesByClassificationOfEntity)='
                               r'(VariableInterestEntityPrimaryBeneficiary\w*|Consolidated\w*(Funds|Entities)\w*);$')


def consolidated_entity_value(dimensioned, tag, col):
    """The one figure a line states for the consolidated funds or VIEs alone, when it states none for the whole."""
    got = {v for _, seg, v in dimensioned.get((tag, col), ()) if CONSOLIDATED_ONLY.match(seg)}
    return got.pop() if len(got) == 1 else None


def claim_borrowing_lines(found, value_of, nodes):
    """(claimed [(line, caption, header)], held [caption]) of the unclaimed borrowing lines. A line is claimed by its printed
    caption, once per printed figure. 'Long-term obligations' counts only where the element also says debt (KDP). A figure that is
    the sum of the other lines is a total and is held; finance leases already counted from the lease note are left to it."""
    noted = any(loc_ == 'NOTE' and re.search(r'FinanceLease|CapitalLease', t) for t, _, loc_, _ in nodes)
    claimed, held, seen = [], [], set()
    values = [v for _, v, *_ in nodes]
    for l, caption, header in found:
        v = value_of(l)
        words = ' '.join(NOTE_REFERENCE.sub(' ', NOTE_NUMBER.sub(' ', PARENS.sub(' ', NOTE_REF_LB.sub(' ', caption)))).split())
        says = CLAIM_PRINT.search(words) or (re.search(r'(?i)\blong[- ]term obligations\b', words) and re.search(r'(?i)debt', re.sub(r'Excluding[A-Za-z]*?Debt', '', l['tag'])))
        if LEASE_PRINT.search(words) and not re.search(r'(?i)debt|borrow|\bloans?\b|\bnotes?\b', words) and noted:
            continue
        others = values + [value_of(x) for x, *_ in claimed]
        if (not says or v < 0 or re.search(r'(?i)inventory financing', words) or MACHINE_NOT_BORROWING.search(NET_OF_COSTS_PRINT.sub('', words)) or re.match(r'(?i)total\b', words)
                or (len(others) > 1 and v == sum(others, D(0)))):
            held.append(caption)
        elif (l['ln'], v) not in seen and (l['tag'], v) not in seen:
            seen |= {(l['ln'], v), (l['tag'], v)}
            claimed.append((l, caption, header))
    return claimed, held


def comparative_only_debt(accession, line, value):
    """A line with a figure only in the earlier column that is debt: a finance lease or financing obligation by label, or a printed
    borrowing caption."""
    lb = NOTE_REF_LB.sub(' ', line['lb'])
    if (FIN_OBL_LB.search(lb) and not NOT_FIN_OBL_LB.search(line['lb'])) or failed_sale_financing(line['lb']):
        return True
    row = printed_row(accession, line['tag'], line['lb'], value)
    return bool(row and borrowing_caption(AT_FAIR_VALUE.sub('', row['printed_caption'])))


def parts_inside_totals(nodes, facts, col):
    """The member-only nodes on the consolidation axis whose figure is the same member's figure of a claimed consolidated line:
    the undimensioned value includes every consolidated entity, so adding the member again counts it twice."""
    members = {}
    for r in facts.split('~'):
        p = r.split('|')
        if len(p) == 6 and p[1] == col and not p[3] and CONSOLIDATION_MEMBER.match(p[4]):
            members[p[0], p[4].rstrip(';')] = D(p[5])
    plain = [t for t, _, loc_, _ in nodes if '[' not in t]
    out = []
    for n in nodes:
        t, v, _, _ = n
        base, _, body = t.partition('[')
        if body and any(members.get((other, body.rstrip(']'))) == v for other in plain if other != base):
            out.append(n)
    return out


CONSOLIDATION_MEMBER = re.compile(r'^ConsolidatedEntities=\w+;?$')
# one face line for operating and finance leases together
MIXED_LEASE_PRINT = re.compile(r'(?i)^(current (portion|maturities) of )?lease (liabilities|liability|obligations)(,? (current( portion)?|net of current portion))?$')


def lease_note_total(nodes, region, accession, stated, value_of):
    """(nodes, line numbers covered) where the face prints finance leases only inside lines that also hold operating leases (Watsco
    'Current portion of lease liabilities', 'Total long-term obligations'): debt is then the finance lease total the filing states.
    None unless every claimed node is such a mixed line, a sum of the lease lines, or a finance lease line."""
    def mixed(n):
        row = printed_row(accession, n[0], n[0], n[1])
        return bool(row and MIXED_LEASE_PRINT.match(' '.join(PARENS.sub(' ', NOTE_REF_LB.sub(' ', row['printed_caption'])).split()).strip(' :,*')))

    if not any(mixed(n) for n in nodes if '[' not in n[0]):
        return None
    operating = [l for l in region if l['tag'].startswith('OperatingLeaseLiabilit') and value_of(l)]
    finance = [l for l in region if l['tag'].startswith('FinanceLeaseLiabilit')]
    if stated is None or not operating:
        return None
    lease_sum = sum(value_of(l) for l in operating) + sum(value_of(l) or D(0) for l in finance)
    if not all(mixed(n) or n[1] == lease_sum or n[0].startswith('FinanceLeaseLiabilit') for n in nodes):
        return None
    covered = {l['ln'] for l in operating + finance}
    why = 'X270: the face prints finance leases inside lines that also hold operating leases; the finance lease total the filing states'
    return [('FinanceLeaseLiability', stated, 'NOTE', why)], covered


# not a balance of debt: fair value and schedule elements ('...IncludingCurrentMaturities' is a balance)
NOT_DEBT_TOTAL = re.compile(r'FairValue|Securit|Receivable|FaceAmount|Gross|Repayment')


def lease_in_debt_total(arcs, values_of, nodes, family):
    """The elements of `family` (total, Current, Noncurrent) that the filer's own debt total already holds: its calculation sums
    the lease into a debt total that equals the claimed lines (GOLF 'DebtAndCapitalLeaseObligations' 402,324 includes the
    non-current lease; APA 'LongTermDebt' 8,715 includes the lease; GABC via LongTermDebt), or into a long-term-debt total the
    filing gives no figure for while the claim counts long-term debt (AMP). The lease is then counted once, inside the lines."""
    up = collections.defaultdict(set)
    for parent, roles in arcs.items():
        for kids in roles.values():
            for c, w in kids:
                if w > 0: up[c].add(parent)
    claimed = [(t.split('[')[0], v) for t, v, *_ in nodes if not FIN_LEASE_FACT.match(t)]
    if not claimed:
        return set()
    total = sum((v for _, v in claimed), D(0))
    long_term = [v for t, v in claimed if t.startswith('LongTermDebt')]
    inside = set()
    for element in (family, family + 'Current', family + 'Noncurrent'):
        seen, todo = set(), [element]
        while todo:
            for p in up.get(todo.pop(), ()):
                if p in seen: continue
                seen.add(p); todo.append(p)
                if not DEBT_PARENT.search(p) or NOT_DEBT_TOTAL.search(p): continue
                stated = values_of(p)
                ties = lambda a, b: abs(a - b) <= tol(a, b)
                if stated:
                    if any(ties(x, total) or (p.startswith('LongTermDebt') and long_term and ties(x, sum(long_term, D(0)))) for x in stated):
                        inside.add(element)
                elif p.startswith('LongTermDebt') and long_term:
                    inside.add(element)
    return inside


def structural_borrowing(l):
    """A line whose XBRL label names a borrowing; like every face claim it counts only by its printed caption (face_gate)."""
    return bool(borrowing_caption(l['lb']) and l['val'] is not None and l['prole'] != 'totalLabel'
                and not l['tag'].endswith(('Abstract', 'Member')) and not REPO.match(l['tag']))


def member_facts_of(raw):
    """X238 (member-only debt lines): extract.sql `dims` -> {(tag, ddate): {axis: {member: value}}}."""
    out = {}
    for s in (raw or '').split('~'):
        x = s.split('|')
        if len(x) == 4 and '=' in x[3]:
            axis, member = x[3].split('=', 1)
            out.setdefault((x[0], x[1]), {}).setdefault(axis, {})[member] = D(x[2])
    return out


PARTIAL_AXIS = re.compile(r'BusinessSegments=|BusinessSectors=|ConsolidationItems=|ConsolidatedEntities=')
SEGMENT_AXES = ('BusinessSegments', 'BusinessSectors')


def single_member_facts(dimensioned, col):
    """member_facts_of's shape from extract.sql `facts`: the registrant's own facts with exactly one dimension at `col`."""
    out = {}
    for (tag, c), rows in dimensioned.items():
        if c != col: continue
        for coreg, seg, v in rows:
            if not coreg and seg.count(';') == 1 and 'LegalEntity=' not in seg:
                axis, member = seg.rstrip(';').split('=', 1)
                out.setdefault((tag, c), {}).setdefault(axis, {})[member] = v
    return out


def segment_splits(dimensioned, tag, col):
    """[(axis, member, value)] of a line stated by business segment: the registrant's facts whose only axes are the segment
    axis and ConsolidationItems. A segment figure further broken down (debt type, accounting-change columns) is not a split of
    the line."""
    out = {}
    for coreg, seg, v in dimensioned.get((tag, col), ()):
        axes = dict(x.split('=', 1) for x in seg.split(';') if '=' in x)
        axis = next((a for a in SEGMENT_AXES if a in axes), None)
        if not coreg and axis and set(axes) <= {axis, 'ConsolidationItems'}:
            out[(axis, axes[axis], axes.get('ConsolidationItems'))] = v
    return [(a, m, v) for (a, m, _), v in sorted(out.items(), key=lambda x: (x[0][0], x[0][1], x[0][2] or ''))]


def segment_tie(arcs, tag, printed, split_of, hidden):
    """The segment sum of `tag` ties to a total the filing prints: a calc group holding it whose parent has a consolidated value
    equal to the sum of its children (each child its consolidated value, else its own segment sum, else nil when nothing hides
    it). Returns the parent element, or None."""
    for parent, groups in arcs.items():
        total = printed(parent)
        if total is None: continue
        for kids in groups.values():
            if tag not in [c for c, _ in kids]: continue
            parts = []
            for c, w in kids:
                v = printed(c)
                if v is None and split_of(c): v = sum((x for _, _, x in split_of(c)), D(0))
                if v is None and not hidden(c): v = D(0)
                parts.append(None if v is None else v * w)
            if None not in parts and abs(sum(parts) - total) <= tol(total, *parts):
                return parent
    return None


def segment_totals_tie(arcs, claimed, printed, split_of, hidden):
    """A column that sums segments must be whole: every printed total whose calc group holds a claimed debt line ties too
    (Ford FY2020: DebtCurrent ties to total current liabilities, but total liabilities does not tie while the long-term segments
    stand beside a 291 consolidated 'Long-term debt'). Returns the totals that do not tie."""
    return [parent for parent, groups in arcs.items()
            if printed(parent) is not None and any(set(claimed) & {c for c, _ in kids} for kids in groups.values())
            and not any(segment_tie({parent: {0: kids}}, t, printed, split_of, hidden)
                        for kids in groups.values() for t in {c for c, _ in kids} & set(claimed))]


def all_facts_of(raw):
    """extract.sql `facts` -> (hidden, plain, taken, dimensioned). The gate judges only the primary registrant's own consolidated
    facts (Dhairya ruling 2026-12-26):
    - plain {(tag, ddate): the most precise consolidated value with no dimension};
    - hidden: the (tag, ddate) pairs with a non-zero figure of the registrant and no plain value that cannot be placed (one
      dimension, a segment split, or several different figures). A co-registrant subsidiary's facts are not evidence; zero facts
      behind a dash are a dash;
    - taken {(tag, ddate): value}: the figure of a printed line with no plain value, tagged once under two dimensions (RE FY2014
      senior notes 400,000K), or identically for ParentCompany and PartnershipInterest (a combined REIT filing: REG FY2016);
    - dimensioned {(tag, ddate): [(coreg, segments, value)]}.
    A three-field record with an empty value (an extract without segments) cannot be judged and stays hidden."""
    from resolve import unit
    hidden, values, taken, dimensioned = set(), {}, {}, {}
    for s in (raw or '').split('~'):
        x = s.split('|')
        if len(x) == 3:
            if x[2]:
                v, cur = D(x[2]), values.get((x[0], x[1]))
                if cur is None or unit(v) < unit(cur): values[(x[0], x[1])] = v
            else:
                hidden.add((x[0], x[1]))
        elif len(x) == 6:
            dimensioned.setdefault((x[0], x[1]), []).append((x[3], x[4], D(x[5])))
    for k, facts in dimensioned.items():
        if k in values: continue
        entity = {coreg: v for coreg, seg, v in facts if coreg and seg == f'LegalEntity={coreg};'}
        if entity.get('ParentCompany') and entity.get('ParentCompany') == entity.get('PartnershipInterest'):
            taken[k] = entity['ParentCompany']; continue
        own = [(seg, v) for coreg, seg, v in facts if not coreg and 'LegalEntity=' not in seg and v]
        if not own: continue
        # several different figures, a single member, or a segment / consolidation split: the printed line cannot be placed (Ford
        # prints its debt by segment only), so the column is held rather than served short
        if any(seg.count(';') == 1 or PARTIAL_AXIS.search(seg) for seg, _ in own) or len({v for _, v in own}) != 1:
            hidden.add(k)
        else:
            taken[k] = own[0][1]
    return hidden | set(values), values, taken, dimensioned


def member_parts(facts, presented, tag, col):
    """The value of a balance-sheet debt line the filing tags only with a member: the facts of the line's tag at the column date
    under the members the statement itself presents (its [Member] rows), one axis. Two presented axes are two views of the same
    line and must give the same total, else nothing is taken. Not a member list: the members are the filing's own face. Returns
    [(part tag 'Tag[Axis=Member]', value)]; [] when the statement presents none of the tag's members."""
    views = []
    for axis, by in sorted((facts.get((tag, col)) or {}).items()):
        hit = sorted((m, v) for m, v in by.items() if m in presented)
        if hit: views.append((axis, hit))
    if not views or len({sum((v for _, v in h), D(0)) for _, h in views}) != 1:
        return []
    axis, hit = views[0]
    return [(f'{tag}[{axis}={m}]', v) for m, v in hit]


def subtotal_parts(nodes, lines_of):
    """Double-count guard (SYF FY2016: 'Long-term Debt' 20,147 = securitization borrowings 12,388, tagged only with a member,
    + bank term loan 0 + senior notes 7,759): a claimed face line that equals the run of claimed face lines right above it,
    one of them member-only, is their subtotal. Returns the indices of that run (dropped; the printed total stays)."""
    order = sorted((i for i in range(len(nodes)) if lines_of[i] is not None), key=lambda i: lines_of[i])
    drop = set()
    for k, i in enumerate(order):
        total, run = D(0), []
        for j in reversed(order[:k]):
            if j in drop: break
            total += nodes[j][1]; run.append(j)
            if (total == nodes[i][1] and sum(1 for x in run if nodes[x][1]) >= 2 and any('[' in nodes[x][0] for x in run)):
                drop.update(run); break
    return drop


SLB_AXIS = 'SaleLeasebackTransactionDescriptionAxis'


def _month_end(d):
    """The FSN column of an instance date (the SEC's month-end rounding: 2017-07-01 -> 2017-06-30)."""
    import calendar
    from datetime import timedelta
    d = date.fromisoformat(d)
    return (d.replace(day=1) - timedelta(days=1) if d.day <= 15 else d.replace(day=calendar.monthrange(d.year, d.month)[1])).isoformat()


def slb_current(nodes, by_date, col):
    """RULEBOOK D21 (ruling 2026-12-25, VIAV FY2017 960.1M): a failed sale-leaseback's financing obligation is debt, current
    and noncurrent. When the claim takes the undimensioned CapitalLeaseObligationsNoncurrent and no current capital lease, and
    the instance tags CapitalLeaseObligationsCurrent ONLY per SaleLeasebackTransactionDescriptionAxis member, each member's
    current fact is added as the part 'CapitalLeaseObligationsCurrent[SaleLeasebackTransactionDescription=Member]', provided the
    same members' noncurrent facts sum exactly to the taken noncurrent (the members partition that one obligation)."""
    nc = [v for t, v, *_ in nodes if t == 'CapitalLeaseObligationsNoncurrent']
    if len(nc) != 1 or any(t.startswith('CapitalLeaseObligationsCurrent') or t == 'CapitalLeaseObligations' for t, *_ in nodes):
        return []
    cur, non = {}, {}
    for d, facts in by_date.items():
        if _month_end(d) != col: continue
        for t, m, v in facts:
            if not m.startswith(SLB_AXIS + '='): continue
            mem = m.split('=', 1)[1]
            if t == 'CapitalLeaseObligationsCurrent': cur[mem] = v
            elif t == 'CapitalLeaseObligationsNoncurrent': non[mem] = v
    if not cur or set(cur) - set(non) or sum(non.values(), D(0)) != nc[0]:
        return []
    out = []
    for mem, v in sorted(cur.items()):
        name = mem.rpartition(':')[2]
        name = name[:-len('Member')] if name.endswith('Member') and name != 'Member' else name
        out.append((f"CapitalLeaseObligationsCurrent[SaleLeasebackTransactionDescription={name}]", v, 'NOTE',
                    'current portion of a failed sale-leaseback financing obligation, tagged per transaction only (D21)'))
    return out


def load_evidence(root=None, cache_dir=None):
    """Committed instance evidence (SEC instances; FSN drops these dimensioned/extensible-list facts):
    - finance-lease location (FinanceLeaseLiability*StatementOfFinancialPositionExtensibleList): exam/eras/inputs-notes-eras.jsonl per
      accession, exam/inputs/notes.jsonl for the latest 10-K of each company ('FY0:' + cik);
    - pre-842 capital leases by BalanceSheetLocationAxis: line_map/_lease-locations-pre842-2026-11-14.csv (fills LEASES);
    - sale-leaseback obligations by SaleLeasebackTransactionDescriptionAxis: line_map/_debt-sale-leaseback-instance-2026-12-25.csv (D21).
    Plus the per-accession instance cache of standard_run (instance_evidence.py, cache_dir) for every other filing.
    Returns flloc."""
    import os
    root = root or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
    flloc = {}
    for l in open(os.path.join(root, 'exam', 'eras', 'inputs-notes-eras.jsonl')):
        o = json.loads(l)
        if 'fl_loc' in o: flloc[o['acc']] = o['fl_loc']
    for l in open(os.path.join(root, 'exam', 'inputs', 'notes.jsonl')):
        o = json.loads(l)
        if o.get('fl_loc'): flloc['FY0:' + o['cik']] = o['fl_loc']
    LEASES.clear()
    for r in csv.DictReader(open(os.path.join(root, 'line_map', '_lease-locations-pre842-2026-11-14.csv'))):
        LEASES.setdefault(r['adsh'], {}).setdefault(r['ddate'], []).append((r['tag'], r['balance_sheet_location_member'], D(r['value'])))
    import instance_evidence
    cf, cl = instance_evidence.load(cache_dir)
    for a, v in cf.items(): flloc.setdefault(a, v)
    for a, v in cl.items():
        if a not in LEASES: LEASES[a] = v
    load_slb(root)   # after the cache, so these rows never hide its facts
    return flloc


def load_slb(root=None):
    """Sale-leaseback financing obligations tagged per transaction (D21) from the committed instance evidence, into LEASES
    as (tag, 'SaleLeasebackTransactionDescriptionAxis=member', value) under the FSN month-end column."""
    import os
    root = root or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')
    for r in csv.DictReader(open(os.path.join(root, 'line_map', '_debt-sale-leaseback-instance-2026-12-25.csv'))):
        k = (r['tag'], f"{SLB_AXIS}={r['member']}", D(r['value']))
        cell = LEASES.setdefault(r['adsh'], {}).setdefault(r['ddate'], [])
        if k not in cell: cell.append(k)
def total_debt_all(filings, vals, tick, cache_dir=None):
    """total_debt rows for every filing (own and comparative column) from the standard extract (vals: standard_inputs.debt_vals) and the
    committed instance evidence; the former total_debt_all.csv."""
    if caption_store.require(): PRINTED_CAPTION.update(_printed_captions())   # fetched just now: read it in
    rows = run(filings, vals, load_evidence(cache_dir=cache_dir))
    for r in rows: r['ticker'] = tick.get(r['cik'].zfill(10), '')
    return hold_later_royalty_years(rows)


def hold_unread_filings(rows, manifest=None):
    """A filing whose caption read failed (the manifest's read_window.filings_not_read) serves nothing from it: which of its
    lines are borrowings is not known."""
    m = manifest or caption_store.read_manifest()
    unread = set((m or {}).get('read_window', {}).get('filings_not_read') or ())
    for r in rows:
        if r['accession'] in unread and r['value']:
            r.update(status='combined', value='', r_pages='', flags='caption_unread')


def hold_later_royalty_years(rows):
    """X212 (population audit 2026-12-21, SUPN FY2015): the FY2015 10-K printed convertible notes only; the FY2016 10-K restates the
    same date with a royalty-sale liability (497 + 30,031), which is debt. The own print omits it, so the own column is not the
    company's figure for the date and is held; the later column serves the year with the liability."""
    hold_unread_filings(rows)
    later = {(r['cik'], r['period_end']): r for r in rows if r['column'] != 'own' and SALE_WHY in r['parts']}
    for r in rows:
        x = later.get((r['cik'], r['period_end']))
        if x and r['column'] == 'own' and x['filing_period'] > r['filing_period'] and r['status'] in ('mapped', 'component_sum') and SALE_WHY not in r['parts']:
            r.update(status='combined', value='', tags=x['tags'], parts=f"restated in {x['accession']}: {x['parts']}", r_pages='',
                     flags='debt_restated_with_royalty_sale_liability')
    return rows
if __name__ == '__main__':
    import standard_inputs
    filings = json.load(open('filings.json')); notefacts = json.load(open('notefacts.json'))
    compfacts = json.load(open('compfacts.json')) if __import__('os').path.exists('compfacts.json') else {}
    tk = {r[1]: r[0] for r in csv.reader(open('tk.csv'))}
    rows = total_debt_all(filings, standard_inputs.debt_vals(filings, notefacts, compfacts), tk)
    w = csv.DictWriter(open('total_debt_all.csv', 'w', newline=''), fieldnames=['ticker'] + [k for k in rows[0] if k != 'ticker']); w.writeheader(); w.writerows(rows)
    print(len(rows), collections.Counter(r['status'] for r in rows))
