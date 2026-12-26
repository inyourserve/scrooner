"""Display-coverage certification (founder decision 2026-11-16, doc 02; method in
data-team/strategy/approvals/CERTIFICATION-METHOD-2026-11-16.md).

The approver's checks, as a system:

1. Gate: no OPEN cell; every shown cell has a value, an accession and an R page; no row is
   both hidden and shown.
2. Shown draw: a seeded random sample of SHOWN_VALUE cells. Each is matched to the SEC
   Financial Statement and Notes data set (fsn.*) of the cited filing: same tag, same period
   end, same duration, same dimensions, and the tag is presented on the cited R page.
   fsn.* is SEC's own extraction of every filing, independent of our mapper and proof.
3. Census: every shown total_debt year is rebuilt from the filing's debt-family and
   lease facts, not from the parts the proof chose.
4. Hides: a HIDDEN_ROW must have no undimensioned fact of its family in any periodic
   filing of the company; a HIDDEN_YEAR must have no statement fact dated at that year end
   in any periodic filing (10-K, 10-Q, 20-F, 40-F, including comparative columns).
5. Bound: exact Clopper-Pearson upper bound on the shown-cell error rate. The draw size is the
   smallest n whose 0-error bound is <= 1.5% at 95% (n >= ln(0.05)/ln(1-0.015) = 198.2, so 199),
   stratified by statement and badge class, capped by the company's shown cells.

A mechanical re-check (`certify(..., mechanical=True)`) runs every census check above with no
draw; it never yields a certificate (the weekly certified re-check uses it; the top100 flow gate
uses the self-check, certify_display.py --self-check-dir, which opens every failing cell).

Pure functions. The fact source is injected (`FactSource.facts(...)`), so the same checks run
on a live connection (`SqlFactSource`) or on an evidence bundle exported as JSON. Money and
counts are Decimal end to end.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import tag_equivalence as teq
from scrooner_pipeline.common.authority import (
    calc_children_sql,
    face_value_dim_sql,
    held_print_sql,
    order_sql,
    original_order_bound_sql,
    place_row_sql,
    place_sql,
    restated_label_sql,
    same_print,
    same_print_sql,
)
from scrooner_pipeline.common.reporting_currency import NON_USD_REASON

SHOWN = "SHOWN_VALUE"
HIDDEN_ROW = "HIDDEN_ROW"
HIDDEN_YEAR = "HIDDEN_YEAR"
OPEN = "OPEN"
PER_SHARE_DPS = frozenset({"basic_eps", "diluted_eps", "dividends_per_share"})
PER_SHARE_CEILING = Decimal(
    1000
)  # above any US per-share EPS or dividend on record (BRK-A excluded)
CONTROL_TAG = "Assets"  # every periodic filer reports it undimensioned
# Draw size (Backbone 2026-11-22): the per-company bound with 0 errors found must be <= 1.5% at 95%.
# For k = 0 the exact Clopper-Pearson upper bound is 1 - alpha**(1/n), so (1 - target)**n <= alpha,
# n >= ln(alpha) / ln(1 - target) = ln(0.05) / ln(0.985) = 198.2 -> 199 (was 32: 8.94%).
TARGET_UPPER_95 = 0.015
ALPHA = 0.05


def required_draw_size(target: float = TARGET_UPPER_95, alpha: float = ALPHA) -> int:
    """Smallest n whose 0-error Clopper-Pearson upper bound is <= target: ceil(ln(alpha)/ln(1-target))."""
    return math.ceil(math.log(alpha) / math.log(1 - target))


DRAW_SIZE = required_draw_size()  # 199
PERIODIC_FORMS = (
    "10-K",
    "10-K/A",
    "10-Q",
    "10-Q/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)

# Balance-sheet and share data points are instants (qtrs 0); everything else is a duration. The registry's statement
# decides too (draw_check.registry_instant): AXP 2017 deposits was looked up as a 12-month value (2026-11-29 reads).
INSTANT_DPS = dck.registry_instant() | frozenset(
    {
        "cash_and_equivalents",
        "accounts_receivable",
        "inventory",
        "current_assets",
        "ppe_net",
        "goodwill",
        "total_assets",
        "accounts_payable",
        "current_liabilities",
        "total_liabilities",
        "stockholders_equity",
        "shares_outstanding",
        "total_debt",
    }
)

# total_debt perimeter (founder 2026-11-04): face short-term debt and commercial paper, current
# and long-term debt, note finance leases, pre-842 capital leases. Never operating leases.
DEBT_FACE_TAGS = frozenset(
    {
        "ShortTermBorrowings",
        "CommercialPaper",
        "DebtCurrent",
        "ShortTermDebt",
        "OtherShortTermBorrowings",
        "LongTermDebtCurrent",
        "LongTermDebtNoncurrent",
        "LongTermDebt",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        "DebtAndCapitalLeaseObligations",
        "ConvertibleDebtCurrent",
        "ConvertibleDebtNoncurrent",
        "ConvertibleNotesPayableCurrent",
        "ConvertibleLongTermNotesPayable",
        "SeniorNotes",
        "SeniorNotesCurrent",
        "SeniorLongTermNotes",
        "LoansPayableCurrent",
        "LongTermLoansPayable",
        "NotesPayableCurrent",
        "LongTermNotesPayable",
        "UnsecuredLongTermDebt",
        "SecuredDebt",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
        "CapitalLeaseObligationsCurrent",
        "CapitalLeaseObligationsNoncurrent",
    }
)
LEASE_TAGS = frozenset(
    {
        "FinanceLeaseLiability",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
        "CapitalLeaseObligations",
        "CapitalLeaseObligationsCurrent",
        "CapitalLeaseObligationsNoncurrent",
    }
)
# DebtCurrent is the total of these; when it is on the face they are its components, not additions.
CURRENT_DEBT_COMPONENTS = frozenset(
    {
        "ShortTermBorrowings",
        "CommercialPaper",
        "ShortTermDebt",
        "OtherShortTermBorrowings",
        "LongTermDebtCurrent",
        "ConvertibleDebtCurrent",
        "ConvertibleNotesPayableCurrent",
        "SeniorNotesCurrent",
        "LoansPayableCurrent",
        "NotesPayableCurrent",
    }
)
# A face debt tag whose definition already includes lease obligations.
LEASE_INCLUSIVE_FACE = frozenset(
    t for t in DEBT_FACE_TAGS if "CapitalLease" in t and t not in LEASE_TAGS
)

# Evidence that a hidden row IS reported: undimensioned facts on these tags in any periodic filing.
HIDE_FAMILY: dict[str, tuple[str, ...]] = {
    "interest_income": (
        "InvestmentIncomeInterest",
        "InterestIncomeOther",
        "InterestAndOtherIncome",
        "InvestmentIncomeInterestAndDividend",
        "InterestIncomeOperating",
        "InterestIncomeNonoperating",
    ),
    "interest_expense": (
        "InterestExpense",
        "InterestExpenseNonoperating",
        "InterestExpenseDebt",
        "InterestExpenseOperating",
        "InterestAndDebtExpense",
    ),
    "sbc": (
        "ShareBasedCompensation",
        "AllocatedShareBasedCompensationExpense",
        "ShareBasedCompensationArrangementByShareBasedPaymentAwardCompensationCost1",
    ),
    "sga_expense": (
        "SellingGeneralAndAdministrativeExpense",
        "GeneralAndAdministrativeExpense",
    ),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "operating_expenses": (
        "OperatingExpenses",
        "CostsAndExpenses",
        "OperatingCostsAndExpenses",
    ),
    "shares_outstanding": ("CommonStockSharesOutstanding",),
    "cf_inventory_change": ("IncreaseDecreaseInInventories",),
    "cf_ap_change": (
        "IncreaseDecreaseInAccountsPayable",
        "IncreaseDecreaseInAccountsPayableTrade",
    ),
    "other_income_expense_net": (
        "OtherNonoperatingIncomeExpense",
        "NonoperatingIncomeExpense",
    ),
    "dividends_paid": ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends"),
    "dividends_per_share": (
        "CommonStockDividendsPerShareDeclared",
        "CommonStockDividendsPerShareCashPaid",
    ),
    "share_buybacks": ("PaymentsForRepurchaseOfCommonStock",),
    "comprehensive_income": ("ComprehensiveIncomeNetOfTax",),
    "research_and_development": ("ResearchAndDevelopmentExpense",),
    "inventory": ("InventoryNet",),
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
    "amortization_of_intangibles": ("AmortizationOfIntangibleAssets",),
    "depreciation_and_amortization": (
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
    ),
    "capex": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ),
    "goodwill": ("Goodwill",),
}
# Balance-sheet rows the draw checker already names a face family for (draw_check.FAMILIES, every tier) and total debt
# (its face lines, DEBT_FACE_TAGS): without an entry every hidden row of these was REVIEW "no tag family on file"
# (26 of the 29 SPAC-heavy requests, approver commit b742be713). One source: the draw checker's families, never a copy.
for _dp in (
    "ppe_net",
    "accounts_receivable",
    "accounts_payable",
    "current_liabilities",
    "current_assets",
):
    HIDE_FAMILY.setdefault(
        _dp, tuple(dict.fromkeys(t for tier in dck.FAMILIES[_dp] for t in tier))
    )
HIDE_FAMILY.setdefault("total_debt", tuple(sorted(DEBT_FACE_TAGS)))


# ---------------------------------------------------------------- coverage and gate
@dataclass(frozen=True)
class Part:
    tag: str
    dims: str  # "" or "Axis=Member;..." normalized by norm_dims
    value: Decimal  # the fact as filed
    accession: str
    r_page: str  # "R5"
    sign: int = (
        1  # -1 when the proof subtracts this fact ("-Tag=..." in the parts column)
    )
    # duration of this part's own fact, only for a quarter derived by subtraction ("Tag[4q]=..."): its parts differ in
    # duration and period end from the cell
    qtrs: int | None = None


@dataclass(frozen=True)
class Cell:
    data_point: str
    fiscal_year: str
    period_end: str
    display: str
    value: Decimal | None
    accession: str
    r_page: str
    tag: str
    parts: tuple[Part, ...] = ()
    reason_code: str | None = None  # None when the export has no reason_code column
    hide_class: str | None = (
        None  # None when the export has no hide_class column (before main 532fc006)
    )
    badge: str | None = (
        None  # None when the export has no badge column (founder decision 2026-11-22)
    )
    sector: str = (
        "general"  # data_points.csv sector; the export's sector column when present
    )
    evidence: str = ""  # the export's evidence column (a hide's quote); "" when absent
    proof: str = (
        ""  # the export's proof_verdict (PROVEN, UNCHECKED, ...); "" when absent
    )
    # "" = an annual cell (grain FY or a year-end I); "Q" = a fiscal quarter's duration (grain Q); "QI" = the balance
    # sheet at a quarter end (grain I). A quarter cell's fiscal_year carries the quarter ("2024Q1") so keys never collide.
    grain: str = ""

    @property
    def hide_basis(self) -> str | None:
        """The hide class the checks judge: the export's hide_class when it writes one, else the
        legacy reason_code (which then stays the evidence)."""
        return self.hide_class if self.hide_class is not None else self.reason_code

    @property
    def key(self) -> tuple[str, str]:
        return (self.data_point, self.fiscal_year)

    @property
    def qtrs(self) -> int:
        if self.data_point in INSTANT_DPS:
            return 0
        return 1 if self.grain == "Q" else 4

    @property
    def db_grain(self) -> str:
        """analytics.cell_display_state grain: Q quarter duration, I instant, FY annual duration."""
        if self.grain == "Q":
            return "Q"
        return "I" if self.data_point in INSTANT_DPS else "FY"

    @property
    def derived_quarter(self) -> bool:
        """A quarter shown as the difference of two printed year-to-date lines (Q4 = FY - 9M, founder 2026-11-04)."""
        return self.grain == "Q" and any(p.qtrs is not None for p in self.parts)


_PART_RX = re.compile(
    r"^(?P<neg>-?)(?P<tag>[A-Za-z0-9_]+)(?:\[(?P<dims>[^\]]*)\])?=(?P<val>-?[0-9.]+)@(?P<acc>[0-9-]+)#(?P<r>R?\d*)(?::\d+)?$"
)


def parse_parts(text: str) -> tuple[Part, ...]:
    out = []
    for raw in (text or "").split(";"):
        raw = raw.strip()
        if not raw:
            continue
        m = _PART_RX.match(raw)
        if not m:
            raise ValueError(f"unparseable part: {raw!r}")
        dims = norm_dims((m["dims"] or "").replace(",", ";"))
        r = m["r"] if m["r"].startswith("R") or not m["r"] else "R" + m["r"]
        out.append(
            Part(m["tag"], dims, Decimal(m["val"]), m["acc"], r, -1 if m["neg"] else 1)
        )
    return tuple(out)


_QPART_RX = re.compile(
    r"^(?P<neg>-?)(?P<tag>[A-Za-z0-9_:]+)\[(?P<q>[1-4])q\]=(?P<val>-?[0-9.]+)@(?P<acc>[0-9-]+)$"
)


def parse_quarter_parts(text: str) -> tuple[Part, ...]:
    """The parts of a quarter derived by subtraction, as top100_coverage.derived_quarter_parts writes them:
    "<tag>[4q]=<ytd>@<acc>; -<tag>[3q]=<prior>@<acc>". No R page: the proof's inputs name filings only."""
    out = []
    for raw in (text or "").removeprefix("parts:").split(";"):
        raw = raw.strip()
        if not raw:
            continue
        m = _QPART_RX.match(raw)
        if not m:
            raise ValueError(f"unparseable quarter part: {raw!r}")
        out.append(
            Part(
                m["tag"].split(":")[-1],
                "",
                Decimal(m["val"]),
                m["acc"],
                "",
                -1 if m["neg"] else 1,
                int(m["q"]),
            )
        )
    return tuple(out)


def quarter_grain_of(r: dict) -> str:
    """ "Q", "QI" or "" (annual) for a coverage row."""
    if (r.get("grain") or r.get("_grain") or "").strip().upper() == "Q":
        return "Q"
    flag = str(r.get("quarter_instant") or r.get("_quarter_instant") or "")
    return "QI" if flag.strip().lower() in ("true", "1", "yes") else ""


def coverage_fiscal_label(r: dict) -> str:
    """The Cell.fiscal_year of a coverage row: the fiscal year, plus the quarter for a quarter cell ("2024Q1")."""
    if not quarter_grain_of(r):
        return r["fiscal_year"]
    fp = (r.get("fiscal_period") or "").strip().upper()
    if not re.fullmatch(r"Q[1-4]", fp):
        raise ValueError(
            f"quarter row without a fiscal_period: {r.get('data_point')} {r.get('period_end')}"
        )
    return f"{r['fiscal_year']}{fp}"


def norm_dims(seg: str) -> str:
    """One spelling for a dimension set: fsn.dim.segments writes 'EquityComponents=AdditionalPaidInCapital;',
    a proof may write 'us-gaap:EquityComponentsAxis=us-gaap:AdditionalPaidInCapitalMember'."""
    out = []
    for kv in (seg or "").split(";"):
        if "=" not in kv:
            continue
        a, m = (x.strip().split(":")[-1] for x in kv.split("=", 1))
        a = a.removesuffix("Axis")
        # fsn.dim drops a leading "Statement" from standard axes (StatementEquityComponentsAxis ->
        # EquityComponents, StatementBusinessSegmentsAxis -> BusinessSegments) but keeps "StatementOf..."
        # (StatementOfIncomeLocationBalance): checked on all 213,416 fsn.dim rows, 2026-11-22.
        if (
            a.startswith("Statement")
            and len(a) > 9
            and a[9].isupper()
            and not a.startswith("StatementOf")
        ):
            a = a[9:]
        out.append(f"{a}={m.removesuffix('Member')}")
    return ";".join(sorted(out))


def _dec(s: str) -> Decimal | None:
    s = (s or "").strip()
    return Decimal(s) if s else None


def _rpage(s: str) -> str:
    s = (s or "").strip().removesuffix(".htm")
    return s if not s or s.startswith("R") else "R" + s


def is_unproven_quarter_row(r: dict) -> bool:
    """A quarter-grain coverage row (grain / _grain Q, or a quarter-end balance-sheet instant flagged _quarter_instant) that
    is not a shown, proven value. Quarter cells land OPEN or hidden while their proofs arrive (271 OPEN
    quarter_instant_never_derived total_debt cells at certified BA, PFE, JNJ, MRK, 2026-12-25); a certificate and the weekly
    re-check judge the FY and year-end I cells only, plus any quarter cell that is SHOWN_VALUE (shown means proven). The
    export writes shown quarter rows to top100-coverage-quarters.csv; the gate appends them to a certification file."""
    quarter = bool(quarter_grain_of(r))
    display = (r.get("display") or r.get("display_class") or "").strip()
    return quarter and display != SHOWN


def read_coverage(path: Path) -> list[Cell]:
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError(f"{path}: empty coverage file")
    col = next((c for c in rows[0] if c.lower() in ("display", "display_class")), None)
    if col is None:
        raise ValueError(
            f"{path}: no display column (CERTIFICATION-METHOD-2026-11-16 needs the display export)"
        )
    cells = []
    for r in rows:
        if is_unproven_quarter_row(r):
            continue
        parts = r.get("parts", "") or ""
        grain = quarter_grain_of(r)
        badge = (r.get("badge") or "").strip()
        derived_q = grain == "Q" and badge.startswith("derived:") and "q]=" in parts
        cells.append(
            Cell(
                data_point=r["data_point"],
                fiscal_year=coverage_fiscal_label(r),
                period_end=r.get("period_end", ""),
                display=r[col],
                value=_dec(r.get("shown_value", "")),
                accession=r.get("accession", "").strip(),
                r_page=_rpage(r.get("r_page", "")),
                tag=(r.get("tag", "") or "").strip(),
                parts=parse_quarter_parts(parts)
                if derived_q
                else parse_parts(parts)
                if "@" in parts
                else (),
                grain=grain,
                reason_code=(r["reason_code"] or "").strip()
                if "reason_code" in r
                else None,
                hide_class=(r["hide_class"] or "").strip()
                if "hide_class" in r
                else None,
                badge=(r["badge"] or "").strip() if "badge" in r else None,
                sector=(r.get("sector") or "general").strip() or "general",
                evidence=(r.get("evidence") or "").strip(),
                proof=(r.get("proof_verdict") or "").strip(),
            )
        )
    return cells


@dataclass(frozen=True)
class Finding:
    check: str  # gate | shown | debt | hidden_row | hidden_year | live
    data_point: str
    fiscal_year: str
    severity: str  # FAIL | REVIEW | INFO
    detail: str
    # a filing read (reads file, check != drawn) that settled this REVIEW finding (MATCH: stays REVIEW, read-settled)
    # or turned it into FAIL (MISMATCH); apply_finding_reads sets it
    settled: dck.Read | None = None


def gate(cells: list[Cell]) -> list[Finding]:
    out = []
    shown_rows = {c.data_point for c in cells if c.display == SHOWN}
    for c in cells:
        if c.display == OPEN:
            out.append(Finding("gate", *c.key, "FAIL", "OPEN cell"))
        elif c.display in (HIDDEN_ROW, HIDDEN_YEAR) and c.value is not None:
            # display_cert_load refuses such a certificate; the judge refuses it first (CRWD cash FY2018 hidden
            # pre_filing with 63,179,000, 2026-11-29): a hidden cell is blank, or it is shown
            out.append(Finding("gate", *c.key, "FAIL", "hidden cell carries a value"))
        elif c.display == SHOWN:
            if c.value is None:
                out.append(Finding("gate", *c.key, "FAIL", "shown cell has no value"))
            if not c.accession or not (c.r_page or c.derived_quarter):
                out.append(
                    Finding(
                        "gate", *c.key, "FAIL", "shown cell has no accession or R page"
                    )
                )
            for p in c.parts:
                if not p.accession or not (p.r_page or c.derived_quarter):
                    out.append(
                        Finding(
                            "gate",
                            *c.key,
                            "FAIL",
                            f"part {p.tag} has no accession or R page",
                        )
                    )
            if (
                c.parts
                and c.value is not None
                and sum(p.sign * p.value for p in c.parts) != c.value
            ):
                out.append(
                    Finding(
                        "gate",
                        *c.key,
                        "FAIL",
                        f"signed parts sum {sum(p.sign * p.value for p in c.parts)} != shown {c.value}",
                    )
                )
        elif c.display == HIDDEN_ROW and c.data_point in shown_rows:
            out.append(
                Finding(
                    "gate",
                    *c.key,
                    "FAIL",
                    "row is hidden in this year but shown in another: a hidden row must be never reported",
                )
            )
    # Census, not sample: a per-share value no reader could believe fails wherever it sits.
    # STX FY2022 dividends per share (2,770,000) passed a later draw only because it was not drawn.
    for c in cells:
        if (
            c.display == SHOWN
            and c.data_point in PER_SHARE_DPS
            and c.value is not None
            and abs(c.value) > PER_SHARE_CEILING
        ):
            out.append(
                Finding(
                    "gate",
                    *c.key,
                    "FAIL",
                    f"implausible per-share value {c.value} (> {PER_SHARE_CEILING}) from {c.accession}",
                )
            )
    return out


BADGE_CLASSES = ("as_printed", "combined", "derived")


def badge_class(c: Cell) -> str:
    """Stratum by how the value reaches the page: derived (badge derived:, or no tag and no parts),
    combined (badge combined:, or a sum of several printed facts), else as_printed."""
    b = c.badge or ""
    if b.startswith("derived:") or is_derived(c):
        return "derived"
    if b.startswith("combined:") or len(c.parts) > 1:
        return "combined"
    return "as_printed"


