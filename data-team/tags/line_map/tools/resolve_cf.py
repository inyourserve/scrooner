"""Cash-flow family resolver (read-only): capex, share_buybacks, dividends_paid, sbc, cf_ar_change, cf_inventory_change, cf_ap_change.
Same output format as resolve_all.py (RESOLVER-OUTPUT-FORMAT.md); merge keeps one row per key, these rows replace the 'roles' rows of the same data points.

Position, not a tag list: every CF line is assigned to a section (operating, investing, financing) by the section total that follows it on the face
(a line sits above its own section total). The element family only ranks lines that already sit in the right section.
Sign: the value is the raw XBRL fact (what the served cells store: Payments* positive = cash out; IncreaseDecrease* positive = the balance rose, i.e. a cash use).
It is never the printed sign (negating) and never abs(): the label sign is a presentation property, the stored sign is the element's own.
Rulings: capex = all capital-purchase lines of the investing section (decision register 2026-11-04 item 3: leased fleets, capitalized software, discontinued block,
turnarounds, REIT improvements, CIP; never oil and gas property or acreage); buybacks = own common stock only (item 4); a combined line is a reason, never a value."""
import csv, json, re, sys, os, collections
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from resolve import parse, face, note_facts, tol


def _cell_rules():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.mapper import cell_rules
    return cell_rules

def _print_rules():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
    from scrooner_pipeline.common import print_rules
    return print_rules

TOTAL = re.compile(r'^NetCashProvidedByUsedIn(Operating|Investing|Financing)Activities(ContinuingOperations|DiscontinuedOperations)?$')
SEC = {'Operating': 'O', 'Investing': 'I', 'Financing': 'F'}

def sections(cf):
    """line -> section letter, by the next section total below it (the face lists a section's lines above its total)."""
    out, pend = {}, []
    for l in cf:
        pend.append(l)
        m = TOTAL.match(l['tag'])
        if m:
            for p in pend: out[p['ln']] = SEC[m.group(1)]
            pend = []
    return out

CAPEX = ['PaymentsToAcquirePropertyPlantAndEquipment', 'PaymentsToAcquireProductiveAssets', 'PaymentsForProceedsFromProductiveAssets', 'PaymentsToAcquireOtherPropertyPlantAndEquipment',
         'PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets', 'PaymentsForCapitalImprovements', 'PaymentsForConstructionInProcess', 'PaymentsToAcquireOtherProductiveAssets',
         'PaymentsToAcquireAndDevelopSoftware', 'PaymentsToDevelopSoftware', 'PaymentsForSoftware', 'PaymentsToAcquireSoftware', 'PaymentsToAcquireEquipmentOnLease',
         'PaymentsToDevelopRealEstateAssets', 'PaymentsForProceedsFromNuclearFuel', 'PaymentsToAcquireTransportationEquipment', 'PaymentsToAcquireMachineryAndEquipment',
         'PaymentsToAcquireBuildings', 'PaymentsToAcquireLandHeldForUse', 'PaymentsToAcquireOtherPropertyPlantAndEquipmentExcludingBuildings',
         'PaymentsForRepurchaseOfPropertyPlantAndEquipment',
         'PaymentsForTenantImprovements']
CAPEX_LABEL = re.compile(r'(?i)capital expenditure|purchases? (of|related to) (property|premises|equipment|fixed assets)|additions? to (property|plant|premises|equipment|fixed)|(acquisition|purchase)s? of (property|premises|equipment)|nuclear fuel|capitalized software|software development|(expenditures|investment) (for|in) (property|plant|equipment|software)|(tenant|building|leasehold|capital|real estate|rental property|property) improvements|improvements to (real estate|rental propert|buildings?|propert)|development in[- ]process')   # X154: REIT improvement lines are capex (doc 02 capex perimeter: REIT tenant improvements, construction in progress)
CAPEX_PPE_INTANG = re.compile(r'(?i)^purchases? (of|related to) (property|premises)[\w ,]*equipment and intangible')   # labels are cut at 60 characters; NVDA FY2015-23 custom line = the PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets perimeter (FY2024+ PaymentsToAcquireProductiveAssets, same label)
CORE_PPE = {'PaymentsToAcquirePropertyPlantAndEquipment', 'PaymentsToAcquireProductiveAssets', 'PaymentsToAcquireOtherPropertyPlantAndEquipment', 'PaymentsForCapitalImprovements',
            'PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets', 'PaymentsToAcquireOtherProductiveAssets', 'PaymentsToAcquireTransportationEquipment', 'PaymentsToAcquireMachineryAndEquipment', 'PaymentsToAcquireBuildings'}
INTANGIBLE_ONLY = re.compile(r'(?i)\bintangibles?\b')
INTANGIBLE_OK = re.compile(r'(?i)propert|plant|equipment|software|capital expenditure|fixed assets|long[- ]lived|improvements|premises')   # TWLO 'Purchases of long-lived and intangible assets' (PP&E element) names long-lived assets with intangibles: stays capex
HARD_NOT = re.compile(r'(?i)proceeds|received|sale of|disposal|oil and gas|acreage|businesses|business combinations')
CAPEX_NOT = re.compile(r'(?i)proceeds|sale of|disposal|oil and gas|acreage|businesses|acquisitions? of (business|subsidiar|compan)|equity method|investments? in (unconsolidated|joint|affiliates)|(purchase|acquisition)s? of (securities|investments|intangible)|intangible')
# X185 (CLF, ruling Dhairya 2026-12-25): an investing line whose label names the purchase / acquisition / addition / expenditure of property, plant,
# equipment or capital is capex, custom tag or not, beside the standard PP&E lines too. 'properties' alone is not enough (REIT property acquisitions).
_PPE = r'(?:propert(?:y|ies),? (?:plant,? )?(?:and |& )(?:[a-z]+ )?equipment|property\b|plant\b|equipment\b|fixed assets|capital (?:assets?|additions?|improvements?|spending|projects?))'
CAPEX_BUY = re.compile(r'(?i)capital expenditures?\b|\b(?:purchases?|acquisitions?|additions?|expenditures?)(?: (?:of|for|to|on|in|related to))? (?:(?!and\b)[\w-]+,? ){0,3}?' + _PPE
                       + r'|\b(?:property and equipment|plant and equipment|plant|equipment) (?:purchases|additions|expenditures|acquisitions)\b')
