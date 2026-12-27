"""Verdict logic of the cell proof system (rule proof.cell_proof@1). Pure.

A displayed cell is PROVEN only when
  (a) the value production shows (analytics.canonical_fact, with its source tag
      and accession) equals, at the filer's own precision (FSN dcml, else the
      company's presentation scale),
  (b) the value at the statement position the STRUCTURE selects in that same
      filing: the line on the expected statement whose tag is one of the
      concept's tags, preferring a line that is a calculation PARENT (a printed
      total) over one that is only a component; for total-type concepts the
      chosen line must not itself be a component of another candidate, and
  (c) every applicable check passes:
      identity_tie     balance sheet: Assets = LiabilitiesAndStockholdersEquity
                       at the same date (what the filer printed, both sides)
      components_sum   the line's calc children, with their signs, sum to it
      period_length    the FSN duration (qtrs) matches the cell's grain
      unit_scale       USD (USD/shares for per-share) and the same magnitude
Anything else is DISAGREE (a reason, never a value), NOT_PRESENTED (the filing
presents no such line on that statement) or UNCHECKED (no structure available:
the FSN quarter is not in the bucket, a derived cell, a cell without source).

Why not compare companyfacts to FSN num: both are the same XBRL instance and
agree by construction (the trap of validating against SEC Frames, root
CLAUDE.md 2026-10-18). The independence here is POSITION, the identity tie,
the components sum and the printed-page sample, never two numeric feeds.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from scrooner_pipeline.common import instance_facts, role_label
from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.polarity import apply_polarity
from scrooner_pipeline.common.redeemable_common import (
    FACE_LABEL_PART,
    SOURCE_TAGS,
    label_count_check,
    label_share_counts,
    redeemable_face_lines,
)
from scrooner_pipeline.common.tag_aliases import with_aliases
from scrooner_pipeline.proof.dims import find_value_dim, split_part
from scrooner_pipeline.proof.filing_signs import filing_signs, printed_total
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine, fsn_ddate
from scrooner_pipeline.proof.rules import RULES_KEY, TEXT_NOT_STORED, rules_used

# the tags mapper/concept_fallback.compute_total_debt sums into total_debt_resolved (DebtInstrumentCarryingAmount is
# only its cross-check, never a part): the registry's debt composition, rule debt_composition. Kept here so the proof
# stays pure (concept_fallback reads settings); tests/unit/test_proof_debt_composition.py pins it to concept_fallback.
DEBT_COMPOSITION_TAGS = frozenset(
    {
        "DebtLongtermAndShorttermCombinedAmount",
        "DebtAndCapitalLeaseObligations",
        "LongTermDebt",
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "LongTermDebtNoncurrent",
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtCurrent",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "DebtCurrent",
        "ShortTermBorrowings",
        "CommercialPaper",
        "ConvertibleLongTermNotesPayable",
    }
)

RULE_ID = "proof.cell_proof@1"
# Bump whenever a rule changes what a verdict means: a row written by an older detector is history, never the
# verdict (coverage and the mapper hold read only rows of this version). The v1 string stayed through R13
# (judge the authoritative copy only), so 48 MSFT DISAGREE rows of the pre-R13 logic outlived the rule.
# v3: component sums judged as sums, face-column-eligible vintages, fsn_xbrl lineage read by shown.py. The
# guard test tests/unit/test_detector_version_pin.py fails when a verdict-relevant source changes without this
# string changing.
# ONE-PATH step 1 (2026-11-16): this string is now the FLOOR, kept at v21. The v22 changes (era-parts component-sum
# authority, split parts) are rule-scoped changes in proof/rules.py, not a floor bump: only the cells that used those
# rules are re-proved. Bump the floor only for a breaking change no rule owns.
DETECTOR_VERSION = "cell_proof_v21_2026-11-16"
PROVEN, DISAGREE, NOT_PRESENTED, UNCHECKED = (
    "PROVEN",
    "DISAGREE",
    "NOT_PRESENTED",
    "UNCHECKED",
)

GRAIN_QTRS = {"I": 0, "Q": 1, "FY": 4}
UNITS_SLACK = Decimal("1.5")

# (canonical data point -> FSN statement, candidate tags in priority order, is the
# line a printed total that must not be a component of another candidate).
# Tags mirror analytics.statement_line / concept_mapping as of 2026-10-31.
EXPECTED: dict[str, tuple[str, tuple[str, ...], bool]] = {
    "revenue_sanity_resolved": (
        "IS",
        (
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "InterestAndDividendIncomeOperating",
        ),
        True,
    ),
    "cost_of_revenue_resolved": (
        "IS",
        ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
        False,
    ),
    "gross_profit_resolved": ("IS", ("GrossProfit",), True),
    "operating_expenses_resolved": (
        "IS",
        # a bank's operating expenses are NoninterestExpense (audit R16); CostsAndExpenses includes
        # cost of revenue and BenefitsLossesAndExpenses an insurer's benefits: neither is a candidate
        ("OperatingExpenses", "NoninterestExpense"),
        True,
    ),
    "operating_income_resolved": ("IS", ("OperatingIncomeLoss",), True),
    "interest_expense_resolved": (
        "IS",
        ("InterestExpense", "InterestExpenseDebt", "InterestExpenseNonoperating"),
        False,
    ),
    "income_before_tax_resolved": (
        "IS",
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ),
        True,
    ),
    "income_tax_expense_resolved": ("IS", ("IncomeTaxExpenseBenefit",), False),
    "net_income_resolved": (
        "IS",
        (
            "NetIncomeLoss",
            "ProfitLoss",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
        ),
        True,
    ),
    "diluted_eps_resolved": (
        "IS",
        ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"),
        False,
    ),
    "cash_and_equivalents_resolved": (
        "BS",
        (
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ),
        False,
    ),
    "current_assets_resolved": ("BS", ("AssetsCurrent",), True),
    "ppe_net_resolved": ("BS", ("PropertyPlantAndEquipmentNet",), False),
    "total_assets_resolved": ("BS", ("Assets",), True),
    "current_liabilities_resolved": ("BS", ("LiabilitiesCurrent",), True),
    "total_liabilities_resolved": ("BS", ("Liabilities",), True),
    "stockholders_equity_resolved": (
        "BS",
        (
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        ),
        True,
    ),
    "cfo_resolved": (
        "CF",
        (
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        ),
        True,
    ),
    "capex_resolved": (
        "CF",
        (
            "PaymentsToAcquirePropertyPlantAndEquipment",
            "PaymentsToAcquireProductiveAssets",
        ),
        False,
    ),
    "depreciation_and_amortization_resolved": (
        "CF",
        (
            "DepreciationDepletionAndAmortization",
            "DepreciationAndAmortization",
            "Depreciation",
        ),
        False,
    ),
    "cash_flow_investing_resolved": (
        "CF",
        (
            "NetCashProvidedByUsedInInvestingActivities",
            "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations",
        ),
        True,
    ),
    "cash_flow_financing_resolved": (
        "CF",
        (
            "NetCashProvidedByUsedInFinancingActivities",
            "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations",
        ),
        True,
    ),
    "dividends_paid_resolved": (
        "CF",
        ("PaymentsOfDividendsCommonStock",),
        False,
    ),
    "share_buybacks_resolved": ("CF", ("PaymentsForRepurchaseOfCommonStock",), False),
}
PER_SHARE = {
    "diluted_eps_resolved",
    "basic_eps_resolved",
    "dividends_per_share_resolved",
}
SHARE_COUNTS = {
    "weighted_basic_shares",
    "weighted_diluted_shares",
    "shares_outstanding_resolved",
}
# claim statements with no printed face statement: a note (UN) or the cover/parenthetical (CP)
NOTE_STMTS = frozenset({"UN", "CP", "NOTE"})
# guard A (Ritwik 2026-12-26): the two reasons a part's calc parent does not confirm it; neither is PROVEN
CALC_DOES_NOT_TIE = "calc_does_not_tie"
CALC_CHILD_MISSING = "calc_child_missing"
# dei cover facts: dated after the balance sheet, never the balance-sheet-date shares outstanding
# (Dhairya shares ruling 2026-11-12; audit R12)
DEI_COVER_TAGS = frozenset({"EntityCommonStockSharesOutstanding"})


def unit_class(data_point: str) -> str:
    """money | per_share | shares: the units and decimals the proof expects."""
    if data_point in SHARE_COUNTS:
        return "shares"
    if data_point in PER_SHARE:
        return "per_share"
    return "money"


def never_derived(data_point: str) -> bool:
    """EPS is never derived (founder, standing: a per-share ratio of two quarters is not the quarter's EPS) and a
    share count is not additive. Dividends per share by subtraction is allowed (founder 2026-11-04)."""
    return data_point in SHARE_COUNTS or data_point in (
        "basic_eps_resolved",
        "diluted_eps_resolved",
    )


def find_value(
    structure: FilingStructure, tag: str, ddate: date, qtrs: int, cls: str
) -> NumValue | None:
    """The filing's value of the tag at (ddate, qtrs) in the unit the class expects, in the filing's ONE reporting currency
    (structure.currency, USD unless the USD layer serves; never a mix of units inside one proof):
    shares -> 'shares'; per_share -> '<CCY>/shares' (FSN may also carry plain '<CCY>', INTC EPS);
    money -> '<CCY>' without a per-unit denominator."""
    for v in structure.num.get((tag, ddate, qtrs), []):
        if uom_matches(v.uom, cls, structure.currency):
            return v
    return None


def uom_matches(uom: str, cls: str, currency: str = "USD") -> bool:
    u = uom.upper()
    if cls == "shares":
        return u.startswith("SHARES")
    if cls == "per_share":
        return u.startswith(currency)
    return u.startswith(currency) and "/" not in u


@dataclass(frozen=True)
class Claim:
    """The company's own company_tag_map decision for one cell (the map is the claim, the filing
    FSN/XBRL is the check). kind 'concept': the tag(s) ARE the data point, printed on `stmt`
    (UN/CP = note only, no face). kind 'component': the data point is the signed sum of `parts`."""

    kind: str
    stmt: str
    tags: tuple[str, ...] = ()
    parts: tuple[tuple[int, str], ...] = ()  # (sign, tag)
    part_stmts: tuple[
        str, ...
    ] = ()  # the statement of each part, aligned with parts (else `stmt`)
    sign: int = 1
    # other statements the company's live concept rows name for the cell: (stmt, tags, sign). The printed line may
    # sit on another statement than the latest row's (S16)
    alts: tuple[tuple[str, tuple[str, ...], int], ...] = ()


# A printed total is itself a component of the next subtotal up (gross profit
# sits under operating income, liabilities under liabilities-and-equity), so
# "component" must mean: a calc child of something OTHER than the standard
# parents of that line. Anything else (a custom total, another aggregation)
# makes the chosen line a component of a line we do not recognise.
STANDARD_PARENTS: dict[str, frozenset[str]] = {
    "revenue_sanity_resolved": frozenset(
        {
            "Revenues",
            "GrossProfit",
            "OperatingIncomeLoss",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
            "CostsAndExpenses",
        }
    ),
    "gross_profit_resolved": frozenset(
        {
            "OperatingIncomeLoss",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        }
    ),
    "operating_expenses_resolved": frozenset(
        {
            "OperatingIncomeLoss",
            "CostsAndExpenses",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        }
    ),
    "operating_income_resolved": frozenset(
        {
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
            "NetIncomeLoss",
            "ProfitLoss",
        }
    ),
    "income_before_tax_resolved": frozenset(
        {
            "NetIncomeLoss",
            "ProfitLoss",
            "IncomeLossFromContinuingOperations",
            "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest",
        }
    ),
    "net_income_resolved": frozenset(
        {
            "ProfitLoss",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
            "ComprehensiveIncomeNetOfTax",
            "ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest",
            "NetIncomeLoss",
        }
    ),
    "current_assets_resolved": frozenset({"Assets"}),
    "total_assets_resolved": frozenset(),
    "current_liabilities_resolved": frozenset(
        {"Liabilities", "LiabilitiesAndStockholdersEquity"}
    ),
    "total_liabilities_resolved": frozenset({"LiabilitiesAndStockholdersEquity"}),
    "stockholders_equity_resolved": frozenset(
        {
            "LiabilitiesAndStockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        }
    ),
    "cfo_resolved": frozenset(
        {
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
            "CashAndCashEquivalentsPeriodIncreaseDecrease",
            "NetCashProvidedByUsedInOperatingActivities",
        }
    ),
    "cash_flow_investing_resolved": frozenset(
        {
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
            "CashAndCashEquivalentsPeriodIncreaseDecrease",
            "NetCashProvidedByUsedInInvestingActivities",
        }
    ),
    "cash_flow_financing_resolved": frozenset(
        {
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
            "CashAndCashEquivalentsPeriodIncreaseDecrease",
            "NetCashProvidedByUsedInFinancingActivities",
        }
    ),
}
# total_debt_resolved is a composition (several lines), not a single printed line. With a company_tag_map component
# claim it is proven by prove_component; without one, rule debt_composition (prove_debt_composition) proves it as the
# sum of the composition's own source tags.


@dataclass(frozen=True)
class Shown:
    """Source (a): the cell as production shows it."""

    company_id: int
    data_point_name: str
    period_grain: str
    period_start: date
    period_end: date
    value: Decimal
    tags: tuple[str, ...]
    accession: str | None
    source_fact_ids: tuple[int, ...]
    is_derived: bool = False
    presentation_scale: int = 6
    copies_disagree: tuple[tuple[str, str], ...] | None = (
        None  # periodic copies (accession, value) outside precision
    )
    # the subset of copies_disagree that is the authoritative copy itself: the shown value is then
    # not the authoritative copy's value
    authoritative_disagrees: tuple[tuple[str, str], ...] | None = None
    copies: int = 0
    claim: Claim | None = None
    # the accession of the period's own periodic filing (proof/runner.py, component claims): judges a sum's signs when
    # the shown value's filing states none
    own_filing: str | None = None
    # tags of the company's 'combined' map rows spanning this data point in this era: one printed
    # line over several concepts is never the data point (audit R15)
    combined: tuple[str, ...] = ()
    # parts of a component claim that the cell's filing omits on its face while its own calc parent ties without
    # them (common/authority.absent_part_is_zero, evidence absent_on_face_parent_ties): counted as 0, never guessed
    zero_parts: tuple[str, ...] = ()
    # the cell is a printed zero (ruling 2026-11-14): served as 0 with no fact id, from a line the own filing prints with
    # a dash or 0 (canonical_fact family company_tag_map:printed_zero); the claim's evidence accession is `accession`
    printed_zero: bool = False
    # the cell is a stated zero (ruling 2026-11-16): served as 0 with no fact id from a zero the filing STATES for the
    # period. Evidence from the resolver row: (quote, locator, accession, quote_period); None = the row is missing or
    # invalid, so the cell is not proven.
    stated_zero: bool = False
    stated_zero_evidence: tuple[str, str, str, str] | None = None
    # the cell is a text_stated value (Dhairya 2026-11-16): a NONZERO value the filing states in its text, served with
    # no fact id. Evidence (quote, locator, accession, quote_period, stated value) of the valid resolver row.
    text_stated: bool = False
    text_stated_evidence: tuple[str, str, str, str, Decimal] | None = None
    # (combined line tag, spanned concept names) of the company's 'combined' rows that span this data point in this
    # era: the data point is split from a note, and the split parts must sum to that printed combined line
    # (founder decision 2026-11-16; proof/identities._check_splits)
    combined_splits: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # rule computed_quarter_source changed this cell's derived flag or source filing
    computed_source: bool = False
    # copies of the cell that are no authority for it (rule authority_copy_role, shown.py:authority_skips): (accession,
    # value, why) with why coarser_print (ruling 15: the finer figure wins), filer_scale (a per-share copy 10^3/10^6 too
    # large) or sub_line (the copy's tag is a calc child of another copy of the cell in that filing: PFE 'Product revenues')
    authority_skips: tuple[tuple[str, str, str], ...] = ()


@dataclass
class Proof:
    shown: Shown
    verdict: str
    reason_code: str | None = None
    reason_text: str | None = None
    position_value: Decimal | None = None
    position_tag: str | None = None
    position_accession: str | None = None
    position_source: str | None = None
    fsn_set: str | None = None
    fsn_stmt: str | None = None
    fsn_line: int | None = None
    fsn_label: str | None = None
    fsn_calc_parent: str | None = None
    position_is_expected_line: bool | None = None
    checks: dict[str, Any] = field(default_factory=dict)

    def row(self) -> dict[str, Any]:
        s = self.shown
        return {
            "company_id": s.company_id,
            "data_point_name": s.data_point_name,
            "period_grain": s.period_grain,
            "period_start": s.period_start,
            "period_end": s.period_end,
            "basis": "latest",
            "shown_value": s.value,
            "shown_tag": ",".join(s.tags) or None,
            "shown_accession": s.accession,
            "shown_source_fact_ids": list(s.source_fact_ids),
            "position_value": self.position_value,
            "position_tag": self.position_tag,
            "position_accession": self.position_accession,
            "position_source": self.position_source,
            "fsn_set": self.fsn_set,
            "fsn_stmt": self.fsn_stmt,
            "fsn_line": self.fsn_line,
            "fsn_label": self.fsn_label,
            "fsn_calc_parent": self.fsn_calc_parent,
            "position_is_expected_line": self.position_is_expected_line,
            # the rules this verdict used, recorded from what ran (proof/rules.py); a copy, p.checks stays check-only
            "checks": {
                **self.checks,
                RULES_KEY: rules_used(self.shown, self.checks),
            },
            "verdict": self.verdict,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "rule_id": RULE_ID,
            "detector_version": DETECTOR_VERSION,
        }


def slack(dcml: int | None, presentation_scale: int) -> Decimal:
    """1.5 units of the filer's stated precision (XBRL decimals: -6 = millions,
    2 = cents), else of the company's presentation scale."""
    exp = -dcml if dcml is not None else presentation_scale
    return UNITS_SLACK * (Decimal(10) ** exp)