@lru_cache(maxsize=1)
def registry_statements() -> dict[str, str]:
    """data_point -> statement from metrics/registry/data_points.csv (one statement per data point)."""
    from scrooner_pipeline.metrics.registry import load_data_points

    return {dp: d.statement for (dp, _sector), d in load_data_points().items()}


def stratum(c: Cell, statements: dict[str, str]) -> str:
    return f"{statements.get(c.data_point, 'other')}|{badge_class(c)}"


GRAIN_MIN = 30  # per-grain minimum drawn cells (or the whole grain, or half an equal share of n)


def allocate_by_grain(
    sizes: dict[str, int],
    n: int,
    grain_of: Callable[[str], str],
    floor: int = GRAIN_MIN,
) -> dict[str, int]:
    """n draws over strata of several grains: each grain gets its proportional share, raised to
    min(floor, its cells, half an equal share of n) when the share is below that; inside a grain, `allocate`."""
    by: dict[str, dict[str, int]] = defaultdict(dict)
    for s, v in sizes.items():
        if v > 0:
            by[grain_of(s)][s] = v
    totals = {g: sum(v.values()) for g, v in by.items()}
    n = max(0, min(n, sum(totals.values())))
    least = {g: min(floor, t, n // (2 * len(totals))) for g, t in totals.items()}
    fixed: dict[str, int] = {}
    while True:
        share = allocate(
            {g: t for g, t in totals.items() if g not in fixed}, n - sum(fixed.values())
        )
        low = [g for g, v in share.items() if v < least[g]]
        if not low:
            break
        fixed.update({g: least[g] for g in low})
    out: dict[str, int] = {}
    for g, quota in {**share, **fixed}.items():
        out.update(allocate(by[g], quota))
    return out


def draw_pool(cells: list[Cell]) -> list[Cell]:
    """Shown cells the draw may pick: every SHOWN_VALUE except total_debt (a census of its own)."""
    return sorted(
        (c for c in cells if c.display == SHOWN and c.data_point != "total_debt"),
        key=lambda c: c.key,
    )


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Stratified allocation of n draws: every non-empty stratum gets one first (when n allows),
    the rest is proportional to the remaining cells by largest remainder (ties: stratum name), and
    no stratum gets more than it holds. n >= the total is a census."""
    keys = sorted(k for k, v in sizes.items() if v > 0)
    total = sum(sizes[k] for k in keys)
    n = max(0, min(n, total))
    if n == total:
        return {k: sizes[k] for k in keys}
    alloc = {k: (1 if n >= len(keys) else 0) for k in keys}
    rest = n - sum(alloc.values())
    cap = {k: sizes[k] - alloc[k] for k in keys}
    capsum = sum(cap.values())
    quota = {
        k: Fraction(rest * cap[k], capsum) if capsum else Fraction(0) for k in keys
    }
    for k in keys:
        alloc[k] += int(quota[k])
    left = n - sum(alloc.values())
    order = sorted(keys, key=lambda k: (-(quota[k] - int(quota[k])), -cap[k], k))
    while left > 0:
        for k in order:
            if left and alloc[k] < sizes[k]:
                alloc[k] += 1
                left -= 1
    return alloc


def _draw_strata(pool: list[Cell], statements: dict[str, str]) -> dict[str, list[Cell]]:
    """Stratum -> pool cells. With any quarter cell in the pool the grain joins the name ("statement|badge|Q");
    without one the names (and so the seeded draw of an annual coverage file) are unchanged."""
    grained = any(c.grain for c in pool)
    by: dict[str, list[Cell]] = defaultdict(list)
    for c in pool:
        k = stratum(c, statements)
        by[f"{k}|{c.db_grain}" if grained else k].append(c)
    return by


def strata(
    cells: list[Cell], n: int = DRAW_SIZE, statements: dict[str, str] | None = None
) -> dict[str, tuple[int, int]]:
    """stratum -> (shown cells in the pool, cells to draw)."""
    st = registry_statements() if statements is None else statements
    pool = draw_pool(cells)
    sizes = {k: len(v) for k, v in _draw_strata(pool, st).items()}
    alloc = (
        allocate_by_grain(sizes, n, lambda s: s.split("|")[2])
        if any(c.grain for c in pool)
        else allocate(sizes, n)
    )
    return {k: (sizes[k], alloc.get(k, 0)) for k in sorted(sizes)}


def draw(
    cells: list[Cell],
    seed: str,
    n: int = DRAW_SIZE,
    statements: dict[str, str] | None = None,
) -> list[Cell]:
    """Seeded stratified draw of min(n, pool) shown cells (statement x badge class)."""
    st = registry_statements() if statements is None else statements
    by = _draw_strata(draw_pool(cells), st)
    rng = random.Random(seed)
    out: list[Cell] = []
    for k, (_size, take) in strata(cells, n, st).items():
        out += rng.sample(by[k], take)
    return out


# ---------------------------------------------------------------- facts
@dataclass(frozen=True)
class Fact:
    accession: str
    tag: str
    ddate: str  # YYYY-MM-DD
    qtrs: int
    dims: str  # "" for undimensioned
    value: Decimal
    reports: tuple[
        str, ...
    ]  # R pages where the tag is presented in that filing ("R5", ...)
    # XBRL decimals; higher is more precise. A filer can tag the same figure twice, once as printed
    # on the face and once rounded in a note (WMT FY2023 ShortTermBorrowings 372M dcml -6 and 400M
    # dcml -8). The most precise fact is the printed figure. Unknown precision counts as exact.
    dcml: int = 32767


class FactSource(Protocol):
    def facts(self, accessions: Iterable[str], tags: Iterable[str]) -> list[Fact]: ...

    def company_facts(self, cik: str, tags: Iterable[str]) -> list[Fact]: ...

    def periodic_year_ends(self, cik: str) -> dict[str, list[str]]: ...

    def presented_lines(self, cik: str, tags: Iterable[str]) -> dict[str, set[str]]: ...

    def face_pages(self, accessions: Iterable[str]) -> dict[str, set[str]]: ...

    def report_pages(self, accessions: Iterable[str]) -> dict[str, set[str]]: ...

    def restate_prints(
        self, keys: Iterable[tuple[str, str, str, int]]
    ) -> list[tuple]: ...

    def face_lines(
        self, accessions: Iterable[str], tags: Iterable[str]
    ) -> list[tuple]: ...

    def calc_children(
        self, accessions: Iterable[str], tags: Iterable[str]
    ) -> list[tuple]: ...


FACT_SQL = """
select f.accession, t.tag, v.ddate::text, v.qtrs, coalesce(d.segments, '') as segments, v.value,
       coalesce(array_agg(distinct 'R' || l.report) filter (where l.report is not null), '{}') as reports,
       v.dcml
from fsn.filing f
join fsn.value v on v.filing_id = f.id
join fsn.tag t on t.id = v.tag_id
join fsn.dim d on d.id = v.dim_id
left join fsn.line l on l.filing_id = f.id and l.tag_id = v.tag_id
where f.accession = any(%(acc)s) and t.tag = any(%(tags)s) and coalesce(v.coreg, '') = '' and v.value is not null
group by 1, 2, 3, 4, 5, 6, 8
"""

COMPANY_FACT_SQL = """
select f.accession, t.tag, v.ddate::text, v.qtrs, '' as segments, v.value,
       coalesce(array_agg(distinct 'R' || l.report) filter (where l.report is not null), '{}') as reports,
       v.dcml
from fsn.filing f
join fsn.value v on v.filing_id = f.id and coalesce(v.coreg, '') = '' and v.value is not null
join fsn.dim d on d.id = v.dim_id and d.segments = ''
join fsn.tag t on t.id = v.tag_id
left join fsn.line l on l.filing_id = f.id and l.tag_id = v.tag_id
where f.cik = lpad(ltrim(%(cik)s, '0'), 10, '0') and f.form = any(%(forms)s) and t.tag = any(%(tags)s)
group by 1, 2, 3, 4, 5, 6, 8
"""

YEAR_END_SQL = """
select f.accession, array_agg(distinct v.ddate::text || '|' || v.qtrs)
from fsn.filing f join fsn.value v on v.filing_id = f.id and v.qtrs in (0, 4)
join fsn.dim d on d.id = v.dim_id and d.segments = ''
join fsn.tag t on t.id = v.tag_id
where f.cik = lpad(ltrim(%(cik)s, '0'), 10, '0') and f.form = any(%(forms)s)
  and t.tag in ('Assets', 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss',
                'NetCashProvidedByUsedInOperatingActivities', 'ProfitLoss')
group by 1
"""

# fsn.filing.cik is stored as 10 zero-padded digits (45,883 of 45,883 rows, 2026-11-22): compare it
# exactly so idx_fsn_filing_cik is used; ltrim(f.cik) forced a scan and timed WMT out at 15 s.
# Statement lines a periodic filing presents, whether or not a column holds a value: a printed
# dash has a line and no fact, and it still counts as printed.
PRESENTED_LINES_SQL = """
select f.accession, array_agg(distinct t.tag)
from fsn.filing f join fsn.line l on l.filing_id = f.id
join fsn.tag t on t.id = l.tag_id
where f.cik = lpad(ltrim(%(cik)s, '0'), 10, '0') and f.form = any(%(forms)s) and t.tag = any(%(tags)s)
group by 1
"""


# Every report page fsn.line holds for a filing: the face statements only (a note page, e.g. MRK's R98 interest note, is
# never in it). A cited page outside this set is a note page.
FACE_PAGES_SQL = """
select f.accession, array_agg(distinct 'R' || l.report)
from fsn.filing f join fsn.line l on l.filing_id = f.id
where f.accession = any(%(acc)s) and l.report is not null
group by 1
"""


# Every R page the filing has (fsn.report: statements and notes): a cited note page must be one of them.
REPORT_PAGES_SQL = """
select f.accession, array_agg(distinct 'R' || r.report)
from fsn.filing f join fsn.report r on r.filing_id = f.id
where f.accession = any(%(acc)s)
group by 1
"""


# ---- restatement: ONE rule shared by the judge (census) and the certificate loader (display_cert_load).
# Decision 12 (doc 02, 2026-11-29): the latest filing that prints the period AS A FACE COLUMN is the authoritative copy. A note,
# a multi-year table or a recast mention that is not a face column never supersedes. Face-column test (Ritwik 2026-11-30): the
# later filing holds the face statement's own total undimensioned at that date and duration (Assets for the balance sheet,
# Revenues / net income / operating cash flow for the flow statements) AND the date lies in that filing's face window: a 10-K
# prints instants at its own and the prior year-end and flows for its own and the two prior years; a 10-Q prints instants at its
# own date and the prior fiscal year-end (and no whole-year flow). Five-year selected-data tables carry Revenues and NetIncomeLoss
# at older dates, so an anchor alone proves nothing. A cell with parts is compared at ITS OWN value: the signed sum of the same
# parts in the later face filing against the shown value (BMY opex FY2020: 1,095M moved from R&D to Acquired IPRD, the total is
# 39,930 in both 10-Ks). fsn.value has no column and fsn.line ties a tag to a report, not to a date. `iprx` marks duplicates
# WITHIN one filing, so it is never compared across filings.
RESTATE_ANCHORS_INSTANT = ("Assets", "LiabilitiesAndStockholdersEquity")
RESTATE_ANCHORS_FLOW = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "NetIncomeLoss",
    "ProfitLoss",
    "NetCashProvidedByUsedInOperatingActivities",
)
# {d}: the cell's date expression, {q}: its duration (0 instant, 4 year); `lf` is the later filing. Pending migration 0139 holds the
# same text with c.period_end and the grain's qtrs (test_restate_sql_in_0139_is_this_template).
FACE_WINDOW_SQL = """(case when lf.form ~ '^(10-K|20-F|40-F)' then
        (case when {q} = 0 then (abs({d} - lf.period) <= 10 or abs({d} - (lf.period - interval '1 year')::date) <= 10)
              when {q} = 4 then (abs({d} - lf.period) <= 10 or abs({d} - (lf.period - interval '1 year')::date) <= 10
                    or abs({d} - (lf.period - interval '2 year')::date) <= 10)
              else false end)
      else (({q} = 0 and (abs({d} - lf.period) <= 10
              or (lf.fye is not null and to_char({d}, 'MMDD') = lf.fye and {d} < lf.period and {d} >= lf.period - 366)))
            or ({q} = 1 and (abs({d} - lf.period) <= 10 or abs({d} - (lf.period - interval '1 year')::date) <= 10))) end)"""
FACE_ANCHOR_SQL = """exists (select 1 from fsn.value a join fsn.tag at on at.id = a.tag_id
          where a.filing_id = lf.id and a.ddate = {d} and a.qtrs = {q} and a.dim_id = 0
            and coalesce(a.coreg, '') = '' and a.value is not null
            and at.tag = any(case when {q} = 0 then {inst} else {flow} end))"""
# "Later" and the order of later filings are the shared selector's (common/authority.place_sql: an amendment takes its
# original filing's place and beats only that original; acceptance breaks ties of equal filing dates). FACE_FILING_SQL
# is the face test of a later filing `lf`; the status view (pending migration 0156) and RESTATE_PRINTS_SQL add the order.
FACE_FILING_SQL = (
    "lf.form ~ '^(10-K|10-Q|20-F|40-F)'\n  and "
    + FACE_WINDOW_SQL
    + "\n  and "
    + FACE_ANCHOR_SQL
)
STATUS_VIEW_0156_HEADER = """-- 0156: the certificate status view reads the shared selector (common/authority, rules X233 and X237): every
-- amendment takes its original filing's place in the order and beats only that original (acceptance breaks ties of
-- equal filing dates), and a later print that differs only within its own XBRL decimals is the
-- same value, not a restatement. A print with an active amendment_does_not_tie row (analytics.cell_evidence, 0100,
-- written by the selector) is never the later print: the view reads that decision, it does not recompute it. The view is the 0152 text with authority.place_sql / same_print_sql in place (parity
-- tests test_one_selector_db). Generated, not hand-edited. View only, changes no rows. Depends on 0152.
-- ROLLBACK: re-apply the view statement of pending/0152_display_certificate_quarter_grain.sql.
set lock_timeout = '10s';
"""


def status_view_0156(sql_0152: str) -> str:
    """Pending migration 0156: the 0152 view with the shared selector's fragments (common/authority) in place of its own
    "later", order and comparison. The committed file is this function's output (test_one_selector_db)."""
    view = sql_0152[
        sql_0152.index(
            "create or replace view analytics.display_cell_certificate_status"
        ) :
    ]

    def swap(old, new, n=1):
        nonlocal view
        assert view.count(old) == n, (old, view.count(old))
        view = view.replace(old, new)

    # which filing is later, and the order of the later ones: per figure of the cell's elements
    cell_tags = "array(select t4.id from fsn.tag t4 join jsonb_to_recordset(c.restate_keys) as k4(tag text) on k4.tag = t4.tag)"
    column = (
        cell_tags,
        "c.period_end",
        "(case c.grain when 'I' then 0 when 'Q' then 1 else 4 end)",
    )
    swap(
        "lf.company_id = bf.company_id and lf.accepted > bf.accepted and",
        # (a print the selector held, amendment_does_not_tie, is never the later print: the row is read, not recomputed)
        "lf.company_id = bf.company_id and lf.id <> bf.id and not "
        + held_print_sql(
            "c.company_id", "c.data_point", "c.grain", "c.period_end", "lf.accession"
        )
        + f" and {place_row_sql('lf', *column)} "
        f"> {place_row_sql('bf', *column)} and",
    )
    swap(
        "order by lf.accepted desc\n                    limit 1",
        f"order by coalesce({place_sql('lf', *column)}, {order_sql('lf')}) desc, {order_sql('lf')} desc\n                    limit 1",
    )
    # the comparison: a single line brings its calc footing and label, a rebuilt sum the strict half unit
    tags = "in (select t3.id from fsn.tag t3 join jsonb_to_recordset(c.restate_keys) as k3(tag text) on k3.tag = t3.tag)"
    single = "(agg.nkeys = 1 and agg.nfound = 1)"
    start = view.index("and not (case when eff.dcml < 0")
    end = view.index(
        "= (case when eff.single then abs(eff.total) else eff.total end) end)", start
    )
    end = view.index(
        "end)",
        end + len("= (case when eff.single then abs(eff.total) else eff.total end) "),
    ) + len("end)")
    view = (
        view[:start]
        + "and not "
        + same_print_sql(
            "(case when eff.single then abs(c.shown_value) else c.shown_value end)",
            "(case when eff.single then abs(eff.total) else eff.total end)",
            "eff.dcml",
            f"case when {single} then {calc_children_sql('face.id', tags)} end",
            f"{single} and {restated_label_sql('face.id', tags)}",
        )
        + view[end:]
    )
    # the later filing's figure of the line: the same one the selector reads (a single-member face line included)
    swap(
        "later.dim_id = 0 and coalesce(later.coreg, '') = ''",
        face_value_dim_sql("later") + " and coalesce(later.coreg, '') = ''",
    )
    # dimensioned keys: the same two rules
    dimensioned = (
        "array(select t5.id from fsn.tag t5 where t5.tag = bt.tag)",
        "c.period_end",
        "(case c.grain when 'I' then 0 when 'Q' then 1 else 4 end)",
        "d.id",
    )
    swap(
        "lf.accepted > bf.accepted and lf.id <> bf.id",
        f"{place_row_sql('lf', *dimensioned)} > {place_row_sql('bf', *dimensioned)} and lf.id <> bf.id and not "
        + held_print_sql(
            "c.company_id", "c.data_point", "c.grain", "c.period_end", "lf.accession"
        ),
    )
    swap(
        "where later.value is distinct from base.value",
        "where later.value is distinct from base.value and not "
        + same_print_sql("base.value", "later.value", "later.dcml"),
    )
    return STATUS_VIEW_0156_HEADER + view.rstrip() + "\n"


# The face-column filings depend on (base filing, date, duration) only, never on the tag: they are found once per distinct
# period (p, ~40 for a company) and then joined to every tag key (k, ~460). Evaluating the face test per tag key, behind an
# `lf.id = bf.id or (...)` join no index can serve, ran past the 15s statement_timeout on every canary (2026-12-05: the
# verifier self-check errored for all 10, so LLY and MA at 0 OPEN stayed NOT_GATE_READY). The base filing is its own row
# (UNION ALL: the face test needs lf.accepted > bf.accepted, so the two arms never return the same filing).
# Each key's tag ids (fsn.tag has one row per tag and taxonomy version) are resolved once, so the later value is read on the
# (filing_id, tag_id, ddate, qtrs, ...) key index. Joining fsn.tag by name inside the lateral read every value of the filing
# at that date and filtered by name: PFE 17.1s, SCHW 18.2s, TMO 17.8s against the 15s timeout (display-certify run
# 47562389254); now 2.2s, 2.4s, 2.8s (0.9s of it server time for TMO), same rows. No index needed.
RESTATE_PRINTS_SQL = (
    """
with k as (
    select u.*, array(select t.id from fsn.tag t where t.tag = u.tag) as tag_ids
    from unnest(%(acc)s::text[], %(tag)s::text[], %(ddate)s::date[], %(qtrs)s::int[]) as u(acc, tag, ddate, qtrs)
), p as (
    select distinct k.acc, k.ddate, k.qtrs, bf.id as bf_id from k join fsn.filing bf on bf.accession = k.acc
), f as (
    select p.acc, p.ddate, p.qtrs, bf.id, bf.accession, bf.accepted
    from p join fsn.filing bf on bf.id = p.bf_id
    union all
    select k.acc, k.ddate, k.qtrs, lf.id, lf.accession, lf.accepted
    from p as k join fsn.filing bf on bf.id = k.bf_id
    join fsn.filing lf on lf.company_id = bf.company_id and lf.id <> bf.id
      and """
    + order_sql("lf")
    + " > "
    + original_order_bound_sql("bf")
    + """
      and """
    + FACE_FILING_SQL.format(
        d="k.ddate", q="k.qtrs", inst="%(inst)s::text[]", flow="%(flow)s::text[]"
    )
    + """
)
select k.acc, k.tag, k.ddate::text, k.qtrs, lf.accession, lf.accepted, lv.value, lv.dcml,
       """
    + place_sql("lf", "k.tag_ids", "k.ddate", "k.qtrs")
    + """ as place_at,
       """
    + calc_children_sql("lf.id", "= any(k.tag_ids)")
    + """ as calc_children,
       """
    + restated_label_sql("lf.id", "= any(k.tag_ids)")
    + """ as restated_label,
       """
    + order_sql("lf")
    + """ as own_at
from k join f as fx on fx.acc = k.acc and fx.ddate = k.ddate and fx.qtrs = k.qtrs
-- by id, one row at a time: the planner estimated fx at one row and seq-scanned fsn.filing per key (30s+)
cross join lateral (select * from fsn.filing x where x.id = fx.id offset 0) lf
left join lateral (
    select later.value, later.dcml
    from fsn.value later
    where later.filing_id = lf.id and later.tag_id = any(k.tag_ids) and later.ddate = k.ddate and later.qtrs = k.qtrs
      and """
    + face_value_dim_sql("later")
    + """ and coalesce(later.coreg, '') = '' and later.value is not null
    order by later.dcml desc nulls last, later.iprx
    limit 1
) lv on true
"""
)


# The face lines of a filing's elements (fsn.line holds the face statements only), each with its own calc parents in that filing:
# the evidence tag_equivalence.face_successor reads to accept a renamed element as the same printed line.
FACE_LINES_SQL = """
select f.accession, t.tag, l.stmt, l.report, l.line, coalesce(l.plabel, ''),
       coalesce(array_agg(distinct pt.tag || ':' || ca.weight) filter (where pt.tag is not null), '{}')
from fsn.filing f
join fsn.line l on l.filing_id = f.id
join fsn.tag t on t.id = l.tag_id
left join fsn.calc_arc ca on ca.filing_id = f.id and ca.child_tag_id = l.tag_id
left join fsn.tag pt on pt.id = ca.parent_tag_id
where f.accession = any(%(acc)s) and t.tag = any(%(tags)s)
group by 1, 2, 3, 4, 5, 6
"""


# X259: the elements each asked element sums in the filing's calculation links: (accession, parent, child, weight sign).
CALC_CHILDREN_SQL = """
select distinct f.accession, p.tag, c.tag, sign(ca.weight)::int
from fsn.filing f
join fsn.calc_arc ca on ca.filing_id = f.id
join fsn.tag p on p.id = ca.parent_tag_id
join fsn.tag c on c.id = ca.child_tag_id
where f.accession = any(%(acc)s) and p.tag = any(%(tags)s)
"""


def _same_at_precision(
    a: Decimal, b: Decimal, d: int, calc_children: int = 0, restated: bool = False
) -> bool:
    """`b`, printed at XBRL decimals d, is the same figure as `a`: the shared selector's comparison."""
    return same_print(a, b, d, calc_children, restated)


# When the latest face-column filing lacks one of a cell's part tags (a line retagged: BMY's MyoKardiaAssetAcquisitionIPRDCharge became
# AcquiredIPRD), the cell's TOTAL is rebuilt from that filing by an identity of face totals. First alternative whose tags are all
# present wins. Operating expenses (everything between gross profit and operating income): the face's own total; gross profit minus
# operating income; revenue (either tag) minus cost of sales minus operating income (GILD); or, for a filer that prints no operating income and nets
# other non-operating income inside CostsAndExpenses (BMY): CostsAndExpenses - cost of sales + other non-operating income.
# Another data point has no identity here yet: REVIEW, never a silent pass. Pending migration 0139 holds the same alternatives.
RESTATE_IDENTITIES: dict[str, tuple[tuple[tuple[str, int], ...], ...]] = {
    "operating_expenses": (
        (("OperatingExpenses", 1),),
        (("GrossProfit", 1), ("OperatingIncomeLoss", -1)),
        (
            ("Revenues", 1),
            ("CostOfGoodsAndServicesSold", -1),
            ("OperatingIncomeLoss", -1),
        ),
        (
            ("RevenueFromContractWithCustomerExcludingAssessedTax", 1),
            ("CostOfGoodsAndServicesSold", -1),
            ("OperatingIncomeLoss", -1),
        ),
        (
            ("CostsAndExpenses", 1),
            ("CostOfGoodsAndServicesSold", -1),
            ("OtherNonoperatingIncomeExpense", 1),
        ),
    ),
    # Approver REVIEW list 2026-12-21 (b742be713): the balance sheet's own totals and subtotals, the equity statement's buyback
    # value and issued less treasury shares rebuild a total whose part the later filing no longer tags. Every alternative is
    # self-calibrated on the base filing like the ones above; a single-element alternative compares magnitudes (sign conventions).
    "share_buybacks": (
        (("PaymentsForRepurchaseOfCommonStock", 1),),
        (("StockRepurchasedDuringPeriodValue", 1),),
        (("TreasuryStockValueAcquiredCostMethod", 1),),
    ),
    "shares_outstanding": (
        (("CommonStockSharesOutstanding", 1),),
        (("CommonStockSharesIssued", 1), ("TreasuryStockShares", -1)),
        (("CommonStockSharesIssued", 1), ("TreasuryStockCommonShares", -1)),
        (("CommonStockSharesIssued", 1),),
    ),
    "total_liabilities": (
        (("Liabilities", 1),),
        (("LiabilitiesCurrent", 1), ("LiabilitiesNoncurrent", 1)),
        (
            ("LiabilitiesAndStockholdersEquity", 1),
            ("StockholdersEquity", -1),
            ("TemporaryEquityCarryingAmountAttributableToParent", -1),
        ),
        (
            ("LiabilitiesAndStockholdersEquity", 1),
            (
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                -1,
            ),
            ("TemporaryEquityCarryingAmountAttributableToParent", -1),
        ),
        (("LiabilitiesAndStockholdersEquity", 1), ("StockholdersEquity", -1)),
        (
            ("LiabilitiesAndStockholdersEquity", 1),
            (
                "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                -1,
            ),
        ),
    ),
    "current_liabilities": (
        (("LiabilitiesCurrent", 1),),
        (("Liabilities", 1), ("LiabilitiesNoncurrent", -1)),
    ),
    "current_assets": (
        (("AssetsCurrent", 1),),
        (("Assets", 1), ("AssetsNoncurrent", -1)),
    ),
    "cash_and_equivalents": (
        (("CashAndCashEquivalentsAtCarryingValue", 1),),
        (("Cash", 1),),
        (("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", 1),),
    ),
}


def identity_tags(dp: str) -> list[str]:
    return sorted({t for alt in RESTATE_IDENTITIES.get(dp, ()) for t, _ in alt})


def _alt_total(
    alt: tuple[tuple[str, int], ...], got: dict[str, tuple], dp: str
) -> tuple[Decimal, int] | None:
    """(signed total, coarsest dcml of the identity tags present) when every tag of `alt` has a value in `got`."""
    if not all(got.get(t) is not None and got[t][6] is not None for t, _ in alt):
        return None
    total = sum((sg * Decimal(got[t][6]) for t, sg in alt), Decimal(0))
    d = min(
        (r[7] if r[7] is not None else 32767)
        for t, r in got.items()
        if r[6] is not None and t in identity_tags(dp)
    )
    return total, d


def _identity_total(
    dp: str, got: dict[str, tuple], base_got: dict[str, tuple], shown: Decimal
) -> tuple:
    """The identity for a later filing lacking a part. The FIRST alternative whose tags the later filing prints is used, and only
    if the same alternative, on the BASE filing the shown copy came from, reproduces the shown value at precision (self-calibration:
    a filer whose total also includes interest or other items fails it). Returns ("ok", total, d, formula), ("uncalibrated", formula,
    base_total | None) or ("none",)."""
    first_uncalibrated: tuple | None = None
    for alt in RESTATE_IDENTITIES.get(dp, ()):
        later = _alt_total(alt, got, dp)
        if later is None:
            continue
        formula = " ".join(f"{'+' if sg > 0 else '-'}{t}" for t, sg in alt)
        base = _alt_total(alt, base_got, dp)
        one = len(alt) == 1  # a single element: magnitudes, signed like the shown value
        if base is None or not _same_at_precision(
            *((abs(shown), abs(base[0])) if one else (shown, base[0])), base[1]
        ):
            # the next alternative may still calibrate (a cell derived on the base filing from other totals)
            first_uncalibrated = first_uncalibrated or (
                "uncalibrated",
                formula,
                None if base is None else base[0],
            )
            continue
        total = (-abs(later[0]) if shown < 0 else abs(later[0])) if one else later[0]
        return ("ok", total, later[1], formula)
    return first_uncalibrated or ("none",)


@dataclass(frozen=True)
class RestateDecision:
    """One cell's restate verdict. FAIL: the latest face-column filing `later_acc` gives `later` (signed like the shown value),
    rebuilt from `used` = (tag, sign) parts or identity parts. REVIEW: nothing rebuilds it (later is None). INFO: the cell
    settles; detail names the parts X256 did not add. key = (data_point, fiscal_year, period_end, qtrs, base accession)."""

    key: tuple
    severity: str
    later_acc: str
    later: Decimal | None
    shown: Decimal
    detail: str
    used: tuple


def restate_decisions(
    cells: Iterable[
        tuple[str, str, str, int, str, list[tuple[str, str, int]], Decimal | None]
    ],
    source,
) -> list["RestateDecision"]:
    """The shared check. cells: (data_point, fiscal_year, period_end, qtrs, accession, [(tag, dims, sign)], shown_value).
    Per cell, the LATEST later periodic filing printing the date as a face column (RESTATE_PRINTS_SQL) rebuilds the cell: the
    signed sum of the same parts (a single tag: its magnitude) against the shown value at the coarser precision. FAIL
    (shown_is_not_the_authoritative_copy) when it differs. A filing lacking one of the parts rebuilds the cell's TOTAL by the
    data point's identity (RESTATE_IDENTITIES); with none possible: REVIEW (an approver reads), never INFO.
    Cells with a dimensioned key are not this check's (the SQL view still checks those).
    Every part X256 drops is named with its amount, and every filing X259 passes over with its value and the part whose
    calculation children differ: on the cell's decision, or as an INFO decision when the cell settles, so a real addend that
    merely equals a printed part, or a restatement that also redrew its calculation links, is visible."""
    todo = []
    for dp, fy, pe, q, acc, keys, shown in cells:
        if shown is None or not keys or any(d for _, d, _ in keys):
            continue
        todo.append((dp, fy, pe, q, acc, list(dict.fromkeys(keys)), shown))
    allkeys = sorted(
        {
            (acc, t, pe, q)
            for dp, _, pe, q, acc, ks, _ in todo
            for t in [x for x, _, _ in ks]
            + [e for x, _, _ in ks for e in teq.successors(x)]
            + identity_tags(dp)
        }
    )
    if not allkeys:
        return []
    rows: dict[tuple, list[tuple]] = defaultdict(list)
    for r in source.restate_prints(allkeys):
        rows[(r[0], r[1], r[2], int(r[3]))].append(r)
    # Every later face-column filing of a cell, latest first: a filing that does not print one of the cell's lines at all
    # (BMY's 10-Q has no parenthetical share counts; MA's FY2025 10-K drops interest paid) is not a print of that cell, and the
    # next later filing decides (_absent_parts_decide).
    groups: list[list[tuple]] = []
    for dp, fy, pe, q, acc, ks, shown in todo:
        by_filing: dict[str, dict[str, tuple]] = {}
        base_got: dict[
            str, tuple
        ] = {}  # the filing the shown copy came from (RESTATE_PRINTS_SQL returns it as lf = bf)
        for t in (
            [x for x, _, _ in ks]
            + [e for x, _, _ in ks for e in teq.successors(x)]
            + identity_tags(dp)
        ):
            for r in rows.get((acc, t, pe, q), ()):
                if r[4] == acc:
                    base_got[t] = r
                else:
                    by_filing.setdefault(r[4], {})[t] = r
        if not by_filing:
            continue
        own_parts = [t for x, _, _ in ks for t in (x, *teq.successors(x))]

        def ordered(got: dict, parts: list = own_parts) -> tuple:
            return _cell_order([got[t] for t in parts if t in got] or got.values())

        # the SQL prefilters on the tag-free bound; a filing is later only when its place for this cell's figure is.
        # Rows without place_at (a bundle: face filings already filtered) are taken as they come.
        base_rows = [r for r in base_got.values() if len(r) > 8]
        if base_rows:
            floor = _cell_order(base_rows)
            by_filing = {
                la: got for la, got in by_filing.items() if ordered(got) > floor
            }
            if not by_filing:
                continue
        order = sorted(by_filing.items(), key=lambda kv: ordered(kv[1]), reverse=True)
        groups.append(
            [(dp, fy, pe, q, acc, ks, shown, la, got, base_got) for la, got in order]
        )
    groups, dropped = _drop_unprinted_duplicates(groups, source)
    renamed = _renamed_parts([p for g in groups for p in g], source)
    counterparts = _line_counterparts(groups, renamed, source)
    components = _calc_components(groups, renamed, source)
    out = []
    for g in groups:
        notes: list[
            str
        ] = []  # X256's drops and X259's pass-overs in the filings consulted for this cell
        noted_acc, decided = "", None
        for dp, fy, pe, q, acc, ks, shown, later_acc, got, base_got in g:
            note = dropped.get((dp, fy, pe, q, acc, later_acc))
            if note:
                notes.append(note)
                noted_acc = later_acc
            passed: list[str] = []
            d = _decide_one(
                dp,
                fy,
                pe,
                q,
                acc,
                ks,
                shown,
                later_acc,
                got,
                base_got,
                renamed.get((acc, later_acc), {}),
                counterparts,
                components,
                passed,
            )
            if passed:
                notes += passed
                noted_acc = later_acc
            if d == "skip":
                continue
            decided = d
            break
        if decided is not None:
            out.append(replace(decided, detail="; ".join([decided.detail, *notes])))
        elif (
            notes
        ):  # settled (the later print agrees, or no filing prints the same line)
            key, detail, shown = g[0][:5], "; ".join(notes), g[0][6]
            out.append(RestateDecision(key, "INFO", noted_acc, None, shown, detail, ()))
    return out


def _print_order(row: tuple) -> tuple:
    """A filing's place in the shared selector's order (RESTATE_PRINTS_SQL place_at, then own_at; place_at is null
    where an amendment does not print the element). Short rows (bundles) carry the acceptance alone."""
    own = row[11] if len(row) > 11 else row[5]
    return ((row[8] if len(row) > 8 else None) or own, own)


def _cell_order(prints: Iterable[tuple]) -> tuple:
    """A filing's place for a cell of several elements: changed when any one is."""
    rows = list(prints)
    judged = [r for r in rows if len(r) > 8 and r[8] is not None] or rows
    return max(_print_order(r) for r in judged)


def same_components(base: dict, later: dict, parts: list[tuple[str, str]]) -> bool:
    """X259: every part of a sum sums the same elements (with the same weight signs) in the later filing's calculation links as
    in the claim's own filing. BIIB FY2015: OtherNonoperatingIncomeExpense totals interest, FX and investment gains in the
    FY2015 10-K and is the narrow 'other' leaf in the FY2017 10-K, so re-summing the claim's signs on it is not a restatement.
    base / later: element -> {(child, sign)} of one filing; parts: (element in the claim, element read in the later filing).
    Pure."""
    return all(base.get(t, set()) == later.get(n, set()) for t, n in parts)


def _calc_components(
    groups: list[list[tuple]], renamed: dict, source
) -> dict[str, dict[str, set]]:
    """accession -> element -> {(child, sign)}, for the filings and elements of the sums. A source without calc_children (an
    older bundle) holds nothing, so every part compares equal and the decision is the one without X259."""
    sums = [p for g in groups for p in g if len(p[5]) > 1]
    if not sums or not hasattr(source, "calc_children"):
        return {}
    tags = {t for p in sums for t, _, _ in p[5]}
    tags |= {n for ren in renamed.values() for n in ren.values()}
    out: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for acc, parent, child, sign in source.calc_children(
        sorted({a for p in sums for a in (p[4], p[7])}), sorted(tags)
    ):
        out[acc][parent].add((child, int(sign)))
    return out


def unprinted_duplicates(
    parts: dict[str, tuple[Decimal, int]], printed
) -> dict[str, str]:
    """X256 (decision-12 restate): a part of a SUM that the tying column does not print AND whose amount duplicates a part
    that column does print is one print tagged twice, not an addend. WMT FY2019 other income: the FY2021 10-K prints
    'Other (gains) and losses' 8,368 and no extinguishment line, yet tags GainsLossesOnExtinguishmentOfDebt -8,368 too; the
    sum of the two served -16,736. An unprinted part with any other amount stays (GD D&A, JEF operating expenses: real
    restatements). `parts`: element -> (signed contribution to the sum, XBRL decimals) as the filing tags it; `printed`:
    element names on the filing's stored lines. A zero duplicates nothing. Returns {dropped element: printed element it
    duplicates}. Pure."""
    out = {}
    for t, (v, d) in parts.items():
        if t in printed or not v:
            continue
        for o, (w, e) in sorted(parts.items()):
            if o != t and o in printed and _same_at_precision(v, w, min(d, e)):
                out[t] = o
                break
    return out


def _drop_unprinted_duplicates(
    groups: list[list[tuple]], source
) -> tuple[list[list[tuple]], dict[tuple, str]]:
    """X256: restate_decisions' inputs without the later filing's values of unprinted_duplicates, so that filing says
    nothing about those parts; and, per (cell key, later accession), the text naming what was dropped. A source without
    face_lines (an older bundle) drops nothing."""
    notes: dict[tuple, str] = {}
    sums = [p for g in groups for p in g if len(p[5]) > 1]
    if not sums or not hasattr(source, "face_lines"):
        return groups, notes
    printed: dict[str, set[str]] = defaultdict(set)
    for r in source.face_lines(
        sorted({p[7] for p in sums}), sorted({t for p in sums for t, _, _ in p[5]})
    ):
        printed[r[0]].add(r[1])

    def cut(p: tuple) -> tuple:
        ks, later_acc, got = p[5], p[7], p[8]
        gone = unprinted_duplicates(
            {
                t: (
                    sg * Decimal(got[t][6]),
                    got[t][7] if got[t][7] is not None else 32767,
                )
                for t, _, sg in ks
                if _has(got, t)
            },
            printed.get(later_acc, set()),
        )
        if not gone:
            return p
        notes[(*p[:5], later_acc)] = "; ".join(
            f"X256 dropped {t} {Decimal(got[t][6]).normalize():,f} "
            f"(duplicates printed {o}) in {later_acc}"
            for t, o in sorted(gone.items())
        )
        return (*p[:8], {t: r for t, r in got.items() if t not in gone}, *p[9:])

    return [[cut(p) for p in g] for g in groups], notes


def _has(got: dict[str, tuple], t: str) -> bool:
    return got.get(t) is not None and got[t][6] is not None


def _swap(ks, got, ren) -> dict[str, str]:
    """Missing parts -> the renamed element the face lines prove (_renamed_parts); empty when two parts land on one line."""
    mine = {t for t, _, _ in ks}
    swap = {
        t: ren[t]
        for t, _, _ in ks
        if not _has(got, t) and t in ren and ren[t] not in mine and _has(got, ren[t])
    }
    return {} if len(set(swap.values())) < len(swap) else swap


def _decide_one(
    dp,
    fy,
    pe,
    q,
    acc,
    ks,
    shown,
    later_acc,
    got,
    base_got,
    ren,
    counterparts,
    components,
    passed,
):
    """One (cell, later face-column filing) pair: a RestateDecision, None (the later print agrees: the cell is settled) or
    'skip' (this filing does not print the cell's line: the next later filing decides)."""
    parts_as_filed = ks
    swap = _swap(ks, got, ren)
    if swap:
        got = {**got, **{t: got[e] for t, e in swap.items()}}
    missing = [t for t, _, _ in ks if not _has(got, t)]
    used = tuple((swap.get(t, t), sg) for t, _, sg in ks)
    how = f"{'+'.join(t + (f'=>{swap[t]}' if t in swap else '') for t, _, _ in ks)} at {pe}"
    if missing:
        ident = _identity_total(dp, got, base_got, shown)
        if ident[0] != "ok":
            absent = _absent_parts_decide(
                ks, missing, got, base_got, counterparts.get((acc, later_acc, pe, q))
            )
            if absent == "ok":
                return None
            if absent == "skip":
                return "skip"
            why = (
                "no identity rebuilds the total"
                if ident[0] == "none"
                else f"identity {ident[1]} does not reproduce the shown value on the base filing {acc} "
                f"({'absent' if ident[2] is None else f'{ident[2]:f}'} vs {shown:f})"
            )
            return RestateDecision(
                (dp, fy, pe, q, acc),
                "REVIEW",
                later_acc,
                None,
                shown,
                f"latest face-column filing {later_acc} lacks {', '.join(missing)} and {why}: an approver reads the cell",
                (),
            )
        later, d, how = ident[1], ident[2], f"identity {ident[3]} at {pe}"
        want = shown
        used = tuple(
            (t, sg)
            for alt in RESTATE_IDENTITIES.get(dp, ())
            if " ".join(f"{'+' if sg > 0 else '-'}{t}" for t, sg in alt) == ident[3]
            for t, sg in alt
        )
    elif len(ks) == 1:
        later, want = abs(Decimal(got[ks[0][0]][6])), abs(shown)
        if shown < 0:
            later, want = -later, shown
        d = got[ks[0][0]][7] if got[ks[0][0]][7] is not None else 32767
    else:
        later = sum((sg * Decimal(got[t][6]) for t, _, sg in ks), Decimal(0))
        want = shown
        d = min((got[t][7] if got[t][7] is not None else 32767) for t, _, _ in ks)
    # a single line carries its own footing and label; a rebuilt sum is judged at the strict half unit
    one_line = len(ks) == 1 and not missing and len(got[ks[0][0]]) > 10
    if not _same_at_precision(
        *((abs(want), abs(later)) if len(ks) == 1 else (want, later)),
        d,
        (got[ks[0][0]][9] or 0) if one_line else 0,
        bool(got[ks[0][0]][10]) if one_line else False,
    ):
        # X259: a sum replaces the claim only when the later filing prints the SAME line. The identity path rebuilds the same
        # total; the same parts re-summed are another line when a part no longer sums the same elements.
        other = [
            t
            for t, _, _ in parts_as_filed
            if not same_components(
                components.get(acc, {}),
                components.get(later_acc, {}),
                [(t, swap.get(t, t))],
            )
        ]
        if other and not missing and len(parts_as_filed) > 1:
            passed.append(
                f"X259 passed over {later_acc}: it gives {later:f} (shown {want:f}), but "
                f"{', '.join(other)} has other calculation children there than in {acc}"
            )
            return "skip"
        return RestateDecision(
            (dp, fy, pe, q, acc),
            "FAIL",
            later_acc,
            later,
            want,
            f"shown_is_not_the_authoritative_copy: shown {want:f}, latest face-column filing {later_acc} "
            f"gives {later:f} ({how})",
            used,
        )
    return None


def _print_equal(a: tuple, b: tuple) -> bool:
    """Two prints (RESTATE_PRINTS_SQL rows, or (.., value, dcml) tails) of one line agree at the coarser precision."""
    av, bv = Decimal(a[6]), Decimal(b[6])
    d = min(x if x is not None else 32767 for x in (a[7], b[7]))
    return _same_at_precision(abs(av), abs(bv), d)


def _absent_parts_decide(ks, missing, got, base_got, lines):
    """A later face-column filing without some of the cell's part tags (decision 12 asks what the LATEST PRINT of the line says;
    a filing that does not print the line says nothing). For each missing part, its counterpart in the later filing is a map
    successor element it prints at the date, else the one element on the same printed face line (tag_equivalence.same_line:
    statement and label, or calc slot) as the base filing's line of the part:
    - every printed part and every counterpart prints the base filing's own value of that part (a retag, same number):
      'ok' (the latest print agrees, the cell is settled), or 'skip' when some part has no counterpart at all (the filing
      does not print that line; the next later filing decides, none left: the shown value stands).
    - a counterpart or a printed part with a different value, or two counterparts: None, the caller keeps REVIEW (a
      different number on a line the face lines do not prove to be the same is an approver's read, never a silent FAIL).
    - the line printed split into consecutive lines of its calc slot (tag_equivalence.split_successor) whose sum equals
      the base print: that part agrees.
    `lines`: {missing part: [(tag, value, dcml, 'line' | 'split')]} candidates of the later filing (_line_counterparts)."""
    for t, _, _ in ks:
        if t in missing:
            continue
        if not _has(base_got, t) or not _print_equal(got[t], base_got[t]):
            return None  # a printed part moved: not this rule's (REVIEW)
    absent = False
    own = {p for p, _, _ in ks}
    for t in missing:
        if any(_has(got, e) for e in teq.successors(t)):
            seen = {e: got[e] for e in teq.successors(t) if _has(got, e)}
        else:
            seen = {
                x[0]: (None,) * 6 + (x[1], x[2])
                for x in (lines or {}).get(t, ())
                if x[0] not in own and x[3] == "line"
            }
        # a line the later filing prints split into consecutive lines of the same calc slot (MRK FY2020 10-K: 'Depreciation
        # and amortization' 4,519 of FY2018 -> 'Amortization' 3,103 + 'Depreciation' 1,416): their sum is the line's print
        splits = [
            x
            for x in (lines or {}).get(t, ())
            if x[3] == "split" and not set(x[0].split("+")) & own
        ]
        if (
            splits
            and _has(base_got, t)
            and any(
                _print_equal((None,) * 6 + (x[1], x[2]), base_got[t]) for x in splits
            )
        ):
            continue
        if not seen:
            if not _has(base_got, t):
                return None  # the base filing does not print the part either: nothing shows the shown copy is its print
            absent = True  # the later filing does not print this line at all
            continue
        if len(seen) != 1 or not _has(base_got, t):
            return None
        if not _print_equal(next(iter(seen.values())), base_got[t]):
            return None
    return "skip" if absent else "ok"


# The face lines of a statement in a filing, each with its undimensioned value at one date and duration (the same coarsest-
# precision row RESTATE_PRINTS_SQL reads): the counterparts of a part the later filing no longer tags with the same element.
STATEMENT_PRINTS_SQL = """
with k as (
    select distinct * from unnest(%(acc)s::text[], %(stmt)s::text[], %(ddate)s::date[], %(qtrs)s::int[]) as u(acc, stmt, ddate, qtrs)
)
select k.acc, k.stmt, k.ddate::text, k.qtrs, t.tag, l.report, l.line, coalesce(l.plabel, ''),
       coalesce((select array_agg(distinct pt.tag || ':' || ca.weight)
                 from fsn.calc_arc ca join fsn.tag pt on pt.id = ca.parent_tag_id
                 where ca.filing_id = f.id and ca.child_tag_id = l.tag_id), '{}'),
       v.value, v.dcml
from k
join fsn.filing f on f.accession = k.acc
join fsn.line l on l.filing_id = f.id and l.stmt = k.stmt
join fsn.tag t on t.id = l.tag_id
join lateral (
    select x.value, x.dcml from fsn.value x
    where x.filing_id = f.id and x.tag_id = l.tag_id and x.ddate = k.ddate and x.qtrs = k.qtrs
      and x.dim_id = 0 and coalesce(x.coreg, '') = '' and x.value is not null
    order by x.dcml desc nulls last, x.iprx
    limit 1
) v on true
"""


def _line_counterparts(
    groups: list[list[tuple]], renamed: dict, source
) -> dict[tuple, dict[str, list[tuple]]]:
    """(base acc, later acc, date, qtrs) -> {missing part: [(tag, value, dcml)]}: the later filing's elements printed on the
    same face line as the base filing's line of the part (tag_equivalence.same_line). Asked only for parts with no map
    successor in the later filing; a source without statement_prints (an older bundle) finds none."""
    need: list[tuple] = []
    for g in groups:
        for _dp, _fy, pe, q, acc, ks, _shown, la, got, _base in g:
            swap = _swap(ks, got, renamed.get((acc, la), {}))
            for t, _, _ in ks:
                if (
                    not _has(got, t)
                    and t not in swap
                    and not any(_has(got, e) for e in teq.successors(t))
                ):
                    need.append((acc, la, pe, q, t))
    if not need or not hasattr(source, "statement_prints"):
        return {}
    base: dict[str, dict[str, list[teq.FaceLine]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for r in source.face_lines(
        sorted({n[0] for n in need}), sorted({n[4] for n in need})
    ):
        base[r[0]][r[1]].append(
            (str(r[2]), int(r[3]), int(r[4]), str(r[5] or ""), frozenset(r[6] or ()))
        )
    keys = sorted(
        {
            (a, b[0], pe, q)
            for acc, la, pe, q, t in need
            for b in base[acc].get(t, ())
            for a in (la, acc)
        }
    )
    if not keys:
        return {}
    later: dict[tuple, list[tuple]] = defaultdict(list)
    for r in source.statement_prints(keys):
        later[(r[0], r[1], r[2], int(r[3]))].append(r)
    out: dict[tuple, dict[str, list[tuple]]] = {}
    for acc, la, pe, q, t in need:
        hits = []
        for b in base[acc].get(t, ()):
            rows = later.get((la, b[0], pe, q), ())
            lines = {
                str(r[4]): (
                    (
                        str(r[1]),
                        int(r[5]),
                        int(r[6]),
                        str(r[7] or ""),
                        frozenset(r[8] or ()),
                    ),
                    r[9],
                    r[10],
                )
                for r in rows
            }
            for tag, (lt, v, d) in lines.items():
                if tag != t and teq.same_line(b, lt):
                    hits.append((tag, v, d, "line"))
            printed = {str(r[4]) for r in later.get((acc, b[0], pe, q), ())}
            for run in teq.split_successor(
                b, {k: x[0] for k, x in lines.items()}, printed
            ):
                ds = [lines[k][2] for k in run]
                hits.append(
                    (
                        "+".join(run),
                        sum((Decimal(lines[k][1]) for k in run), Decimal(0)),
                        None if any(x is None for x in ds) else min(ds),
                        "split",
                    )
                )
        if hits:
            out.setdefault((acc, la, pe, q), {})[t] = hits
    return out


def _renamed_parts(
    prepared: list[tuple], source
) -> dict[tuple[str, str], dict[str, str]]:
    """(base accession, later accession) -> {old part tag: the one successor element (tag_equivalence map) the two filings'
    face lines show to be the same printed line}. Only parts the later filing lacks, with a map successor it prints, are
    asked; a source without face_lines (an older bundle) renames nothing and the cell stays REVIEW."""
    want: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}
    for _dp, _fy, _pe, _q, acc, ks, _shown, later_acc, got, _base in prepared:
        for t, _, _ in ks:
            if got.get(t) is not None and got[t][6] is not None:
                continue
            cands = tuple(
                e
                for e in teq.successors(t)
                if got.get(e) is not None and got[e][6] is not None
            )
            if cands:
                want.setdefault((acc, later_acc), {})[t] = cands
    if not want or not hasattr(source, "face_lines"):
        return {}
    accs = sorted({a for pair in want for a in pair})
    tags = sorted({x for m in want.values() for t, cs in m.items() for x in (t, *cs)})
    lines: dict[str, dict[str, list[teq.FaceLine]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for r in source.face_lines(accs, tags):
        lines[r[0]][r[1]].append(
            (str(r[2]), int(r[3]), int(r[4]), str(r[5] or ""), frozenset(r[6] or ()))
        )
    out: dict[tuple[str, str], dict[str, str]] = {}
    for (acc, later_acc), m in want.items():
        for t, cs in m.items():
            new = teq.face_successor(t, cs, lines[acc], lines[later_acc])
            if new is not None:
                out.setdefault((acc, later_acc), {})[t] = new
    return out


def restate_findings(cells, source) -> list[Finding]:
    """The shared check as findings. The decision itself is restate_decisions: the resolver's authority rule
    (mapper/cell_rules) reads that same one, never a copy."""
    return [
        Finding("restate", x.key[0], x.key[1], x.severity, x.detail)
        for x in restate_decisions(cells, source)
    ]


def _fact(row) -> Fact:
    acc, tag, ddate, qtrs, seg, val, reports = row[:7]
    dcml = row[7] if len(row) > 7 and row[7] is not None else 32767
    return Fact(
        acc,
        tag,
        str(ddate)[:10],
        int(qtrs),
        norm_dims(seg),
        Decimal(str(val)),
        tuple(sorted(reports or ())),
        int(dcml),
    )


class SqlFactSource:
    """Live source: read-only SELECTs on fsn.*, each under an explicit statement_timeout."""

    def __init__(self, conn, timeout_ms: int = 15000):
        self.conn = conn
        self.timeout_ms = timeout_ms

    def _q(self, sql: str, params: dict):
        """One read under this source's statement_timeout; the caller's own timeout is restored afterwards, so a resolver
        connection that set 900s (tagmap-plan) is not left at this source's cap for its remaining statements and companies."""
        with self.conn.cursor() as cur:
            cur.execute("select current_setting('statement_timeout')")
            prev = cur.fetchone()[0]
            cur.execute(f"set statement_timeout = {int(self.timeout_ms)}")
            cur.execute(sql, params)
            rows = cur.fetchall()
            # on success only: a failed read raises, and inside a transaction its rollback reverts the SET
            cur.execute("select set_config('statement_timeout', %s, false)", (prev,))
            return rows

    def _qc(self, sql: str, params: dict):
        """_q for the draw checker's three per-filing reads: rows come from the local read cache (egress fix,
        common/fsn_read_cache) while the filing's fsn.filing.src_sha256 is unchanged. The rows depend only on the
        accession (and the period ends for the fact read, which are part of the key); other SQL goes straight to _q."""
        if sql not in (
            dck.FILING_FACT_SQL,
            dck.FILING_LINE_SQL,
            dck.FILING_CALC_SQL,
        ):
            return self._q(sql, params)
        from scrooner_pipeline.common import fsn_read_cache as rc

        acc = list(params["acc"])
        if not rc.enabled():
            return self._q(sql, params)
        try:
            shas = rc.filing_shas(self.conn, acc)
        except Exception:
            return self._q(sql, params)
        extra = hashlib.sha256(
            (sql + "|" + ",".join(params.get("pe", ()))).encode()
        ).hexdigest()

        def fetch(missing):
            by: dict = {}
            for r in self._q(sql, {**params, "acc": missing}):
                by.setdefault(r[0], []).append(r)
            return by

        got = rc.rows_by_key("draw_check", extra, acc, shas, fetch)
        return [r for a in acc for r in got.get(a, [])]

    def facts(self, accessions, tags):
        return [
            _fact(r)
            for r in self._q(
                FACT_SQL, {"acc": sorted(set(accessions)), "tags": sorted(set(tags))}
            )
        ]

    def company_facts(self, cik, tags):
        rows = self._q(
            COMPANY_FACT_SQL,
            {"cik": cik, "forms": list(PERIODIC_FORMS), "tags": sorted(set(tags))},
        )
        return [_fact(r) for r in rows]

    def periodic_year_ends(self, cik):
        return {
            acc: sorted(d)
            for acc, d in self._q(
                YEAR_END_SQL, {"cik": cik, "forms": list(PERIODIC_FORMS)}
            )
        }

    def presented_lines(self, cik, tags):
        rows = self._q(
            PRESENTED_LINES_SQL,
            {"cik": cik, "forms": list(PERIODIC_FORMS), "tags": sorted(set(tags))},
        )
        return {acc: set(t) for acc, t in rows}

    def restate_prints(self, keys):
        ks = sorted(set(keys))
        return self._q(
            RESTATE_PRINTS_SQL,
            {
                "acc": [k[0] for k in ks],
                "tag": [k[1] for k in ks],
                "ddate": [k[2] for k in ks],
                "qtrs": [k[3] for k in ks],
                "inst": list(RESTATE_ANCHORS_INSTANT),
                "flow": list(RESTATE_ANCHORS_FLOW),
            },
        )

    def face_lines(self, accessions, tags):
        return self._q(
            FACE_LINES_SQL, {"acc": sorted(set(accessions)), "tags": sorted(set(tags))}
        )

    def calc_children(self, accessions, tags):
        return self._q(
            CALC_CHILDREN_SQL,
            {"acc": sorted(set(accessions)), "tags": sorted(set(tags))},
        )

    def statement_prints(self, keys):
        """keys: (accession, statement, date, qtrs) -> STATEMENT_PRINTS_SQL rows."""
        ks = sorted(set(keys))
        return self._q(
            STATEMENT_PRINTS_SQL,
            {
                "acc": [k[0] for k in ks],
                "stmt": [k[1] for k in ks],
                "ddate": [k[2] for k in ks],
                "qtrs": [k[3] for k in ks],
            },
        )

    def report_pages(self, accessions):
        rows = self._q(REPORT_PAGES_SQL, {"acc": sorted(set(accessions))})
        return {acc: set(p) for acc, p in rows}

    def face_pages(self, accessions):
        rows = self._q(FACE_PAGES_SQL, {"acc": sorted(set(accessions))})
        return {acc: set(p) for acc, p in rows}

    def filing_facts(self, accessions, period_ends):
        """The automated draw checker's own read of the cited filings (draw_check.FILING_FACT_SQL)."""
        return dck.sql_filing_facts(self._qc, accessions, period_ends)

    def ytd_reads(self, accessions):
        """(YTD facts, lines, {cited accession: earlier 10-Q accessions}) for draw_check.period_subtraction."""
        acc = sorted(set(accessions))
        priors: dict[str, set[str]] = {}
        for c, p in self._q(dck.PRIOR_FILING_SQL, {"acc": acc}):
            priors.setdefault(c, set()).add(p)
        both = sorted(set(acc).union(*priors.values()))
        facts = [
            dck.FilingFact(
                a,
                t,
                str(d)[:10],
                int(q),
                s or "",
                Decimal(str(v)),
                32767 if m is None else int(m),
                u or "",
            )  # fmt: skip
            for a, t, d, q, s, v, m, u in self._q(dck.YTD_FACT_SQL, {"acc": both})
        ]
        lines = [
            dck.FilingLine(a, t, int(r), s, p, int(ln), bool(n))
            for a, t, r, s, p, ln, n in self._q(dck.FILING_LINE_SQL, {"acc": both})
        ]
        return facts, lines, priors

    def filing_calc(self, accessions):
        """The cited filings' calculation arcs (draw_check.FILING_CALC_SQL)."""
        return dck.sql_filing_calc(self._qc, accessions)

    def identity_facts(self, cik, tags):
        """The identity web's operands: the company's own undimensioned facts of `tags` (any duration) and the first
        lines of each filing's cash-flow statement (proof/identity_web WEB_FACT_SQL, WEB_CF_LINE_SQL)."""
        from scrooner_pipeline.proof import identity_web as idw

        p = {
            "cik": cik,
            "forms": list(idw.WEB_FORMS),
            "tags": sorted(set(tags)),
            "floor": idw.WEB_FLOOR,
        }
        return idw.WebFacts(
            self._q(idw.WEB_FACT_SQL, p), self._q(idw.WEB_CF_LINE_SQL, p)
        )


class BundleFactSource:
    """Offline source: an evidence bundle (JSON) holding the rows of the three queries above."""

    def __init__(self, bundle: dict):
        self.b = bundle

    def facts(self, accessions, tags):
        acc, tg = set(accessions), set(tags)
        return [
            _fact(r)
            for r in self.b.get("facts", [])
            if r[0] in acc and r[1] in tg and r[5] is not None
        ]

    def company_facts(self, cik, tags):
        tg = set(tags)
        return [
            _fact(r)
            for r in self.b.get("company_facts", [])
            if r[1] in tg and r[5] is not None
        ]

    def periodic_year_ends(self, cik):
        return {k: sorted(v) for k, v in self.b.get("year_ends", {}).items()}

    def presented_lines(self, cik, tags):
        tg = set(tags)
        return {k: set(v) & tg for k, v in self.b.get("lines", {}).items()}

    def face_pages(self, accessions):
        acc = set(accessions)
        return {k: set(v) for k, v in self.b.get("face_pages", {}).items() if k in acc}

    def restate_prints(self, keys):
        ks = set(keys)
        return [
            r
            for r in self.b.get("restate_prints", [])
            if (r[0], r[1], r[2], int(r[3])) in ks
        ]

    def face_lines(self, accessions, tags):
        acc, tg = set(accessions), set(tags)
        return [r for r in self.b.get("face_lines", []) if r[0] in acc and r[1] in tg]

    def calc_children(self, accessions, tags):
        acc, tg = set(accessions), set(tags)
        rows = self.b.get("calc_children", [])
        return [r for r in rows if r[0] in acc and r[1] in tg]

    def statement_prints(self, keys):
        ks = set(keys)
        return [
            r
            for r in self.b.get("statement_prints", [])
            if (r[0], r[1], r[2], int(r[3])) in ks
        ]

    def report_pages(self, accessions):
        acc = set(accessions)
        return {
            k: set(v) for k, v in self.b.get("report_pages", {}).items() if k in acc
        }

    def filing_facts(self, accessions, period_ends):
        return dck.bundle_filing_facts(self.b, accessions)

    def filing_calc(self, accessions):
        return dck.bundle_filing_calc(self.b, accessions)

    def identity_facts(self, cik, tags):
        """bundle['identity_facts'] rows [acc, form, tag, ddate, qtrs, value, dcml, uom] and bundle['cf_lines']
        rows [acc, tag, report, line]; None when the bundle has no identity read."""
        if "identity_facts" not in self.b:
            return None
        from scrooner_pipeline.proof import identity_web as idw

        tg = set(tags)
        return idw.WebFacts(
            [r for r in self.b["identity_facts"] if r[2] in tg],
            self.b.get("cf_lines", []),
        )


# ---------------------------------------------------------------- checks
@dataclass(frozen=True)
class Term:
    tag: str
    dims: str
    accession: str
    r_page: str
    sign: int = 1
    claimed: Decimal | None = None  # the part value the proof says it read


def terms(c: Cell) -> list[Term]:
    if c.parts:
        return [
            Term(p.tag, p.dims, p.accession, p.r_page, p.sign, p.value) for p in c.parts
        ]
    return [Term(c.tag.strip().split(":")[-1], "", c.accession, c.r_page)]


def _days(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _pick(facts: list[Fact], term: Term, period_end: str, qtrs: int) -> Fact | None:
    """The fact for a term: same filing, tag, dimensions, duration, and a period end within 7 days
    (52/53-week fiscal years end on a weekday near the nominal date)."""
    cand = [
        f
        for f in facts
        if f.accession == term.accession
        and f.tag == term.tag
        and f.dims == term.dims
        and f.qtrs == qtrs
        and period_end
        and _days(f.ddate, period_end) <= 7
    ]
    cand.sort(key=lambda f: (_days(f.ddate, period_end), -f.dcml))
    return cand[0] if cand else None


@dataclass(frozen=True)
class CellCheck:
    cell: Cell
    result: str  # MATCH | MISMATCH | NOT_FOUND | LOCATOR
    filing_value: Decimal | None
    evidence: str
    settled: dck.Read | None = None  # a derived-census read (apply_finding_reads)


def check_quarter_parts(c: Cell, facts: list[Fact]) -> CellCheck:
    """A derived quarter against its stated inputs: the year-to-date fact at the quarter end and the shorter
    year-to-date fact one quarter earlier, each in its named filing; their signed sum is the shown value."""
    total, ev = Decimal(0), []
    for p in c.parts:
        f = _quarter_input(facts, p, c.period_end)
        if f is None:
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                f"no fsn fact {p.tag} qtrs={p.qtrs} for quarter ending {c.period_end} in {p.accession}",
            )
        total += p.sign * f.value
        ev.append(
            f"{'-' if p.sign < 0 else ''}{p.tag}[{p.qtrs}q]={f.value}@{f.accession} ({f.ddate})"
        )
        if f.value != p.value:
            return CellCheck(
                c,
                "MISMATCH",
                f.value,
                f"part {p.tag} claimed {p.value}; " + "; ".join(ev),
            )
    shown = c.value if c.value is not None else Decimal(0)
    if total != shown:
        return CellCheck(c, "MISMATCH", total, "; ".join(ev))
    return CellCheck(c, "MATCH", total, "; ".join(ev))


def _quarter_input(facts, p: Part, period_end: str):
    """The fact of a derived quarter's input. The subtracted (prior) year-to-date ends one fiscal quarter earlier:
    12 to 15 weeks before the quarter's end."""
    lo, hi = (0, 7) if p.sign > 0 else (75, 105)
    cand = [
        f
        for f in facts
        if f.accession == p.accession
        and f.tag == p.tag
        and f.dims == ""
        and f.qtrs == p.qtrs
        and lo <= _days(f.ddate, period_end) <= hi
        and (p.sign > 0 or f.ddate < period_end)
    ]
    cand.sort(key=lambda f: -f.dcml)
    return cand[0] if cand else None


def check_cell(
    c: Cell,
    facts: list[Fact],
    face_pages: dict[str, set[str]] | None = None,
    report_pages: dict[str, set[str]] | None = None,
) -> CellCheck:
    """A single-tag cell matches on magnitude (display sign conventions differ by row); a summed
    cell must match part by part, as filed, and its signed sum must equal the shown value.

    Claim check for note pages (MRK other_income_expense_net FY2019/FY2021, interest parts citing R98): fsn.line holds
    face statements only, so a part citing a NOTE page never appears in a fact's `reports`. `face_pages` (accession ->
    every report page fsn.line holds for it) tells a note page from a wrong face page: a cited page that is not a face
    page of that filing is a note page, and the part counts as located when its undimensioned fact exists in the cited
    filing at the period (it was just found by _pick). A cited FACE page that does not carry the tag stays LOCATOR, and
    so does every cell when `face_pages` is None (the source cannot tell)."""
    if c.derived_quarter:
        return check_quarter_parts(c, facts)
    if not c.tag and not c.parts:
        # printed (badge) but untagged: a sentence located by its quote; no fact to match, the approver reads it
        return CellCheck(
            c,
            "LOCATOR",
            None,
            f"text-stated value located by its quote ({c.r_page or 'no locator'} of {c.accession}), no tag: "
            "approver reads the quote",
        )
    ts = terms(c)
    total = Decimal(0)
    ev, locator_ok, part_ok = [], True, True
    for t in ts:
        f = _pick(facts, t, c.period_end, c.qtrs)
        if f is None:
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                f"no fsn fact {t.tag}[{t.dims}] qtrs={c.qtrs} near {c.period_end} in {t.accession}",
            )
        if t.r_page and f.reports and t.r_page not in f.reports:
            faces = (face_pages or {}).get(t.accession) or set()
            exists = t.r_page in ((report_pages or {}).get(t.accession) or set())
            note_located = (
                bool(faces) and t.dims == "" and t.r_page not in faces and exists
            )  # the cited note page must exist in the filing (R999 is a wrong locator)
            if not note_located:
                locator_ok = False
        if t.claimed is not None and t.claimed != f.value:
            part_ok = False
        total += abs(f.value) if len(ts) == 1 and not c.parts else t.sign * f.value
        ev.append(
            f"{'-' if t.sign < 0 else ''}{t.tag}{'[' + t.dims + ']' if t.dims else ''}={f.value}@{f.accession}#{t.r_page} (fsn reports {','.join(f.reports) or '-'})"
        )
    shown = c.value if c.value is not None else Decimal(0)
    if dck.split_ratio(c.badge):
        # X142: the cited filing prints the count before a later stock split; the shown value is it times the ratio
        shown = dck.filed_value(c)
    if c.data_point in PER_SHARE_DPS and abs(shown) > PER_SHARE_CEILING:
        # Matching the filing is not enough: STX's FY2024 10-K tags FY2022 dividends per share as
        # 2,770,000 (a filer scale error). A shown value no reader could believe is wrong.
        return CellCheck(
            c,
            "MISMATCH",
            total,
            f"implausible per-share value {shown} (> {PER_SHARE_CEILING}); "
            + "; ".join(ev),
        )
    same = total == shown if c.parts else abs(total) == abs(shown)
    if not same and dck.split_ratio(c.badge):
        same = dck.prints_as(total, c)  # X236: compared at the filing's precision
    if not part_ok or not same:
        return CellCheck(c, "MISMATCH", total, "; ".join(ev))
    return CellCheck(c, "MATCH" if locator_ok else "LOCATOR", total, "; ".join(ev))


TOTAL_EQUITY_TAGS = (
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    "StockholdersEquity",
)
# Mezzanine (temporary) equity sits between liabilities and stockholders' equity: neither.
# GILD FY2015 (FY2016 10-K R2): assets 51,716 - total equity 19,113 - temporary equity 2 = 32,601.
TEMP_EQUITY_TAGS = (
    "TemporaryEquityCarryingAmountAttributableToParent",
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterest",
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
)
SHARES_ISSUED_TAGS = ("CommonStockSharesIssued",)
TREASURY_SHARES_TAGS = ("TreasuryStockCommonShares", "TreasuryStockShares")
# shares held by an employee benefit trust: issued, not outstanding (Dhairya ruling 2026-11-22, LLY; registry step 4)
TRUST_SHARES_TAG = "CommonStockSharesHeldInEmployeeTrustShares"
DERIVED_TAGS = frozenset(
    {*SHARES_ISSUED_TAGS, *TREASURY_SHARES_TAGS, *TEMP_EQUITY_TAGS, TRUST_SHARES_TAG}
) | frozenset(
    {
        "Assets",
        "LiabilitiesAndStockholdersEquity",
        "MinorityInterest",
        *TOTAL_EQUITY_TAGS,
    }
)


def is_derived(c: Cell) -> bool:
    """A computation the filing does not print: no tag and no parts. A cell whose registry badge says it is printed
    (as_printed, combined:<label>) is never derived, whatever columns it lacks: a text-stated value located by its quote
    is a printed value (MA cash_paid_for_interest FY2025 and DPS FY2020-21, 2026-11-22)."""
    if c.badge and not str(c.badge).startswith("derived:"):
        return False
    return not c.tag and not c.parts


def check_derived(c: Cell, cells: list[Cell], facts: list[Fact]) -> CellCheck:
    """A value the filing does not print, computed from printed lines. Only the identities below
    are checked mechanically; any other derived cell goes to the approver."""
    shown = c.value if c.value is not None else Decimal(0)
    if c.data_point == "total_liabilities":
        at = {
            f.tag: f.value
            for f in facts
            if f.accession == c.accession
            and f.qtrs == 0
            and f.dims == ""
            and c.period_end
            and _days(f.ddate, c.period_end) <= 7
            and f.tag in DERIVED_TAGS
        }
        assets = at.get("Assets", at.get("LiabilitiesAndStockholdersEquity"))
        equity = next((at[t] for t in TOTAL_EQUITY_TAGS if t in at), None)
        if assets is None or equity is None:
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                f"no Assets or total equity fact at {c.period_end} in {c.accession}",
            )
        temp = sum((at[t] for t in TEMP_EQUITY_TAGS if t in at), Decimal(0))
        liab = assets - equity - temp
        ev = f"Assets {assets} - total equity incl. NCI {equity} - temporary equity {temp} ({', '.join(f'{k}={v}' for k, v in sorted(at.items()))})"
        return CellCheck(c, "MATCH" if liab == shown else "MISMATCH", liab, ev)
    if c.data_point in ("basic_eps", "diluted_eps"):
        # Founder approvals 2026-11-17 (doc 02, 93c8d6ba): EPS is never derived.
        return CellCheck(
            c,
            "MISMATCH",
            None,
            "EPS is never derived (founder 2026-11-17): it must be the filing's printed EPS",
        )
    if c.data_point == "shares_outstanding":
        # Founder approvals 2026-11-17 (doc 02, 93c8d6ba): shares issued minus treasury shares,
        # both printed in the same filing at the same date.
        at = {
            f.tag: f.value
            for f in facts
            if f.accession == c.accession
            and f.qtrs == 0
            and f.dims == ""
            and c.period_end
            and _days(f.ddate, c.period_end) <= 7
            and f.tag in DERIVED_TAGS
        }
        # a split-rebased count (X142) is compared as its cited filing printed it
        shown = dck.filed_value(c)
        issued = next((at[t] for t in SHARES_ISSUED_TAGS if t in at), None)
        treasury = next((at[t] for t in TREASURY_SHARES_TAGS if t in at), None)
        if issued is None or treasury is None:
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                f"no shares issued or treasury shares fact at {c.period_end} in {c.accession}",
            )
        if "employee_benefit_trust" in str(c.badge or ""):
            trust = at.get(TRUST_SHARES_TAG)
            if trust is None:
                return CellCheck(
                    c,
                    "NOT_FOUND",
                    None,
                    f"no employee-trust shares fact at {c.period_end} in {c.accession}",
                )
            return CellCheck(
                c,
                "MATCH" if issued - treasury - trust == shown else "MISMATCH",
                issued - treasury - trust,
                f"shares issued {issued} - treasury shares {treasury} - employee trust shares {trust} in {c.accession}",
            )
        return CellCheck(
            c,
            "MATCH" if issued - treasury == shown else "MISMATCH",
            issued - treasury,
            f"shares issued {issued} - treasury shares {treasury} in {c.accession}",
        )
    if c.data_point == "gross_profit":
        same = {
            x.data_point: x.value
            for x in cells
            if x.fiscal_year == c.fiscal_year and x.display == SHOWN
        }
        rev, cor = same.get("revenue"), same.get("cost_of_revenue")
        if rev is None or cor is None:
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                "revenue or cost_of_revenue not shown for this year",
            )
        return CellCheck(
            c,
            "MATCH" if rev - abs(cor) == shown else "MISMATCH",
            rev - abs(cor),
            f"shown revenue {rev} - shown cost_of_revenue {cor}",
        )
    if c.data_point == "other_income_expense_net":
        # registry step: income_before_tax - operating_income + interest_expense - interest_income, all printed in ONE
        # filing (data_points.csv; WMT FY2015 = 24,799 - 27,147 + 2,461 - 113 = 0 in 0000104169-15-000011 R2)
        shown_cells: dict[str, Cell] = {
            x.data_point: x
            for x in cells
            if x.fiscal_year == c.fiscal_year and x.display == SHOWN
        }
        need = (
            "income_before_tax",
            "operating_income",
            "interest_expense",
            "interest_income",
        )
        inputs = [shown_cells.get(k) for k in need]
        got = [x for x in inputs if x is not None and x.value is not None]
        if len(got) != len(need):
            return CellCheck(
                c, "NOT_FOUND", None, f"identity inputs not all shown this year: {need}"
            )
        if any(x.accession != c.accession for x in got):
            return CellCheck(
                c,
                "NOT_FOUND",
                None,
                "identity inputs come from other filings ("
                + ", ".join(
                    f"{k} {x.accession}" for k, x in zip(need, got, strict=True)
                )
                + f"); a derivation uses one filing ({c.accession})",
            )
        pt, oi, ie, ii = (x.value or Decimal(0) for x in got)
        v = pt - oi + abs(ie) - abs(ii)
        return CellCheck(
            c,
            "MATCH" if v == shown else "MISMATCH",
            v,
            f"shown income_before_tax {pt} - operating_income {oi} + interest_expense {abs(ie)} - interest_income "
            f"{abs(ii)}, all in {c.accession}",
        )
    return CellCheck(
        c,
        "NOT_FOUND",
        None,
        "derived cell with no tag, parts or known identity: approver checks by hand",
    )