CAPEX_BUY_NOT = re.compile(r'(?i)payable|accru|included in|change in|non-?cash|reimburs|grant|refund|recover|insurance|casualty|receivable|\bloans?\b|\bnotes?\b|mortgage|securit|\bstock\b|\bshares\b|contribution|lease (payment|obligation)|principal|held for sale|customer|hedg|restricted cash|utilized|return of')
CAPEX_BUY_TAG_NOT = re.compile(r'Business|Intangible|Securit|Proceeds|IncreaseDecrease|Acreage|MineralRights|Loan|Receivable|Stock|EquityMethod|Subsidiar|JointVenture|RealEstate')
# X188 (AR FY2014-25): an E&P's development and midstream spending is capex (drilling and completion, gathering and water systems); oil and gas
# PROPERTY or acreage acquisitions stay out (doc 02 register 2026-11-04 item 3).
CAPEX_EP_TAGS = {'PaymentsToExploreAndDevelopOilAndGasProperties', 'PaymentsToAcquireOilAndGasEquipment', 'PaymentsToAcquireWaterSystems'}
CAPEX_EP_LABEL = re.compile(r'(?i)\bdrilling(,| and| &) (completion|development)|\b(additions?|purchases?|expenditures?) (to|of|for|on) (?:[\w-]+ ){0,3}?(gathering|water)\b[\w ]*\b(systems?|facilities)')
CAPEX_EP_NOT = re.compile(r'(?i)proceeds|sale of|disposal|reimburs|payable|accru|acreage|unproved|businesses|^(?!.*(develop|drilling|capital)).*\bacquisi')
# X189 (verifier, x185-verify): acquisitions are not capex. 'Capital expenditures for acquisitions' (EQT FY2014) on any element; a buildings /
# real-estate element whose label names an acquisition of properties or facilities, not improvements, construction or development (UDR FY2019 'Acquisition of real estate assets');
# an added line 'Acquisitions of property / real estate / assets' (DVN FY2024 3,808M), except where it names plant, fixed assets or leasehold improvements
CAPEX_FOR_ACQ = re.compile(r'(?i)capital expenditures? (for|on|related to) (?:[\w-]+ ){0,2}?acquisitions?')
CAPEX_RE_TAG = re.compile(r'^PaymentsToAcquire(Buildings|(Commercial|Residential)?RealEstate)$')
CAPEX_RE_ACQ = re.compile(r'(?i)acqui|real estate|propert|facilit|center|hotel')   # a bare 'Purchase of building' (GPS, AAON) stays: an own-use building
CAPEX_RE_KEEP = re.compile(r'(?i)capital expenditure|improvement|construction|develop|^payments to acquire buildings')
CAPEX_ACQ = re.compile(r'(?i)\bacquisitions? of (?:(?!fixed)[\w-]+,? ){0,2}?(propert|real estate|assets)')
CAPEX_ACQ_PPE = re.compile(r'(?i)\bplant\b|leasehold improvement')
# X190: development, construction-in-progress and infrastructure lines (AMH 'Cash paid for development activity', FANG 'Infrastructure additions');
# construction of assets counts even 'pending sale/leaseback' (Dow FY2016, ruling Dhairya 2026-12-25)
CAPEX_BUILD = re.compile(r'(?i)\bdevelopment activit|\bconstruction[- ]in[- ]progress\b|\binfrastructure additions\b|\bconstruction of (?:[\w-]+ )?(assets|property|plant)\b')
CAPEX_BUILD_NOT = re.compile(r'(?i)investment|advance')
# X191: an insurer's one line for investment real estate and equipment (AFG): combined until ruled (Dhairya 2026-12-25)
CAPEX_INV_RE = re.compile(r'(?i)\b(purchases?|acquisitions?|additions?) (of|to) real estate, property')
# X192 (BXP FY2015 'Tenant improvements' 144.6M): REIT tenant improvements are capex (doc 02 register 2026-11-04 item 3); leasing commissions never
CAPEX_TI = re.compile(r'(?i)\btenant improvements\b|leasing costs capitalized as improvements')
CAPEX_TI_NOT = re.compile(r'(?i)commission|\bleas(e|ing) costs\b(?! capitalized as improvements)')   # tested on label AND element name
# CIK 765880 (ruling Dhairya 2026-12-25): leasing costs printed in one line with capital expenditures: combined, held like the insurer line
CAPEX_LEASE_MIX = re.compile(r'(?i)\bleasing (costs|commissions)\b.*\bcapital expenditures\b|\bcapital expenditures\b.*\bleasing (costs|commissions)\b')
BUY_LABEL = re.compile(r'(?i)(repurchase|purchases?|acquisition|retirement|buyback).*(common|treasury|capital stock|shares|own stock|stock)|treasury (stock|shares)')
BUY_NOT = re.compile(r'(?i)withh|excise|tax|employee|option|exercise|subsidiar|noncontrolling|preferred|swap|accelerated|forward|proceeds|issuance|settlement')
DIV_LABEL = re.compile(r'(?i)dividends?|distributions?')
DIV_NOT = re.compile(r'(?i)noncontrolling|non-controlling|minority|subsidiar|preferred|redeemable|unitholders? of|joint venture|partner.*other|\bto (an )?affiliates?\b')   # TMUS FY2014 'Distribution to affiliate' (Deutsche Telekom): not a common dividend
# PR #4 lane rules (cf_family_replay buyback_class / dividend_class, Verifier 2026-11-08), ported 2026-11-15:
BUY_SBC_PLAN = re.compile(r'(?i)under (the )?(equity|employee|stock|incentive|compensation)( compensation| incentive| purchase)? plans?|for (delivery|settlement) under')   # MU FY2014 'Cash paid to purchase common stock under equity plans': not a buyback
BUY_COMBINED = re.compile(r'(?i)includ\w*\b.*\b(withh|surrender|tax)|\bwarrants?\b')   # MCK 'Share repurchases, including shares surrendered for tax withholding'; JPM 'Treasury stock and warrants repurchased'
DIV_NONCASH = re.compile(r'(?i)\bnot\s+(yet\s+)?paid\b|\bunpaid\b|^(?!.*\b(paid|payments?)\b).*\b(declared|payable)\b')   # BXP 'declared but not paid': a non-cash disclosure
DIV_UNITS = re.compile(r'(?i)\bdividends?\s+and\s+distributions?\b|\bdistributions?\s+and\s+dividends?\b|exchangeable (limited )?partnership units')   # BXP / AVGO FY2016-19: stockholders AND partnership-unit holders in one line
BUY_NET = re.compile(r'(?i)(sales?|dispositions?|issuances?)\s*\(purchases?\)|purchases?\s*\((sales?|dispositions?|issuances?)\)|\bnet (dispositions?|purchases?|sales?)\b|purchases?,?\s+net\b')
SBC_NOT = re.compile(r'(?i)\btax|withh|proceeds|payments? (for|of)|excess|liabilit|cash[- ]settled|capitali[sz]ed|accrued|per share|unrecogni')
SBC_FACE_TAGS = {'ShareBasedPaymentArrangementExpenseNetOfCashAcquisitionSBC'}   # ESTC FY2022 face line 'Stock-based compensation expense, net of amounts capitalized' (the capitalized part is already out of the printed amount)
SBC_LABEL = re.compile(r'(?i)(stock|share|equity)[- ]based (compensation|payment)|stock compensation')
# X200 (population audit 2026-12-21, GTBP FY2022 0001493152-23-009812 R7:4-6): 'Stock based compensation - consultants and research and
# development' and '... - officers, employees and board of directors' have 'And' in their element names but name only WHO or WHICH
# FUNCTION the expense belongs to. Such a line is part of the add-back; a line naming another item ('... and depreciation') is not.
SBC_RECIPIENT_WORDS = frozenset(('consultants consultant research development officers officer employees employee non nonemployees '
                                 'directors director board of the and to for issued vested stock options option restricted units awards '
                                 'services service general administrative expense management advisors').split())