def slack_for(cls: str, dcml: int | None, presentation_scale: int) -> Decimal:
    """Money: the filer's decimals, else the company's presentation scale. Share counts and
    per-share values never take the money scale (1.5M of slack on a share count would prove anything):
    decimals, else whole shares / cents."""
    if cls == "money":
        return slack(dcml, presentation_scale)
    exp = -dcml if dcml is not None else (0 if cls == "shares" else -2)
    return UNITS_SLACK * (Decimal(10) ** exp)


def same(a: Decimal, b: Decimal, tol: Decimal) -> bool:
    return abs(a - b) <= tol


def _revenue_like(tag: str) -> bool:
    t = tag.lower()
    return "revenue" in t or t.startswith("sales")


def select_position(
    structure: FilingStructure, data_point: str, claim: Claim | None = None
) -> tuple[PreLine | None, str | None]:
    """The line the structure selects for the data point on its expected
    statement: the highest-priority candidate tag that is presented. For a
    total-type data point the line must be a printed total or subtotal, i.e.
    not a calculation child of a line OUTSIDE the candidate set (a candidate
    may be a child of another candidate: StockholdersEquity sits under the
    total including NCI). Returns (None, 'not_presented' | 'component_only')."""
    if claim is not None:
        # the company's own map names the tag(s) and the statement (custom tags allowed: it is the claim)
        stmt, tags = claim.stmt, claim.tags
        must_be_total = EXPECTED[data_point][2] if data_point in EXPECTED else False
    else:
        stmt, tags, must_be_total = EXPECTED[data_point]
    lines = structure.lines_on(stmt)
    candidates = [
        p for p in lines if p.tag in tags and (claim is not None or not p.custom)
    ]
    if not candidates:
        return None, "not_presented"
    candidate_tags = {p.tag for p in candidates}
    candidates.sort(key=lambda p: (tags.index(p.tag), p.report, p.line))
    chosen = candidates[0]
    if must_be_total:
        # A us-gaap parent of a us-gaap total is a higher aggregate by construction
        # (gross profit under operating income, operating income under the many
        # income-before-tax variants). A line is a COMPONENT only when its parent is
        # a filer extension: a custom "total revenues" with the standard revenue tag
        # beneath it means the printed total is not the standard line.
        custom = structure.custom_parents.get(chosen.tag, set()) - candidate_tags
        if data_point == "revenue_sanity_resolved":
            # S4: the top line is a component only of a custom parent that is itself a revenue total (every
            # calc child a revenue/sales line). A roll-up that also sums costs, other income or equity income
            # (EBITDA, contribution profit, revenues-and-other-income) is not a higher revenue total.
            custom = {
                c
                for c in custom
                if not structure.calc_children.get(c)
                or all(
                    _revenue_like(t) for t, _neg in structure.calc_children.get(c, ())
                )
            }
        # a line that is itself a calc parent is a printed total, whatever a filer
        # rolls it up into (AMZN cash from operations under a custom cash roll-up,
        # PG operating income under a custom pre-tax line): never a component
        if custom and not structure.calc_children.get(chosen.tag):
            return None, "component_only"
    return chosen, None


def cf_instant_line(
    structure: FilingStructure, ddate: date, cls: str, value: Decimal, scale: int = 0
) -> tuple[PreLine, NumValue] | None:
    """A cash-flow statement line of the filing that prints an instant value at `ddate` (the cash reconciliation's
    beginning or end of period) equal to `value` within the unit slack. The first such line, or None. Pure."""
    for pre in structure.pre:
        if pre.stmt != "CF":
            continue
        for nv in structure.num.get((pre.tag, ddate, 0), ()):
            if uom_matches(nv.uom, cls, structure.currency) and same(
                value, nv.value, slack_for(cls, nv.dcml, scale)
            ):
                return pre, nv
    return None