@dataclass(frozen=True)
class DebtCheck:
    cell: Cell
    result: str  # MATCH | MISMATCH | REVIEW
    perimeter: Decimal
    evidence: str
    settled: dck.Read | None = None  # a debt-census read (apply_finding_reads)


def check_debt(
    c: Cell, facts: list[Fact], calc: list[dck.CalcArc] | None = None
) -> DebtCheck:
    """Rebuild total_debt from the cited filing's own facts at the year end: every undimensioned
    face debt-family fact presented on the balance sheet, plus the lease total from the notes
    unless the face debt tags already include leases or carry the lease lines themselves, or the
    filing's own calculation tree puts the lease inside a face debt line (`calc`: SCHW FY2020
    LongTermDebt 13,632 = SeniorNotes + FinanceLeaseLiability 6 - discounts, 0000316709-21-000012)."""
    acc = c.parts[0].accession if c.parts else c.accession
    at = [
        f
        for f in facts
        if f.accession == acc
        and f.qtrs == 0
        and c.period_end
        and _days(f.ddate, c.period_end) <= 7
    ]
    # Face = presented on the balance-sheet page the cell cites. A debt tag that only appears in a
    # note (JNJ DebtCurrent 7,000 beside face ShortTermBorrowings 7,004) is not a face line.
    bs = {p.r_page for p in c.parts if p.r_page} or ({c.r_page} if c.r_page else set())
    face = {
        f.tag: f.value
        for f in sorted(at, key=lambda f: f.dcml)  # the most precise fact per tag wins
        if f.tag in DEBT_FACE_TAGS and f.dims == "" and (not bs or bs & set(f.reports))
    }
    # Prefer totals over their components when the filing prints both.
    if "DebtCurrent" in face:
        for t in CURRENT_DEBT_COMPONENTS:
            face.pop(t, None)
    if "LongTermDebt" in face and (
        {"LongTermDebtCurrent", "LongTermDebtNoncurrent"} & set(face)
    ):
        face.pop("LongTermDebt")
    if "DebtAndCapitalLeaseObligations" in face and len(face) > 1:
        face = {
            "DebtAndCapitalLeaseObligations": face["DebtAndCapitalLeaseObligations"]
        }
    lease = Decimal(0)
    lease_ev = (
        "leases inside face lines"
        if (set(face) & (LEASE_INCLUSIVE_FACE | LEASE_TAGS))
        else "no lease facts"
    )
    inside = sorted(
        {
            (a.child, a.parent)
            for a in calc or ()
            if a.accession == acc
            and a.parent in face
            and a.child in LEASE_TAGS
            and a.weight > 0
        }
    )
    if inside and not set(face) & (LEASE_INCLUSIVE_FACE | LEASE_TAGS):
        lease_ev = "leases inside face lines by the filing's calc: " + ", ".join(
            f"{ch} in {pa}" for ch, pa in inside
        )
    elif not set(face) & (LEASE_INCLUSIVE_FACE | LEASE_TAGS):
        tot = sorted(
            (
                f
                for f in at
                if f.tag in ("FinanceLeaseLiability", "CapitalLeaseObligations")
                and f.dims == ""
            ),
            key=lambda f: -f.dcml,
        )
        # one fact per (tag, dims), the most precise: a rounded duplicate must not be added twice
        best: dict[tuple[str, str], Fact] = {}
        for f in sorted(at, key=lambda f: f.dcml):
            if f.tag in LEASE_TAGS - {
                "FinanceLeaseLiability",
                "CapitalLeaseObligations",
            }:
                best[(f.tag, f.dims)] = f
        parts = list(best.values())
        if tot:
            lease, lease_ev = (
                tot[0].value,
                f"{tot[0].tag}={tot[0].value} ({','.join(tot[0].reports)})",
            )
        elif parts:
            lease = sum((f.value for f in parts), Decimal(0))
            lease_ev = "; ".join(f"{f.tag}[{f.dims}]={f.value}" for f in parts)
    perim = sum(face.values(), Decimal(0)) + lease
    ev = f"face {dict(sorted(face.items()))}; lease {lease_ev}"
    if c.value is not None and perim == c.value:
        return DebtCheck(c, "MATCH", perim, ev)
    # A face line outside the debt family (custom tag) or a lease location the facts cannot show
    # needs the approver's eye; a perimeter that is strictly larger than the served value is a fail.
    res = "MISMATCH" if c.value is not None and perim > c.value else "REVIEW"
    return DebtCheck(c, res, perim, ev)