def sbc_recipient_tail(label):
    """True when the label starts with the share-based compensation phrase and every later word only names recipients or functions."""
    m = SBC_LABEL.match((label or '').strip())
    return bool(m) and all(w in SBC_RECIPIENT_WORDS for w in re.findall(r'[a-z]+', label.strip()[m.end():].lower()))
WC = {
    'cf_ar_change': dict(fam=['IncreaseDecreaseInAccountsReceivable', 'IncreaseDecreaseInReceivables', 'IncreaseDecreaseInAccountsAndOtherReceivables', 'IncreaseDecreaseInAccountsAndNotesReceivable'],
                         comb=['IncreaseDecreaseInAccountsReceivableAndOtherOperatingAssets', 'IncreaseDecreaseInReceivablesAndOtherAssets'], label=r'(?i)^(trade |accounts |net )?(accounts )?receivables?[ ,]*(net)?$|^(increase|decrease|change).*receivable'),
    'cf_inventory_change': dict(fam=['IncreaseDecreaseInInventories', 'IncreaseDecreaseInRetailRelatedInventories', 'IncreaseDecreaseInMaterialsAndSupplies'], comb=[], label=r'(?i)^inventor(y|ies)[ ,]*(net)?$'),
    'cf_ap_change': dict(fam=['IncreaseDecreaseInAccountsPayable', 'IncreaseDecreaseInAccountsPayableTrade'],
                         comb=['IncreaseDecreaseInAccountsPayableAndAccruedLiabilities', 'IncreaseDecreaseInAccountsPayableAndOtherOperatingLiabilities'], label=r'(?i)^(trade )?accounts payable[ ,]*(trade)?$'),
}

WC_HEAD = {'cf_ar_change': r'(?i)^(\(increase\)|increase|decrease|change in)?\s*(trade )?(accounts |notes )?receivables?\b',
           'cf_inventory_change': r'(?i)^(\(increase\)|increase|decrease|change in)?\s*inventor(y|ies)\b',
           'cf_ap_change': r'(?i)^(increase|decrease|change in)?\s*(trade )?accounts payable\b'}

def fmt(ls):
    return '; '.join(f"{l['tag']}={l['val']} [R{l['rep']}.htm:{l['ln']}]" for l in ls)

MEMBER_FACTS: dict[str, str] = {}   # accession -> member facts (resolve_all sets it from the standard extract)


def class_member_lines(f, cf, sec, tags):
    """A financing face line with no consolidated value whose own-period facts are ClassOfStock members only (V 2016 'Repurchase of
    common stock': Class A + Class C): [(tag, member, value, line)] when two or more members, one value each."""
    out = []
    for l in cf:
        if l['tag'] not in tags or l['val'] is not None or sec.get(l['ln']) != 'F': continue
        ms = {}
        for e in (MEMBER_FACTS.get(f.get('a')) or '').split('~'):
            x = e.split('|')
            if len(x) >= 4 and x[0] == l['tag'] and x[1] == '4':
                m = re.fullmatch(r'ClassOfStock=(\w+);', x[3])
                if not m: return []
                ms.setdefault(m.group(1), set()).add(D(x[2]))
        if len(ms) >= 2 and all(len(v) == 1 for v in ms.values()):
            out += [(l['tag'], m, v.pop(), l) for m, v in sorted(ms.items())]
    return out


def has_member_facts(f, tag):
    return any(e.split('|')[0] == tag and e.split('|')[1:2] == ['4'] for e in (MEMBER_FACTS.get(f.get('a')) or '').split('~') if e)


def entity_member_tie(f, cf, sec, unvalued):
    """Member-sum ruling 2026-11-14 (Dhairya): a member sum is served only when the members demonstrably make up the consolidated figure.
    The valueless capex lines' ConsolidatedEntities members (VLO FY2025: excluding VIEs + Diamond Green Diesel + other VIEs), with every
    valued investing line, must reproduce the printed investing total. Returns ([(tag, member, value, line)], total line) or None."""
    tot = next((l for l in cf if l['tag'] == 'NetCashProvidedByUsedInInvestingActivities' and l['val'] is not None), None)
    if tot is None: return None
    parts = []
    for l in unvalued:
        ms = {}
        for e in (MEMBER_FACTS.get(f.get('a')) or '').split('~'):
            x = e.split('|')
            if len(x) >= 4 and x[0] == l['tag'] and x[1] == '4':
                m = re.fullmatch(r'ConsolidatedEntities=(\w+);', x[3])
                if not m: return None
                ms.setdefault(m.group(1), set()).add(D(x[2]))
        if not ms or any(len(v) != 1 for v in ms.values()): return None
        parts += [(l['tag'], m, v.pop(), l) for m, v in sorted(ms.items())]
    out = sum(v for _, _, v, _ in parts)
    for l in cf:
        if sec.get(l['ln']) != 'I' or l['val'] is None or l is tot or l['tag'].endswith('Abstract'): continue
        if l['tag'].startswith('Proceeds'): out -= l['val']
        elif l['tag'].startswith('Payments'): out += l['val']
        else: return None   # a line of unknown direction: no tie can be shown
    return (parts, tot) if abs(out + tot['val']) <= tol(out, tot['val'], *[v for _, _, v, _ in parts]) else None


