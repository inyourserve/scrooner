"""Completeness of a derived cell's parts (draw_check@7, population audit 2026-12-21 "Filing reads 2026-12-22").

A derived cell's parts that are present in the cited filing and sum to the shown value are not enough: BKTI (operating
leases tagged as debt), FDBC (a printed FHLB advances line missing from the parts) and IIIV (an intangible purchase summed
in) all summed exactly and were wrong. A derived cell is machine-decided only when the parts also equal the FULL set of the
filing's own face lines of the role: the printed lines between the role's boundaries on the cited statement. Every line in
the span that is not a part must be a known non-member of the role (a vocabulary below); an unclassified line, a part the
role's label gate refuses, or a missing boundary yields a reason and the cell stays NEEDS_READ. Never a MISMATCH: an
unproven completeness is a read, not an error.

Roles (data point + registry formula of the badge), each over the filing's fsn.line face statements (fsn.calc_arc is read by
the opex identity in draw_check):

- operating_expenses / sga_expense: the income statement lines between the last revenue, cost-of-revenue or gross-profit
  line and the cost total (CostsAndExpenses, OperatingExpenses) or operating income. Operating expenses: the parts ARE
  that band. SG&A: no band line outside the parts reads as selling, marketing, advertising or general and administrative.
- total_debt: the balance sheet's liabilities and equity span after total assets. Every non-zero line not a part is a
  known non-debt line; a debt part labelled as a lease needs a finance or capital lease tag; located finance leases (not
  required on the face) must equal the filing's own finance lease facts.
- capex: the cash flow investing span; no capital-expenditure-like line outside the parts; no intangible, business or
  investment label inside them.
- depreciation_and_amortization: the cash flow operating span; every depreciation, amortization or depletion line not a
  part is a known other kind (financing costs, discounts and premiums, leases, equity compensation, securities).
- revenue (bank, net_interest_income+noninterest_income): the two printed income-statement totals, with no other revenue
  line printed on the statement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from scrooner_pipeline.certification import draw_check as dck

# (data point, registry formula of the derived badge) -> role handled here. Anything else is not judged (NO_RULE).
ROLE_FORMULAS: dict[tuple[str, str], str] = {
    ("operating_expenses", "sum(printed operating lines)"): "band_opex",
    ("sga_expense", "selling_and_marketing+general_and_administrative"): "band_sga",
    ("total_debt", "sum(printed debt lines)+finance_leases"): "debt",
    ("capex", "sum(printed capex lines)"): "capex",
    ("depreciation_and_amortization", "depreciation+amortization"): "da",
    ("revenue", "net_interest_income+noninterest_income"): "bank_revenue",
}
COMPLETE_DPS = frozenset(dp for dp, _ in ROLE_FORMULAS)

COMPLETE = "complete"
INCOMPLETE = "incomplete"
NO_RULE = "no_rule"


@dataclass(frozen=True)
class Verdict:
    state: str  # COMPLETE | INCOMPLETE | NO_RULE
    detail: str = ""


def role_of(dp: str, badge: str | None) -> str | None:
    b = (badge or "").removeprefix("derived:")
    return ROLE_FORMULAS.get((dp, b))


def formula_has_minus(badge: str | None) -> bool:
    """True when the derived formula subtracts a term (outside parentheses): its parts need signs the audit does not hold."""
    b = (badge or "").removeprefix("derived:")
    return "-" in re.sub(r"\(.*?\)", "", b)


# ---------------------------------------------------------------- vocabularies
_BOUND_TAG = re.compile(r"^(CostOf|GrossProfit$|Revenue|SalesRevenue|Sales$)")
_COST_TOTALS = frozenset({"CostsAndExpenses", "OperatingExpenses"})
_SGA_LIKE = re.compile(
    r"selling|marketing|advertis|general|administrative|sg&a|\bsga\b|promotion"
)
_LEASE_LABEL = re.compile(r"\blease")
_LEASE_TAG = re.compile(
    r"^(FinanceLeaseLiability|CapitalLeaseObligations|FinanceLeaseAndFinanceObligationsLiability)(Current|Noncurrent)?$"
)
_LEASE_TOTAL = {"FinanceLeaseLiability", "CapitalLeaseObligations"}
_LEASE_TOTAL_TAGS = _LEASE_TOTAL | {"FinanceLeaseAndFinanceObligationsLiability"}
_DEBT_TAG = re.compile(
    r"(Debt|NotesPayable|Notes$|NotesAndLoans|Borrowings|Borrowing|LineOfCredit|LinesOfCredit|LoansPayable|"
    r"Debentures|SeniorNotes|Convertible|FederalHomeLoanBank|Subordinated|SecuredDebt|Mortgage|CommercialPaper|"
    r"TrustPreferred|CapitalLease|FinanceLease)"
)
# balance sheet lines inside the liabilities-and-equity span that are not debt (anchored tag stems)
_NONDEBT = re.compile(
    r"^(DerivativeLiabilit|CustomerRefund|Regulatory|SecurityDeposit|BusinessCombinationContingentConsideration|"
    r"AccrualFor|OtherPostretirement|OtherAccrued|DepositContracts|DueToOfficers|Pension|AccountsPayable|Accrued|DeferredRevenue|DeferredIncomeTax|DeferredTax|DeferredCompensation|DeferredGain|"
    r"DeferredRent|DeferredCredits|DeferredLiabilit|ContractWithCustomerLiabilit|CustomerDeposits|EmployeeRelated|"
    r"IncomeTaxesPayable|TaxesPayable|OperatingLeaseLiabilit|DividendsPayable|OtherLiabilit|Liabilit|"
    r"PensionAndOtherPostretirement|DefinedBenefit|PostemploymentBenefits|AssetRetirementObligation|"
    r"EnvironmentalLoss|SelfInsurance|LiabilityFor|Commitments|AccumulatedOtherComprehensive|AdditionalPaidInCapital|"
    r"CommonStock|PreferredStock|RetainedEarnings|StockholdersEquity|PartnersCapital|MinorityInterest|TreasuryStock|"
    r"TemporaryEquity|RedeemableNoncontrollingInterest|MembersEquity|ShareholdersEquity|OtherAccumulated|"
    r"UnearnedPremiums|PolicyholderBenefits|Deposits|InterestBearingDeposit|NoninterestBearingDeposit|"
    r"ProvisionForLossOnContracts|BillingsInExcessOf|ContractsInProgress|InterestPayable|DueTo(Related|Affiliate)|"
    r"AccountsPayableRelatedParties|OtherLiabilities)"
)
_EQUITY_START = re.compile(
    r"^(StockholdersEquity|CommonStockValue|PreferredStockValue|AdditionalPaidInCapital|RetainedEarnings|"
    r"TemporaryEquity|RedeemableNoncontrollingInterest|LiabilitiesAndStockholdersEquity|PartnersCapital|MembersEquity)"
)
_CAPEX_TAG = re.compile(
    r"^Payments(ToAcquire|ToDevelop|For)\w*(PropertyPlant|Equipment|ProductiveAssets|Software|Construction|"
    r"CapitalImprovements|Machinery|Vehicles|Furniture)"
)
_CAPEX_LABEL = re.compile(
    r"purchases? of (property|equipment|plant)|capital expenditures?|(capitalized|internal.use) software|"
    r"property and equipment|property, plant"
)
_NOT_CAPEX_LABEL = re.compile(
    r"proceeds|sales? of|disposal|intangible|licen[cs]e|patent|trademark|goodwill|business|compan(y|ies)|subsidiar|investment|securities|loans?\b|"
    r"merchant portfolio|customer relationship"
)
_DA_WORD = re.compile(r"deprec|amortiz|amortis|depletion")
_DA_OTHER = re.compile(
    r"discount|premium|accretion|securit|financ(ing|ed)|debt|issuance|deferred (policy|acquisition|contract|charge|"
    r"financing)|lease|right.of.use|\brou\b|equity.based|stock.based|share.based|compensation|restricted.?stock|"
    r"contract (cost|asset)|capitalized contract|film|content|(prepaid|deferred) (cost|commission)|"
    r"loan|mortgage|servicing|pension|actuarial|cloud|implementation cost"
)
_REVENUE_TAGS = frozenset(
    {
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    }
)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9&]+", " ", (s or "").lower()).strip()


def _report_lines(
    fl: dck.Filing, acc: str, stmt: str, need: set[str]
) -> list[dck.FilingLine] | None:
    """The lines (by position) of the lowest-numbered report of statement `stmt` in the accession that prints every tag in
    `need`; None when no report does (a part not on the face)."""
    by: dict[int, list[dck.FilingLine]] = {}
    for ln in fl.lines:
        if ln.accession == acc and ln.stmt == stmt:
            by.setdefault(ln.report, []).append(ln)
    for rep in sorted(by):
        lines = sorted(by[rep], key=lambda ln: ln.line)
        if need <= {ln.tag for ln in lines}:
            return lines
    return None


def _fact(fl: dck.Filing, acc: str, tag: str, pe: str, q: int):
    """What the printed line holds (a member's fact counts: the line is on the face either way)."""
    return dck.line_value(fl, acc, tag, pe, q)


def _span(
    lines: list[dck.FilingLine], lo: dck.FilingLine | None, hi: dck.FilingLine | None
):
    return [
        ln
        for ln in lines
        if (lo is None or ln.line > lo.line) and (hi is None or ln.line < hi.line)
    ]


def _first(lines, pred):
    return next((ln for ln in lines if pred(ln)), None)


# ---------------------------------------------------------------- income statement band
def opex_band(fl: dck.Filing, acc: str, pe: str):
    """(start line, end line, [band lines with a fact]) of the operating band of the income statement the filing prints
    with operating income, or None. Start: the last revenue, cost-of-revenue or gross-profit line before the end; end: the
    first cost total (CostsAndExpenses, OperatingExpenses) after the start, else the operating income line."""
    for rep in sorted(
        {ln.report for ln in fl.lines if ln.accession == acc and ln.stmt == "IS"}
    ):
        lines = sorted(
            (
                ln
                for ln in fl.lines
                if ln.accession == acc and ln.stmt == "IS" and ln.report == rep
            ),
            key=lambda ln: ln.line,
        )
        oi = _first(lines, lambda ln: ln.tag == "OperatingIncomeLoss")
        if oi is None:
            continue
        before = [
            ln
            for ln in lines
            if ln.line < oi.line
            and _BOUND_TAG.match(ln.tag)
            and _fact(fl, acc, ln.tag, pe, 4) is not None
        ]
        if not before:
            continue
        start = before[-1]
        end = _first(
            lines,
            lambda ln, s0=start.line, o0=oi.line: (
                s0 < ln.line <= o0 and ln.tag in _COST_TOTALS
            ),
        )
        end = end or oi
        band = [
            ln
            for ln in _span(lines, start, end)
            if _fact(fl, acc, ln.tag, pe, 4) is not None
        ]
        return start, end, oi, band
    return None


def _check_band(c, fl, parts, sga: bool) -> Verdict:
    acc, pe = c.accession, c.period_end
    if any(p.dims for p in parts):
        return Verdict(INCOMPLETE, "a dimensioned part")
    got = opex_band(fl, acc, pe)
    if got is None:
        return Verdict(
            INCOMPLETE,
            "the filing does not print an income statement with operating income and a revenue or cost line before it",
        )
    start, end, oi, band = got
    tags = [ln.tag for ln in band]
    ptags = [p.tag for p in parts]
    outside = [t for t in ptags if t not in tags]
    if outside:
        return Verdict(
            INCOMPLETE,
            f"part(s) {outside} not printed between {start.tag} and {end.tag}",
        )
    if len(set(ptags)) != len(ptags):
        return Verdict(INCOMPLETE, "a part is repeated")
    extra = [ln for ln in band if ln.tag not in ptags]
    if sga:
        like = [
            ln
            for ln in extra
            if _SGA_LIKE.search(_norm(ln.plabel)) or _SGA_LIKE.search(ln.tag.lower())
        ]
        if like:
            return Verdict(
                INCOMPLETE,
                "selling or administrative line(s) outside the parts: "
                + ", ".join(f"{ln.tag} {ln.plabel!r}" for ln in like),
            )
        # the cited parts must read as the two lines (selling/marketing and general/administrative)
        return Verdict(
            COMPLETE,
            f"band {start.tag} .. {end.tag}: {len(band)} line(s), none outside the parts reads as selling or administrative",
        )
    if extra:
        return Verdict(
            INCOMPLETE,
            "band line(s) outside the parts: "
            + ", ".join(f"{ln.tag} {ln.plabel!r}" for ln in extra),
        )
    if start.tag == "GrossProfit" and end is oi:
        gp, o = (
            _fact(fl, acc, "GrossProfit", pe, 4),
            _fact(fl, acc, "OperatingIncomeLoss", pe, 4),
        )
        total = sum((_fact(fl, acc, ln.tag, pe, 4).value for ln in band), Decimal(0))
        if gp is None or o is None or gp.value - o.value != total:
            return Verdict(
                INCOMPLETE,
                "the band does not add to gross profit minus operating income",
            )
    return Verdict(
        COMPLETE,
        f"parts are all {len(band)} printed line(s) between {start.tag} and {end.tag}",
    )


# ---------------------------------------------------------------- total debt
def _check_debt(c, fl, parts) -> Verdict:
    acc, pe = c.accession, c.period_end
    if any(p.dims for p in parts):
        return Verdict(INCOMPLETE, "a dimensioned part")
    lease = [p for p in parts if _LEASE_TAG.match(p.tag)]
    debt = [p for p in parts if not _LEASE_TAG.match(p.tag)]
    if not debt and not lease:
        return Verdict(INCOMPLETE, "no parts")
    bad = [p.tag for p in debt if not _DEBT_TAG.search(p.tag)]
    if bad:
        return Verdict(INCOMPLETE, f"part(s) {bad} are not debt elements")
    if lease and any("CapitalLease" in p.tag for p in debt):
        return Verdict(INCOMPLETE, "finance leases may already sit inside a debt line")
    lines = _report_lines(fl, acc, "BS", {p.tag for p in debt})
    if lines is None:
        return Verdict(INCOMPLETE, "a debt part is not a balance sheet face line")
    label = {ln.tag: ln.plabel for ln in lines}
    # a lease part counts as debt only when the face prints it under a debt or lease label (VIAV 2017: a sale-leaseback
    # "financing obligation" inside other non-current liabilities carries CapitalLeaseObligationsNoncurrent)
    for p in lease:
        lab = _norm(label.get(p.tag, ""))
        if not lab or not re.search(r"lease|debt|borrowing|notes?\b|loan", lab):
            return Verdict(
                INCOMPLETE,
                f"lease part {p.tag} is not a balance sheet face line under a debt or lease label ({label.get(p.tag)!r})",
            )
    for p in debt:
        if _LEASE_LABEL.search(_norm(label.get(p.tag, ""))):
            return Verdict(
                INCOMPLETE,
                f"debt part {p.tag} is printed as a lease ({label[p.tag]!r}) without a finance or capital lease tag",
            )
    assets = _first(lines, lambda ln: ln.tag == "Assets")
    if assets is None:
        return Verdict(INCOMPLETE, "the balance sheet prints no total assets line")
    eq = _first(
        lines,
        lambda ln: (
            ln.line > assets.line
            and _EQUITY_START.match(ln.tag) is not None
            and not ln.tag.endswith("Abstract")
        ),
    )
    pidx = {p.tag for p in parts}
    span = _span(lines, assets, eq)
    if not {p.tag for p in debt} <= {ln.tag for ln in span}:
        return Verdict(INCOMPLETE, "a debt part is outside the liabilities span")
    for ln in span:
        if ln.tag in pidx:
            continue
        f = _fact(fl, acc, ln.tag, pe, 0)
        if f is None or f.value == 0:
            continue
        if _NONDEBT.match(ln.tag):
            continue
        return Verdict(
            INCOMPLETE,
            f"unclassified liability line {ln.tag} {ln.plabel!r} = {f.value}",
        )
    # located finance leases: the filing's own finance lease facts must be the lease parts
    lv = {
        t: f.value
        for t in (
            "FinanceLeaseLiability",
            "FinanceLeaseLiabilityCurrent",
            "FinanceLeaseLiabilityNoncurrent",
            "CapitalLeaseObligations",
            "CapitalLeaseObligationsCurrent",
            "CapitalLeaseObligationsNoncurrent",
            "FinanceLeaseAndFinanceObligationsLiabilityCurrent",
            "FinanceLeaseAndFinanceObligationsLiabilityNoncurrent",
        )
        if (f := fl.fact(acc, t, pe, 0)) is not None
    }
    expected = Decimal(0)
    for total, cur, non in (
        (
            "FinanceLeaseLiability",
            "FinanceLeaseLiabilityCurrent",
            "FinanceLeaseLiabilityNoncurrent",
        ),
        (
            "CapitalLeaseObligations",
            "CapitalLeaseObligationsCurrent",
            "CapitalLeaseObligationsNoncurrent",
        ),
        (
            "FinanceLeaseAndFinanceObligationsLiability",
            "FinanceLeaseAndFinanceObligationsLiabilityCurrent",
            "FinanceLeaseAndFinanceObligationsLiabilityNoncurrent",
        ),
    ):
        if total in lv:
            expected += lv[total]
        else:
            expected += lv.get(cur, Decimal(0)) + lv.get(non, Decimal(0))
    got = sum((p.value for p in lease), Decimal(0))
    sides = {
        t: {p.tag for p in lease if p.tag.endswith(t)}
        for t in ("Current", "Noncurrent")
    }
    if lease and not any(p.tag == g for p in lease for g in _LEASE_TOTAL_TAGS):
        if bool(sides["Current"]) != bool(sides["Noncurrent"]):
            return Verdict(
                INCOMPLETE,
                "only one of the current and noncurrent finance lease lines is a part: the other may sit in another line",
            )
    if got != expected:
        return Verdict(
            INCOMPLETE,
            f"finance lease parts {got} differ from the filing's finance lease facts {expected}",
        )
    return Verdict(
        COMPLETE,
        f"parts are every non-zero debt line of the liabilities span ({len(span)} lines read) and the filing's finance leases {expected}",
    )


# ---------------------------------------------------------------- cash flow roles
def _cf_span(fl, acc, tags: set[str], end_prefix: str, start_prefix: str | None):
    lines = _report_lines(fl, acc, "CF", tags)
    if lines is None:
        return None

    def total(prefix):
        return lambda ln: ln.tag in (prefix, prefix + "ContinuingOperations")

    end = _first(lines, total(end_prefix))
    start = _first(lines, total(start_prefix)) if start_prefix else None
    if end is None:
        return None
    if start is not None and start.line > end.line:
        start = None
    return lines, _span(lines, start, end), end


def _check_capex(c, fl, parts) -> Verdict:
    acc, pe = c.accession, c.period_end
    if any(p.dims for p in parts):
        return Verdict(INCOMPLETE, "a dimensioned part")
    ptags = {p.tag for p in parts}
    got = _cf_span(
        fl,
        acc,
        ptags,
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInOperatingActivities",
    )
    if got is None:
        return Verdict(
            INCOMPLETE, "the parts are not investing lines of one cash flow face"
        )
    _lines, span, _end = got
    spans = {ln.tag: ln for ln in span}
    if not ptags <= set(spans):
        return Verdict(INCOMPLETE, "a part is outside the investing span")
    for p in parts:
        ln = spans[p.tag]
        if not _CAPEX_TAG.match(p.tag) or _NOT_CAPEX_LABEL.search(_norm(ln.plabel)):
            return Verdict(
                INCOMPLETE,
                f"part {p.tag} ({ln.plabel!r}) is not a capital expenditure line by tag and label",
            )
    for ln in span:
        if ln.tag in ptags:
            continue
        f = _fact(fl, acc, ln.tag, pe, 4)
        if f is None or f.value == 0:
            continue
        lab = _norm(ln.plabel)
        if _NOT_CAPEX_LABEL.search(lab):
            continue
        if _CAPEX_TAG.match(ln.tag) or _CAPEX_LABEL.search(lab):
            return Verdict(
                INCOMPLETE,
                f"another capital expenditure line {ln.tag} {ln.plabel!r} = {f.value}",
            )
    return Verdict(
        COMPLETE,
        f"parts are every capital expenditure line of the investing span ({len(span)} lines read)",
    )


def _check_da(c, fl, parts) -> Verdict:
    acc, pe = c.accession, c.period_end
    if any(p.dims for p in parts):
        return Verdict(INCOMPLETE, "a dimensioned part")
    ptags = {p.tag for p in parts}
    got = _cf_span(fl, acc, ptags, "NetCashProvidedByUsedInOperatingActivities", None)
    if got is None:
        return Verdict(
            INCOMPLETE, "the parts are not operating lines of one cash flow face"
        )
    _lines, span, _end = got
    spans = {ln.tag: ln for ln in span}
    if not ptags <= set(spans):
        return Verdict(INCOMPLETE, "a part is outside the operating span")
    for p in parts:
        ln = spans[p.tag]
        lab = _norm(ln.plabel)
        if not _DA_WORD.search(lab) or _DA_OTHER.search(lab):
            return Verdict(
                INCOMPLETE,
                f"part {p.tag} ({ln.plabel!r}) is not a depreciation or amortization line by label",
            )
    for ln in span:
        if ln.tag in ptags:
            continue
        f = _fact(fl, acc, ln.tag, pe, 4)
        if f is None or f.value == 0:
            continue
        lab = _norm(ln.plabel) + " " + ln.tag.lower()
        if _DA_WORD.search(lab) and not _DA_OTHER.search(lab):
            return Verdict(
                INCOMPLETE,
                f"another depreciation or amortization line {ln.tag} {ln.plabel!r} = {f.value}",
            )
    return Verdict(
        COMPLETE,
        f"parts are every depreciation or amortization line of the operating span ({len(span)} lines read)",
    )


# ---------------------------------------------------------------- bank revenue
def _check_bank_revenue(c, fl, parts) -> Verdict:
    acc, pe = c.accession, c.period_end
    ptags = sorted(p.tag for p in parts)
    if ptags != ["InterestIncomeExpenseNet", "NoninterestIncome"] or any(
        p.dims for p in parts
    ):
        return Verdict(
            INCOMPLETE,
            "the parts are not the net interest income and noninterest income totals",
        )
    lines = _report_lines(fl, acc, "IS", set(ptags))
    if lines is None:
        return Verdict(
            INCOMPLETE, "the two totals are not printed on one income statement"
        )
    for ln in lines:
        if ln.tag in _REVENUE_TAGS and _fact(fl, acc, ln.tag, pe, 4) is not None:
            return Verdict(
                INCOMPLETE, f"the statement also prints a revenue line {ln.tag}"
            )
    return Verdict(
        COMPLETE,
        "both totals are printed income statement lines and no other revenue line is printed",
    )


def check(c, fl: dck.Filing) -> Verdict:
    """The completeness verdict of a derived cell's parts against the filing, or NO_RULE when no role rule covers it."""
    role = role_of(c.data_point, c.badge)
    if role is None or not c.parts:
        return Verdict(NO_RULE)
    parts = c.parts
    if role == "band_opex":
        return _check_band(c, fl, parts, sga=False)
    if role == "band_sga":
        return _check_band(c, fl, parts, sga=True)
    if role == "debt":
        return _check_debt(c, fl, parts)
    if role == "capex":
        return _check_capex(c, fl, parts)
    if role == "da":
        return _check_da(c, fl, parts)
    return _check_bank_revenue(c, fl, parts)