# Hide classes doc 02 allows (founder decision 2026-11-16 and "Display rules under the
# 2026-11-16 founder decision", main 2bc5a106): a line never presented, a line reported only
# combined, a pre-filing year, an allowlisted absence. A hide whose reason is anything else (an
# unmapped era, an unverified reason) is a pipeline gap shown as a hide, and fails.
HIDE_REASONS = frozenset(
    {"structural_not_presented", "line_presented_combined", "only_after_tax_disclosed"}
)
ONLY_COMBINED = "line_presented_combined"


HC_STRUCTURAL = "structural_not_presented"
HC_PRE_FILING = "pre_filing"
HC_VERIFIED_ABSENT = "verified_absent"
# ruling 2026-11-21 (Dhairya): sbc disclosed only after tax is never served as sbc. Like only-combined, the pure
# (pre-tax) line is not printed; a hidden year of this class passes the same printed-line test on the row's own line.
HC_AFTER_TAX = "only_after_tax_disclosed"
# ruling 2026-12-25 (Dhairya, V1 is USD only): the monetary cells of a company reporting in another currency are not served.
# The ONE definition of the name is common/reporting_currency.NON_USD_REASON; the reporting currency is read from the filing's
# units there, so this check cannot judge it (check_hidden_rows reports the class as INFO).
HC_NON_USD = NON_USD_REASON
HIDE_CLASSES = frozenset(
    {
        HC_STRUCTURAL,
        ONLY_COMBINED,
        HC_PRE_FILING,
        HC_VERIFIED_ABSENT,
        HC_AFTER_TAX,
        HC_NON_USD,
    }
)
# hide classes whose hidden year inside the filing window is judged by the printed-line test, not the allowlist
LINE_NOT_PURE = frozenset({ONLY_COMBINED, HC_AFTER_TAX})