def inv_weight(arcs, tag, seen=()):
    """The product of calc weights from `tag` up to the investing total; None when the calc tree does not reach it."""
    got = set()
    for p, grps in arcs.items():
        for g in grps.values():
            for c, w in g:
                if c != tag or p in seen: continue
                m = TOTAL.match(p)
                up = D(1) if m and m.group(1) == 'Investing' else None if m else inv_weight(arcs, p, seen + (tag,))
                if up is not None: got.add(w * up)
    return got.pop() if len(got) == 1 else None


def below(arcs, tag):
    """Every calc descendant of `tag`, over all groups."""
    out, stack = set(), [tag]
    while stack:
        p = stack.pop()
        for g in (arcs[p].values() if p in arcs else ()):
            for c, _ in g:
                if c not in out: out.add(c); stack.append(c)
    return out - {tag}


def capex_amount(arcs, l):
    """X186: the cash paid on a capex line. A standard element keeps its raw fact (positive = paid). A filer's own element may store the outflow
    negative (CLF PropertyPlantandEquipmentCashAdditions -208.6M), and so may a non-Payments standard element (PropertyPlantAndEquipmentAdditions):
    the calc weight up to the investing total orients it; with no calc, a stored negative printed negative is turned."""
    if not l['custom'] and l['tag'].startswith('Payments'): return l['val']
    w = inv_weight(arcs, l['tag'])
    if w is None: return -l['val'] if l['val'] < 0 and not l['neg'] else l['val']   # no calc: only a stored negative printed as an outflow turns
    return -w * l['val']