def prove_on_cf_column(
    p: Proof, shown: Shown, structure: FilingStructure, cls: str, ddate: date
) -> Proof | None:
    """Rule cf_period_column (M3-cert, CRWD cash 2018-01-31): an instant cell before the filing's first balance-sheet column
    whose date the filing's cash-flow statement prints (a three-year cash flow's end- or beginning-of-period cash line) is
    presented by that filing: proven on the CF line, never a pre-filing year. None when no CF line prints it."""
    cf_line = cf_instant_line(
        structure, ddate, cls, shown.value, shown.presentation_scale
    )
    if cf_line is None:
        return None
    cf_pre, cf_nv = cf_line
    p.fsn_stmt = "CF"
    p.position_tag, p.fsn_line, p.fsn_label = cf_pre.tag, cf_pre.line, cf_pre.label
    p.checks["cf_period_column"] = {
        "status": "pass",
        "accession": structure.adsh,
        "report": cf_pre.report,
        "line": cf_pre.line,
        "tag": cf_pre.tag,
    }
    p.checks["period_length"] = {"status": "pass", "qtrs": 0}
    p.checks["statement_face"] = {
        "status": "pass",
        "why": f"the cash-flow statement of {structure.adsh} prints a column dated {ddate}",
    }
    return _finish(
        p,
        shown,
        cls,
        cf_nv.value,
        cf_nv.uom,
        cf_nv.dcml,
        1,
        f"the cash-flow statement's printed {cf_pre.tag} line at {ddate}",
        currency=structure.currency,
    )


def prove_on_equity_column(
    p: Proof, shown: Shown, structure: FilingStructure, cls: str, ddate: date
) -> Proof | None:
    """Rule equity_statement_column: a parent-equity balance dated before the filing's first balance-sheet column that
    the filing's statement of changes in equity prints as an opening balance (MKTX 2015-12-31 in the FY2018 10-K, whose
    balance sheet prints 2018 and 2017): presented by that filing, proven on the EQ line. None when it prints none."""
    if shown.data_point_name != "stockholders_equity_resolved":
        return None
    for pre in structure.pre:
        if pre.stmt != "EQ" or pre.tag != "StockholdersEquity":
            continue
        for nv in structure.num.get((pre.tag, ddate, 0), ()):
            if not uom_matches(nv.uom, cls, structure.currency) or not same(
                shown.value, nv.value, slack_for(cls, nv.dcml, shown.presentation_scale)
            ):
                continue
            p.fsn_stmt = "EQ"
            p.position_tag, p.fsn_line, p.fsn_label = pre.tag, pre.line, pre.label
            p.checks["equity_statement_column"] = {
                "status": "pass",
                "accession": structure.adsh,
                "report": pre.report,
                "line": pre.line,
                "tag": pre.tag,
            }
            p.checks["period_length"] = {"status": "pass", "qtrs": 0}
            p.checks["statement_face"] = {
                "status": "pass",
                "why": f"the statement of changes in equity of {structure.adsh} prints the balance at {ddate}",
            }
            return _finish(
                p,
                shown,
                cls,
                nv.value,
                nv.uom,
                nv.dcml,
                1,
                f"the equity statement's printed {pre.tag} balance at {ddate}",
                currency=structure.currency,
            )
    return None


def first_balance_sheet_date(structure: FilingStructure) -> date | None:
    """The earliest balance-sheet column date the filing prints (the dates it values total assets, or total
    liabilities and equity). None when it prints none."""
    dates = {d for (tag, d, q) in structure.num if tag == "Assets" and q == 0} or {
        d
        for (tag, d, q) in structure.num
        if tag == "LiabilitiesAndStockholdersEquity" and q == 0
    }
    return min(dates) if dates else None


def on_statement_face(
    structure: FilingStructure, stmt: str, nv: NumValue
) -> tuple[bool, str]:
    """Does the statement print a column for this value? FSN num holds every
    fact of the filing, notes and MD&A included (the quarterly-data note of a
    10-K, 3-month cash-flow figures where the statement prints 6 or 9 months).
    Form-based rule, conservative: a 10-K statement prints annual columns only
    (qtrs 4); a 10-Q income statement prints the 3-month and the year-to-date
    columns, its cash-flow statement the year-to-date only; a balance sheet
    prints the dates at which the filing values total assets."""
    form = (structure.form or "").upper()
    if stmt == "BS":
        dates = {d for (tag, d, q) in structure.num if tag == "Assets" and q == 0}
        if not dates:
            dates = {
                d
                for (tag, d, q) in structure.num
                if tag == "LiabilitiesAndStockholdersEquity" and q == 0
            }
        if nv.ddate in dates or not dates:
            return True, "balance sheet date"
        return False, f"the balance sheet prints no column dated {nv.ddate}"
    if form.startswith(("10-K", "20-F", "40-F")):
        if nv.qtrs == 4:
            return True, f"annual column of a {form.split('/')[0]}"
        return (
            False,
            f"a 10-K {stmt} prints annual columns; a {nv.qtrs}-quarter value comes from a note",
        )
    if form.startswith("10-Q"):
        ytd = max(
            (q for (tag, d, q) in structure.num if tag == nv.tag and d == nv.ddate),
            default=nv.qtrs,
        )
        if stmt == "CF":
            if nv.qtrs == ytd:
                return True, "year-to-date column of a 10-Q cash-flow statement"
            return (
                False,
                f"the cash-flow statement prints the {ytd}-quarter year-to-date column, not a {nv.qtrs}-quarter one",
            )
        if nv.qtrs in (1, ytd):
            return True, "3-month or year-to-date column of a 10-Q"
        return (
            False,
            f"a 10-Q {stmt} prints the 3-month and {ytd}-quarter columns, not {nv.qtrs}",
        )
    return True, f"form {form}: no column rule"


# interest lines of a non-operating total: the "other income / expense" data point is the band without them
INTEREST_BAND_TAGS = frozenset(
    {
        "InvestmentIncomeInterest",
        "InvestmentIncomeInterestAndDividend",
        "InterestExpenseNonoperating",
        "InterestExpense",
        "InterestIncomeOther",
        "InterestIncomeExpenseNet",
        "InterestIncomeExpenseNonoperatingNet",
        "InterestIncomeExpenseNonoperating",
        "InterestAndDebtExpense",
        "InterestExpenseDebt",
        "InterestIncomeOperating",
    }
)


def non_interest_band(
    structure: FilingStructure, total_tag: str, ddate: date, qtrs: int, cls: str
) -> tuple[Decimal, Decimal, list[dict[str, str]]] | None:
    """The calc children of a printed non-operating total WITHOUT its interest lines, signed by their calc weights:
    (band sum, rounding tolerance of the parts, parts). None unless the total has at least one interest child and
    one other child and EVERY child is valued in the column (never a guessed zero). STX FY2026: 'Other expense, net'
    -404 = interest income 30 - interest expense 284 + band -150 (other 1, debt transactions -151, divestiture 0,
    swap termination 0); the cell -150 is judged against the band, never against the total that holds interest."""
    kids = structure.calc_children.get(total_tag) or []
    if len(kids) < 2 or not any(t in INTEREST_BAND_TAGS for t, _n in kids):
        return None
    total = Decimal(0)
    tol = Decimal(0)
    parts: list[dict[str, str]] = []
    for tag, negative in kids:
        nv = find_value(structure, tag, ddate, qtrs, cls)
        if nv is None:
            return None
        if tag in INTEREST_BAND_TAGS:
            continue
        w = Decimal(-1) if negative else Decimal(1)
        total += w * nv.value
        tol += Decimal("0.5") * Decimal(10) ** (
            -(nv.dcml if nv.dcml is not None else -6)
        )
        parts.append({"tag": tag, "weight": str(w), "value": str(nv.value)})
    if not parts:
        return None
    return total, tol, parts


def _check_identity_tie(
    structure: FilingStructure, ddate: date, tol: Decimal
) -> dict[str, Any]:
    a = structure.value("Assets", ddate, 0)
    le = structure.value("LiabilitiesAndStockholdersEquity", ddate, 0)
    if a is None or le is None:
        return {
            "status": "n/a",
            "why": "Assets or LiabilitiesAndStockholdersEquity not in the filing at this date",
        }
    ok = same(a.value, le.value, tol)
    return {
        "status": "pass" if ok else "fail",
        "assets": str(a.value),
        "liabilities_and_equity": str(le.value),
    }


def _check_components_sum(
    structure: FilingStructure, line: PreLine, nv: NumValue, tol: Decimal
) -> dict[str, Any]:
    """The line's calc children sum to it, evaluated PER CALC GROUP: a statement
    line can be totalled in several roles (income before tax = operating income
    + non-operating on the face, and = domestic + foreign in the tax note);
    merging the groups double-counts. Pass when any complete group ties; fail
    only when every complete group misses; n/a when no group is complete."""
    groups = structure.calc_groups.get(line.tag)
    if not groups and structure.calc_children.get(line.tag):
        groups = {"all": structure.calc_children[line.tag]}
    if not groups:
        return {"status": "n/a", "why": "no calculation children for this line"}
    complete: list[dict[str, Any]] = []
    incomplete = 0
    for grp, children in groups.items():
        if len(children) < 2:
            continue  # a single arc is a reclassification, not a decomposition
        total = Decimal(0)
        missing = []
        for ctag, negative in children:
            cv = structure.value(ctag, nv.ddate, nv.qtrs)
            if cv is None:
                missing.append(ctag)
                continue
            total += -cv.value if negative else cv.value
        if missing:
            incomplete += 1
            continue
        # a sum of n rounded children can miss the rounded total by n/2 units
        unit = tol / UNITS_SLACK
        ok = same(total, nv.value, max(tol, unit * Decimal(len(children)) / 2))
        if ok:
            return {
                "status": "pass",
                "group": grp,
                "children": len(children),
                "children_sum": str(total),
                "printed": str(nv.value),
            }
        complete.append(
            {"group": grp, "children": len(children), "children_sum": str(total)}
        )
    if not complete:
        return {
            "status": "n/a",
            "why": f"{incomplete} calc group(s), none with every child valued at this date",
        }
    return {"status": "fail", "printed": str(nv.value), "groups": complete}


# the element family of a data point outside EXPECTED (rules/roles.csv: interest_income lists InvestmentIncomeInterest and
# InterestIncomeOperating beside the other interest-income elements; CRWD FY2023-24 prints 'Interest income' as
# InterestIncomeOperating while the map row names InvestmentIncomeInterest)
ELEMENT_FAMILY: dict[str, tuple[str, tuple[str, ...]]] = {
    "interest_income": (
        "IS",
        (
            "InvestmentIncomeInterest",
            "InterestIncomeOperating",
            "InterestIncomeOther",
            "InvestmentIncomeInterestAndDividend",
            "InterestAndDividendIncomeOperating",
            "InterestIncomeOperatingAndNonoperating",
        ),
    ),
}


def element_family_claim(dp: str, claim: Claim | None) -> Claim | None:
    """Rule element_family (close-out 2026-11-23): where the company's claim locates no line, the data point's element
    family is searched on its statement (the claim's statement when it has one), same sign. None for a data point
    without a family. Pure."""
    fam = ELEMENT_FAMILY.get(dp)
    if fam is None:
        return None
    stmt = claim.stmt if claim is not None and claim.stmt not in NOTE_STMTS else fam[0]
    tags = tuple(dict.fromkeys((claim.tags if claim is not None else ()) + fam[1]))
    return Claim(
        "concept", stmt, tags=tags, sign=claim.sign if claim is not None else 1
    )