# Founder decision 2026-12-25 (doc 02, "open the 192 hides"): a "searched every filing, found nothing" sentence cannot be
# verified, so it hides nothing. A verified_absent year inside the filing window needs the VERIFIED_ABSENT_HIDE allowlist.


def line_tested_hide(c: Cell) -> bool:
    """A hidden year inside the filing window that is judged by the printed-line test: an allowlisted data point or
    a not-pure line (only combined, only after tax)."""
    return c.data_point in HIDE_YEAR_ALLOWLIST or c.hide_basis in LINE_NOT_PURE


def _hide_fail(c: Cell, why: str) -> Finding:
    return Finding("hide_reason", *c.key, "FAIL", why)


def check_hide_reasons(cells: list[Cell]) -> list[Finding]:
    """Each hide must name a doc 02 hide class. With a hide_class column (main 532fc006) that is
    the class, exactly one of HIDE_CLASSES, and the class must fit the cell; reason_code is evidence only.
    Without it, the legacy reason_code is judged. Whether the class is TRUE is proved elsewhere:
    check_hidden_rows (facts), check_hidden_years (pre-filing, printed lines)."""
    out = []
    for c in cells:
        if c.display not in (HIDDEN_ROW, HIDDEN_YEAR):
            continue
        if c.hide_class is not None:
            hc = c.hide_class
            if hc not in HIDE_CLASSES:
                out.append(
                    _hide_fail(
                        c,
                        f"hide_class {hc or '(none)'!r} is not one of the doc 02 classes",
                    )
                )
            elif hc == HC_PRE_FILING and c.display != HIDDEN_YEAR:
                out.append(
                    _hide_fail(c, "pre_filing applies to a year, not a whole row")
                )
            elif hc == HC_VERIFIED_ABSENT and c.display != HIDDEN_YEAR:
                # doc 02 rule 1 defines it for a year inside the filing window; a row hidden in
                # every year is structural_not_presented (JNJ 2026-11-16 passed this misfit)
                out.append(
                    _hide_fail(
                        c,
                        "verified_absent applies to a year, not a whole row (that is structural_not_presented)",
                    )
                )
            elif hc == HC_VERIFIED_ABSENT and c.data_point not in HIDE_YEAR_ALLOWLIST:
                out.append(
                    _hide_fail(
                        c,
                        f"verified_absent, but {c.data_point} is not on the VERIFIED_ABSENT_HIDE allowlist "
                        "(a search sentence is not evidence, doc 02 2026-12-25)",
                    )
                )
            continue
        if c.reason_code is None:
            continue
        if c.display == HIDDEN_YEAR and c.reason_code in (
            "",
            "pre_filing",
            "before_first_10k",
        ):
            continue  # a pre-filing year needs no line reason; check_hidden_years proves it
        if c.reason_code not in HIDE_REASONS:
            out.append(
                _hide_fail(
                    c,
                    f"hidden with reason {c.reason_code or '(none)'!r}, which is not a doc 02 hide class "
                    "(never presented, only combined, pre-filing year, allowlisted absence)",
                )
            )
    return out


_INCLUDED_IN_RE = re.compile(r"\bincluded_in:([a-z_]+)")


def included_in_shown(c: Cell, cells: list[Cell]) -> str:
    """The data point whose SHOWN cell of the same fiscal year holds this hidden cell's amount, or ''. Resolver .92 X130 (Dhairya
    2026-11-22): one printed line serves the data point its label names first; the other cell is hidden as reported only combined
    with the evidence 'reported only combined: <tag> included_in:<first>'. Its line IS printed (inside the shown cell), so the
    printed-line and reported-fact tests do not apply; the cell is valid only while <first> is shown for that year."""
    if c.hide_basis != "line_presented_combined":
        return ""
    m = _INCLUDED_IN_RE.search(c.evidence or "")
    if not m:
        return ""
    dp = m.group(1)
    return (
        dp
        if any(
            x.data_point == dp
            and x.fiscal_year == c.fiscal_year
            and x.display == SHOWN
            and x.value is not None
            for x in cells
        )
        else ""
    )