def resolve_cf(f, notes):
    """Returns {data_point: dict(status, tags, value, nodes, why, flags)} for one 10-K."""
    L, arcs = parse(f)
    cf = face(L, 'CF')
    sec = sections(cf)
    val = [l for l in cf if l['val'] is not None]
    # undimensioned note facts (own period, qtrs 4); the face line wins when it exists
    def note(tags):
        vs = [(t, notes.get((t, 4))) for t in tags]
        return [(t, v) for t, v in vs if v is not None]
    in_sec = lambda s: [l for l in val if sec.get(l['ln']) == s and not TOTAL.match(l['tag'])]
    out = {}
    def put(dp, status, tags, value, nodes, why, flags='', alt=None):
        out[dp] = dict(status=status, tags=tags, value=value, nodes=nodes, why=why, flags=flags, alt=alt)
    # ---- capex: every capital-purchase line of the investing section
    inv = in_sec('I')
    mem = [l for l in inv if l['tag'] in CAPEX and not HARD_NOT.search(l['lb'])]
    if not any(l['tag'] in CORE_PPE for l in mem):   # an extension line counts only when no standard PP&E line is on the section (VLO prints a VIE capex line beside PP&E: inside the standard family, not added)
        mem += [l for l in inv if l['custom'] and CAPEX_LABEL.search(l['lb']) and (not CAPEX_NOT.search(l['lb']) or CAPEX_PPE_INTANG.search(l['lb']))]
    # X155 (population audit 2026-12-21, IIIV FY2017 'Acquisition of other intangibles' 1,177 tagged PaymentsToAcquireOtherProductiveAssets summed
    # into capex 4,486 instead of PP&E 2,217 + software 1,092): the capex perimeter (doc 02 register, 2026-11-04 item 3) lists fleets, software,
    # turnarounds, REIT improvements and construction in progress, never intangible-asset purchases. A capex-element line whose label names
    # intangibles and no property, plant, equipment, software or improvements is not capex, whatever its element.
    mem = [l for l in mem if not (INTANGIBLE_ONLY.search(l['lb'] or '') and not INTANGIBLE_OK.search(l['lb'] or ''))]
    # X241 (WMB FY2017 'Dispositions - net' 41, DKS FY2017 'Deposits and purchases of other assets' 2.3 summed into capex): the net
    # element PaymentsForProceedsFromProductiveAssets counts only when its label names an asset: cell_rules, the quarter path's test
    unnamed = [l for l in mem if l['tag'] == 'PaymentsForProceedsFromProductiveAssets' and not _cell_rules().names_capex_asset(l['lb'])]
    mem = [l for l in mem if l not in unnamed]
    have = {l['tag'] for l in mem}
    buys = []
    for l in inv:   # X185
        lb = l['lb'] or ''
        build = CAPEX_BUILD.search(lb) and not CAPEX_BUILD_NOT.search(lb)
        ti = CAPEX_TI.search(lb) and not (CAPEX_TI_NOT.search(lb) or CAPEX_TI_NOT.search(l['tag']))
        if l['tag'] in have or not (CAPEX_BUY.search(lb) or build or ti) or CAPEX_BUY_NOT.search(lb) or HARD_NOT.search(lb): continue
        if CAPEX_ACQ.search(lb) and not CAPEX_ACQ_PPE.search(lb): continue   # X189
        if CAPEX_NOT.search(lb) and not CAPEX_PPE_INTANG.search(lb): continue
        if re.match(r'Proceeds|IncreaseDecrease', l['tag']) or not l['custom'] and (CAPEX_BUY_TAG_NOT.search(l['tag']) or ('OilAndGas' in l['tag'] and not re.search(r'(?i)capital expenditure', lb))): continue
        have.add(l['tag']); buys.append(l)
    for l in inv:   # X188
        lb = l['lb'] or ''
        if l['tag'] in have or not (l['tag'] in CAPEX_EP_TAGS or CAPEX_EP_LABEL.search(lb)) or CAPEX_EP_NOT.search(lb) or re.match(r'Proceeds|IncreaseDecrease', l['tag']): continue
        have.add(l['tag']); buys.append(l)
    if buys and mem:   # X187: a printed total with no calc arc is not added to its parts (same amount as the lines it would join)
        base = sum(capex_amount(arcs, l) for l in mem)
        buys = [l for l in buys if inv_weight(arcs, l['tag']) is not None or capex_amount(arcs, l) != base]
    mem += buys
    mem = [l for l in mem if not (CAPEX_FOR_ACQ.search(l['lb'] or '') or (CAPEX_RE_TAG.search(l['tag']) and CAPEX_RE_ACQ.search(l['lb'] or '') and not CAPEX_RE_KEEP.search(l['lb'] or '')))]   # X189
    # X272 (NXT FY2017 'Proceeds from sale / purchase of property & equipment, net' served as capex): a line that nets
    # property sales against purchases is never capex, whatever its element. A PP&E purchase printed on a line of its own
    # still serves; else the purchase amount the filing prints apart in a note; else the cell holds.
    pr = _print_rules()
    net = [l for l in inv if pr.capex_net_of_disposals(l['lb'])]
    mem = [l for l in mem if l not in net]
    net_hold = bool(net) and not any(l['tag'] in CORE_PPE for l in mem)
    apart = None
    if net_hold:
        apart = pr.separate_purchase_amount((t, v, '') for t, v in note(list(pr.CAPEX_PURCHASE_ELEMENTS)) if t not in {l['tag'] for l in net})
    mixed = [l for l in inv if CAPEX_INV_RE.search(l['lb'] or '')]
    ti_mixed = [l for l in inv if CAPEX_TI.search(l['lb'] or '') and (CAPEX_TI_NOT.search(l['lb']) or CAPEX_TI_NOT.search(l['tag']))]
    lease_mix = [l for l in inv if CAPEX_LEASE_MIX.search(l['lb'] or '')]
    tagset = {l['tag'] for l in mem}
    if 'PaymentsToAcquirePropertyPlantAndEquipment' in tagset:   # a productive-assets line beside a PP&E line is something else (MCD restaurant purchases)
        mem = [l for l in mem if l['tag'] != 'PaymentsToAcquireProductiveAssets']
    mt = {l['tag'] for l in mem}   # a member whose calc parent is also a member is inside that parent
    inside = {c for p in mt for c in below(arcs, p)}   # X187: parts of a member total, at any calc depth
    mem = [l for l in mem if l['tag'] not in inside]
    cmb = [l for l in mem if re.search(r'(?i)\band (other )?investments\b', l['lb'] or '')]
    if apart:
        put('capex', 'mapped', apart[0], apart[1], f'{apart[0]}={apart[1]} [NOTE]',
            f"the investing section prints '{net[0]['lb']}' (sales netted against purchases); the purchase amount the filing prints apart (X272)")
    elif net_hold:
        put('capex', 'combined', '+'.join(l['tag'] for l in net), None, fmt(net), f"CF investing prints '{net[0]['lb']}': property and equipment sales netted against purchases, and no purchase amount is printed apart (X272)", flags=pr.CAPEX_NET_OF_DISPOSALS)
    elif mixed:
        put('capex', 'combined', '+'.join(l['tag'] for l in mixed), None, fmt(mixed), f"CF investing prints '{mixed[0]['lb']}': investment real estate and equipment in one line; ruling pending (combined_investment_re)", flags='combined_investment_re')
    elif lease_mix:
        put('capex', 'combined', '+'.join(l['tag'] for l in lease_mix), None, fmt(lease_mix), f"CF investing prints '{lease_mix[0]['lb']}': leasing costs (not capex) and capital expenditures in one line: combined", flags='combined_leasing_costs')
    elif ti_mixed:
        # X201 (population audit 2026-12-21, HIW FY2025 R9 line 34 'Investments in tenant improvements and deferred leasing costs'
        # 154,960 beside development 3,944 and building improvements 45,790): tenant improvements are capex and the line cannot be
        # split, so the other lines alone are an incomplete sum, never the total (supersedes X192's exclusion beside other lines)
        put('capex', 'combined', '+'.join(l['tag'] for l in ti_mixed), None, fmt(ti_mixed), f"CF investing prints '{ti_mixed[0]['lb']}': tenant improvements and leasing commissions / lease costs in one line (commissions are not capex): combined; the other capital lines alone would be an incomplete total", flags='combined_leasing_costs')
    elif cmb and len(cmb) == len(mem):   # NEE: a combined segment line beside other capex lines stays in the sum (Dhairya ruling: NEE capex = sum of the segment lines); PSX 'Capital expenditures and investments': capex printed together with investments in affiliates (founder ruling 2026-11-01 item 3: a combined line is never one concept)
        put('capex', 'combined', '+'.join(l['tag'] for l in cmb), None, fmt(cmb), "CF investing section: the capital-purchase line also holds investments ('" + cmb[0]['lb'] + "'): combined")
    elif mem and (gap := [l for l in cf if sections(cf).get(l['ln']) == 'I' and l['val'] is None and l['tag'] in CORE_PPE and not HARD_NOT.search(l['lb'] or '') and has_member_facts(f, l['tag'])]):   # a dash line has no facts (GLW 2020)
        # VLO 2018: 'Deferred turnaround' 915 is valued, 'Capital expenditures' carries members only; never sum an incomplete group
        tie = entity_member_tie(f, cf, sections(cf), gap)
        if tie:
            parts, tot = tie
            put('capex', 'component_sum', '+'.join([l['tag'] for l in mem] + [t for t, _, _, _ in parts]), sum(capex_amount(arcs, l) for l in mem) + sum(v for _, _, v, _ in parts),
                '; '.join([('-' if capex_amount(arcs, l) != l['val'] else '') + fmt([l]) for l in mem] + [f"{t}[ConsolidatedEntities={m}]={v} [R{l['rep']}.htm:{l['ln']}]" for t, m, v, l in parts]),
                f"capital-purchase lines, '{gap[0]['lb']}' by its ConsolidatedEntities members; with the other investing lines they tie to '{tot['lb']}' {tot['val']} (member-sum ruling 2026-11-14)", flags='member_sum')
        else:
            put('capex', 'not_presented', '', None, fmt(mem), f"the investing section prints '{gap[0]['lb']}' with no consolidated value beside {', '.join(repr(l['lb']) for l in mem[:2])}; an incomplete group is never summed")
    elif mem:
        amt = [capex_amount(arcs, l) for l in mem]
        put('capex', 'mapped' if len(mem) == 1 else 'component_sum', '+'.join(l['tag'] for l in mem), sum(amt),
            '; '.join(('-' if a == -l['val'] and a != l['val'] else '') + fmt([l]) for l, a in zip(mem, amt)),
            "CF investing section: capital-purchase line(s) (register 2026-11-04 item 3)" + ('; sum of ' + str(len(mem)) if len(mem) > 1 else ''))
    elif unnamed:
        put('capex', 'no_role', '', None, fmt(unnamed), f"CF investing prints '{unnamed[0]['lb']}': it names no property, plant or equipment asset (X241)", flags='capex_line_names_no_asset')
    else:
        # VLO 2019-25: the investing section prints 'Capital expenditures' / 'Deferred turnaround and catalyst cost expenditures' whose facts
        # carry members only; the filing's undimensioned capex-class fact is the figure (a false 'no line' reason otherwise, ruling 2026-11-14)
        sec_all = sections(cf)
        unvalued = [l for l in cf if sec_all.get(l['ln']) == 'I' and l['val'] is None and (l['tag'] in CAPEX or (l['custom'] and CAPEX_LABEL.search(l['lb'] or '')))]
        n = note([t for t in ('PaymentsToAcquireProductiveAssets', 'PaymentsToAcquirePropertyPlantAndEquipment') if t])
        if unvalued and n:
            put('capex', 'mapped', n[0][0], n[0][1], f'{n[0][0]}={n[0][1]} [NOTE]',
                f"the investing section prints {', '.join(repr(l['lb']) for l in unvalued[:2])} with no undimensioned value (member facts only); the filing's undimensioned capex-class fact", flags='face_lines_member_only')
        elif unvalued and (tie := entity_member_tie(f, cf, sec_all, unvalued)):
            parts, tot = tie
            put('capex', 'component_sum', '+'.join(t for t, _, _, _ in parts), sum(v for _, _, v, _ in parts),
                '; '.join(f"{t}[ConsolidatedEntities={m}]={v} [R{l['rep']}.htm:{l['ln']}]" for t, m, v, l in parts),
                f"the capex lines carry ConsolidatedEntities members only; their sum with the other investing lines ties to '{tot['lb']}' {tot['val']}, so the members make up the consolidated figure (member-sum ruling 2026-11-14)", flags='member_sum')
        else:
            put('capex', 'not_presented', '', None, '', 'no capital-purchase line in the investing section of this filing')
    # ---- buybacks: own common stock, financing section
    fin = in_sec('F')
    bb = [l for l in fin if l['tag'] in ('PaymentsForRepurchaseOfCommonStock', 'PaymentsForRepurchaseOfEquity')]
    if not bb:
        bb = [l for l in fin if l['custom'] and BUY_LABEL.search(l['lb']) and not BUY_NOT.search(l['lb'])]
    sbcp = [l for l in bb if BUY_SBC_PLAN.search(l['lb'] or '')]
    bbc = [l for l in bb if l not in sbcp and BUY_COMBINED.search(l['lb'] or '')]
    bb = [l for l in bb if l not in sbcp and l not in bbc]
    if bbc:
        put('share_buybacks', 'combined', bbc[0]['tag'], None, fmt(bbc[:1]), f"CF financing prints '{bbc[0]['lb']}': the repurchase of common stock together with another item in one line (a combined line is a reason, never a value)", flags='buyback_label_combined')
    elif sbcp and not bb:
        put('share_buybacks', 'not_presented', '', None, fmt(sbcp), f"the only repurchase-tagged financing line '{sbcp[0]['lb']}' is stock bought for equity compensation plans, not a repurchase program", flags='buyback_sbc_plan_only')
    elif bb:
        put('share_buybacks', 'mapped' if len(bb) == 1 else 'component_sum', '+'.join(l['tag'] for l in bb), sum(l['val'] for l in bb), fmt(bb), 'CF financing: repurchase of own common stock (register item 4)')
    else:
        n = note(['PaymentsForRepurchaseOfCommonStock', 'PaymentsForRepurchaseOfEquity'])
        comb = [l for l in fin if l['tag'].startswith('PaymentsRelatedToCommonStockRepurchase') or (BUY_LABEL.search(l['lb']) and re.search(r'(?i)withh|employee tax', l['lb']))]
        if not comb:   # a net line: purchases of treasury shares net of dispositions/issuances (GE FY2017 'Net dispositions (purchases) of GE shares for treasury')
            comb = [l for l in fin if re.search(r'(?i)treasury|own (stock|shares)|common (stock|shares)', l['lb'] or '') and BUY_NET.search(l['lb'] or '')]
        cls = class_member_lines(f, cf, sec, ('PaymentsForRepurchaseOfCommonStock',))
        # a line carrying ClassOfStock members only: their sum is a last resort, after a later 10-K's consolidated figure for the year
        # (the comparative fill; DELL FY2017 class sum 711 where the FY2019 10-K prints 611)
        alt = dict(status='component_sum', tags='+'.join(t for t, _, _, _ in cls), value=sum(v for _, _, v, _ in cls),
                   nodes='; '.join(f"{t}[ClassOfStock={m}]={v} [R{l['rep']}.htm:{l['ln']}]" for t, m, v, l in cls),
                   why=f"CF financing: '{cls[0][3]['lb']}' carries ClassOfStock member facts only and no later 10-K prints the year consolidated; their sum",
                   flags='class_member_sum') if cls else None
        if n: put('share_buybacks', 'mapped', n[0][0], n[0][1], f'{n[0][0]}={n[0][1]} [NOTE]', 'undimensioned consolidated note fact at the filing own column (par. AG)')
        elif comb:
            put('share_buybacks', 'combined', comb[0]['tag'], None, fmt(comb[:1]), f"CF financing prints '{comb[0]['lb']}' only: it holds the repurchase of common stock together with " + ('dispositions/issuances, net' if BUY_NET.search(comb[0]['lb'] or '') else 'employee tax withholdings') + " (a combined line is a reason, never a value)")
        else: put('share_buybacks', 'not_presented', '', None, '', 'no own-stock repurchase line in the financing section nor an undimensioned note fact', alt=alt)
    # ---- dividends: financing section; common (or the unlabelled total) beside no separate common line
    com = [l for l in fin if l['tag'] in ('PaymentsOfDividendsCommonStock', 'PaymentsOfOrdinaryDividends')]
    tot = [l for l in fin if l['tag'] in ('PaymentsOfDividends', 'PaymentsOfCapitalDistribution', 'CashDistributionsToStockholders')]  # REIT 'Cash distributions to stockholders' (WELL)
    cus = [l for l in fin if l['custom'] and DIV_LABEL.search(l['lb']) and not DIV_NOT.search(l['lb'])]
    ncom = note(['PaymentsOfDividendsCommonStock'])
    pick = com or tot or ([] if ncom else (cus if len(cus) == 1 else []))
    if pick:   # declared but not paid (a non-cash disclosure) and a distribution to an affiliate are never the common cash dividend
        pick = [l for l in pick if not DIV_NONCASH.search(l['lb'] or '') and not re.search(r'(?i)\bto (an )?affiliates?\b', l['lb'] or '')]
    # X175: a line whose own label names preferred (and not common) is never part of the common dividend, also when a common line is
    # printed beside it (APO 'Dividends to Preferred Stockholders' under PaymentsOfCapitalDistribution next to 'Dividends paid')
    if len(pick) > 1 and any(re.search(r'(?i)preferred', l['lb'] or '') and not re.search(r'(?i)common', l['lb'] or '') for l in pick):
        pick = [l for l in pick if not (re.search(r'(?i)preferred', l['lb'] or '') and not re.search(r'(?i)common', l['lb'] or ''))] or pick
    if pick and all(re.search(r'(?i)preferred', l['lb'] or '') and not re.search(r'(?i)common', l['lb'] or '') for l in pick):
        put('dividends_paid', 'not_presented', '', None, fmt(pick), f"the financing dividend line '{pick[0]['lb']}' is preferred dividends; no common dividend line", flags='dividends_preferred_only'); pick = None
    elif pick and any(DIV_UNITS.search(l['lb'] or '') for l in pick):
        u = next(l for l in pick if DIV_UNITS.search(l['lb'] or ''))
        put('dividends_paid', 'combined', u['tag'], None, fmt([u]), f"the financing line '{u['lb']}' pays common holders and partnership-unit holders in one figure: common dividends are not printed", flags='dividends_incl_unit_distributions'); pick = None
    # preferred inside a single generic dividend line: the data point is common dividends (roles.csv: never preferred). When the
    # filing reports preferred dividends and the financing section prints no separate preferred line, a generic line ('Cash
    # dividends paid', BAC; 'Dividends paid to shareholders', GE) holds both: combined. A label naming only common stays mapped;
    # a label naming only preferred means no common dividend line (BA, TMUS)
    pref = [l for l in L if l['val'] and re.search(r'Preferred\w*Dividend|Dividend\w*Preferred', l['tag']) and (not re.search(r'OtherAdjustments', l['tag']) or re.search(r'(?i)preferred', l['lb'] or ''))]  # 'and other adjustments' counts only when its label names preferred (GOOG's Class C adjustment does not)
    cfpref = [l for l in fin if re.search(r'Preferred', l['tag']) and re.search(r'Dividend', l['tag']) or (DIV_LABEL.search(l['lb'] or '') and re.search(r'(?i)preferred', l['lb'] or '') and not re.search(r'(?i)common', l['lb'] or ''))]
    if pick and len(pick) == 1 and pick[0]['tag'] in ('PaymentsOfOrdinaryDividends', 'PaymentsOfDividends', 'CashDistributionsToStockholders', 'PaymentsOfCapitalDistribution') and pref:   # WELL 2014-18 'Cash distributions to stockholders' while preferred was outstanding (Dhairya ruling 2026-11-14 b)
        lb = pick[0]['lb'] or ''
        names_c, names_p = bool(re.search(r'(?i)common', lb)), bool(re.search(r'(?i)preferred', lb))
        if names_p and not names_c:
            put('dividends_paid', 'not_presented', '', None, fmt(pick), f"the only financing dividend line '{lb}' is preferred dividends; no common dividend line", flags='dividends_preferred_only'); pick = None
        elif (names_p and names_c) or (not names_c and not [l for l in cfpref if l is not pick[0]]):
            put('dividends_paid', 'combined', pick[0]['tag'], None, fmt(pick) + '; ' + fmt(pref[:1]), f"the single financing line '{lb}' holds common and preferred dividends (the filing reports {pref[0]['tag']}={pref[0]['val']}; no separate preferred line): common dividends are not printed", flags='dividends_incl_preferred'); pick = None
    if pick is None:
        pass
    elif pick:
        put('dividends_paid', 'mapped', '+'.join(l['tag'] for l in pick), sum(l['val'] for l in pick), fmt(pick), 'CF financing: common dividends / distributions (REIT and MLP distributions count; never NCI)')
    else:
        n = note(['PaymentsOfDividendsCommonStock', 'PaymentsOfDividends', 'PaymentsOfOrdinaryDividends'])
        if n: put('dividends_paid', 'mapped', n[0][0], n[0][1], f'{n[0][0]}={n[0][1]} [NOTE]', 'undimensioned consolidated note fact at the filing own column (par. AG)')
        else: put('dividends_paid', 'not_presented', '', None, '', 'no dividend line in the financing section nor an undimensioned note fact')
    # ---- sbc: operating add-back; a custom line that names another item too is not pure
    op = in_sec('O')
    sb = [l for l in op if l['tag'] == 'ShareBasedCompensation']
    # X156 (population audit 2026-12-21, GTBP FY2023: the add-back is printed on three lines, vested stock options 3,032 + consultants 2,522 +
    # officers and employees 2,092, served as the first only): every operating-section line that is the SBC element or a custom line whose
    # label names stock/share-based compensation is part of the add-back; they are summed (component_sum, flag sbc_multi_line). A line that
    # is the calc parent of another member is the total and is never summed with its parts; tax-benefit, withholding and proceeds lines are
    # not the expense.
    sbx = [l for l in op if l['custom'] and SBC_LABEL.search(l['lb'] or '') and not SBC_NOT.search(l['lb'] or '')
           and (not re.search(r'And', re.sub(r'ShareBased|StockBased', '', l['tag'])) or sbc_recipient_tail(l['lb']))]
    # ESTC FY2022: a face SBC line in the operating section always wins over note facts (SBC_FACE_TAGS, label 'net of amounts capitalized' is the printed expense)
    sbx += [l for l in op if l['tag'] in SBC_FACE_TAGS and l not in sbx]
    if not sb:
        sb = sbx
    else:
        sb = sb + [l for l in sbx if l not in sb]
    # X156 fix (ANF FY2020/21: the same ShareBasedCompensation fact repeats at R7 line 47 below the operating total): only lines before the
    # operating total, and an identical tag+value is one printed amount
    otot = min((l['ln'] for l in cf if re.match(r'NetCashProvidedByUsedInOperatingActivities', l['tag']) and l['val'] is not None), default=None)
    if otot is not None: sb = [l for l in sb if l['ln'] < otot] or sb
    _seen, _sb = set(), []
    for l in sb:
        if (l['tag'], l['val']) not in _seen: _seen.add((l['tag'], l['val'])); _sb.append(l)
    sb = _sb
    if len(sb) > 1:
        mt_ = {l['tag'] for l in sb}
        parents_ = {l['tag'] for l in sb if any(c in mt_ for g in arcs.get(l['tag'], {}).values() for c, _ in g)}
        sb = [l for l in sb if l['tag'] not in parents_] or sb
    # a ShareBasedCompensation line whose own label names no compensation/expense ('Share-based payments', MA FY2014-16: -15 / 22 / 50)
    # and whose value is not the filing's own SBC expense (AllocatedShareBasedCompensationExpense 111 / 122 / 148) is not the
    # add-back (10-K 0001141391-15-000011 note: 'Share-based compensation expense ... $111'): the SBC ruling takes the note fact
    exp = note(['AllocatedShareBasedCompensationExpense'])
    if len(sb) == 1 and exp and not re.search(r'(?i)compensation|expense|award|plans?\b', sb[0]['lb'] or '') and sb[0]['val'] != exp[0][1]:
        put('sbc', 'mapped', exp[0][0], exp[0][1], f"{exp[0][0]}={exp[0][1]} [NOTE]",
            f"the CF line '{sb[0]['lb']}' ({fmt(sb)}) names no compensation expense and differs from the filing's SBC expense: note fact (SBC ruling)", flags='sbc_face_not_addback')
    elif len(sb) > 1:
        put('sbc', 'component_sum', '+'.join(l['tag'] for l in sb), sum(l['val'] for l in sb), fmt(sb),
            'CF operating section: the share-based compensation add-back is printed on ' + str(len(sb)) + " lines (" + ', '.join(repr(l['lb']) for l in sb) + '): sum (X156)', flags='sbc_multi_line')
    elif sb:
        put('sbc', 'mapped', sb[0]['tag'], sb[0]['val'], fmt(sb), 'CF operating section: share-based compensation add-back')
    else:
        n = note(['ShareBasedCompensation', 'AllocatedShareBasedCompensationExpense', 'RestrictedStockExpense'])
        if n: put('sbc', 'mapped', n[0][0], n[0][1], f'{n[0][0]}={n[0][1]} [NOTE]', 'undimensioned consolidated note fact at the filing own column (par. AG)')
        else: put('sbc', 'not_presented', '', None, '', 'no share-based compensation line on the CF nor an undimensioned note fact')
    # ---- working-capital lines: operating section, else the undimensioned note fact; only a combined line on the face is a reason
    for dp, spec in WC.items():
        # X242 (RJF FY2026 'Brokerage client receivables and other receivables, net' on IncreaseDecreaseInReceivables): a line whose
        # own label names a non-trade receivable never serves cf_ar_change, on a standard element too (ruling 2026-12-22)
        barred = [l for l in op if dp == 'cf_ar_change' and _cell_rules().non_trade_ar_change(l['lb'])]
        ln = [l for l in op if l['tag'] in spec['fam'] and l not in barred]
        ln = sorted(ln, key=lambda l: spec['fam'].index(l['tag']))[:1]
        if not ln:
            cl = [l for l in op if l['custom'] and re.search(spec['label'], l['lb']) and not (dp == 'cf_ar_change' and _cell_rules().non_trade_receivable(l['lb']))]   # CG consolidated funds, OSBC accrued interest (population audit 2026-12-21)
            ln = cl if len(cl) == 1 else []
        if not ln and dp == 'cf_ar_change':   # the receivables line filed under the other-receivables element (GEV 'current receivables'), never a vendor/other line beside a trade line
            orl = [l for l in op if l['tag'] == 'IncreaseDecreaseInOtherReceivables' and l not in barred and re.search(r'(?i)receivable', l['lb']) and not re.search(r'(?i)other|vendor|non-?trade|related', l['lb'])]
            ln = orl if len(orl) == 1 else []
        if ln:
            put(dp, 'mapped', ln[0]['tag'], ln[0]['val'], fmt(ln), 'CF operating section: working-capital line')
            continue
        n = note([t for t in spec['fam'] if t not in {l['tag'] for l in barred}])   # the barred line's own fact is not a note figure
        if len({v for _, v in n}) > 1:
            put(dp, 'no_role', '', None, '; '.join(f'{t}={v} [NOTE]' for t, v in n), 'two undimensioned note facts of this role disagree: reader check', 'READER CHECK ambiguous note facts'); continue
        if n: put(dp, 'mapped', n[0][0], n[0][1], f'{n[0][0]}={n[0][1]} [NOTE]', 'undimensioned consolidated note fact at the filing own column (par. AG); the face prints only aggregates')
        else:
            cm = [l for l in op if l['tag'] in spec['comb'] and l not in barred]
            if not cm:   # a line under another element whose label starts with the item and names more (ADI FY2015-16 'Accounts payable, deferred income and accrued liabilities')
                cm = [l for l in op if l['tag'] not in spec['fam'] and (m := re.match(WC_HEAD[dp], l['lb'] or '')) and re.search(r'(?i)\band\b|,(?!\s*net\b)', l['lb'][m.end():]) and not re.search(r'(?i)broker|clients|clearing|write-?downs?|reserves?|obsolesc|provision|impairment|allowance|credit loss|bad debt|doubtful', l['lb'])][:1]
            cm = [l for l in cm if l not in barred]
            if cm: put(dp, 'combined', cm[0]['tag'], cm[0]['val'], fmt(cm[:1]), f"CF face prints only the combined line {cm[0]['tag']} '{cm[0]['lb']}'")
            elif held := [l for l in barred if l['tag'] in spec['fam'] + spec['comb']]: put(dp, 'no_role', '', None, fmt(held[:1]), f"CF operating section prints '{held[0]['lb']}': a non-trade receivable never serves {dp} (X242)", flags='non_trade_receivable')
            else: put(dp, 'not_presented', '', None, '', f'no {dp} line in the operating section nor an undimensioned note fact')
    return out