def locate(
    structure: FilingStructure, shown: Shown
) -> tuple[PreLine | None, str | None, str, Claim | None]:
    """(line, why, statement, claim used). The company's claim first; the hand EXPECTED map is the
    fallback where the claim's line is not on the claimed statement (or there is no claim)."""
    dp = shown.data_point_name
    claim = shown.claim
    if claim is not None and claim.kind == "concept" and claim.stmt not in NOTE_STMTS:
        line, why = select_position(structure, dp, claim)
        if line is not None or (dp not in EXPECTED and dp not in ELEMENT_FAMILY):
            return line, why, claim.stmt, claim
    if dp in EXPECTED:
        line, why = select_position(structure, dp)
        return line, why, EXPECTED[dp][0], None
    fam = element_family_claim(dp, claim)
    if fam is not None:
        line, why = select_position(structure, dp, fam)
        if line is not None:
            return line, why, fam.stmt, fam
    return None, "not_presented", claim.stmt if claim else "", claim


def _claim_check(claim: Claim | None) -> dict[str, Any]:
    if claim is None:
        return {"source": "expected_map"}
    return {
        "source": "company_tag_map",
        "kind": claim.kind,
        "stmt": claim.stmt,
        "tags": list(claim.tags) or [t for _s, t in claim.parts],
    }