def check_hidden_rows(cells: list[Cell], company_facts: list[Fact]) -> list[Finding]:
    """A hidden row fails when the company presents a fact of the row's family for one of the
    display years: undimensioned, on a rendered page (a fact no page shows is not reported to a
    reader), annual for a duration row, dated at a fiscal year end in the coverage."""
    out = []
    year_ends = sorted({c.period_end for c in cells if c.period_end})
    hidden = sorted({c.data_point for c in cells if c.display == HIDDEN_ROW})
    for dp in hidden:
        rowc = [c for c in cells if c.data_point == dp and c.display == HIDDEN_ROW]
        if rowc and all(c.hide_class == HC_NON_USD for c in rowc):
            out.append(
                Finding(
                    "hidden_row",
                    dp,
                    "*",
                    "INFO",
                    f"{HC_NON_USD}: the company reports in another currency, V1 serves USD only (no fact test applies)",
                )
            )
            continue
        inc = {included_in_shown(c, cells) for c in rowc}
        if rowc and "" not in inc:
            out.append(
                Finding(
                    "hidden_row",
                    dp,
                    "*",
                    "INFO",
                    f"every year is included in the shown {', '.join(sorted(inc))} line (X130, included_in)",
                )
            )
            continue
        fam = set(HIDE_FAMILY.get(dp, ()))
        if not fam:
            out.append(
                Finding(
                    "hidden_row",
                    dp,
                    "*",
                    "REVIEW",
                    "no tag family on file for this data point: approver checks the filings by hand",
                )
            )
            continue
        hits = [
            f
            for f in company_facts
            if f.tag in fam
            and f.dims == ""
            and f.reports
            and f.qtrs == (0 if dp in INSTANT_DPS else 4)
            and any(_days(f.ddate, y) <= 7 for y in year_ends)
        ]
        if hits:
            ex = sorted(hits, key=lambda f: f.ddate)[-3:]
            out.append(
                Finding(
                    "hidden_row",
                    dp,
                    "*",
                    "FAIL",
                    f"reported: {len(hits)} undimensioned fact(s), e.g. "
                    + "; ".join(
                        f"{f.tag}={f.value}@{f.accession} {f.ddate} {','.join(f.reports)}"
                        for f in ex
                    ),
                )
            )
        else:
            out.append(
                Finding(
                    "hidden_row",
                    dp,
                    "*",
                    "INFO",
                    f"no presented, undimensioned, annual {sorted(fam)} fact at a display-year end in any periodic filing",
                )
            )
    return out


# Doc 02, "Display rules under the 2026-11-16 founder decision" (main 2bc5a106), rule 1
# (VERIFIED_ABSENT_HIDE): for these data points a HIDDEN_YEAR is also valid inside the filing
# window when no periodic filing that presents the period prints the row's line (a dash counts as
# printed). Rule 2: a year hidden as reported only combined passes the same printed-line test on
# the row's own (pure) line. Every other hidden year must be a pre-filing year (rule 4).
HIDE_YEAR_ALLOWLIST = frozenset(
    {
        "operating_income",
        "shares_outstanding",
        "share_buybacks",
        "dividends_paid",
        "gross_profit",
        "total_debt",
        "current_assets",
        "current_liabilities",
    }
)
YEAR_HIDE_FAMILY: dict[str, frozenset[str]] = {
    "total_debt": DEBT_FACE_TAGS,
    "current_assets": frozenset({"AssetsCurrent"}),
    "current_liabilities": frozenset({"LiabilitiesCurrent"}),
}


def _year_end(entry: str) -> tuple[str, int | None]:
    """'2019-12-31|4' -> ('2019-12-31', 4); a bare date (older bundles) matches either kind."""
    d, _, q = entry.partition("|")
    return d, (int(q) if q else None)


def own_line_tags(
    part_tags: Iterable[str], tag_tags: Iterable[str] = ()
) -> frozenset[str]:
    """The tags of a shown cell's OWN line, the one definition the approver (row_tags) and the hide audit (rule 4)
    share: the cell's single tag, or its parts when every part is the same tag (class members of one line). A cell
    whose parts name two or more tags is a derived value: its parts are other lines (revenue under gross profit, net
    interest under interest expense, issued and treasury under shares outstanding), and a filing that prints one of
    them does not print the row (rule own_line_only, 2026-12-22). Pure."""
    parts = {t for t in part_tags if t}
    if len(parts) >= 2:
        return frozenset()
    return frozenset(parts or {t for t in tag_tags if t})


def row_tags(cells: list[Cell], dp: str) -> frozenset[str]:
    """The tags that print this row: its tag family plus the own-line tag of every shown cell (own_line_tags)."""
    tags = set(HIDE_FAMILY.get(dp, ())) | set(YEAR_HIDE_FAMILY.get(dp, ()))
    for c in cells:
        if c.data_point == dp and c.display == SHOWN:
            tags |= own_line_tags(t.tag for t in terms(c))
    return frozenset(tags)


def check_hidden_years(
    cells: list[Cell],
    year_ends: dict[str, list[str]],
    lines: dict[str, set[str]] | None = None,
) -> list[Finding]:
    out = []
    lines = lines or {}
    for c in cells:
        if c.display != HIDDEN_YEAR or not c.period_end:
            continue
        want = 0 if c.data_point in INSTANT_DPS else 4
        presenting = sorted(
            acc
            for acc, ends in year_ends.items()
            if any(
                _days(d, c.period_end) <= 7 and q in (None, want)
                for d, q in map(_year_end, ends)
            )
        )
        if not presenting:
            continue  # a pre-filing year: no periodic filing presents it
        inc = included_in_shown(c, cells)
        if inc:
            out.append(
                Finding(
                    "hidden_year",
                    *c.key,
                    "INFO",
                    f"included in the shown {inc} cell of the year (X130, included_in)",
                )
            )
            continue
        if not line_tested_hide(c):
            out.append(
                Finding(
                    "hidden_year",
                    *c.key,
                    "FAIL",
                    f"periodic filing {presenting[0]} presents {c.period_end} (own or comparative column): not a pre-filing year, "
                    f"and {c.data_point} is neither on the hide allowlist nor hidden as reported only combined",
                )
            )
            continue
        tags = row_tags(cells, c.data_point)
        printed = [acc for acc in presenting if lines.get(acc, set()) & tags]
        if printed:
            out.append(
                Finding(
                    "hidden_year",
                    *c.key,
                    "FAIL",
                    f"{printed[0]} presents {c.period_end} and prints the line ({', '.join(sorted(lines[printed[0]] & tags))}); "
                    "a printed value or dash must be shown",
                )
            )
        else:
            out.append(
                Finding(
                    "hidden_year",
                    *c.key,
                    "INFO",
                    f"{'only combined' if c.hide_basis == ONLY_COMBINED else 'only after tax' if c.hide_basis == HC_AFTER_TAX else 'allowlisted'}: {len(presenting)} periodic filing(s) present {c.period_end}, none prints a {c.data_point} line",
                )
            )
    return out