DPS = ['capex', 'share_buybacks', 'dividends_paid', 'sbc', 'cf_ar_change', 'cf_inventory_change', 'cf_ap_change']

def run(filings, cfnotes, tick, version='resolver-cf-2026-11-14.1'):
    rows = []
    for f in filings:
        tk = tick.get(f['cik'].zfill(10))
        if not tk: continue
        notes = note_facts(cfnotes.get(f['a']))
        res = resolve_cf(f, notes)
        for dp in DPS:
            r = res[dp]; v = r['value']
            rows.append(dict(cik=f['cik'].zfill(10), ticker=tk, data_point=dp, period_end=f['p'], grain='FY', decision=r['status'],
                             nodes=(r['nodes'] + ' | why: ' + r['why']) if r['nodes'] else 'why: ' + r['why'],
                             value='' if v is None or r['status'] in ('combined', 'not_presented') else str(D(v).normalize() if D(v) != D(v).to_integral() else D(v).to_integral()),
                             accession=f['a'], column='own', calc_check='', flags='roles:cf', resolver_version=version))
    return rows

if __name__ == '__main__':
    filings = json.load(open(sys.argv[1])); cfnotes = json.load(open(sys.argv[2]))
    tick = {r[1].zfill(10): r[0] for r in csv.reader(open(sys.argv[3]))}
    rows = run(filings, cfnotes, tick)
    rows.sort(key=lambda r: (r['ticker'], r['period_end'], r['data_point']))
    w = csv.DictWriter(open(sys.argv[4], 'w', newline=''), fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    print(len(rows), collections.Counter(r['decision'] for r in rows))