def printed_statement_claim(shown: Shown, structure: FilingStructure) -> Claim | None:
    """S16: the claim's line is searched on every statement the company's rows name, then on every face statement
    of the filing, not only the latest row's statement. Returns a replacement claim (same tags/sign, the statement
    where the filing prints the line) when the claimed statement prints none of the claimed tags and another does
    (NVDA dividends per share claimed on IS, printed on EQ; MU/PGR comprehensive income claimed on CI or IS, printed
    on the other). None keeps the claim as it is: the claimed statement prints a line, a note path applies, or no
    face statement prints the tag."""
    c = shown.claim
    if c is None or c.kind != "concept" or c.stmt in NOTE_STMTS:
        return None
    if shown.data_point_name == "shares_outstanding_resolved":
        return None
    if shown.data_point_name in EXPECTED:
        return None  # the hand expectation is already the fallback for these (locate)

    def printed(stmt: str, tags: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(p.tag for p in structure.lines_on(stmt) if p.tag in tags)

    if printed(c.stmt, c.tags):
        return None
    for stmt, tags, sign in c.alts:
        if stmt not in NOTE_STMTS and printed(stmt, tags):
            return Claim("concept", stmt, tags=tags, sign=sign)
    every = tuple(dict.fromkeys(c.tags + tuple(t for _s, ts, _g in c.alts for t in ts)))
    first: dict[str, tuple[int, int]] = {}
    for p in structure.pre:
        if p.tag in every and p.stmt not in NOTE_STMTS:
            first[p.stmt] = min(
                first.get(p.stmt, (p.report, p.line)), (p.report, p.line)
            )
    if not first:
        return None
    stmt = min(first, key=lambda k: (first[k], k))
    return Claim(
        "concept",
        stmt,
        tags=tuple(t for t in every if printed(stmt, (t,))),
        sign=c.sign,
    )


def _note_only(shown: Shown) -> bool:
    c = shown.claim
    return (
        c is not None
        and c.kind == "concept"
        and (
            c.stmt in NOTE_STMTS
            # the parenthetical share line of a balance sheet is not in FSN pre (inpth 1)
            or shown.data_point_name == "shares_outstanding_resolved"
        )
    )


def _note_fact_claim(shown: Shown, structure: FilingStructure) -> bool:
    """The map claims a tag on a face statement (IS/BS/CF), but the filing does not print that tag
    as a line of the statement and carries it as an undimensioned (consolidated) note fact at the
    cell's column: the line is a note line (audit R01: the maps store note facts on IS/BS/CF).
    A claimed tag that IS a face line keeps the face path, and with it the
    value_in_note_not_on_statement_face reason."""
    c = shown.claim
    if (
        c is None
        or c.kind != "concept"
        or c.stmt in NOTE_STMTS
        or not c.tags
        or shown.data_point_name == "shares_outstanding_resolved"
    ):
        return False
    # a tag printed on ANY face statement is a face line (a wrong claimed statement falls back to the
    # expected line, as before); only a tag on no face statement at all is a note line
    face = {ln.tag for ln in structure.pre if ln.stmt not in NOTE_STMTS}
    if any(t in face for t in c.tags):
        return False
    ddate, qtrs = _column(shown)
    if qtrs is None:
        return False
    cls = unit_class(shown.data_point_name)
    return any(find_value(structure, t, ddate, qtrs, cls) for t in c.tags)


def _finish(
    p: Proof,
    shown: Shown,
    cls: str,
    printed: Decimal,
    uom: str,
    dcml: int | None,
    sign: int,
    label: str,
    tol_override: Decimal | None = None,
    single_element: bool = True,
    currency: str = "USD",
) -> Proof:
    """unit_scale + value comparison -> verdict (shared by every proof path). single_element: one printed fact
    (not a component sum): the concept's fixed polarity applies (common/polarity.py, the table the serve path
    uses); a component sum keeps its computed sign."""
    tol = (
        tol_override
        if tol_override is not None
        else slack_for(cls, dcml, shown.presentation_scale)
    )
    expect = sign * printed
    if single_element:
        expect, _flipped = apply_polarity(shown.data_point_name, expect)
    p.position_value = expect
    mag_ok = (
        shown.value == 0
        or expect == 0
        or (Decimal("0.5") <= abs(shown.value / expect) <= Decimal(2))
    )
    p.checks["unit_scale"] = {
        "status": "pass" if (uom_matches(uom, cls, currency) and mag_ok) else "fail",
        "uom": uom,
        "dcml": dcml,
        "class": cls,
    }
    failed = [k for k, v in p.checks.items() if v.get("status") == "fail"]
    if (
        "components_sum" in failed
        and p.checks.get("statement_face", {}).get("status") == "pass"
    ):
        # S1: a total the face prints proves itself. Its calc children may sit on another statement or in a
        # note (JPM interest income, MCD cash from operations), so a failed components_sum is advisory.
        failed.remove("components_sum")
        p.checks["components_sum"]["advisory"] = True
    if same(shown.value, expect, tol) and not failed:
        p.verdict = PROVEN
        return p
    p.verdict = DISAGREE
    if not same(shown.value, expect, tol):
        p.reason_code = "shown_differs_from_printed_line"
        p.reason_text = (
            f"production shows {shown.value} ({','.join(shown.tags)}), {label} "
            f"reads {expect} (slack {tol})"
        )
    else:
        p.reason_code = "check_failed:" + ",".join(failed)
        p.reason_text = f"value matches {label} but {', '.join(failed)} failed"
    return p


def _column(shown: Shown) -> tuple[date, int | None]:
    return fsn_ddate(shown.period_end), GRAIN_QTRS.get(shown.period_grain)


def printed_zero_note(
    shown: Shown, structure: FilingStructure, tags: tuple[str, ...]
) -> bool:
    """Rule printed_zero_note (close-out 2026-11-23, BA DPS FY2020-21): a printed_zero cell (value 0) read on the note path
    is proven when the filing presents one of the claim's tags on any statement or note (a presentation line) and stores
    no value for the column: the printed dash. Never for a nonzero value. Pure."""
    return printed_zero_proven(shown) and any(pl.tag in tags for pl in structure.pre)


def prove_note(shown: Shown, structure: FilingStructure, p: Proof) -> Proof:
    """A line printed only in a note or the cover (interest paid, taxes paid, the parenthetical
    share count): there is no face statement; the claim's tag is read as the filing's own fact at
    the cell's column, in the right unit."""
    claim = shown.claim
    assert claim is not None
    cls = unit_class(shown.data_point_name)
    p.fsn_stmt = claim.stmt
    p.position_accession = structure.adsh
    p.position_source = "fsn_pre_calc"
    p.position_is_expected_line = True
    p.checks["claim"] = _claim_check(claim)
    ddate, qtrs = _column(shown)
    if qtrs is None:
        p.reason_text = f"grain {shown.period_grain} has no FSN duration"
        return p
    nv = None
    for t in claim.tags:
        nv = find_value(structure, t, ddate, qtrs, cls)
        if nv is not None:
            break
    if nv is None:
        alt = sorted(
            {
                v.qtrs
                for t in claim.tags
                for (tg, d, _q), vs in structure.num.items()
                if tg == t and d == ddate
                for v in vs
                if uom_matches(v.uom, cls, structure.currency)
            }
        )
        if alt:
            p.verdict, p.reason_code = DISAGREE, "period_length_mismatch"
            p.checks["period_length"] = {
                "status": "fail",
                "expected_qtrs": qtrs,
                "found_qtrs": alt,
            }
            p.reason_text = (
                f"the note fact {claim.tags} at {shown.period_end} covers {alt} "
                f"quarter(s), the cell needs {qtrs}"
            )
        elif printed_zero_note(shown, structure, claim.tags):
            p.verdict, p.reason_code = PROVEN, None
            p.position_value = Decimal(0)
            p.checks["printed_zero_note"] = {
                "status": "pass",
                "why": f"{structure.adsh} presents {','.join(claim.tags)} with no stored value for the column: a printed "
                "dash or 0",
            }
            p.reason_text = f"{','.join(claim.tags)} is presented with no value for the column; served as 0 (printed_zero)"
        else:
            p.verdict, p.reason_code = NOT_PRESENTED, "no_value_for_this_column"
            p.reason_text = (
                f"{structure.adsh} carries no {','.join(claim.tags)} fact for the "
                f"column ending {shown.period_end}"
            )
        return p
    p.position_tag = nv.tag
    p.checks["period_length"] = {"status": "pass", "qtrs": qtrs}
    p.checks["statement_face"] = {
        "status": "n/a",
        "why": "note-only line: proven against the note fact of this filing, no face statement",
    }
    p.checks["identity_tie"] = {"status": "n/a"}
    p.checks["components_sum"] = {"status": "n/a", "why": "note fact"}
    return _finish(
        p,
        shown,
        cls,
        nv.value,
        nv.uom,
        nv.dcml,
        claim.sign,
        f"the note fact {nv.tag}",
        currency=structure.currency,
    )


def structure_face(structure: FilingStructure, stmt: str) -> set[str]:
    return {ln.tag for ln in structure.lines_on(stmt)}


def face_label_value(
    structure: FilingStructure,
    ddate: date | None = None,
    permanent: Decimal | None = None,
) -> dict[str, Any] | None:
    """The one balance-sheet line of the filing that prints redeemable common shares on its own and exactly one share count
    in its label: {value, report, line, label}, else None (rule `face_label_count`). The label is the stored filing text."""
    face = [ln for ln in structure.pre if ln.stmt == "BS"]
    hits = [face[i] for i in redeemable_face_lines([(ln.tag, ln.label) for ln in face])]
    if len(hits) != 1:
        return None
    counts = label_share_counts(hits[0].label)
    if len(counts) != 1:
        return None
    at = ddate or (structure.period and fsn_ddate(structure.period))
    facts = [
        (tag, "", v.value)
        for (tag, d, q), values in structure.num.items()
        if tag in SOURCE_TAGS and d == at and q == 0
        for v in values
    ] + [
        (tag, segs, v.value)
        for (tag, d, q, segs), values in structure.dim_num.items()
        if tag in SOURCE_TAGS and d == at and q == 0
        for v in values
    ]
    status, count, pos = label_count_check(
        counts[0], [ln.label for ln in face], facts, permanent
    )
    if count is None:
        return None
    cited = hits[0] if pos is None else face[pos]
    return {
        "value": count,
        "report": cited.report,
        "line": cited.line,
        "label": cited.label,
        "status": status,
    }


def prove_component(shown: Shown, structure: FilingStructure, p: Proof) -> Proof:
    """A component sum (total debt): the shown value is the signed sum of the parts the company's
    map names, each sign read from the filing (proof/filing_signs, never the map; X244), each part matched in the filing the shown value comes from (same accession), at the cell's column and
    on the claimed statement. Handed another filing's structure, the parts are read from the shown filing's own
    structure instead (FilingStructure.filing); only when that filing is not held or prints none of the parts is the
    cell UNCHECKED (parts_not_in_the_shown_filing). A part the filing does not carry leaves the cell UNCHECKED
    (never a guessed zero), and so does a part the
    filing gives no sign. A printed calc total of exactly these parts wins over their sum."""
    claim = shown.claim
    assert claim is not None
    cls = unit_class(shown.data_point_name)
    p.fsn_stmt = claim.stmt
    p.position_source = "fsn_pre_calc"
    p.position_is_expected_line = True
    ddate, qtrs = _column(shown)
    if qtrs is None:
        p.position_accession = structure.adsh
        p.reason_text = f"grain {shown.period_grain} has no FSN duration"
        return p
    handed = structure.adsh
    if shown.accession and structure.adsh != shown.accession:
        # one vintage: every part of the sum is read from the filing the shown value comes from. Another filing's
        # parts (the own-year 10-K's G&A 6,872 + S&M under GOOG FY2017 SG&A, shown from the FY2019 10-K's 6,840)
        # judge a different print, so the parts are fetched from the shown accession's own structure
        own = structure.filing(shown.accession)
        if own is not None:
            structure = own
    p.position_accession = structure.adsh
    if shown.accession and structure.adsh != shown.accession:
        p.checks["component_parts"] = {
            "status": "n/a",
            "why": "parts_not_in_the_shown_filing",
            "shown_accession": shown.accession,
            "structure_accession": handed,
            "shown_filing_held": False,
        }
        p.reason_text = (
            f"component sum not provable: the shown value comes from {shown.accession}, whose structure is not "
            f"held; the parts would be read from {handed}; a tie never mixes filing vintages"
        )
        return p
    notes: list[str] = []
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    zeroed: list[str] = []
    off_face: list[str] = []
    dcmls: list[int | None] = []
    all_face = {ln.tag for ln in structure.pre if ln.stmt not in NOTE_STMTS}
    values: list[tuple[str, str, Decimal]] = []  # (claimed tag, base tag read, value)
    for i, (map_sign, tag) in enumerate(claim.parts):
        if tag == FACE_LABEL_PART:  # read from the face line's own label, never a fact
            permanent = sum((v for _t, _b, v in values), Decimal(0))
            label_read = face_label_value(structure, ddate, permanent)
            if label_read is None:
                missing.append(tag)
                continue
            p.checks["face_label_count"] = {
                "status": "pass",
                "accession": structure.adsh,
                "report": label_read["report"],
                "line": label_read["line"],
                "label": label_read["label"],
                "value": str(label_read["value"]),
            }
            values.append((tag, tag, label_read["value"]))
            found.append(
                {"tag": tag, "map_sign": map_sign, "value": str(label_read["value"])}
            )
            dcmls.append(0)  # a printed whole share count
            continue
        pstmt = claim.part_stmts[i] if i < len(claim.part_stmts) else claim.stmt
        try:
            base, segs = split_part(tag)
        except (
            ValueError
        ):  # a malformed member claim is unknown, never read as a plain tag
            missing.append(tag)
            continue
        inst = None
        if segs and qtrs == 0 and cls == "money":
            # an instance-sourced part: the committed instance-facts row of THIS filing and column (the FSN load
            # drops facts that carry only a BalanceSheetLocationAxis member); same accession, column, value
            inst = instance_facts.lookup(structure.adsh, base, segs, ddate)
        if inst is not None:
            nv = inst.num_value()
        elif segs:  # member claim: ONLY the value under exactly these members, never the total (proof/dims.py)
            nv = find_value_dim(structure, base, ddate, qtrs, cls, segs)
        else:  # plain claim: the non-dimensional value only; a renamed extension tag is the same line
            nv = None
            for alt in with_aliases(tag):
                nv = find_value(structure, alt, ddate, qtrs, cls)
                if nv is not None:
                    tag = alt
                    break
        if nv is None:
            if not segs and tag in shown.zero_parts:
                zeroed.append(tag)  # rule 1: absent_on_face_parent_ties, counts as 0
                continue
            missing.append(tag)
            continue
        if not segs:
            # a face part must be a line of ITS statement; a note part (stmt UN/CP, or a tag the
            # filing prints on no face statement) is the filing's undimensioned note fact
            if pstmt not in NOTE_STMTS and tag not in structure_face(structure, pstmt):
                if tag in all_face:
                    off_face.append(tag)
                    continue
                notes.append(tag)
            elif pstmt in NOTE_STMTS:
                notes.append(tag)
        values.append((tag, base if segs else tag, nv.value))
        dcmls.append(nv.dcml)
        found.append(
            {
                "tag": tag,
                "map_sign": map_sign,  # what the mapper assumed; the proof never uses it
                "value": str(nv.value),
                **({"source": f"instance:{inst.instance}"} if inst is not None else {}),
            }
        )
    p.checks["claim"] = _claim_check(claim)
    if handed != structure.adsh and not found and not zeroed:
        # the shown filing is held but prints none of the parts at this column: nothing in it to judge the sum by
        p.checks["component_parts"] = {
            "status": "n/a",
            "why": "parts_not_in_the_shown_filing",
            "shown_accession": shown.accession,
            "structure_accession": handed,
            "shown_filing_held": True,
            "missing": missing,
            "not_on_statement": off_face,
        }
        p.reason_text = (
            f"component sum not provable: the shown filing {shown.accession} prints none of the parts "
            f"{[t for _s, t in claim.parts]} at {shown.period_end}"
        )
        return p
    p.checks["component_parts"] = {
        **(
            {"read_from": structure.adsh, "handed": handed}
            if handed != structure.adsh
            else {}
        ),
        "status": "n/a" if (missing or off_face) else "pass",
        "found": found,
        "missing": missing,
        "not_on_statement": off_face,
        "note_facts": notes,
        **(
            {"absent_zero": zeroed, "evidence": "absent_on_face_parent_ties"}
            if zeroed
            else {}
        ),
    }
    if missing or off_face:
        p.reason_text = (
            f"component sum not provable: part(s) {missing + off_face} not on the "
            f"{claim.stmt} of {structure.adsh} at {shown.period_end}"
        )
        return p
    read = tuple(b for _t, b, _v in values)
    signs = filing_signs(structure, shown.data_point_name, read)
    unsigned = sorted({t for t, b, v in values if v != 0 and b not in signs})
    for f, (_t, b, v) in zip(found, values):
        f["sign"] = signs.get(b, 1 if v == 0 else None)
    total = sum((signs.get(b, 1) * v for _t, b, v in values), Decimal(0))
    printed = None
    named = printed_total(structure, shown.data_point_name, read)
    if named is not None:
        nv = find_value(structure, named[0], ddate, qtrs, cls)
        if nv is not None:
            printed = (named[0], named[1] * nv.value, nv.dcml)
    if unsigned and printed is None:
        other = sign_judged_elsewhere(shown, structure, values, ddate, qtrs, cls)
        if other is None:
            p.checks["component_signs"] = {"status": "n/a", "unsigned": unsigned}
            p.reason_text = (
                f"sign_not_established: {structure.adsh} gives {unsigned} no calculation weight or explicit "
                "presentation, so the sum cannot be proven"
            )
            return p
        adsh, total, signs = other
        structure_read = adsh
        p.checks["component_signs"] = {
            "status": "pass",
            "judged_in": adsh,
            "unsigned_in_shown_filing": unsigned,
            "signs": signs,
        }
    else:
        structure_read = structure.adsh
        p.checks["component_signs"] = {
            "status": "n/a" if unsigned else "pass",
            "signs": signs,
            **({"unsigned": unsigned} if unsigned else {}),
        }
    p.position_tag = "+".join(t for _s, t in claim.parts)
    p.checks["period_length"] = {"status": "pass", "qtrs": qtrs}
    p.checks["identity_tie"] = {"status": "n/a"}
    p.checks["components_sum"] = {
        "status": "n/a",
        "why": "the cell is itself the sum of parts",
    }
    known = [d for d in dcmls if d is not None]
    dcml = min(known) if known else None  # the coarsest filer precision among the parts
    # TMO ruling (audit R05): the sum of n printed parts is exact to half a unit of each part's own
    # printed precision, n/2 units in all (not a flat 1.5 units whatever the number of parts)
    part_tol = sum(
        (
            Decimal("0.5")
            * (Decimal(10) ** (-d if d is not None else shown.presentation_scale))
            for d in dcmls
        ),
        Decimal(0),
    )
    what = "the sum of " + ",".join(t for _s, t in claim.parts)
    value, tol, checked_dcml = total, part_tol, dcml
    if printed is not None:
        tag, value, checked_dcml = printed
        tol = slack_for(cls, checked_dcml, shown.presentation_scale)
        what = f"the printed total {tag}"
        p.position_tag = tag
        agrees = unsigned or same(value, total, max(tol, part_tol))
        p.checks["printed_total"] = {
            "status": "pass" if agrees else "fail",
            "tag": tag,
            "value": str(value),
            **({} if unsigned else {"component_sum": str(total)}),
        }
    p = _finish(
        p,
        shown,
        cls,
        value,
        "shares" if cls == "shares" else "USD",  # a share-count sum is in shares (R11)
        checked_dcml,
        claim.sign,
        what,
        tol_override=tol,
        single_element=False,
        currency=structure.currency,
    )
    if structure_read != structure.adsh and p.verdict == PROVEN:
        # never PROVEN from another filing's signs: it only shows a wrong value
        p.verdict = UNCHECKED
        p.reason_text = f"sign_not_established in {structure.adsh}; {structure_read} signs the same figures and agrees"
    if p.verdict == PROVEN:
        signed = [  # plain face or note facts with a sign; a member or instance amount has no calc parent to tie
            b for t, b, v in values if v != 0 and t == b and b in signs
        ]
        untied = untied_parents(
            structure, signed, ddate, qtrs, cls, shown.presentation_scale
        )
        if untied:
            # a failing sum with every child present goes to sign review, whatever else is only missing a value
            why = (
                CALC_DOES_NOT_TIE
                if CALC_DOES_NOT_TIE in untied.values()
                else CALC_CHILD_MISSING
            )
            parents = sorted(k for k, v in untied.items() if v == why)
            p.verdict = UNCHECKED
            p.checks["calc_tie"] = {"status": "n/a", "why": why, "parents": parents}
            p.reason_text = f"{why}: " + (
                f"the calculation of {parents} in {structure.adsh} does not add up to its printed value with every "
                "child present, so a part may be tagged with the wrong sign"
                if why == CALC_DOES_NOT_TIE
                else f"a calculation child of {parents} in {structure.adsh} has no stored value for the column, so the "
                "tie cannot be judged"
            )
    return p


def untied_parents(
    structure: FilingStructure,
    tags: list[str],
    ddate: date,
    qtrs: int,
    cls: str,
    scale: int,
) -> dict[str, str]:
    """Calc parents of the signed parts that the filing prints a value for but whose own arcs do not add up to it,
    within half a unit of each figure's printed precision, each with why. CALC_CHILD_MISSING: every such role has a
    child with no stored value, so the tie cannot be judged (a data gap: extract/loader backlog). CALC_DOES_NOT_TIE:
    a role has every child and still fails (a filer may tag an expense negative under a -1 weight, which flips the
    part: sign review). A parent with no value for the column ties nothing. With several roles, one role that holds the
    part and adds up is enough. Pure."""
    bad: dict[str, str] = {}
    for tag in tags:
        for parent in structure.calc_parents.get(tag, ()):
            total = find_value(structure, parent, ddate, qtrs, cls)
            if total is None:
                continue
            roles = [
                arcs
                for arcs in structure.calc_groups.get(parent, {}).values()
                if any(child == tag for child, _neg in arcs)
            ] or [structure.calc_children.get(parent, [])]
            if any(
                _arcs_add_up(structure, total, arcs, ddate, qtrs, cls, scale)
                for arcs in roles
            ):
                continue
            complete = any(
                all(
                    find_value(structure, child, ddate, qtrs, cls) is not None
                    for child, _neg in arcs
                )
                for arcs in roles
            )
            if complete or bad.get(parent) == CALC_DOES_NOT_TIE:
                bad[parent] = CALC_DOES_NOT_TIE
            else:
                bad[parent] = CALC_CHILD_MISSING
    return bad


def _arcs_add_up(
    structure: FilingStructure,
    total: NumValue,
    arcs: list[tuple[str, bool]],
    ddate: date,
    qtrs: int,
    cls: str,
    scale: int,
) -> bool:
    figures = [total]
    added = Decimal(0)
    for child, negative in arcs:
        nv = find_value(structure, child, ddate, qtrs, cls)
        if nv is not None:  # a child with no value adds nothing
            figures.append(nv)
            added += -nv.value if negative else nv.value
    tol = sum(
        (
            Decimal("0.5") * Decimal(10) ** (-f.dcml if f.dcml is not None else scale)
            for f in figures
        ),
        Decimal(0),
    )
    return same(total.value, added, tol)


def sign_judged_elsewhere(
    shown: Shown,
    structure: FilingStructure,
    values: list[tuple[str, str, Decimal]],
    ddate: date,
    qtrs: int,
    cls: str,
) -> tuple[str, Decimal, dict[str, int]] | None:
    """(accession, sum, signs) from the period's OWN filing when the shown filing cannot sign the parts: every part must
    be there at the same column, be signed there, and print the same magnitude (only the sign may differ: a changed
    magnitude is a restatement that filing cannot judge)."""
    if not shown.own_filing or shown.own_filing == structure.adsh:
        return None
    own = structure.filing(shown.own_filing)
    if own is None:
        return None
    signs = filing_signs(own, shown.data_point_name, tuple(b for _t, b, _v in values))
    total = Decimal(0)
    for tag, base, value in values:
        if tag != base:  # a member claim is not re-read elsewhere
            return None
        nv = find_value(own, base, ddate, qtrs, cls)
        if nv is None or abs(nv.value) != abs(value) or (value and base not in signs):
            return None
        total += signs.get(base, 1) * nv.value
    return own.adsh, total, signs


SEGMENT_AXES = ("BusinessSegments=", "BusinessSectors=")


def segment_parts_tie(shown: Shown, p: Proof, structure: FilingStructure) -> Proof:
    """Rule segment_parts_tie (Dhairya / Ritwik ruling 2026-12-26): a sum of business-segment lines is PROVEN only when
    it ties to a total the filing prints. The parts always add up to the shown value (they are what was summed), so a
    face that presents a debt line per segment and no total for it (PACCAR, Lennar) is served as derived and stays
    UNCHECKED. A tie: a calc group holding the line whose parent has a value equal to the sum of its children (each
    child its printed value, else the sum of its own segment parts, else nil)."""
    claim = shown.claim
    if claim is None or p.verdict != PROVEN:
        return p
    split: dict[str, list[tuple[int, str]]] = {}
    for sign, part in claim.parts:
        tag, segs = split_part(part)
        if any(a in segs for a in SEGMENT_AXES):
            split.setdefault(tag, []).append((sign, segs))
    if not split:
        return p
    st = structure.filing(p.position_accession) or structure
    ddate, qtrs = _column(shown)
    sums: dict[str, Decimal] = {}
    for tag, members in split.items():
        for sign, segs in members:
            nv = find_value_dim(st, tag, ddate, qtrs, "money", segs)
            if nv is not None:
                sums[tag] = sums.get(tag, Decimal(0)) + sign * nv.value
    ties: dict[str, str] = {}
    for tag in split:
        if qtrs is None:
            continue
        for parent in sorted(st.calc_parents.get(tag, ())):
            total = find_value(st, parent, ddate, qtrs, "money")
            if total is None:
                continue
            for kids in st.calc_groups.get(parent, {}).values():
                if tag not in [c for c, _ in kids]:
                    continue
                got = Decimal(0)
                slack = _half_unit(total, shown)
                for child, negative in kids:
                    nv = find_value(st, child, ddate, qtrs, "money")
                    if nv is not None:
                        slack += _half_unit(nv, shown)
                    v = nv.value if nv is not None else sums.get(child, Decimal(0))
                    got += -v if negative else v
                if abs(got - total.value) <= slack:
                    ties[tag] = parent
    if set(ties) == set(split):
        p.checks["segment_parts_tie"] = {"status": "pass", "ties_to": ties}
        return p
    untied = sorted(set(split) - set(ties))
    p.verdict, p.reason_code = UNCHECKED, None
    p.checks["segment_parts_tie"] = {"status": "unchecked", "untied": untied}
    p.reason_text = (
        f"derived: the sum of the business-segment lines {untied} ties to no total the filing prints, so it "
        "is served as derived and not proven"
    )
    return p


def _half_unit(v: NumValue, shown: Shown) -> Decimal:
    exp = -v.dcml if v.dcml is not None else shown.presentation_scale
    return Decimal("0.5") * Decimal(10) ** exp


def stated_zero_problem(shown: Shown) -> str | None:
    """Why a stated_zero cell is not proven, or None. It needs the value 0 and the exact quote, the section locator, the
    accession and a quote_period that is the cell's own period (a zero inferred from silence, or a sentence about
    another period, proves nothing). Pure."""
    ev = shown.stated_zero_evidence
    if shown.value != 0:
        return "the value is not 0"
    if ev is None:
        return "no valid stated_zero evidence row (quote, locator, accession, period)"
    quote, locator, accession, qperiod = ev
    if not quote.strip():
        return "no quoted sentence"
    if not locator.strip():
        return "no section locator"
    if not accession.strip():
        return "no accession"
    try:
        qp = date.fromisoformat(qperiod)
    except ValueError:
        return "no quote period"
    if not fsn_end_matches(qp, shown.period_end):
        return f"the quote speaks for {qp}, the cell is {shown.period_end}"
    return None


def text_stated_problem(shown: Shown) -> str | None:
    """Why a text_stated cell is not proven, or None. It needs a NONZERO value equal to the one the filing states and
    the exact quote, the section locator, the accession and a quote_period that is the cell's own period. Pure."""
    ev = shown.text_stated_evidence
    if shown.value == 0:
        return "the value is 0 (a stated zero is a stated_zero cell)"
    if ev is None:
        return "no valid text_stated evidence row (quote, locator, accession, period, value)"
    quote, locator, accession, qperiod, value = ev
    if not quote.strip():
        return "no quoted sentence"
    if not locator.strip():
        return "no section locator"
    if not accession.strip():
        return "no accession"
    try:
        qp = date.fromisoformat(qperiod)
    except ValueError:
        return "no quote period"
    if not fsn_end_matches(qp, shown.period_end):
        return f"the quote speaks for {qp}, the cell is {shown.period_end}"
    if value != shown.value:
        return f"the filing states {value}, the cell shows {shown.value}"
    return None


# Audit row 27: the quote, locator and value of a stated claim come from the claim itself. Proving it needs the quote
# found in the stored text of that accession, and Scrooner stores no filing text (raw.sec_filing_documents has no stored
# document; the fsn store holds statement lines and values only). So a complete claim is UNCHECKED, never PROVEN.


def _unchecked_stated(
    p: Proof,
    check: str,
    value: Decimal,
    accession: str,
    locator: str,
    quote: str,
    qperiod: str,
) -> Proof:
    # an UNCHECKED row carries no reason_code (0114 check): the reason is in checks and reason_text
    p.verdict, p.reason_code = UNCHECKED, None
    p.position_value, p.position_accession = value, accession
    p.checks[check] = {
        "status": "unchecked",
        "why": TEXT_NOT_STORED,
        "accession": accession,
        "locator": locator,
        "quote": quote,
        "quote_period": qperiod,
        "value": str(value),
    }
    p.reason_text = (
        f"{TEXT_NOT_STORED}: the claim quotes filing {accession} ({locator}) for {qperiod}, but its text is not stored, "
        f"so the quote is not verified: {quote}"
    )
    return p


def prove_text_stated(shown: Shown, p: Proof) -> Proof:
    """Rule `text_stated` (proof/rules.py): DISAGREE (text_stated_evidence_incomplete) when the claim's evidence is
    incomplete or contradicts the cell; else UNCHECKED filing_text_not_stored (the quote cannot be located)."""
    why = text_stated_problem(shown)
    if why or shown.text_stated_evidence is None:
        p.verdict, p.reason_code = DISAGREE, "text_stated_evidence_incomplete"
        p.reason_text = f"served as a text-stated value but {why}"
        p.checks["text_stated"] = {"status": "fail", "why": why}
        return p
    quote, locator, accession, qperiod, value = shown.text_stated_evidence
    return _unchecked_stated(
        p, "text_stated", value, accession, locator, quote, qperiod
    )


def prove_stated_zero(shown: Shown, p: Proof) -> Proof:
    """Rule `stated_zero` (proof/rules.py): DISAGREE (stated_zero_evidence_incomplete) when the claim's evidence is
    incomplete or the value is not 0; else UNCHECKED filing_text_not_stored (the quote cannot be located)."""
    why = stated_zero_problem(shown)
    if why or shown.stated_zero_evidence is None:
        p.verdict, p.reason_code = DISAGREE, "stated_zero_evidence_incomplete"
        p.reason_text = f"served as a stated zero but {why}"
        p.checks["stated_zero"] = {"status": "fail", "why": why}
        return p
    quote, locator, accession, qperiod = shown.stated_zero_evidence
    return _unchecked_stated(
        p, "stated_zero", Decimal(0), accession, locator, quote, qperiod
    )


def printed_zero_proven(shown: Shown) -> bool:
    """A printed_zero cell holds only the value 0, never another number. Pure."""
    return shown.printed_zero and shown.value == 0


def prove_cell(
    shown: Shown,
    structure: FilingStructure | None,
    fsn_set: str | None,
    prior_structure: FilingStructure | None = None,
) -> Proof:
    """_prove_cell, plus the evidence of a filer XBRL correction the verdict stood on: the structure's printed values
    were corrected before the comparison (proof/fsn_db.apply_filer_corrections), so a cell equal to the filing's
    printed line is PROVEN; the check records which correction and its evidence."""
    p = _prove_cell(shown, structure, fsn_set, prior_structure)
    if structure is not None and structure.corrections:
        tags = {
            *(t for t in (p.position_tag,) if t),
            *shown.tags,
            *(t.split("[")[0] for _s, t in (shown.claim.parts if shown.claim else ())),
        }
        used = [
            c for c in structure.corrections if c.tag in tags
        ]  # corrections and dropped facts
        if used:
            p.checks["filer_xbrl_correction"] = {
                "status": "applied",
                "corrections": [c.as_detail() for c in used],
            }
    return p


def prove_debt_composition(
    shown: Shown,
    structure: FilingStructure | None,
    fsn_set: str | None,
    prior_structure: FilingStructure | None = None,
) -> Proof | None:
    """Rule debt_composition (Stage 4 Prove, M1, 2026-11-29): a total_debt_resolved cell without a company_tag_map
    claim is the composition mapper/concept_fallback.compute_total_debt wrote: the plain sum of the company's own debt
    tags (borrowings, current and noncurrent long-term debt, an all-in total). It is proven as that sum: every source
    tag must be a composition tag, and the cell is then judged exactly as a component claim of those tags
    (prove_component: each part read from the shown value's own filing, same accession, same column; the sum within
    the parts' own printed precision). The perimeter post-pass (proof/perimeter.py) then requires every face
    short-term debt line and the finance-lease liability (founder 2026-11-04, doc 02: debt includes note finance
    leases) to be in the sum, else DISAGREE perimeter_incomplete. A source tag outside the composition (an unknown
    line) is no proof path: None, and the cell stays UNCHECKED. Returns None when the rule does not apply."""
    if (
        shown.data_point_name != "total_debt_resolved"
        or shown.claim is not None
        or shown.is_derived
        or not shown.tags
        or len(set(shown.tags)) != len(shown.tags)
        or not set(shown.tags) <= DEBT_COMPOSITION_TAGS
    ):
        return None
    claim = Claim("component", "BS", parts=tuple((1, t) for t in shown.tags))
    p = _prove_cell(replace(shown, claim=claim), structure, fsn_set, prior_structure)
    p.checks["debt_composition"] = {
        "status": "applied",
        "parts": list(shown.tags),
        "why": "no company_tag_map claim: the cell is the composition's sum of its own source tags",
    }
    if isinstance(p.checks.get("claim"), dict):
        p.checks["claim"]["source"] = "debt_composition"
    return p


def _prove_cell(
    shown: Shown,
    structure: FilingStructure | None,
    fsn_set: str | None,
    prior_structure: FilingStructure | None = None,
) -> Proof:
    p = Proof(shown=shown, verdict=UNCHECKED, fsn_set=fsn_set)
    if shown.stated_zero:
        return prove_stated_zero(shown, p)
    if shown.text_stated:
        return prove_text_stated(shown, p)
    debt = prove_debt_composition(shown, structure, fsn_set, prior_structure)
    if debt is not None:
        return debt
    if shown.data_point_name not in EXPECTED and shown.claim is None:
        p.reason_text = (
            "no company_tag_map claim for this cell and no hand expectation: "
            "nothing to prove it against"
        )
        return p
    if shown.data_point_name == "shares_outstanding_resolved":
        cover = sorted(
            DEI_COVER_TAGS & {*shown.tags, *(shown.claim.tags if shown.claim else ())}
        )
        if cover:
            p.verdict, p.reason_code = (
                DISAGREE,
                "dei_cover_count_is_not_shares_outstanding",
            )
            p.reason_text = (
                f"shares outstanding rests on the dei cover fact {cover}; the cover count is dated "
                "after the balance sheet and is never the balance-sheet-date shares outstanding"
            )
            return p
    veto = sorted(set(shown.tags) & set(shown.combined))
    if veto:
        p.verdict, p.reason_code = DISAGREE, "combined_line_shown_as_concept"
        p.reason_text = (
            f"production shows {shown.value} from {veto}, which the company's map declares a combined "
            f"line spanning several concepts; a combined line is never {shown.data_point_name}"
        )
        return p
    if shown.authoritative_disagrees:
        p.verdict, p.reason_code = DISAGREE, "shown_is_not_the_authoritative_copy"
        others = "; ".join(
            f"{v} in {acc}" for acc, v in shown.authoritative_disagrees[:4]
        )
        p.reason_text = (
            f"production shows {shown.value} ({shown.accession}) but the authoritative copy of this "
            f"cell reads {others}"
        )
        return p
    if shown.copies_disagree:
        # earlier or non-authoritative copies that differ are restated history, not the verdict:
        # the proof judges the shown (authoritative) copy against its own filing
        p.checks["restated_history"] = {
            "status": "n/a",
            "copies": [{"accession": a, "value": v} for a, v in shown.copies_disagree],
        }
    if structure is not None:
        moved = printed_statement_claim(shown, structure)
        if moved is not None:
            shown = replace(shown, claim=moved)
    if shown.is_derived:
        return prove_derived(shown, structure, prior_structure, fsn_set)
    if structure is None:
        p.reason_text = "no FSN structure for the shown accession (quarter not in bucket, or filing absent from the set)"
        return p
    claim = shown.claim
    if claim is not None and claim.kind == "component":
        return segment_parts_tie(shown, prove_component(shown, structure, p), structure)
    if _note_only(shown) or _note_fact_claim(shown, structure):
        return prove_note(shown, structure, p)
    cls = unit_class(shown.data_point_name)
    line, why, stmt, used = locate(structure, shown)
    sign = used.sign if used is not None else 1
    p.fsn_stmt = stmt
    p.position_accession = structure.adsh
    p.checks["claim"] = _claim_check(used)
    if line is None:
        if why == "not_presented":
            p.verdict, p.reason_code = NOT_PRESENTED, "line_not_presented_on_statement"
            p.reason_text = (
                f"the filing presents no {shown.data_point_name} line on its {stmt}"
            )
        else:
            p.verdict, p.reason_code = DISAGREE, "only_a_component_line_presented"
            p.reason_text = f"every candidate {shown.data_point_name} line on the {stmt} is a component of another candidate"
        return p
    p.position_tag, p.fsn_line, p.fsn_label = line.tag, line.line, line.label
    if _role_label_misfit(p, shown, line) or _revenue_is_a_profit_line(p, shown, line):
        return p
    if line.tag in shown.combined:
        p.verdict, p.reason_code = DISAGREE, "combined_line_shown_as_concept"
        p.reason_text = (
            f"the printed {line.tag} line is a combined line spanning several concepts "
            f"(company map); it is never {shown.data_point_name}"
        )
        return p
    parents = structure.calc_parents.get(line.tag, set())
    p.fsn_calc_parent = ",".join(sorted(parents)) or None
    p.position_source = "fsn_pre_calc"
    p.position_is_expected_line = True
    ddate, qtrs = _column(shown)
    if qtrs is None:
        p.reason_text = f"grain {shown.period_grain} has no FSN duration"
        return p
    nv = find_value(structure, line.tag, ddate, qtrs, cls)
    if nv is None:
        # the line exists but not for this column: a different duration or date
        alt = [
            v
            for (t, d, q), vs in structure.num.items()
            if t == line.tag and d == ddate
            for v in vs
            if uom_matches(v.uom, cls, structure.currency)
        ]
        if alt:
            d = prove_quarter_from_ytd(
                shown, structure, prior_structure, fsn_set, line.tag
            )
            if d is not None:
                return d
            p.verdict, p.reason_code = DISAGREE, "period_length_mismatch"
            p.checks["period_length"] = {
                "status": "fail",
                "expected_qtrs": qtrs,
                "found_qtrs": sorted({v.qtrs for v in alt}),
            }
            p.reason_text = f"the printed {line.tag} at {shown.period_end} covers {sorted({v.qtrs for v in alt})} quarter(s), the cell needs {qtrs}"
        elif printed_zero_proven(shown):
            # the statement prints the line and the filing stores no value for the column: a dash, served as 0
            p.verdict, p.reason_code = PROVEN, None
            p.position_value = Decimal(0)
            p.checks["printed_zero"] = {
                "status": "pass",
                "why": f"{line.tag} is a line of the {stmt} with no stored value for the column: a printed dash or 0",
            }
            p.reason_text = f"the {stmt} prints {line.tag} with no value for the column; served as 0 (printed_zero)"
        elif (
            qtrs == 0
            and (first := first_balance_sheet_date(structure))
            and ddate < first
        ):
            # the filing's balance sheet starts after this date: the value (CRWD cash 2018-01-31 = 63.2M) is only
            # the cash-flow opening balance of an earlier column. A date before every balance sheet column of the
            # filing is a pre-filing period (HIDDEN_YEAR, Dhairya ruling 2026-11-16: a year counts only when a
            # 10-K, 10-Q, 20-F or 40-F presents it), never a value the proof demands.
            # Rule cf_period_column (M3-cert, CRWD cash 2018-01-31): the cash-flow statement of this very filing prints
            # the date as a column (a three-year cash flow's end-of-period or beginning-of-period cash line): a
            # periodic filing presents the period, so it is no pre-filing year and the line is proven there.
            if (
                done := prove_on_cf_column(p, shown, structure, cls, ddate)
            ) is not None:
                return done
            p.verdict, p.reason_code = NOT_PRESENTED, "pre_filing_period"
            p.checks["pre_filing"] = {
                "status": "n/a",
                "first_balance_sheet_date": str(first),
                "accession": structure.adsh,
            }
            p.reason_text = (
                f"no balance sheet of {structure.adsh} presents {ddate}: it starts at {first}; "
                f"a pre-filing period is a hidden year, not a value"
            )
        else:
            p.verdict, p.reason_code = NOT_PRESENTED, "no_value_for_this_column"
            p.reason_text = f"{line.tag} is presented but carries no value for the column ending {shown.period_end}"
        return p
    p.position_value = apply_polarity(shown.data_point_name, sign * nv.value)[0]
    face, why_face = on_statement_face(structure, stmt, nv)
    p.checks["statement_face"] = {"status": "pass" if face else "fail", "why": why_face}
    if not face:
        if (
            qtrs == 0
            and (first := first_balance_sheet_date(structure))
            and ddate < first
            and (
                done := prove_on_cf_column(p, shown, structure, cls, ddate)
                or prove_on_equity_column(p, shown, structure, cls, ddate)
            )
            is not None
        ):
            return done
        if shown.period_grain == "Q" and not never_derived(shown.data_point_name):
            d = prove_derived(
                replace(shown, is_derived=True),
                structure,
                prior_structure,
                fsn_set,
                require_face=True,
            )
            if d.verdict == PROVEN:
                d.checks["statement_face"] = {
                    "status": "derived",
                    "why": why_face,
                    "rule": "quarter_column_by_subtraction",
                }
                return d
            p.checks["derivation_attempt"] = {
                "status": d.verdict,
                "why": d.reason_text or d.reason_code,
            }
        p.verdict, p.reason_code = NOT_PRESENTED, "value_in_note_not_on_statement_face"
        p.reason_text = f"{line.tag} = {nv.value} exists in {structure.adsh} but {why_face}; the statement face proves nothing here"
        return p
    p.checks["period_length"] = {"status": "pass", "qtrs": qtrs}
    tol = slack_for(cls, nv.dcml, shown.presentation_scale)
    if stmt == "BS":
        p.checks["identity_tie"] = _check_identity_tie(structure, ddate, tol)
    else:
        p.checks["identity_tie"] = {"status": "n/a"}
    p.checks["components_sum"] = _check_components_sum(structure, line, nv, tol)
    if (
        shown.data_point_name.removesuffix("_resolved") == "other_income_expense_net"
        and not same(shown.value, sign * nv.value, tol)
        and (band := non_interest_band(structure, line.tag, ddate, qtrs, cls))
        is not None
        and same(shown.value, sign * band[0], max(band[1], tol))
    ):
        p.checks["non_interest_band"] = {
            "status": "pass",
            "total_tag": line.tag,
            "total": str(nv.value),
            "band": str(band[0]),
            "parts": band[2],
        }
        p.position_tag = "+".join(x["tag"] for x in band[2])
        return _finish(
            p,
            shown,
            cls,
            band[0],
            nv.uom,
            nv.dcml,
            sign,
            f"the non-interest band lines of the printed {line.tag}",
            tol_override=max(band[1], tol),
            single_element=False,
            currency=structure.currency,
        )
    return _finish(
        p,
        shown,
        cls,
        nv.value,
        nv.uom,
        nv.dcml,
        sign,
        f"the printed {line.tag} line",
        currency=structure.currency,
    )


# ---- derived cells (Q4 and interim quarters built by subtraction) --------------


def _role_label_misfit(p: Any, shown: Shown, line: PreLine) -> bool:
    """X145 (rule role_label_fit): the located line carries the concept's element but its own label names another line (a
    filer mistag, C 'Total provisions for credit losses and for benefits and claims' tagged CostOfRevenue): a tag match
    alone never proves. The same function the resolver's fallback calls (common/role_label.py). A no-op for a data point
    without a roles.csv label rule. Sets the DISAGREE verdict when it fires."""
    if not role_label.has_rule(shown.data_point_name):
        return False
    if not role_label.label_misfit(shown.data_point_name, line.label):
        p.checks["role_label_fit"] = {"status": "pass", "label": line.label}
        return False
    p.checks["role_label_fit"] = {"status": "fail", "label": line.label}
    p.verdict, p.reason_code = DISAGREE, "role_label_misfit"
    p.reason_text = (
        f"the printed {line.tag} line '{line.label}' does not fit the {shown.data_point_name} role "
        "(rules/roles.csv fallback_label_not): a filer mistag, not the concept"
    )
    return True


def _revenue_is_a_profit_line(p: Any, shown: Shown, line: PreLine) -> bool:
    """X274 (rule revenue_caption): the line the revenue claim names is captioned as a profit (MPLX 'Income from operations').
    The claim is the company's own map, so agreeing with it proves nothing; the filing's caption decides. The same function
    the resolver calls (common/role_label.names_a_profit). Sets the DISAGREE verdict when it fires."""
    if shown.data_point_name not in ("revenue_sanity_resolved", "revenue_resolved"):
        return False
    bad = role_label.names_a_profit(line.label)
    p.checks["revenue_caption"] = {
        "status": "fail" if bad else "pass",
        "label": line.label,
    }
    if bad:
        p.verdict, p.reason_code = DISAGREE, "revenue_is_a_profit_line"
        p.reason_text = f"the filing captions the {line.tag} line '{line.label}': a profit, never revenue"
    return bad


def prove_quarter_from_ytd(
    shown: Shown,
    structure: FilingStructure,
    prior_structure: FilingStructure | None,
    fsn_set: str | None,
    tag: str,
) -> Proof | None:
    """Rule quarter_from_ytd: the face prints only year-to-date columns for the line (AES, MKTX: a year-to-date 0
    buyback line), so a served quarter is the difference of two printed year-to-date lines, the same rule as a quarter
    fact found only in a note. None unless that subtraction PROVES the value."""
    if shown.period_grain != "Q" or never_derived(shown.data_point_name):
        return None
    d = prove_derived(
        replace(shown, is_derived=True),
        structure,
        prior_structure,
        fsn_set,
        require_face=True,
    )
    if d.verdict != PROVEN:
        return None
    why = f"{structure.adsh} prints {tag} only as year-to-date"
    d.checks["statement_face"] = {
        "status": "derived",
        "why": why,
        "rule": "quarter_column_by_subtraction",
    }
    d.checks["quarter_from_ytd"] = {"status": "pass", "why": why}
    return d


def prove_derived(
    shown: Shown,
    structure: FilingStructure | None,
    prior_structure: FilingStructure | None,
    fsn_set: str | None,
    require_face: bool = False,
) -> Proof:
    """A derived quarter has no printed line. It is PROVEN when its two
    inputs are printed lines of the filings they come from and the arithmetic
    reproduces the shown value at the filer's precision:
        Q_n = YTD_n (the derived fact's own filing: the 10-K for Q4, the 10-Q
              for an interim quarter) - YTD_(n-1) (the prior quarter's filing;
              Q1 counts as YTD_1)
    where each YTD is the structure-selected line's value at that period end
    with the matching duration (qtrs). A missing prior filing or YTD leaves
    the cell UNCHECKED with that reason; a mismatch is DISAGREE (the
    same-vintage hold's territory: a recast FY against an original 9M)."""
    p = Proof(shown=shown, verdict=UNCHECKED, fsn_set=fsn_set)
    if shown.data_point_name not in EXPECTED and shown.claim is None:
        p.reason_text = "no company_tag_map claim for this cell and no hand expectation: nothing to prove it against"
        return p
    if unit_class(shown.data_point_name) == "shares" or (
        shown.data_point_name not in EXPECTED
        and unit_class(shown.data_point_name) == "per_share"
    ):
        p.reason_text = "a share count or per-share value is never derived by subtraction; nothing to prove"
        return p
    if shown.data_point_name not in EXPECTED and (
        shown.claim is None or shown.claim.kind != "concept" or _note_only(shown)
    ):
        p.reason_text = "derived component sum or note-only line: no printed year-to-date line to subtract"
        return p
    if shown.period_grain != "Q":
        p.reason_text = f"derived {shown.period_grain} cell: only derived quarters are proven through inputs"
        return p
    if structure is None:
        p.reason_text = "no FSN structure for the derived fact's filing (quarter not in bucket, or filing absent)"
        return p
    if _note_fact_claim(shown, structure):
        p.reason_text = "derived quarter of a note-only line: no printed year-to-date line to subtract"
        return p
    line, why, stmt, used = locate(structure, shown)
    sign = used.sign if used is not None else 1
    p.checks["claim"] = _claim_check(used)
    p.fsn_stmt = stmt
    p.position_accession = structure.adsh
    if line is None:
        if why == "not_presented":
            p.verdict, p.reason_code = NOT_PRESENTED, "line_not_presented_on_statement"
            p.reason_text = (
                f"the filing presents no {shown.data_point_name} line on its {stmt}"
            )
        else:
            p.verdict, p.reason_code = DISAGREE, "only_a_component_line_presented"
            p.reason_text = "the standard line sits under a filer-extension total"
        return p
    p.position_tag, p.fsn_line, p.fsn_label = line.tag, line.line, line.label
    if _role_label_misfit(p, shown, line) or _revenue_is_a_profit_line(p, shown, line):
        return p
    # 0114 allows slot_record / fsn_pre_calc / face_total: the inputs' line is located through the
    # filing's pre/calc structure; the derivation itself is recorded in checks["derivation"]
    p.position_source = "fsn_pre_calc"
    p.checks["derivation"] = {"status": "n/a", "source": "derived_inputs"}
    p.position_is_expected_line = True
    end_dd = fsn_ddate(shown.period_end)
    ytd_n = None
    for n in (4, 3, 2):
        ytd_n = structure.value(line.tag, end_dd, n, "USD")
        if ytd_n is not None:
            break
    if ytd_n is None:
        p.verdict, p.reason_code = NOT_PRESENTED, "no_year_to_date_value_in_own_filing"
        p.reason_text = f"{line.tag} has no year-to-date value ending {shown.period_end} in {structure.adsh}"
        return p
    prior_end = shown.period_start - timedelta(days=1)
    prior_dd = fsn_ddate(prior_end)
    sources = [s for s in (prior_structure, structure) if s is not None]
    ytd_prev = None
    prev_src: FilingStructure = structure
    for s in sources:
        ytd_prev = s.value(line.tag, prior_dd, ytd_n.qtrs - 1, "USD")
        if ytd_prev is not None:
            prev_adsh = s.adsh
            prev_src = s
            break
    if ytd_prev is None:
        p.reason_text = (
            f"no {ytd_n.qtrs - 1}-quarter year-to-date value of {line.tag} ending {prior_end} "
            f"in the prior quarter's filing{'' if prior_structure else ' (prior filing not loaded)'}"
        )
        return p
    if require_face:
        # a quarter column the statement face does not print (Q4 of a 10-K, Q2/Q3 cash flow of a 10-Q) is proven
        # only through inputs that are themselves printed on a statement face of their own filings
        for nv, src in ((ytd_n, structure), (ytd_prev, prev_src)):
            on, why_on = on_statement_face(src, stmt, nv)
            if not on:
                p.reason_text = f"derivation input {line.tag} {nv.value} ({src.adsh}) is not printed on the face: {why_on}"
                return p
    q = apply_polarity(shown.data_point_name, sign * (ytd_n.value - ytd_prev.value))[0]
    tol = slack(ytd_n.dcml, shown.presentation_scale)
    p.position_value = q
    p.checks["period_length"] = {
        "status": "pass",
        "ytd_qtrs": ytd_n.qtrs,
        "prior_qtrs": ytd_prev.qtrs,
    }
    uom_ok = ytd_n.uom.upper().startswith(
        structure.currency
    ) and ytd_prev.uom.upper().startswith(structure.currency)
    mag_ok = (
        shown.value == 0
        or q == 0
        or (Decimal("0.5") <= abs(shown.value / q) <= Decimal(2))
    )
    p.checks["unit_scale"] = {
        "status": "pass" if (uom_ok and mag_ok) else "fail",
        "uom": ytd_n.uom,
        "dcml": ytd_n.dcml,
    }
    p.checks["identity_tie"] = {"status": "n/a"}
    if require_face:
        p.checks["derivation"] = {
            "status": "pass",
            "source": "face_inputs",
            "formula": "year-to-date minus prior year-to-date",
        }
    p.checks["components_sum"] = {
        "status": "n/a",
        "why": "derived by subtraction of two printed year-to-date lines",
        "inputs": {
            "ytd": str(ytd_n.value),
            "ytd_accession": structure.adsh,
            "prior": str(ytd_prev.value),
            "prior_accession": prev_adsh,
        },
    }
    if same(shown.value, q, tol) and p.checks["unit_scale"]["status"] == "pass":
        p.verdict = PROVEN
        return p
    p.verdict = DISAGREE
    p.reason_code = "derived_quarter_differs_from_inputs"
    p.reason_text = (
        f"production shows {shown.value}; the printed {line.tag} year-to-date {ytd_n.value} ({structure.adsh}) "
        f"minus the prior year-to-date {ytd_prev.value} ({prev_adsh}) gives {q} (slack {tol})"
    )
    return p