def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """Exact one-sided upper bound: the p with P(X <= k | n, p) = alpha. The CDF is summed in log space: comb(n, i)
    as an integer does not fit a float at large n (240 errors in 14,002 cells raised OverflowError)."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(100):
        p = (lo + hi) / 2
        step = math.log(p) - math.log1p(-p)
        term = n * math.log1p(-p)  # log P(X = 0)
        terms = [term]
        for i in range(k):
            term += math.log((n - i) / (i + 1)) + step
            terms.append(term)
        top = max(terms)
        log_cdf = top + math.log(math.fsum(math.exp(t - top) for t in terms))
        lo, hi = (p, hi) if log_cdf > math.log(alpha) else (lo, p)
    return hi


# ---------------------------------------------------------------- run and verdict
@dataclass
class Run:
    ticker: str
    coverage_path: str
    coverage_sha256: str
    seed: str
    counts: dict[str, int]
    gate: list[Finding] = field(default_factory=list)
    shown: list[CellCheck] = field(default_factory=list)
    debt: list[DebtCheck] = field(default_factory=list)
    hides: list[Finding] = field(default_factory=list)
    # INFO records that never judge a cell or the verdict (X256's dropped parts); printed in the report and the cell detail
    notes: list[Finding] = field(default_factory=list)
    cells: list[Cell] = field(default_factory=list)  # every cell of the coverage file
    derived: list[CellCheck] = field(
        default_factory=list
    )  # census of undrawn derived cells
    strata: dict[str, tuple[int, int]] = field(
        default_factory=dict
    )  # stratum -> (pool cells, drawn)
    mechanical: bool = False  # census checks only, no draw: never a certificate
    # automated draw checker (draw_check): one AutoCheck per drawn cell, None when the source has no filing read
    auto: list[dck.AutoCheck] | None = None
    reads: dict[tuple[str, str], dck.Read] = field(default_factory=dict)
    audit: dict | None = (
        None  # draw_check.audit_agreement of the checker's 5% audit sample, when read
    )
    # identity web (proof/identity_web, 2026-11-22): every identity x fiscal year over the shown cells; None when the
    # source has no identity read
    web: list | None = None
    # three-source agreement (draw_check.three_source) per drawn cell; None when not run (no source store)
    three: list[dck.SourceCheck] | None = None
    # a re-certification of a partly withdrawn company: the coverage sha of the certificate it replaces
    previous_coverage_sha256: str | None = None

    @property
    def pending_reads(self) -> list[dck.AutoCheck]:
        """Drawn cells the machine did not settle (NEEDS_READ, AUTO_MISMATCH) and no person or agent has read yet."""
        return [
            a
            for a in self.auto or ()
            if a.outcome != dck.AUTO_MATCH and a.key not in self.reads
        ]

    @property
    def read_wrong(self) -> list[dck.Read]:
        """Filing reads that found a drawn cell wrong."""
        drawn = {a.key for a in self.auto or ()}
        return [
            r for k, r in self.reads.items() if k in drawn and r.verdict == "MISMATCH"
        ]

    def settled_by_read(self, s: "CellCheck") -> bool:
        """A drawn text-stated cell (untagged, no parts: check_cell can only say LOCATOR) is settled by the filing read
        the draw checker sent it to (NEEDS_READ), when that read is a MATCH with reader and evidence (BMY
        accounts_receivable 2026-11-28: read MATCH, yet the company stayed REVIEW forever). A tagged cell's LOCATOR
        (value found, page differs) and every NOT_FOUND stay for the approver."""
        if s.result != "LOCATOR" or s.cell.tag or s.cell.parts:
            return False
        routed = {a.key for a in self.auto or () if a.outcome == dck.NEEDS_READ}
        r = self.reads.get(s.cell.key)
        return s.cell.key in routed and r is not None and r.verdict == "MATCH"

    @property
    def errors(self) -> int:
        wrong = {s.cell.key for s in self.shown if s.result == "MISMATCH"}
        return len(wrong | {(r.data_point, r.fiscal_year) for r in self.read_wrong})

    @property
    def verdict(self) -> str:
        if any(f.severity == "FAIL" for f in self.gate + self.hides):
            return "FAIL"
        if (
            self.errors
            or any(d.result == "MISMATCH" for d in self.debt)
            or any(d.result == "MISMATCH" for d in self.derived)
        ):
            return "FAIL"
        if (
            any(
                s.result in ("LOCATOR", "NOT_FOUND") and not self.settled_by_read(s)
                for s in self.shown
            )
            or self.pending_reads
            or any(d.result == "REVIEW" and d.settled is None for d in self.debt)
            or any(
                d.result in ("LOCATOR", "NOT_FOUND") and d.settled is None
                for d in self.derived
            )
            # every REVIEW finding of every finding list (gate holds the restate check, badges and the source
            # controls; hides the hide checks): PFE 2026-12-06 printed PASS over 6 REVIEW restate findings in gate.
            # A REVIEW a MATCH filing read settled (apply_finding_reads) no longer holds the company.
            or any(
                f.severity == "REVIEW" and f.settled is None
                for f in self.gate + self.hides
            )
        ):
            return "REVIEW"
        return "PASS"


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass(frozen=True)
class Plan:
    cells: list[Cell]
    sha: str
    seed: str
    sample: list[Cell]
    debt: list[Cell]
    family_tags: frozenset[str]
    strata: dict[str, tuple[int, int]] = field(default_factory=dict)
    # changed cells of a partly withdrawn company, checked one by one on top of the draw
    census: list[Cell] = field(default_factory=list)

    @property
    def debt_acc(self) -> set[str]:
        return {(c.parts[0].accession if c.parts else c.accession) for c in self.debt}


def plan(
    ticker: str,
    coverage: Path,
    seed: str | None = None,
    n: int = DRAW_SIZE,
    census: frozenset[tuple[str, str]] = frozenset(),
) -> Plan:
    """Everything the checks will read, decided from the coverage file alone (so an offline bundle
    and a live run look at exactly the same cells). n = 0 plans a mechanical re-check (no draw)."""
    cells = read_coverage(coverage)
    sha = sha256(coverage)
    seed = seed or f"{ticker}-{sha[:12]}"
    debt = [c for c in cells if c.display == SHOWN and c.data_point == "total_debt"]
    fam = frozenset(
        t
        for dp in {c.data_point for c in cells if c.display == HIDDEN_ROW}
        for t in HIDE_FAMILY.get(dp, ())
    )
    sample = draw(cells, seed, n)
    drawn = {c.key for c in sample}
    must = [
        c
        for c in cells
        if c.key in census
        and c.key not in drawn
        and c.display == SHOWN
        and c.data_point != "total_debt"  # its own census
    ]
    return Plan(cells, sha, seed, sample, debt, fam, strata(cells, n), must)


def auto_check(sample: list[Cell], source) -> list[dck.AutoCheck] | None:
    """The automated draw checker over the drawn cells: its own read of the cited filings, never the export's tag or
    canonical_fact (draw_check docstring). None when the source cannot read filings (an old evidence bundle)."""
    read = getattr(source, "filing_facts", None)
    if read is None or not sample:
        return None if read is None else []
    got = read(*dck.needs(sample))
    if got is None:
        return None
    if not got[0]:
        # Positive control: a drawn filing always carries facts at its own period ends. None means the read or its
        # filters are broken, and every cell would look NEEDS_READ: refuse instead.
        raise SourceBroken(
            "draw checker read no facts for the drawn filings: source broken"
        )
    checks = dck.check_draw(sample, *got, dck.read_calc(source, dck.needs(sample)[0]))
    return period_reads(sample, checks, source)


def period_reads(
    sample: list[Cell], checks: list[dck.AutoCheck], source
) -> list[dck.AutoCheck]:
    """Quarters derived by subtraction get one more read (the earlier 10-Qs' YTD figures, every face line). A match
    needs the subtraction exact on the faces with no sibling line left out (draw_check.period_subtraction): agreeing
    with the proof's stated inputs alone is not enough (AR capex, CIEN D&A), so such a match without that
    confirmation is NEEDS_READ, and so is every one when the source cannot read the earlier filings."""
    read = getattr(source, "ytd_reads", None)
    todo = [
        i
        for i, (c, a) in enumerate(zip(sample, checks, strict=True))
        if (
            (a.outcome == dck.NEEDS_READ and c.badge in dck.PERIOD_BADGES)
            or (a.outcome == dck.AUTO_MATCH and c.derived_quarter)
        )
        and c.accession
        and dck.family_tags(c.data_point)
    ]
    out = list(checks)
    found: dict[int, dck.AutoCheck] = {}
    if read is not None and todo:
        facts, lines, priors = read({sample[i].accession for i in todo})
        fl = dck.Filing(facts, lines)
        for i in todo:
            r = dck.period_subtraction(
                sample[i], fl, priors.get(sample[i].accession, set())
            )
            if r is not None:
                found[i] = r
    for i, (c, a) in enumerate(zip(sample, checks, strict=True)):
        if i in found:
            out[i] = found[i]
        elif a.outcome == dck.AUTO_MATCH and c.derived_quarter:
            out[i] = dck.to_read(
                a, "the subtraction is not confirmed on the filing faces"
            )
    return out


class SourceBroken(RuntimeError):
    pass


def identity_web_check(
    cells: list[Cell], cik: str, source
) -> tuple[list, dict[tuple[str, str], dck.AutoCheck]] | None:
    """The identity web (proof/identity_web.identity_web) over every SHOWN member cell of the export: each member's
    support is the draw checker's census outcome against its cited filing (one Filing per accession) and its proof
    verdict; the operands come from the company's own filings (source.identity_facts). Returns (results, census) or
    None when the source cannot read the operands or the filings."""
    from scrooner_pipeline.proof import identity_web as idw

    read, filing = (
        getattr(source, "identity_facts", None),
        getattr(source, "filing_facts", None),
    )
    if read is None or filing is None:
        return None
    members = [
        c
        for c in cells
        if c.display == SHOWN
        and c.data_point in idw.WEB_MEMBER_DPS
        and c.value is not None
    ]
    if not members:
        return [], {}
    wf = read(cik, idw.web_tags(members))
    got = filing(*dck.needs(members))
    if wf is None or got is None:
        return None
    facts, lines = got
    calc = dck.read_calc(source, dck.needs(members)[0])
    by_acc: dict[str, list[Cell]] = defaultdict(list)
    for c in members:
        by_acc[c.accession].append(c)
    checked: list[Cell] = []
    checks: list[dck.AutoCheck] = []
    for acc, cs in by_acc.items():
        accs = {acc} | {p.accession for c in cs for p in c.parts}
        fl_f = [f for f in facts if f.accession in accs]
        fl_l = [ln for ln in lines if ln.accession in accs]
        fl_c = [a for a in calc if a.accession in accs]
        checked += cs
        checks += dck.check_draw(cs, fl_f, fl_l, fl_c)
    census = {a.key: a for a in period_reads(checked, checks, source)}
    auto = {k: a.outcome for k, a in census.items()}
    proof = {c.key: c.proof for c in members}
    return idw.identity_web(members, wf, auto, proof), census


def certify(
    ticker: str,
    cik: str,
    coverage: Path,
    source: FactSource,
    seed: str | None = None,
    mechanical: bool = False,
    reads: dict[tuple[str, str], dck.Read] | None = None,
    store: dck.SourceStore | None = None,
    sample: list[Cell] | None = None,
    finding_reads: dict[tuple[str, str, str], dck.Read] | None = None,
    strict_reads: bool = True,
    census: frozenset[tuple[str, str]] = frozenset(),
    previous_coverage_sha256: str | None = None,
) -> Run:
    """Run every check (_certify), then settle census REVIEW findings with the approver's finding reads
    (draw_check.load_finding_reads; apply_finding_reads)."""
    run = _certify(
        ticker, cik, coverage, source, seed, mechanical, reads, store, sample, census
    )
    run.previous_coverage_sha256 = previous_coverage_sha256
    return apply_finding_reads(run, finding_reads or {}, strict_reads)


def _read_note(r: dck.Read) -> str:
    return f"filing read {r.verdict} ({r.check}, {r.reader}): {r.evidence}"


def cell_fingerprint(c: Cell) -> tuple[str, str, str, str]:
    """The content a filing read is about: (value, accession, period end, tag; the part tags joined by '+' for a summed
    cell). The reads file carries it as cell_value, cell_accession, cell_period, cell_tag (draw_check.CELL_COLS)."""
    v = "" if c.value is None else format(c.value.normalize(), "f")
    return (
        v,
        c.accession,
        c.period_end,
        c.tag or "+".join(p.tag for p in c.parts),
    )


def read_names_cell(r: dck.Read, c: Cell | None) -> bool:
    """True when the read is not content-keyed (legacy: the file's coverage sha is the key) or its fingerprint equals the
    current cell's content (value compared as a number, the rest exactly). A content-keyed read of a cell whose value,
    accession, period or tag changed is stale: it does not settle the new cell."""
    if not r.cell:
        return True
    if c is None:
        return False
    try:
        same = Decimal(r.cell[0].replace(",", "")) == (
            c.value if c.value is not None else Decimal("NaN")
        )
    except ArithmeticError:
        return False
    return same and r.cell[1:] == cell_fingerprint(c)[1:]


def apply_finding_reads(
    run: Run, reads: dict[tuple[str, str, str], dck.Read], strict: bool = True
) -> Run:
    """Each finding read (reads file check != drawn) settles exactly the one open census finding with its check and
    key: restate (a REVIEW restate finding in gate), hidden_row / hidden_year (a REVIEW hide finding; a hidden_row
    key's fiscal_year is '*'), debt (a REVIEW total_debt census year), derived (a LOCATOR/NOT_FOUND derived-census
    cell). MATCH keeps the finding and marks it read-settled (the verdict no longer holds on it); MISMATCH turns it
    into FAIL (a MISMATCH census cell). A read that matches no open finding raises: a typo must fail loudly, never
    certify silently (approver proposal 2026-12-21: PFE share_buybacks FY2023-24, shares_outstanding FY2025).

    A content-keyed read (dck.Read.cell) settles the finding only while the current cell has that content (value,
    accession, period, tag); a changed cell leaves the finding open and the read is reported stale in its detail.
    strict=False (the weekly re-check, which loads every read of a company across coverage shas) lets a read whose
    finding no longer exists go unused instead of raising: the cell is now clean or no longer shown."""
    used: set[tuple[str, str, str]] = set()
    stale: list[tuple[str, str, str]] = []
    by_key = {c.key: c for c in run.cells}

    def take(chk: str, key: tuple[str, str]) -> dck.Read | None:
        r = reads.get((chk, *key))
        if r is not None:
            used.add((chk, *key))
            if not read_names_cell(r, by_key.get(key)):
                stale.append((chk, *key))
                return None
        return r

    def settle_finding(f: Finding) -> Finding:
        r = take(f.check, (f.data_point, f.fiscal_year))
        if r is None:
            return f
        if r.verdict == "MATCH":
            return replace(f, settled=r)
        return replace(
            f, severity="FAIL", settled=r, detail=f"{_read_note(r)}; was: {f.detail}"
        )

    run.gate = [
        settle_finding(f) if f.check == "restate" and f.severity == "REVIEW" else f
        for f in run.gate
    ]
    run.hides = [
        settle_finding(f)
        if f.check in ("hidden_row", "hidden_year") and f.severity == "REVIEW"
        else f
        for f in run.hides
    ]
    debt = []
    for d in run.debt:
        r = take("debt", d.cell.key) if d.result == "REVIEW" else None
        if r is not None:
            d = replace(
                d,
                settled=r,
                result=d.result if r.verdict == "MATCH" else "MISMATCH",
                evidence=f"{_read_note(r)}; was: {d.evidence}",
            )
        debt.append(d)
    run.debt = debt
    derived = []
    for c in run.derived:
        r = (
            take("derived", c.cell.key)
            if c.result in ("LOCATOR", "NOT_FOUND")
            else None
        )
        if r is not None:
            c = replace(
                c,
                settled=r,
                result=c.result if r.verdict == "MATCH" else "MISMATCH",
                evidence=f"{_read_note(r)}; was {c.result}: {c.evidence}",
            )
        derived.append(c)
    run.derived = derived
    for chk, dp, fy in stale:
        note = f"stale filing read ignored: the cell no longer has the content that was read ({chk} {dp} {fy})"
        for lst in (run.gate, run.hides):
            for i, f in enumerate(lst):
                if (f.check, f.data_point, f.fiscal_year) == (
                    chk,
                    dp,
                    fy,
                ) and note not in f.detail:
                    lst[i] = replace(f, detail=f"{f.detail}; {note}")
    orphans = sorted(set(reads) - used) if strict else []
    if orphans:
        raise ValueError(
            f"{run.ticker}: {len(orphans)} finding read(s) match no open REVIEW finding of that check, first "
            f"{' '.join(orphans[0])} (check, data_point and fiscal_year must name the finding exactly)"
        )
    return run


def _certify(
    ticker: str,
    cik: str,
    coverage: Path,
    source: FactSource,
    seed: str | None = None,
    mechanical: bool = False,
    reads: dict[tuple[str, str], dck.Read] | None = None,
    store: dck.SourceStore | None = None,
    sample: list[Cell] | None = None,
    census: frozenset[tuple[str, str]] = frozenset(),
) -> Run:
    """mechanical=True: every census check, no draw (a re-check of a certified export or the flow
    gate). Its verdict says whether the mechanical checks pass; it is never a certificate.
    reads: filing reads (draw_check.load_reads) for the drawn cells the automated checker sent to a read.
    store: companyfacts and R pages (draw_check.SourceStore): every drawn cell also gets its three-source agreement.
    sample: this company's cells of a cohort draw (cohort_cert.draw_cohort) in place of the per-company draw; every
    census check runs as usual. Its Run is a cohort input, never a per-company certificate."""
    p = plan(
        ticker,
        coverage,
        seed,
        0 if mechanical or sample is not None else DRAW_SIZE,
        census,
    )
    if sample is not None:
        own = {c.key: c for c in p.cells}
        if any(own.get(c.key) != c for c in sample):
            raise ValueError(
                f"{ticker}: a cohort-drawn cell is not a cell of {coverage}"
            )
        p = replace(p, sample=list(sample), strata={})
    counts: dict[str, int] = defaultdict(int)
    for c in p.cells:
        counts[c.display] += 1
    run = Run(ticker, str(coverage), p.sha, p.seed, dict(counts), gate=gate(p.cells))
    run.cells = p.cells
    run.strata = p.strata
    run.mechanical = mechanical
    annual = [c for c in p.cells if not c.grain]
    run.hides += check_hide_reasons(annual)
    if hasattr(source, "restate_prints"):
        restated = restate_findings(
            [
                (
                    c.data_point,
                    c.fiscal_year,
                    c.period_end,
                    c.qtrs,
                    c.accession,
                    [(t.tag, t.dims, t.sign) for t in terms(c)],
                    # a split-rebased count (X142) is compared as its cited filing printed it
                    dck.filed_value(c) if dck.split_ratio(c.badge) else c.value,
                )
                for c in p.cells
                if c.display == SHOWN and (c.tag or c.parts) and not c.derived_quarter
            ],
            source,
        )
        run.gate += [f for f in restated if f.severity != "INFO"]
        run.notes += [f for f in restated if f.severity == "INFO"]
    run.gate += check_badges(p.cells)
    need_tags = (
        {t.tag for c in p.sample for t in terms(c)}
        | {t.tag for c in p.cells if has_value_badge(c) for t in terms(c) if t.tag}
        | DEBT_FACE_TAGS
        | LEASE_TAGS
        | DERIVED_TAGS
        | {t.tag for c in p.census for t in terms(c)}
    )
    sampled = {c.key for c in p.sample}
    derived_census = [
        c
        for c in p.cells
        if c.display == SHOWN
        and (is_derived(c) or has_value_badge(c) or c.key in census)
        and c.key not in sampled
        and c.data_point != "total_debt"
    ]
    need_acc = (
        {t.accession for c in p.sample for t in terms(c)}
        | p.debt_acc
        | {c.accession for c in derived_census}
    )
    facts = source.facts(need_acc, need_tags)
    if (p.sample or p.debt or derived_census) and not facts:
        # Positive control: the drawn filings always carry facts. None at all means the source
        # or its filters are broken (2026-11-16: a coreg filter matched nothing), never a pass.
        run.gate.append(
            Finding(
                "gate",
                "*",
                "*",
                "FAIL",
                "fact source returned no facts for the drawn filings: source broken",
            )
        )
    _acc = need_acc | {t.accession for c in p.cells for t in terms(c)}
    face = source.face_pages(_acc) if hasattr(source, "face_pages") else None
    rpages = source.report_pages(_acc) if hasattr(source, "report_pages") else None
    run.shown = [
        check_derived(c, p.cells, facts)
        if is_derived(c)
        else check_cell(c, facts, face, rpages)
        for c in p.sample
    ]
    debt_acc = {c.parts[0].accession if c.parts else c.accession for c in p.debt}
    debt_calc = dck.read_calc(source, {a for a in debt_acc if a})
    run.debt = [check_debt(c, facts, debt_calc) for c in p.debt]
    run.reads = dict(reads or {})
    try:
        run.auto = auto_check(p.sample, source)
    except SourceBroken as e:
        run.auto = None
        run.gate.append(Finding("gate", "*", "*", "FAIL", str(e)))
    got_web = identity_web_check(annual, cik, source)
    if got_web is not None:
        from scrooner_pipeline.proof import identity_web as idw

        run.web = got_web[0]
        if run.auto:
            # a drawn cell an exact identity corroborates (every other member matched its filing fact) is settled
            run.auto = dck.corroborate(run.auto, idw.web_corroborated(run.web))
    if store is not None and run.auto is not None and p.sample:
        got = getattr(source, "filing_facts")(*dck.needs(p.sample))
        run.three = dck.three_source(p.sample, run.auto, *got, store, cik)
    # Census, not sample: every derived cell is checked against its identity (founder 2026-11-17
    # allows derived instants; each one is a computation the filing does not print).
    run.derived = [
        check_derived(c, p.cells, facts)
        if is_derived(c)
        else check_cell(c, facts, face, rpages)
        for c in derived_census
    ]
    year_ends = source.periodic_year_ends(cik)
    if not year_ends:
        # A wrong CIK would make every hide look evidenced: refuse instead.
        run.gate.append(
            Finding(
                "gate",
                "*",
                "*",
                "FAIL",
                f"no periodic filing for CIK {cik} in fsn.*: wrong CIK or company not loaded",
            )
        )
        return run
    company = source.company_facts(cik, p.family_tags | {CONTROL_TAG})
    if not any(f.tag == CONTROL_TAG for f in company):
        # Positive control for the hide checks: without it an empty result would read as
        # "never reported" for every hidden row.
        run.gate.append(
            Finding(
                "gate",
                "*",
                "*",
                "FAIL",
                f"company fact query returned no {CONTROL_TAG} control fact: source broken",
            )
        )
        return run
    run.hides += check_hidden_rows(annual, [f for f in company if f.tag != CONTROL_TAG])
    if counts.get(HIDDEN_YEAR):
        allow = {
            c.data_point
            for c in annual
            if c.display == HIDDEN_YEAR and line_tested_hide(c)
        }
        lines: dict[str, set[str]] = {}
        if allow:
            tags = frozenset().union(*(row_tags(annual, dp) for dp in allow)) | {
                CONTROL_TAG
            }
            lines = source.presented_lines(cik, tags)
            if not any(CONTROL_TAG in t for t in lines.values()):
                # Positive control: every periodic filing presents an Assets line.
                run.gate.append(
                    Finding(
                        "gate",
                        "*",
                        "*",
                        "FAIL",
                        f"presented-lines query returned no {CONTROL_TAG} line: source broken",
                    )
                )
                return run
        run.hides += check_hidden_years(annual, year_ends, lines)
    return run


def _lit(v: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_/\-]*", v):
        raise ValueError(f"refusing to inline {v!r}")
    return "'" + v + "'"


def bundle_sql(cik: str, p: Plan, per_tag: int = 3) -> str:
    """One read-only SELECT that returns the evidence bundle as JSON, for running where only a SQL
    console reaches the database. Narrowed to the exact (filing, tag, year end) of each check, so
    the bundle stays small; hidden-row evidence keeps the latest `per_tag` facts of each tag."""
    want = sorted(
        {
            (t.accession, t.tag, c.period_end)
            for c in (*p.sample, *p.census)
            for t in terms(c)
            if c.period_end
        }
    )
    want += sorted(
        {
            (a, "", c.period_end)
            for c in p.debt
            for a in [c.parts[0].accession if c.parts else c.accession]
        }
    )
    debt_tags = ",".join(_lit(t) for t in sorted(DEBT_FACE_TAGS | LEASE_TAGS))
    vals = (
        ",".join(f"({_lit(a)},{_lit(t)},date {_lit(d)})" for a, t, d in want)
        or "(null,null,null)"
    )
    fam = ",".join(_lit(t) for t in sorted(p.family_tags | {CONTROL_TAG}))
    forms = ",".join(_lit(f) for f in PERIODIC_FORMS)
    return f"""set statement_timeout = '30s';
with want(acc, tag, pe) as (values {vals}),
fact as (
  select f.accession, t.tag, v.ddate, v.qtrs, d.segments, v.value, v.filing_id, v.tag_id, v.dcml
  from want w join fsn.filing f on f.accession = w.acc
  join fsn.value v on v.filing_id = f.id and v.ddate between w.pe - 7 and w.pe + 7 and coalesce(v.coreg, '') = '' and v.value is not null
  join fsn.tag t on t.id = v.tag_id and (t.tag = w.tag or (w.tag = '' and t.tag in ({debt_tags})))
  join fsn.dim d on d.id = v.dim_id
),
fam as (
  select * from (
    select f.accession, t.tag, v.ddate, v.qtrs, '' as segments, v.value, v.filing_id, v.tag_id, v.dcml,
           row_number() over (partition by t.tag order by v.ddate desc) as rn
    from fsn.filing f join fsn.value v on v.filing_id = f.id and coalesce(v.coreg, '') = '' and v.value is not null
    join fsn.dim d on d.id = v.dim_id and d.segments = ''
    join fsn.tag t on t.id = v.tag_id and t.tag in ({fam})
    where f.cik = {_lit(cik.lstrip("0").zfill(10))} and f.form in ({forms})) x where rn <= {per_tag}
),
ye as (
  select f.accession, array_agg(distinct v.ddate::text) as d
  from fsn.filing f join fsn.value v on v.filing_id = f.id and v.qtrs in (0, 4)
  join fsn.dim d on d.id = v.dim_id and d.segments = ''
  join fsn.tag t on t.id = v.tag_id and t.tag in ('Assets', 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
    'NetIncomeLoss', 'NetCashProvidedByUsedInOperatingActivities', 'ProfitLoss')
  where f.cik = {_lit(cik.lstrip("0").zfill(10))} and f.form in ({forms})
  group by 1
)
select json_build_object(
  'facts', (select coalesce(json_agg(json_build_array(x.accession, x.tag, x.ddate::text, x.qtrs, x.segments, x.value::text,
             (select coalesce(array_agg(distinct 'R' || l.report), '{{}}') from fsn.line l where l.filing_id = x.filing_id and l.tag_id = x.tag_id), x.dcml)), '[]') from fact x),
  'company_facts', (select coalesce(json_agg(json_build_array(x.accession, x.tag, x.ddate::text, x.qtrs, x.segments, x.value::text,
             (select coalesce(array_agg(distinct 'R' || l.report), '{{}}') from fsn.line l where l.filing_id = x.filing_id and l.tag_id = x.tag_id), x.dcml)), '[]') from fam x),
  'year_ends', (select coalesce(json_object_agg(accession, d), '{{}}') from ye)) as bundle"""


def bound(run: Run) -> dict:
    """The certificate's bound block: drawn n, errors, the exact upper bound, the target and the
    draw-size rule, and the stratified draw (statement x badge class)."""
    n, k = len(run.shown), run.errors
    pool = sum(m for m, _ in run.strata.values())
    return {
        "n": n,
        "errors": k,
        "upper_95": f"{clopper_pearson_upper(k, n):.6f}",
        "target_upper_95": f"{TARGET_UPPER_95:.6f}",
        "required_n": DRAW_SIZE,
        "rule": f"n = min(ceil(ln({ALPHA}) / ln(1 - {TARGET_UPPER_95})), shown cells) = min({DRAW_SIZE}, {pool})",
        "pool": pool,
        "census": n == pool,
        "strata": [
            {
                "statement": key.split("|")[0],
                "badge_class": key.split("|")[1],
                **({"grain": key.split("|")[2]} if key.count("|") == 2 else {}),
                "cells": m,
                "drawn": a,
            }
            for key, (m, a) in sorted(run.strata.items())
        ],
    }


def render(run: Run, today: str, approver: str) -> str:
    n, k = len(run.shown), run.errors
    ub = clopper_pearson_upper(k, n)
    b = bound(run)
    title = (
        "mechanical re-check (no draw; not a certificate)"
        if run.mechanical
        else "display certification"
    )
    lines = [
        f"# {run.ticker} {title} ({approver}, {today}): {run.verdict}",
        "",
        f"Coverage `{run.coverage_path}` (sha256 `{run.coverage_sha256}`). Cells by display class: "
        + ", ".join(f"{k_}={v}" for k_, v in sorted(run.counts.items()))
        + f". Seed `{run.seed}`.",
        "Method: CERTIFICATION-METHOD-2026-11-16.md. Each shown value is matched to SEC's Financial Statement and Notes data "
        "set for the cited filing (fsn.*): same tag, period end, duration and dimensions, presented on the cited R page.",
        "",
        "| Check | Result |",
        "|---|---|",
        f"| Gate (no OPEN; value, accession and R page on every shown cell and part; parts sum) | {sum(1 for f in run.gate if f.severity == 'FAIL')} failing |",
        f"| {n} random shown cells (stratified, {len(run.strata)} strata of {b['pool']} shown) | {sum(1 for s in run.shown if s.result == 'MATCH')} match, {k} wrong, {sum(1 for s in run.shown if s.result == 'LOCATOR')} locator only |",
        (
            f"| Automated draw checker ({dck.CHECKER_VERSION}, the filing's own facts) | "
            + (
                "not run (source has no filing read) |"
                if run.auto is None
                else f"{sum(1 for a in run.auto if a.outcome == dck.AUTO_MATCH)} auto-matched, "
                f"{sum(1 for a in run.auto if a.outcome == dck.AUTO_MISMATCH)} auto-mismatched, "
                f"{sum(1 for a in run.auto if a.outcome == dck.NEEDS_READ)} need a read; "
                f"{len(run.auto) - len(run.pending_reads) - sum(1 for a in run.auto if a.outcome == dck.AUTO_MATCH)} read, "
                f"{len(run.pending_reads)} pending |"
            )
        ),
        f"| total_debt census ({len(run.debt)} years) | {sum(1 for d in run.debt if d.result == 'MATCH')} match, {sum(1 for d in run.debt if d.result == 'MISMATCH')} wrong, {sum(1 for d in run.debt if d.result == 'REVIEW')} for review |",
        f"| Derived cells census ({len(run.derived)} undrawn) | {sum(1 for d in run.derived if d.result == 'MATCH')} match, {sum(1 for d in run.derived if d.result == 'MISMATCH')} wrong, {sum(1 for d in run.derived if d.result != 'MATCH' and d.result != 'MISMATCH')} for review |",
        f"| Hidden rows and years | {sum(1 for f in run.hides if f.severity == 'FAIL')} failing, {sum(1 for f in run.hides if f.severity == 'REVIEW')} for review, {sum(1 for f in run.hides if f.severity == 'INFO')} evidenced |",
        "",
        (
            "**Bound:** none: a mechanical re-check draws no cells; it checks every census rule of the export."
            if run.mechanical
            else f"**Bound:** {k} error(s) in {n} random shown cells: Clopper-Pearson 95% upper bound **{ub:.2%}** for {run.ticker} alone "
            f"(target {TARGET_UPPER_95:.1%}; draw {b['rule']}{', a census of every shown cell' if b['census'] else ''}). "
            "The 0.10% target is pooled across certified companies in registry.csv."
        ),
        "",
        "Draw by stratum (statement | badge class: drawn of shown): "
        + (
            ", ".join(f"{key} {a}/{m}" for key, (m, a) in sorted(run.strata.items()))
            or "none"
        ),
        "",
    ]
    bad = (
        [s for s in run.shown if s.result != "MATCH"]
        + [d for d in run.debt if d.result != "MATCH"]
        + [d for d in run.derived if d.result != "MATCH"]
    )
    fails = [f for f in run.gate + run.hides if f.severity in ("FAIL", "REVIEW")]
    queue = dck.read_queue(run.auto or ())
    if queue:
        lines += [
            "## Drawn cells for a person or agent read (the machine did not settle them)",
            "",
        ]
        for a in queue:
            r = run.reads.get(a.key)
            lines.append(
                f"- **{a.outcome}** {a.data_point} FY{a.fiscal_year} ({a.method}): {a.detail}"
                + (
                    f" -- read by {r.reader}: {r.verdict} ({r.evidence})"
                    if r
                    else " -- pending read"
                )
            )
        lines.append("")
    if run.notes:
        lines += ["## Restate notes (not findings; parts a rule did not add)", ""]
        lines += [
            f"- {f.check} {f.data_point} {f.fiscal_year}: {f.detail}" for f in run.notes
        ]
        lines.append("")
    if bad or fails:
        lines += ["## Findings", ""]
        for f in fails:
            lines.append(
                f"- **{f.severity}** {f.check} {f.data_point} {f.fiscal_year}: {f.detail}"
                + (
                    f" -- read-settled by {f.settled.reader}: {f.settled.evidence}"
                    if f.settled is not None and f.severity == "REVIEW"
                    else ""
                )
            )
        for s in bad:
            filed = s.filing_value if isinstance(s, CellCheck) else s.perimeter
            lines.append(
                f"- **{s.result}** {s.cell.data_point} FY{s.cell.fiscal_year}: served {s.cell.value}, filing {filed}. {s.evidence}"
            )
        lines.append("")
    lines += (
        ["## Hidden rows evidenced", ""]
        + [
            f"- {f.data_point}: {f.detail}"
            for f in run.hides
            if f.severity == "INFO" and f.check == "hidden_row"
        ]
        + [""]
    )
    allowed = [
        f for f in run.hides if f.severity == "INFO" and f.check == "hidden_year"
    ]
    if allowed:
        lines += (
            ["## Hidden years evidenced (allowlist)", ""]
            + [f"- {f.data_point} FY{f.fiscal_year}: {f.detail}" for f in allowed]
            + [""]
        )
    lines += [
        "## Limits",
        "",
        "- This certifies the evidence for the cells listed; it does not authorize a production write (founder's typed words in the applying session).",
        "- A change to any cell, a proof-version bump that changes a verdict, or a new filing period voids the affected cells until re-sampled.",
        "",
    ]
    return "\n".join(lines)


def evidence_rows(run: Run) -> list[list[str]]:
    rows = [
        ["check", "data_point", "fiscal_year", "result", "served", "filing", "evidence"]
    ]
    for s in [*run.shown, *run.derived]:
        rows.append(
            [
                "shown" if s in run.shown else "derived",
                s.cell.data_point,
                s.cell.fiscal_year,
                s.result,
                str(s.cell.value),
                str(s.filing_value),
                s.evidence,
            ]
        )
    for d in run.debt:
        rows.append(
            [
                "total_debt",
                d.cell.data_point,
                d.cell.fiscal_year,
                d.result,
                str(d.cell.value),
                str(d.perimeter),
                d.evidence,
            ]
        )
    for a in run.auto or ():
        rows.append(
            [
                "draw_check",
                a.data_point,
                a.fiscal_year,
                a.outcome,
                "",
                "" if a.filing_value is None else str(a.filing_value),
                f"{a.method}; verified_by {dck.verified_by(a, run.reads)}; {a.detail}",
            ]
        )
    for f in run.gate + run.hides:
        rows.append(
            [f.check, f.data_point, f.fiscal_year, f.severity, "", "", f.detail]
        )
    return rows


REGISTRY_HEADER = [
    "ticker",
    "date",
    "verdict",
    "coverage_sha256",
    "seed",
    "n",
    "errors",
    "upper_bound_95",
    "approver",
]


def history_path(registry: Path) -> Path:
    """registry.csv holds ONE row per company (its latest verdict); every verdict ever recorded,
    superseded ones included, is appended to registry-history.csv beside it."""
    registry = Path(registry)
    return registry.with_name(f"{registry.stem}-history{registry.suffix}")


def _read_rows(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def latest_rows(rows: Iterable[dict]) -> list[dict]:
    """The latest row per ticker: latest date; on the same date the later line. Sorted by ticker."""
    latest: dict[str, tuple[str, int, dict]] = {}
    for i, r in enumerate(rows):
        tk, d = (r.get("ticker") or "").strip(), (r.get("date") or "").strip()
        if tk and (tk not in latest or (d, i) >= latest[tk][:2]):
            latest[tk] = (d, i, r)
    return [latest[tk][2] for tk in sorted(latest)]


def _write_rows(path: Path, rows: list[dict]) -> None:
    tmp = Path(path).with_suffix(".tmp")
    with open(tmp, "w", newline="") as fh:
        # LF only: the committed registry files are LF, and a CRLF writer mixed with hand-appended LF rows
        # left a carriage return inside the last field (2026-11-22)
        w = csv.DictWriter(
            fh, fieldnames=REGISTRY_HEADER, extrasaction="ignore", lineterminator="\n"
        )
        w.writeheader()
        w.writerows(
            [{k: str(r.get(k) or "").strip() for k in REGISTRY_HEADER} for r in rows]
        )
    tmp.replace(path)


def record_verdict(registry: Path, row: dict) -> None:
    """Append one verdict to the history, then rewrite registry.csv as the latest row per ticker.
    A legacy registry with no history file seeds the history first, so no row is lost."""
    registry, hist = Path(registry), history_path(registry)
    rows = _read_rows(hist) if hist.exists() else _read_rows(registry)
    rows.append({k: str(row[k]) for k in REGISTRY_HEADER})
    _write_rows(hist, rows)
    _write_rows(registry, latest_rows(rows))


def registry_problems(registry: Path) -> list[str]:
    """registry.csv must hold one row per ticker, each the latest row of registry-history.csv for
    that ticker, and every history row's ticker must be in the registry."""
    reg, hist = _read_rows(registry), _read_rows(history_path(registry))
    out = []
    for f, rows in ((Path(registry), reg), (history_path(registry), hist)):
        if f.exists() and b"\r" in f.read_bytes():
            out.append(
                f"{f.name}: carriage return (mixed line endings); rewrite it with record_verdict"
            )
        for r in rows:
            if None in r or any(
                v != v.strip() for v in r.values() if isinstance(v, str)
            ):
                out.append(
                    f"{f.name}: malformed row for {(r.get('ticker') or '').strip()!r}"
                )
    seen: set[str] = set()
    for r in reg:
        if r["ticker"] in seen:
            out.append(f"{r['ticker']}: more than one registry row")
        seen.add(r["ticker"])
    want = {r["ticker"]: r for r in latest_rows(hist)}
    have = {r["ticker"]: r for r in reg}
    for tk in sorted(set(want) | set(have)):
        if tk not in have:
            out.append(f"{tk}: in the history, not in the registry")
        elif tk not in want:
            out.append(f"{tk}: in the registry, not in the history")
        elif dict(want[tk]) != dict(have[tk]):
            out.append(f"{tk}: registry row is not the latest history row")
    return out


def certified_tickers(registry: Path) -> list[str]:
    """Tickers whose latest verdict is PASS."""
    return [
        r["ticker"]
        for r in latest_rows(_read_rows(registry))
        if (r.get("verdict") or "").strip().upper() == "PASS"
    ]


def pooled_bound(registry: Path) -> tuple[int, int, float]:
    """Pool the random shown draws of every row (latest per ticker), whatever its verdict: pooling only PASS rows drops
    exactly the draws that found errors."""
    if not Path(registry).exists():
        return 0, 0, 1.0
    rows = latest_rows(_read_rows(registry))
    n = sum(int(r["n"]) for r in rows)
    k = sum(int(r["errors"]) for r in rows)
    return n, k, clopper_pearson_upper(k, n)


@dataclass(frozen=True)
class Request:
    ticker: str
    company_id: int
    coverage: str  # repo-relative path
    sha256: str
    detector_version: str | None = None  # "proof DETECTOR_VERSION" line
    resolver: str | None = None  # "resolver" line (repo path)
    code_sha: str | None = None  # "code" line (git sha the export was built from)


_REQ_TITLE = re.compile(
    r"^# Certification request: (?P<t>[A-Z.\-]+) \(company (?P<c>\d+)\)", re.MULTILINE
)


def read_request(path: Path) -> Request:
    text = Path(path).read_text()
    m = _REQ_TITLE.search(text)
    cov = re.search(r"coverage csv: `([^`]+)`", text)
    sha = re.search(r"sha256: `([0-9a-f]{64})`", text)
    if not (m and cov and sha):
        raise ValueError(
            f"{path}: not a certification request (needs title, coverage csv and sha256 lines)"
        )

    def line(name: str) -> str | None:
        hit = re.search(rf"^- {name}: `([^`]+)`", text, re.MULTILINE)
        return hit[1] if hit else None

    return Request(
        m["t"],
        int(m["c"]),
        cov[1],
        sha[1],
        detector_version=line("proof DETECTOR_VERSION"),
        resolver=line("resolver"),
        code_sha=line("code"),
    )


def resolve_cik(conn, company_id: int) -> str:
    with conn.cursor() as cur:
        cur.execute("set statement_timeout = 15000")
        cur.execute(
            "select distinct ltrim(cik, '0') from fsn.filing where company_id = %s",
            (company_id,),
        )
        ciks = [r[0] for r in cur.fetchall()]
    if len(ciks) != 1:
        raise ValueError(
            f"company {company_id}: expected one CIK in fsn.filing, found {ciks}"
        )
    return ciks[0]


def to_json(run: Run) -> str:
    return json.dumps(
        {
            "ticker": run.ticker,
            "verdict": run.verdict,
            "coverage_sha256": run.coverage_sha256,
            "seed": run.seed,
            "counts": run.counts,
            "n": len(run.shown),
            "errors": run.errors,
        },
        indent=1,
    )


# ---------------------------------------------------------------- machine-readable certificate
CERTIFICATE_SCHEMA = "display-certificate/1"
CERTIFICATE_SCHEMA_PATH = (
    Path(__file__).parent / "schemas" / "display_certificate.v1.schema.json"
)


def draw_check_block(run: Run) -> dict:
    """Who verified the draw: counts of the automated checker's outcomes and, per verifier, the drawn cells the
    machine settled (AUTO_MATCH) versus those a person or agent read (reads) or still must read."""
    if run.auto is None:
        return {"checker": dck.CHECKER_VERSION, "ran": False}
    by: dict[str, int] = defaultdict(int)
    for a in run.auto:
        by[dck.verified_by(a, run.reads)] += 1
    read_cells = [
        {
            "data_point": a.data_point,
            "fiscal_year": a.fiscal_year,
            "machine": a.outcome,
            "reader": run.reads[a.key].reader,
            "verdict": run.reads[a.key].verdict,
            "evidence": run.reads[a.key].evidence,
        }
        for a in run.auto
        if a.outcome != dck.AUTO_MATCH and a.key in run.reads
    ]
    return {
        "checker": dck.CHECKER_VERSION,
        "ran": True,
        "drawn": len(run.auto),
        "auto_matched": sum(1 for a in run.auto if a.outcome == dck.AUTO_MATCH),
        "auto_mismatched": sum(1 for a in run.auto if a.outcome == dck.AUTO_MISMATCH),
        "needs_read": sum(1 for a in run.auto if a.outcome == dck.NEEDS_READ),
        "verified_by_machine": by.get("machine", 0),
        "verified_by_read": sum(v for k, v in by.items() if k.startswith("read:")),
        "pending_read": by.get("pending_read", 0),
        "read_cells": read_cells,
        "audit": run.audit,
        **(
            {}
            if run.three is None
            else {"three_source": dck.agreement_counts(run.three)}
        ),
    }


def certificate(
    run: Run, req: Request | None, certified_at: str, approver: str
) -> dict:
    """The certificate as data (schema display-certificate/1), one entry per cell of the coverage
    file. evidence: drawn = individually matched to the filing; census = every total_debt year and
    every hidden cell's hide proof; sampled = covered by the bound, not individually checked."""
    drawn = {s.cell.key: s for s in run.shown}
    debt: dict[tuple[str, str], CellCheck | DebtCheck] = {
        d.cell.key: d for d in run.debt
    }
    debt.update({d.cell.key: d for d in run.derived})
    row_hide = {f.data_point: f for f in run.hides if f.check == "hidden_row"}
    year_hide = {
        (f.data_point, f.fiscal_year): f for f in run.hides if f.check == "hidden_year"
    }
    reason_fail = {
        (f.data_point, f.fiscal_year): f for f in run.hides if f.check == "hide_reason"
    }
    # a gate finding marks its cell MISMATCH unless a MATCH filing read settled it (apply_finding_reads)
    gate_fail = {
        (f.data_point, f.fiscal_year): f
        for f in run.gate
        if not (f.severity == "REVIEW" and f.settled is not None)
    }
    gate_settled = {
        (f.data_point, f.fiscal_year): f
        for f in run.gate
        if f.severity == "REVIEW" and f.settled is not None
    }
    noted = {(f.data_point, f.fiscal_year): f.detail for f in run.notes}
    auto = {a.key: a for a in run.auto or ()}
    three = {s.key: s for s in run.three or ()}
    cells = []
    for c in run.cells:
        if c.key in drawn:
            ev, res, why = "drawn", drawn[c.key].result, drawn[c.key].evidence
            if run.settled_by_read(drawn[c.key]):
                # the verdict counts a text-stated cell its MATCH read settled; the certificate must say MATCH too,
                # or display_cert_load refuses the PASS (BMY accounts_receivable FY2020/22/25, 2026-11-28)
                r = run.reads[c.key]
                res, why = (
                    "MATCH",
                    f"settled by filing read ({r.reader}): {r.evidence}; claim check: {why}",
                )
        elif c.key in debt:
            ev, res, why = "census", debt[c.key].result, debt[c.key].evidence
            if debt[c.key].settled is not None and res != "MISMATCH":
                res = "MATCH"  # a MATCH finding read settled this census REVIEW (evidence carries the read)
        elif c.display in (HIDDEN_ROW, HIDDEN_YEAR):
            f = reason_fail.get(c.key) or (
                row_hide.get(c.data_point)
                if c.display == HIDDEN_ROW
                else year_hide.get(c.key)
            )
            ev = "census"
            if f is None:  # a hidden year that no periodic filing presents
                res, why = (
                    "MATCH",
                    "pre-filing year: no periodic filing presents this period",
                )
            elif f.severity == "REVIEW" and f.settled is not None:
                res, why = "MATCH", f"{_read_note(f.settled)}; finding: {f.detail}"
            else:
                res, why = (
                    {"INFO": "MATCH", "FAIL": "MISMATCH"}.get(f.severity, "REVIEW"),
                    f.detail,
                )
        elif c.display == SHOWN:
            ev, res, why = (
                "sampled",
                "SAMPLED",
                "covered by the certificate's bound; not individually checked",
            )
        else:
            ev, res, why = "census", "MISMATCH", "OPEN cell"
        if c.key in gate_fail:
            res, why = "MISMATCH", gate_fail[c.key].detail
        elif c.key in gate_settled:
            g = gate_settled[c.key]
            gr = g.settled
            assert gr is not None  # gate_settled holds only read-settled findings
            why = f"{why}; {g.check} finding read-settled: {_read_note(gr)} (finding: {g.detail})"
        if c.key in noted:
            why = f"{why}; {noted[c.key]}"
        cells.append(
            {
                "data_point": c.data_point,
                "fiscal_year": c.fiscal_year,
                "period_end": c.period_end,
                "grain": c.db_grain,
                "display": c.display,
                "hide_class": c.hide_class or None,
                "reason_code": c.reason_code or None,
                "shown_value": None if c.value is None else str(c.value),
                "accession": c.accession or None,
                "r_page": c.r_page or None,
                "tag": c.tag or None,
                "parts": [
                    {
                        "tag": x.tag,
                        "dims": x.dims,
                        "value": str(x.value),
                        "sign": x.sign,
                        "accession": x.accession,
                        "r_page": x.r_page,
                        **({} if x.qtrs is None else {"qtrs": x.qtrs}),
                    }
                    for x in c.parts
                ],
                "evidence": ev,
                "result": res,
                "detail": why,
                **(
                    {
                        "auto_check": {
                            "outcome": auto[c.key].outcome,
                            "method": auto[c.key].method,
                            "filing_value": None
                            if auto[c.key].filing_value is None
                            else str(auto[c.key].filing_value),
                            "detail": auto[c.key].detail,
                        },
                        "verified_by": dck.verified_by(auto[c.key], run.reads),
                    }
                    if c.key in auto
                    else {}
                ),
                **(
                    {"source_agreement": three[c.key].as_json()}
                    if c.key in three
                    else {}
                ),
            }
        )
    if run.mechanical:
        raise ValueError("a mechanical re-check is not a certificate")
    return {
        "schema": CERTIFICATE_SCHEMA,
        "ticker": run.ticker,
        "company_id": req.company_id if req else None,
        "verdict": run.verdict,
        "coverage_path": req.coverage if req else run.coverage_path,
        "coverage_sha256": run.coverage_sha256,
        "sample_hash": run.coverage_sha256,
        **(
            {"previous_coverage_sha256": run.previous_coverage_sha256}
            if run.previous_coverage_sha256
            else {}
        ),
        "seed": run.seed,
        "detector_version": req.detector_version if req else None,
        "resolver": req.resolver if req else None,
        "code_sha": req.code_sha if req else None,
        "method": "data-team/strategy/approvals/CERTIFICATION-METHOD-2026-11-16.md",
        "approver": approver,
        "certified_at": certified_at,
        "counts": dict(sorted(run.counts.items())),
        "bound": bound(run),
        "draw_check": draw_check_block(run),
        "gate": [_gate_item(f) for f in run.gate + _traced_hides(run)],
        "cells": cells,
    }


HIDE_FINDING_CHECKS = ("hidden_row", "hidden_year")


def _traced_hides(run: Run) -> list[Finding]:
    """Hide findings the certificate's gate list records beside the gate findings: every hidden_row / hidden_year REVIEW
    (read-settled or not) and every one a filing read decided (a MISMATCH read made it FAIL). A read that settles a hide
    REVIEW leaves the same trace as a restate read: check, reader, evidence (CRAC-7e744bd1c343, 2026-12-21: the run's
    .md said read-settled, the JSON carried no reader). display_cert_load refuses a settled cell without it."""
    return [
        f
        for f in run.hides
        if f.check in HIDE_FINDING_CHECKS
        and (f.severity == "REVIEW" or f.settled is not None)
    ]


def _gate_item(f: Finding) -> dict:
    return {
        "data_point": f.data_point,
        "fiscal_year": f.fiscal_year,
        "severity": f.severity,
        "detail": f.detail,
        **(
            {
                "check": f.check,
                "read_settled": {
                    "check": f.settled.check,
                    "verdict": f.settled.verdict,
                    "reader": f.settled.reader,
                    "evidence": f.settled.evidence,
                },
            }
            if f.settled is not None
            else {"check": f.check}
            if f.check in HIDE_FINDING_CHECKS
            else {}
        ),
    }


# ---------------------------------------------------------------- badges (founder decision 2026-11-22, doc 02)
BADGE_VALUE_KINDS = ("combined:", "derived:")


QUARTER_DERIVED_BADGES = ("derived:fy-9m", "derived:9m-6m", "derived:6m-q1")


def has_value_badge(c: Cell) -> bool:
    return bool(c.badge) and str(c.badge).startswith(BADGE_VALUE_KINDS)


def badge_allowed(badge: str, allowed: tuple[str, ...]) -> bool:
    """A registry badge with a <placeholder> accepts any filled-in text after its fixed prefix."""
    for b in allowed:
        if "<" in b:
            prefix = b.split("<", 1)[0]
            if badge.startswith(prefix) and badge[len(prefix) :].strip():
                return True
        elif badge == b:
            return True
    return False


def _filings(c: Cell) -> set[str]:
    accs = set()
    for part in c.parts:
        accs.add(part.accession)
    if c.accession:
        accs.add(c.accession)
    return accs


# A locator that is a formula of two tagged lines ("R2.htm (us-gaap:Revenues - us-gaap:CostOfGoodsAndServicesSold)") names a
# computation, not a printed line (BMY gross_profit FY2015-20 badged as_printed, 2026-11-22).
_FORMULA_LOCATOR_RE = re.compile(r"\b[a-z][\w-]*:\w+\s*[-+]\s*[a-z][\w-]*:\w+")


def check_badges(cells: list[Cell], defs: dict | None = None) -> list[Finding]:
    """Gate census over every SHOWN cell of an export that carries a badge column: the badge is one
    the registry (metrics/registry/data_points.csv) lists for the data point and sector; a
    never_derive point (EPS) is never derived; a derived value comes from one filing. Values are
    checked separately: every combined/derived cell is in the value census (certify)."""
    if not any(c.badge is not None for c in cells):
        return []
    if defs is None:
        from scrooner_pipeline.metrics.registry import load_data_points

        defs = load_data_points()
    out = []
    for c in cells:
        if c.display != SHOWN or c.badge is None:
            continue
        d = defs.get((c.data_point, c.sector))
        why = ""
        if not c.badge:
            why = "shown cell has no badge"
        elif d is None:
            why = f"no data_points.csv row for {c.data_point}/{c.sector}"
        elif not d.applies:
            why = f"{c.data_point} is not applicable to sector {c.sector}: a shown value is wrong"
        elif c.badge.startswith("derived:") and (
            d.never_derive or (c.derived_quarter and c.data_point in PER_SHARE_DPS)
        ):
            why = f"{c.data_point} is never derived (founder 2026-11-17), badge {c.badge!r}"
        elif c.derived_quarter:
            # Q4 = FY - 9M (and Q3, Q2) by subtraction of two printed year-to-date lines, two filings by construction
            # (founder 2026-11-04); EPS and share counts stay never derived (the branch above)
            if c.badge not in QUARTER_DERIVED_BADGES:
                why = f"derived quarter badge {c.badge!r} is not one of {', '.join(QUARTER_DERIVED_BADGES)}"
        elif not badge_allowed(c.badge, d.badges):
            why = f"badge {c.badge!r} is not a {c.data_point}/{c.sector} fallback step ({' | '.join(d.badges)})"
        elif not c.badge.startswith("derived:") and _FORMULA_LOCATOR_RE.search(
            c.r_page or ""
        ):
            why = (
                f"badge {c.badge!r} on a computation: the locator is a formula ({c.r_page}); "
                "a value the filing does not print carries its derived: badge"
            )
        elif c.badge.startswith("derived:") and len(_filings(c)) > 1:
            why = "derivation uses more than one filing (doc 02: one filing per derivation)"
        if why:
            out.append(Finding("badge", *c.key, "FAIL", why))
    return out


# ---------------------------------------------------------------- flow self-check (founder 2026-11-22)
# "Why were these gaps not found before?" The verifier ran only after a company reached 0 OPEN, so each gap class surfaced
# one company per round trip. The top-100 flow now runs these same checks on every company's export and turns each failure
# into an OPEN cell carrying the check's reason, so gate_ready means "would pass the verifier's mechanical checks".
SELF_CHECK_WORK = "verifier_check"
SELF_CHECK_PREFIX = "verifier self-check"


def self_check_findings(run: Run) -> list[Finding]:
    """Every failure of a certify() run except OPEN cells (already open): gate, badge, hide-class, hidden-row and
    hidden-year FAILs, and MISMATCH on a drawn, debt or derived-census cell. REVIEW items need the approver's eye and
    are not mechanical failures; they stay in the report only."""
    out = [
        f
        for f in run.gate + run.hides
        if f.severity == "FAIL" and not (f.check == "gate" and f.detail == "OPEN cell")
    ]
    for kind, checks in (("shown", run.shown), ("derived", run.derived)):
        out += [
            Finding(kind, *s.cell.key, "FAIL", f"filing differs: {s.evidence}")
            for s in checks
            if s.result == "MISMATCH"
        ]
    out += [
        Finding("debt", *d.cell.key, "FAIL", f"perimeter {d.perimeter}: {d.evidence}")
        for d in run.debt
        if d.result == "MISMATCH"
    ]
    # Automated draw checker: a drawn cell whose filing fact differs is OPEN with the checker's reason.
    out += [
        Finding(
            "draw_check",
            a.data_point,
            a.fiscal_year,
            "FAIL",
            f"AUTO_MISMATCH ({a.method}) filing {a.filing_value}: {a.detail}",
        )
        for a in run.auto or ()
        if a.outcome == dck.AUTO_MISMATCH
    ]
    # Identity web: a broken identity opens the member(s) no filing fact or proof supports, with the identity's reason
    # (a banded identity never opens a proven cell: WebResult.opens).
    out += [
        Finding("identity", dp, r.fiscal_year, "FAIL", r.reason(dp))
        for r in run.web or ()
        for dp in r.suspects
        if r.opens(dp)
    ]
    return out


def apply_self_check(
    rows: list[dict], findings: list[Finding]
) -> tuple[list[dict], list[Finding]]:
    """Turn findings into OPEN cells, in place, on one company's export rows (dicts with data_point, fiscal_year,
    display, hide_class, reason). A finding on a cell opens that cell; a hidden_row finding ('*' year) opens every
    hidden cell of the row; a company-level finding ('*' data point: source broken) opens nothing and is returned, so
    the caller marks the company not gate-ready. Returns (opened rows, company-level findings)."""
    by_key: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        by_key[(r["data_point"], str(r["fiscal_year"]))].append(r)
    opened: dict[int, dict] = {}
    company: list[Finding] = []
    for f in findings:
        if f.data_point == "*":
            company.append(f)
            continue
        if f.fiscal_year == "*":
            targets = [
                r
                for (dp, _), rs in by_key.items()
                if dp == f.data_point
                for r in rs
                if r.get("display") in (HIDDEN_ROW, HIDDEN_YEAR)
            ]
        else:
            targets = by_key.get((f.data_point, f.fiscal_year), [])
        for r in targets:
            if r.get("display") == OPEN and id(r) not in opened:
                continue  # already open for its own reason
            r["display"] = OPEN
            if "hide_class" in r:
                r["hide_class"] = ""
            why = f"{SELF_CHECK_PREFIX} {f.check}: {f.detail}"
            r["reason"] = why if not r.get("reason") else f"{why} | {r['reason']}"
            opened[id(r)] = r
    return list(opened.values()), company
