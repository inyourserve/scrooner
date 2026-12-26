"""Independent reading of a proven cell (rule proof.independent_reading@1, proof/rules.py `independent_reading`).

The cell proof re-reads the line the resolver cited, so a wrong line is proven by agreeing with itself. This check is
handed only the data point, the shown value and its column, and reads the SAME filing by a route that does not use the
resolver's line, tag or parts:

  identity       the statement's own arithmetic (balance sheet, cash-flow sections, pretax - tax, revenue - costs)
  cross          a second statement or note of the filing (cash-flow start line, cash-flow ending cash, a separately
                 stated receivable / interest expense fact)
  section_sum    every face line whose PRINTED LABEL belongs to the data point (D&A, capex, stock compensation, debt)
  role           the printed label / calculation parent of the line that carries the value contradicts the data point
  label_line     the face line(s) whose PRINTED LABEL names the data point, or their sum
  cross_period   that label reading in the next year's filing's prior-year column, when this filing offers none

Outcome `agree` (the filing confirms the value by another route), `conflict` (another route contradicts it) or
`no_independent_check` (nothing in this filing can test it: said so, never a silent pass). A conflict is not a second
resolver: it never supplies a value. Pure: a FilingStructure in, a dict out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Any

from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.rule_flags import OFF, ON
from scrooner_pipeline.mapper.cell_rules import non_trade_receivable
from scrooner_pipeline.proof.fsn import FilingStructure, fsn_ddate

RULE_KEY = "independent_reading"
DECIDED_KEY = "independent_reading_decided"
FLAG = "proof.independent_reading@1"
CONFLICT_REASON = "independent_reading_conflicts"

AGREE, CONFLICT, NO_CHECK = "agree", "conflict", "no_independent_check"

GRAIN_QTRS = {"I": 0, "Q": 1, "FY": 4}


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


@dataclass(frozen=True)
class Line:
    line: int
    report: int
    tag: str
    label: str
    value: Decimal
    unit: Decimal  # half of the printed rounding unit


def _half_unit(value: Decimal, dcml: int | None) -> Decimal:
    if dcml is not None:
        return Decimal(1).scaleb(-dcml) / 2
    text = str(abs(value).quantize(Decimal(1))) if value == int(value) else ""
    zeros = len(text) - len(text.rstrip("0")) if text.strip("0") else 0
    return Decimal(10) ** min(zeros, 9) / 2


class Column:
    """One column (date, duration) of one filing, as printed."""

    def __init__(self, st: FilingStructure, ddate: date, qtrs: int):
        self.st, self.ddate, self.qtrs = st, ddate, qtrs

    def fact(self, tag: str, qtrs: int | None = None) -> tuple[Decimal, Decimal] | None:
        for v in self.st.num.get(
            (tag, self.ddate, self.qtrs if qtrs is None else qtrs), []
        ):
            u = v.uom.upper()
            if u.startswith((self.st.currency, "SHARES")):
                return v.value, _half_unit(v.value, v.dcml)
        return None

    def lines(self, stmt: str) -> list[Line]:
        """The face lines of a statement that carry a value in this column, one per tag, in printed order."""
        out, seen = [], set()
        for p in self.st.lines_on(stmt):
            got = self.fact(p.tag)
            if got is None or p.tag in seen:
                continue
            seen.add(p.tag)
            out.append(Line(p.line, p.report, p.tag, p.label, got[0], got[1]))
        return out


def _close(a: Decimal, b: Decimal, *units: Decimal) -> bool:
    return abs(a - b) <= sum(units, Decimal(0))


def _words(label: str) -> str:
    """A printed label without its sign hints: 'Operating (loss) income' reads 'Operating loss income'."""
    return " ".join(label.replace("(", " ").replace(")", " ").split())


def _find(
    lines: Iterable[Line], pattern: re.Pattern[str], drop: re.Pattern[str] | None = None
) -> list[Line]:
    return [
        x
        for x in lines
        if pattern.search(_words(x.label))
        and not (drop and drop.search(_words(x.label)))
    ]


def _res(status: str, method: str, why: str) -> dict[str, Any]:
    return {"status": status, "method": method, "why": why}


def _agree(method: str, why: str) -> dict[str, Any]:
    return _res(AGREE, method, why)


def _conflict(method: str, why: str) -> dict[str, Any]:
    return _res(CONFLICT, method, why)


# ---------------------------------------------------------------- label vocabulary (what the filer PRINTED)

_PRETAX = _rx(r"(before|prior to).{0,40}tax")
_TAX = _rx(r"(income tax|provision for.{0,20}tax|tax (expense|benefit|provision))")
_OP_INCOME = _rx(
    r"((?<!non)(?<!non-)(?<!non )operating (income|loss|profit|earnings)|(income|loss|profit|earnings).{0,20}(from|of) operations)"
)
_LSE = _rx(r"total.{0,40}liabilities.{0,60}(equity|capital|deficit)")
_TOTAL_LIAB = _rx(r"^\W*total liabilities\W*$")
_MEZZ = _rx(
    r"(redeemable|temporary equity|mezzanine|non-?controlling|minority|convertible.{0,20}preferred|preferred.{0,20}convertible)"
)
_TOTAL_EQUITY = _rx(r"total.{0,60}(equity|capital|deficit)")
_CF_SECTION = {
    "cfo": _rx(r"net cash.{0,80}operating activities"),
    "cash_flow_investing": _rx(r"net cash.{0,80}investing activities"),
    "cash_flow_financing": _rx(r"net cash.{0,80}financing activities"),
}
_CASH_CHANGE = _rx(r"(net )?\(?(increase|decrease|change)\)?.{0,40}cash")
_FX = _rx(
    r"(exchange rate|foreign currency|currency translation).{0,60}cash|effect of.{0,30}exchange"
)
_TO_COMMON = _rx(
    r"(available|allocable|applicable|attributable).{0,30}common (share|stock|unit)"
)
_PREFERRED = _rx(
    r"preferred.{0,40}(dividend|distribution)|(dividend|distribution)s?.{0,40}preferred"
)
_DISPOSAL_CASH = _rx(
    r"cash.{0,80}(disposal group|discontinued|held for sale)|(disposal group|held for sale).{0,40}cash"
)
_NI_LINE = _rx(r"net\s*\(?(income|loss|earnings)")

# data point -> (statement, label that puts a line in it, label that keeps it out)
_SECTION: dict[str, tuple[str, re.Pattern[str], re.Pattern[str]]] = {
    "depreciation_and_amortization": (
        "CF",
        _rx(r"(depreciation|amortization|depletion)"),
        _rx(
            r"(debt|financing|discount|premium|issuance|stock|share|lease|right.of.use|\brou\b|securit|investment"
            r"|compensation|commission|contract (cost|acquisition)|deferred (rent|revenue|gain)|pension"
            r"|accumulated|proceeds|payment|prepaid)"
        ),
    ),
    "capex": (
        "CF",
        _rx(
            r"((purchase|acquisition|addition|expenditure|investment|payment|development|construction)s?.{0,60}"
            r"(property|plant|equipment|software|real estate|capital|fixed asset|development|improvement)"
            r"|capital expenditure|capitali[sz](ed|ation).{0,30}(software|interest|development)|internal.use software)"
        ),
        _rx(
            r"(proceeds|sale of|disposal|disposition|business|net of cash acquired|subsidiar|affiliate|joint venture"
            r"|securities|investments? in (unconsolidated|equity)|loan|note|accrued|unpaid|non-?cash)"
        ),
    ),
    "sbc": (
        "CF",
        _rx(
            r"((stock|share|equity|unit).{0,3}(based)?.{0,40}(compensation|payment|award)"
            r"|compensation.{0,40}(stock|share|equity|option)|vested stock|stock option|restricted stock)"
        ),
        _rx(
            r"(tax|proceeds|repurchase|paid|cash (settlement|payment)|issuance of|withh[eo]ld|excess|deferred comp)"
        ),
    ),
    "total_debt": (
        "BS",
        _rx(
            r"(\bdebt\b|borrowing|notes? payable|loans? payable|\bloans?\b|lines?[- ]of[- ]credit|credit (facilit|line)|debenture|\bfhlb\b"
            r"|senior notes|convertible.{0,20}notes|subordinated|advances from|finance lease|capital lease|commercial paper"
            r"|term loan|securitized|secured financing|mortgage note|mortgages? payable|repurchase agreement)"
        ),
        _rx(
            r"(operating lease|receivable|securities available|held.to|net of loans|interest payable|accrued interest"
            r"|^\W*(less:? )?(unamortized |deferred )?(debt |loan )?(issuance|financing) costs?|allowance|total (debt|borrowing)|investment|held for (sale|investment))"
        ),
    ),
}
# data point -> (statement, label that names it, label that keeps a line out): a face line picked by what the filer PRINTED.
# The value agrees when it is one of those lines or a sum of them; lines that exist and give another value conflict.
_LABELLED: dict[str, tuple[str, re.Pattern[str], re.Pattern[str] | None]] = {
    "inventory": ("BS", _rx(r"inventor"), _rx(r"(increase|decrease)")),
    "ppe_net": (
        "BS",
        _rx(r"(property|properties|plant|equipment|premises|fixed assets)"),
        _rx(
            r"(gross|accumulated|^less|lease|held for sale|intangible|payable|\bat cost$)"
        ),
    ),
    "goodwill": ("BS", _rx(r"goodwill"), _rx(r"(accumulated|gross)")),
    "accounts_payable": (
        "BS",
        _rx(r"(accounts|trade).{0,30}payable|payable.{0,10}(trade|accounts)"),
        _rx(r"related"),
    ),
    "current_assets": ("BS", _rx(r"total.{0,10}current assets"), None),
    "current_liabilities": ("BS", _rx(r"total.{0,10}current liabilities"), None),
    "sga_expense": (
        "IS",
        _rx(r"(selling|general|administrative|marketing|\bsg ?& ?a\b)"),
        _rx(r"(depreciation|total (operating|cost))"),
    ),
    "research_and_development": (
        "IS",
        _rx(r"research|(product|technology) development"),
        _rx(r"in.process"),
    ),
    "interest_income": (
        "IS",
        _rx(r"interest.{0,30}income|income.{0,20}interest"),
        _rx(r"(expense|\bnet\b|after)"),
    ),
    "cf_ap_change": (
        "CF",
        _rx(r"payable"),
        _rx(r"(income tax|taxes payable|interest|notes|loan|related part|dividend)"),
    ),
    "cf_inventory_change": ("CF", _rx(r"inventor"), None),
    "share_buybacks": (
        "CF",
        _rx(
            r"(repurchase|buy.?back|purchase|acquisition|reacquisition).{0,40}(common|stock|share|unit)"
            r"|treasury (stock|share)"
        ),
        _rx(r"(proceeds|tax|withh|under agreement|securities sold|issuance)"),
    ),
    "dividends_paid": (
        "CF",
        _rx(r"(dividend|distribution)"),
        _rx(
            r"(received|proceeds|non-?controlling|minority|reinvest|equity (method|investee)|unconsolidated|from )"
        ),
    ),
    "cash_paid_for_interest": (
        "CF",
        _rx(r"interest"),
        _rx(r"(received|income|accrued|payable|amortization|accretion)"),
    ),
    "cash_paid_for_income_taxes": (
        "CF",
        _rx(r"(paid|payments?|cash).{0,40}tax|tax.{0,40}paid"),
        _rx(r"(withh|received|deferred|shares|benefit)"),
    ),
    "amortization_of_intangibles": (
        "CF",
        _rx(r"amortization.{0,40}intangible|intangible.{0,30}amortization"),
        None,
    ),
}
# a face caption over more than one data point, and the element that states the data point alone
_COMBINED = _rx(r"(intangible|accrued|\band other\b)")
_OWN_ELEMENT = {
    "goodwill": ("Goodwill",),
    "accounts_payable": ("AccountsPayableCurrent", "AccountsPayableTradeCurrent"),
    "inventory": ("InventoryNet",),
    "research_and_development": ("ResearchAndDevelopmentExpense",),
}
_RECEIVABLE = _rx(r"receivable")
# Which receivable lines are not trade receivables is the shared ruling (mapper/cell_rules.non_trade_receivable, doc 02
# 2026-12-22); a wider line that merely holds more ("and other current assets") is allowed with a combined badge. Beyond
# that list only a line that is notes or loans alone, or a related party's balance alone, is refused.
_NOT_TRADE = _rx(
    r"^\W*(notes?|loans?)\b(?!.*(account|trade))|receivables?,? (due )?from (related part|affiliate)|^due from"
)


# ---------------------------------------------------------------- the checks


def _bs(col: Column, dp: str, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    lines = col.lines("BS")
    lse = _find(lines, _LSE)
    if not lse:
        return None
    total = lse[-1]
    if dp == "total_assets":
        ok = _close(v, total.value, half, total.unit)
        why = f"printed '{total.label}' = {total.value}"
        return (_agree if ok else _conflict)("identity", why)
    mezz = [x for x in _find(lines, _MEZZ) if not _LSE.search(x.label)]
    if dp == "total_liabilities":
        others = [x for x in _find(lines, _TOTAL_EQUITY) if not _LSE.search(x.label)]
    else:  # stockholders_equity
        others = _find(lines, _TOTAL_LIAB)
    if not others:
        return None
    units = [half, total.unit]
    for o in others:
        adds = {Decimal(0)}
        for m in mezz:
            if m.tag != o.tag:
                adds |= {a + m.value for a in adds} if len(adds) < 64 else set()
        for a in adds:
            rest = total.value - o.value - v
            if _close(rest, a, *units, o.unit, *(m.unit for m in mezz)) or _close(
                rest, -a, *units, o.unit
            ):
                return _agree(
                    "identity",
                    f"'{total.label}' {total.value} - '{o.label}' {o.value} - {a} = {v}",
                )
    return _conflict(
        "identity",
        f"'{total.label}' {total.value} does not leave {v} after '{others[-1].label}' {others[-1].value}",
    )


def _cf_section(
    col: Column, dp: str, v: Decimal, half: Decimal
) -> dict[str, Any] | None:
    lines = col.lines("CF")
    change = [
        x
        for x in _find(lines, _CASH_CHANGE)
        if not _rx(r"(operating|investing|financing) activities").search(x.label)
    ]
    others = []
    for k, pattern in _CF_SECTION.items():
        if k != dp:
            found = _find(lines, pattern)
            if not found:
                return None
            others.append(found[-1])
    if not change:
        return None
    fx = _find(lines, _FX, _rx(r"(increase|decrease) in cash"))
    held_cash = _find(lines, _DISPOSAL_CASH, _rx(r"activities|including"))
    base = v + sum((x.value for x in others), Decimal(0))
    units = [half, *(x.unit for x in others)]
    adds = {Decimal(0), *(x.value for x in fx)}
    adds |= {a + s * x.value for a in adds for x in held_cash for s in (1, -1)}
    units += [x.unit for x in held_cash]
    for c in change:
        for add in adds:
            if _close(base + add, c.value, c.unit, *units, *(x.unit for x in fx)):
                return _agree(
                    "identity",
                    f"the three cash-flow sections sum to '{c.label}' {c.value}",
                )
    return _conflict(
        "identity",
        f"sections with {v} sum to {base}; the filing's change in cash is {change[-1].value}",
    )


def _net_income(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    income = col.lines("IS")
    common = [x for x in _find(income, _TO_COMMON) if _close(v, x.value, half, x.unit)]
    preferred = [x for x in _find(income + col.lines("CF"), _PREFERRED) if x.value != 0]
    if common and preferred:
        return _conflict(
            "role",
            f"'{common[0].label}' is income to common holders, after '{preferred[0].label}' {preferred[0].value}",
        )
    lines = col.lines("CF")
    if not lines or not _NI_LINE.search(lines[0].label):
        return None
    start = lines[0]
    if _close(v, start.value, half, start.unit):
        return _agree(
            "cross", f"the cash flow starts from '{start.label}' {start.value}"
        )
    nci = _find(col.lines("IS"), _rx(r"non-?controlling|minority"))
    for x in nci:
        if any(
            _close(v, start.value - s * x.value, half, start.unit, x.unit)
            for s in (1, -1)
        ):
            return _agree(
                "cross", f"cash-flow start {start.value} less '{x.label}' {x.value}"
            )
    if nci and start.tag == "ProfitLoss":
        return None  # parent and total income cannot be told apart from these lines
    return _conflict(
        "cross", f"the cash flow starts from '{start.label}' {start.value}, not {v}"
    )


def _pairs(lines: list[Line], v: Decimal, half: Decimal) -> Iterable[tuple[Line, Line]]:
    """(a, b) printed lines with a - |b| = v."""
    for a in lines:
        for b in lines:
            if (
                a.tag != b.tag
                and b.value != 0
                and _close(a.value - abs(b.value), v, half, a.unit, b.unit)
            ):
                yield a, b


def _net_revenue(lines: list[Line], v: Decimal, half: Decimal) -> dict[str, Any] | None:
    """Ruling 2026-12-26 (broker_am): where the statement prints total revenues, an interest-expense deduction and net
    revenues, revenue is the net line. Found by that place in the statement; net is never computed when not printed."""
    for total, interest, net in zip(lines, lines[1:], lines[2:], strict=False):
        if not (
            _rx(r"interest expense|total interest").search(interest.label)
            and _rx(r"revenue").search(total.label)
            and _rx(r"revenue").search(net.label)
            and _close(
                net.value,
                total.value - abs(interest.value),
                half,
                total.unit,
                interest.unit,
                net.unit,
            )
        ):
            continue
        if _close(v, net.value, half, net.unit):
            return _agree(
                "net_revenue",
                f"'{net.label}' {net.value}, printed after the interest deduction",
            )
        if _close(v, total.value, half, total.unit):
            return _conflict(
                "net_revenue",
                f"'{total.label}' {total.value} is before interest expense; revenue is '{net.label}' {net.value}",
            )
    return None


def _revenue(
    col: Column, v: Decimal, half: Decimal, group: str | None
) -> dict[str, Any] | None:
    lines = col.lines("IS")
    if group == "broker_am" and (got := _net_revenue(lines, v, half)):
        return got
    for x in _find(lines, _OP_INCOME, _PRETAX) + _find(lines, _PRETAX):
        if v > 0 and _close(x.value, -v, half, x.unit):
            return _conflict(
                "identity",
                f"'{x.label}' is {x.value}: {v} is the expense total, not revenue",
            )
    for a, b in _pairs(lines, v, half):
        if _rx(r"interest expense|total interest").search(b.label) and a.value > v:
            return _conflict(
                "identity",
                f"{v} = '{a.label}' {a.value} less '{b.label}' {b.value}: a net interest figure",
            )
    costs = _find(lines, _rx(r"(total.{0,30}(cost|expense)|costs? (of|and))"))
    results = (
        _find(lines, _rx(r"gross (profit|margin)"))
        + _find(lines, _OP_INCOME, _PRETAX)
        + _find(lines, _PRETAX)
    )
    for c in costs:
        for r in results:
            if c.tag != r.tag and _close(
                r.value + abs(c.value), v, half, r.unit, c.unit
            ):
                return _agree(
                    "identity", f"'{r.label}' {r.value} + '{c.label}' {c.value} = {v}"
                )
    return None


def _pl_identity(
    col: Column, dp: str, v: Decimal, half: Decimal
) -> dict[str, Any] | None:
    lines = col.lines("IS")
    pretax, tax = _find(lines, _PRETAX), _find(lines, _TAX, _PRETAX)
    income = _find(
        lines,
        _rx(
            r"(net|continuing).{0,30}(income|loss|earnings)|(income|loss|earnings).{0,30}continuing"
        ),
        _PRETAX,
    )
    if dp in ("income_before_tax", "income_tax_expense"):
        left = (
            [Line(0, 0, "", "shown", v, half)] if dp == "income_before_tax" else pretax
        )
        right = tax if dp == "income_before_tax" else [Line(0, 0, "", "shown", v, half)]
        for p in left:
            for t in right:
                for n in income:
                    for sign in (1, -1):
                        if n.tag != t.tag and _close(
                            p.value - sign * t.value, n.value, p.unit, t.unit, n.unit
                        ):
                            return _agree(
                                "identity",
                                f"pretax {p.value} and tax {t.value} give '{n.label}' {n.value}",
                            )
        return None
    if dp == "operating_income":
        for a, b in _pairs(lines, v, half):
            if _rx(r"gross|revenue|sales").search(a.label) and _rx(
                r"expense|cost"
            ).search(b.label):
                return _agree(
                    "identity", f"'{a.label}' {a.value} - '{b.label}' {b.value} = {v}"
                )
        return None
    for a, b in _pairs(lines, v, half):  # gross_profit
        if _rx(r"revenue|sales").search(a.label) and _rx(r"cost").search(b.label):
            return _agree(
                "identity", f"'{a.label}' {a.value} - '{b.label}' {b.value} = {v}"
            )
    return None


def _contribution(st: FilingStructure, x: Line) -> Decimal:
    """What a line adds to pretax income: the filer's calculation weight; without one, an expense caption takes a
    positive figure off, and a figure printed under "expense (income)" is read as that caption says."""
    weights = {
        negative
        for parent, kids in st.calc_children.items()
        if "Expense" not in parent or "Income" in parent
        for tag, negative in kids
        if tag == x.tag
    }
    if len(weights) == 1:
        return -x.value if weights.pop() else x.value
    words = _words(x.label).lower()
    if "expense income" in words or (x.value > 0 and "expense" in words):
        return -x.value
    return x.value


def _other_income(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    lines = col.lines("IS")
    carrying = [x for x in lines if _close(abs(x.value), abs(v), half, x.unit)]
    for x in carrying:
        if "Revenues" in col.st.calc_parents.get(x.tag, set()):
            return _conflict(
                "role", f"'{x.label}' is a part of total revenues, not non-operating"
            )
    op, pretax = _find(lines, _OP_INCOME, _PRETAX), _find(lines, _PRETAX)
    if not op or not pretax:
        return None
    oi, pt = op[-1], pretax[0]
    if oi.line >= pt.line:
        return None
    band = [
        x
        for x in lines
        if x.report == pt.report
        and oi.line < x.line < pt.line
        and not _rx(r"total|^net (non|other)").search(x.label)
    ]
    interest = [
        x
        for x in band
        if _rx(r"interest").search(x.label) and not _rx(r"other|sundry").search(x.label)
    ]
    full = pt.value - oi.value
    units = [half, oi.unit, pt.unit]
    if _close(v, full, *units) and not interest:
        return _agree(
            "identity", f"pretax {pt.value} - operating income {oi.value} = {full}"
        )
    cost = -sum((_contribution(col.st, x) for x in interest), Decimal(0))
    ex_interest = full + cost
    if interest and _close(v, ex_interest, *units, *(x.unit for x in interest)):
        return _agree(
            "identity",
            f"pretax - operating income {full}, interest lines removed ({cost}) = {ex_interest}",
        )
    return _conflict(
        "identity",
        f"pretax - operating income is {full} ({ex_interest} without the interest lines), not {v}",
    )


# the elements a debt note states its total under; a face sum that ties to one is confirmed by the note
_DEBT_NOTE_TOTAL = (
    "DebtLongtermAndShorttermCombinedAmount",
    "DebtInstrumentCarryingAmount",
    "LongTermDebt",
)


def _without_totals(found: list[Line], half: Decimal) -> list[Line]:
    """A printed total of the debt lines just above it is not one more debt line."""
    kept: list[Line] = []
    for x in found:
        run, units, is_total = Decimal(0), [half, x.unit], False
        for y in reversed(kept):
            run += y.value
            units.append(y.unit)
            if y is not kept[-1] and _close(x.value, run, *units):
                is_total = True
                break
        if not is_total:
            kept.append(x)
    return kept


def _debt_line_without_value(
    col: Column, keep: re.Pattern[str], drop: re.Pattern[str]
) -> bool:
    """A debt caption printed with no value of its own (its amounts sit under members): the face sum is not the debt,
    so adding note parts to it could tie to a wrong figure by chance."""
    return any(
        not p.tag.endswith("Abstract") and col.fact(p.tag) is None
        for p in _find(col.st.lines_on("BS"), keep, drop)
    )


def _note_debt(col: Column, found: list[Line]) -> list[tuple[str, tuple]]:
    """Debt the filing states only in its notes: finance leases (in total debt by definition, face or note) and the
    current portion beside a face line whose element is the noncurrent part alone. A part a printed line already
    includes (its element or caption says lease) is never added again."""
    on_face = {x.tag for x in col.lines("BS")}
    out: list[tuple[str, tuple]] = []
    if (
        any(x.tag == "LongTermDebtNoncurrent" for x in found)
        and not on_face & {"LongTermDebtCurrent", "DebtCurrent"}
        and (got := col.fact("LongTermDebtCurrent")) is not None
        and got[0]
    ):
        out.append(("LongTermDebtCurrent", got))
    covered = {"Current": False, "Noncurrent": False}
    for x in found:
        both = "IncludingCurrentMaturities" in x.tag
        if "Lease" in x.tag or _rx(r"lease").search(x.label):
            side = (
                "Current"
                if x.tag.endswith("Current") and not x.tag.endswith("Noncurrent")
                else "Noncurrent"
            )
            if _rx(r"\bcurrent\b").search(x.label) and not _rx(
                r"non-?current|(excluding|less|net of) current"
            ).search(x.label):
                side = "Current"
            covered[side] = True
            if both:
                covered = {"Current": True, "Noncurrent": True}
    parts = [
        (tag, got)
        for side, done in covered.items()
        if not done
        and (got := col.fact(tag := f"FinanceLeaseLiability{side}")) is not None
        and got[0]
    ]
    if not parts and not any(covered.values()):
        if (got := col.fact("FinanceLeaseLiability")) is not None and got[0]:
            parts = [("FinanceLeaseLiability", got)]
    return out + parts


def _section_sum(
    col: Column, dp: str, v: Decimal, half: Decimal
) -> dict[str, Any] | None:
    stmt, keep, drop = _SECTION[dp]
    lines = col.lines(stmt)
    if stmt == "CF":
        # operating / investing section only: everything above the section's own total line
        ops = _find(lines, _CF_SECTION["cfo"])
        if ops:
            cut = ops[-1].line
            lines = [x for x in lines if (x.line > cut) == (dp == "capex")]
        if dp == "capex":
            inv = _find(lines, _CF_SECTION["cash_flow_investing"])
            if inv:
                lines = [x for x in lines if x.line < inv[-1].line]
    else:
        liab = _find(lines, _rx(r"total assets"))
        if liab:
            lines = [x for x in lines if x.line > liab[-1].line]
    found = [x for x in _find(lines, keep, drop) if x.value != 0]
    if not found:
        return None
    if dp == "total_debt":
        found = _without_totals(found, half)
    # add-backs keep their sign (a line netting accretion can be negative); payments and balances are magnitudes
    signed = dp in ("depreciation_and_amortization", "sbc")
    if signed and any(x.value < 0 for x in found):
        # an add-back printed negative nets a credit (accretion) into the line: it states no amount of its own
        return None
    total = sum((x.value if signed else abs(x.value) for x in found), Decimal(0))
    names = "; ".join(f"'{x.label}' {x.value}" for x in found[:5])
    method = "section_sum"
    if dp == "total_debt":
        units = [x.unit for x in found]
        for tag in _DEBT_NOTE_TOTAL:
            got = col.fact(tag)
            if got is not None and _close(total, got[0], half, got[1], *units):
                method, names = (
                    "debt_note_tie",
                    f"{names} (ties to the debt note's {tag})",
                )
                break
    if _close(abs(v), total, half, *(x.unit for x in found)):
        return _agree(method, f"the lines the filing labels as {dp} sum to it: {names}")
    if (
        dp == "total_debt"
        and not _debt_line_without_value(col, keep, drop)
        and (noted := _note_debt(col, found))
    ):
        with_notes = total + sum((got[0] for _, got in noted), Decimal(0))
        units = [x.unit for x in found] + [got[1] for _, got in noted]
        names += "; " + "; ".join(f"note {tag} {got[0]}" for tag, got in noted)
        if _close(abs(v), with_notes, half, *units):
            return _agree(method, f"face debt plus debt stated in notes: {names}")
        total = with_notes
    return _conflict(
        method,
        f"the lines the filing labels as {dp} sum to {total}, not {abs(v)}: {names}",
    )


def _non_trade(label: str, header: str = "") -> bool:
    words = _words(label)
    if not _RECEIVABLE.search(f"{header} {words}"):
        return True
    return non_trade_receivable(label) or bool(_NOT_TRADE.search(words))


def _header(st: FilingStructure, col: Column, line: Line, stmt: str) -> str:
    """The caption a line is printed under ("Accounts and notes receivable" over "Trade and other"): the nearest line
    above it, on the same statement page, that carries no value, when no valued line lies between."""
    above = [
        p for p in st.lines_on(stmt) if p.report == line.report and p.line < line.line
    ]
    return above[-1].label if above and col.fact(above[-1].tag) is None else ""


def _receivable(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    got = col.fact("AccountsReceivableNetCurrent")
    tag = "AccountsReceivableNetCurrent"
    if got is None and (total := col.fact("AccountsReceivableNet")) is not None:
        # the total element can include the long-term portion: take the stated long-term part off
        later = col.fact("AccountsReceivableNetNoncurrent")
        got = (total[0] - later[0], total[1] + later[1]) if later else total
        tag = "AccountsReceivableNet"
    if got is not None and not _close(abs(v), abs(got[0]), half, got[1]):
        return _conflict("cross", f"the filing also states {tag} = {got[0]}, not {v}")
    held = [x for x in col.lines("BS") if _close(abs(x.value), abs(v), half, x.unit)]
    named = [x for x in held if _RECEIVABLE.search(x.label)]
    if held and all(_non_trade(x.label, _header(col.st, col, x, "BS")) for x in held):
        x = (named or held)[0]
        return _conflict(
            "role", f"the line printing {v} is '{x.label}', not a trade receivable"
        )
    return None


def _ar_change(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    held = [x for x in col.lines("CF") if _close(abs(x.value), abs(v), half, x.unit)]
    if held and all(_non_trade(x.label, _header(col.st, col, x, "CF")) for x in held):
        return _conflict(
            "role",
            f"the line printing {v} is '{held[0].label}', not the trade receivable change",
        )
    return None


def _interest_expense(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    stated = []
    for tag in (
        "InterestExpense",
        "InterestExpenseNonoperating",
        "InterestExpenseDebt",
    ):
        got = col.fact(tag)
        if got is not None:
            if _close(abs(v), abs(got[0]), half, got[1]):
                break
            stated.append((tag, got))
    else:
        if stated:
            tag, got = stated[0]
            income = col.fact("InvestmentIncomeInterest")
            if income is not None and _close(
                abs(v) - abs(income[0]), abs(got[0]), half, got[1], income[1]
            ):
                return _agree(
                    "cross",
                    f"{tag} {got[0]} is {v} less interest income {income[0]}: a net figure",
                )
            return _conflict("cross", f"the filing states {tag} = {got[0]}, not {v}")
    paid = col.fact("InterestPaidNet") or col.fact("InterestPaid")
    if (
        paid is not None
        and paid[0]
        and Decimal("0.8") <= abs(v) / abs(paid[0]) <= Decimal("1.25")
    ):
        return _agree("cross", f"interest paid {paid[0]} is within 25% of {v}")
    return None


def _cash(col: Column, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    # line by line, not one per tag: the beginning and ending balance lines share their tag
    end = Column(col.st, col.ddate, 0)
    for p in col.st.lines_on("CF"):
        got = end.fact(p.tag)
        if (
            got is None
            or not _rx(r"cash").search(p.label)
            or _rx(r"beginning|increase|decrease").search(p.label)
        ):
            continue
        if _close(v, got[0], half, got[1]):
            return _agree("cross", f"the cash flow ends at '{p.label}' {got[0]}")
    return None


def _per_share(
    col: Column, dp: str, v: Decimal, half: Decimal
) -> dict[str, Any] | None:
    kind = "Diluted" if "diluted" in dp else "Basic"
    shares_tag = (
        "WeightedAverageNumberOfDilutedSharesOutstanding"
        if kind == "Diluted"
        else "WeightedAverageNumberOfSharesOutstandingBasic"
    )
    income = col.fact("NetIncomeLoss")
    other = (
        col.fact(shares_tag)
        if dp.endswith("_eps")
        else col.fact(f"EarningsPerShare{kind}")
    )
    if income is None or other is None or v == 0 or other[0] == 0:
        return None
    per, shares = (v, other[0]) if dp.endswith("_eps") else (other[0], v)
    if _close(
        per * shares,
        income[0],
        Decimal("0.005") * abs(shares),
        Decimal("0.03") * abs(income[0]),
    ):
        return _agree(
            "identity", f"{kind.lower()} EPS x shares = net income {income[0]}"
        )
    return None  # preferred dividends and two-class EPS break the product without the value being wrong


def _matches(found: list[Line], v: Decimal, half: Decimal) -> list[Line] | None:
    """The lines whose value, alone or summed (signed or as magnitudes, among the first 6), is v."""
    for x in found:
        if _close(abs(v), abs(x.value), half, x.unit):
            return [x]
    pool = found[:6]
    for n in range(2, len(pool) + 1):
        for some in combinations(pool, n):
            units = [half, *(x.unit for x in some)]
            for total in (
                sum((x.value for x in some), Decimal(0)),
                sum((abs(x.value) for x in some), Decimal(0)),
            ):
                if _close(abs(v), abs(total), *units):
                    return list(some)
    return None


def _labelled(col: Column, dp: str, v: Decimal, half: Decimal) -> dict[str, Any] | None:
    stmt, keep, drop = _LABELLED[dp]
    if stmt == "BS":
        col = Column(col.st, col.ddate, 0)
    lines = col.lines(stmt)
    if dp.startswith("cash_paid_for_"):
        # the supplemental block under the statement, never the interest or tax lines inside its sections
        totals = _find(lines, _CF_SECTION["cash_flow_financing"])
        lines = [x for x in lines if totals and x.line > totals[-1].line]
    found = _find(lines, keep, drop)
    if not found:
        return None
    if some := _matches(found, v, half):
        names = " + ".join(f"'{x.label}' {x.value}" for x in some)
        return _agree("label_line", f"the line(s) the filing labels as {dp}: {names}")
    if dp == "ppe_net":
        gross = _find(
            lines,
            _rx(r"(property|plant|equipment|premises|fixed assets)"),
            _rx(r"(accumulated|net|lease)"),
        )
        less = _find(lines, _rx(r"accumulated (depreciation|amortization)|^less"))
        for g in gross:
            for a in less:
                if _close(abs(v), abs(g.value) - abs(a.value), half, g.unit, a.unit):
                    return _agree(
                        "label_line",
                        f"'{g.label}' {g.value} less '{a.label}' {a.value}",
                    )
    if any(_COMBINED.search(x.label) for x in found):
        for tag in _OWN_ELEMENT.get(dp, ()):
            if (got := col.fact(tag)) is not None:
                if _close(abs(v), abs(got[0]), half, got[1]):
                    return _agree(
                        "cross",
                        f"the face line is combined; the filing states {tag} = {got[0]}",
                    )
                break
    names = "; ".join(f"'{x.label}' {x.value}" for x in found[:4])
    return _conflict(
        "label_line",
        f"no line the filing labels as {dp}, and no sum of them, is {v}: {names}",
    )


def check(
    st: FilingStructure | None,
    data_point: str,
    value: Decimal | None,
    period_end: date,
    grain: str,
    later: FilingStructure | None = None,
    group: str | None = None,
) -> dict[str, Any]:
    """The independent reading of one cell. `data_point` with or without the _resolved suffix. `later` is the next year's
    filing of the same company, whose prior-year column is read by label when this filing offers no reading; `group` is the
    company's sector template group."""
    dp = data_point.removesuffix("_resolved").removesuffix("_sanity")
    qtrs = GRAIN_QTRS.get(grain)
    if st is None or value is None or qtrs is None:
        return _res(
            NO_CHECK, "none", "no filing structure, value or column for this cell"
        )
    ddate = fsn_ddate(period_end)
    if not any(k[1] == ddate for k in st.num):
        ddate = next((k[1] for k in st.num if fsn_end_matches(k[1], period_end)), ddate)
    col = Column(st, ddate, qtrs)
    v = value
    half = _half_unit(v, None) if v == int(v) else Decimal("0.005")
    # the shown value is stored at full precision; its own slack is at most one unit of what the filer printed
    half = min(half, abs(v) / 2000) if v else half
    out: dict[str, Any] | None = None
    if dp in ("total_assets", "total_liabilities", "stockholders_equity"):
        out = _bs(col, dp, v, half)
    elif dp in _CF_SECTION:
        out = _cf_section(col, dp, v, half)
    elif dp == "net_income":
        out = _net_income(col, v, half)
    elif dp == "revenue":
        out = _revenue(col, v, half, group)
    elif dp in (
        "gross_profit",
        "operating_income",
        "income_before_tax",
        "income_tax_expense",
    ):
        out = _pl_identity(col, dp, v, half)
    elif dp == "other_income_expense_net":
        out = _other_income(col, v, half)
    elif dp in _SECTION:
        out = _section_sum(col, dp, v, half)
    elif dp == "accounts_receivable":
        out = _receivable(col, v, half)
    elif dp == "cf_ar_change":
        out = _ar_change(col, v, half)
    elif dp == "interest_expense":
        out = _interest_expense(col, v, half)
    elif dp == "cash_and_equivalents":
        out = _cash(col, v, half)
    elif dp in (
        "basic_eps",
        "diluted_eps",
        "weighted_basic_shares",
        "weighted_diluted_shares",
    ):
        out = _per_share(col, dp, v, half)
    elif dp in _LABELLED:
        out = _labelled(col, dp, v, half)
    if out is None and later is not None and dp in _LABELLED:
        if (got := _labelled(Column(later, ddate, qtrs), dp, v, half)) is not None:
            out = _res(
                got["status"],
                "cross_period",
                f"prior-year column of {later.adsh}: {got['why']}",
            )
    return out or _res(
        NO_CHECK,
        "none",
        f"the filing offers no independent route to {dp} for this column",
    )


def later_filing(
    st: FilingStructure, structures: dict[str, FilingStructure], grain: str
) -> FilingStructure | None:
    """Among the filings already loaded, the same company's filing of the same kind about a year after `st`."""
    if st.period is None:
        return None
    form = "10-Q" if grain == "Q" else "10-K"
    found = [
        s
        for s in structures.values()
        if s.cik == st.cik
        and s.form == form
        and s.period
        and 300 <= (s.period - st.period).days <= 430
    ]
    return min(found, key=lambda s: (s.filed or date.max, s.adsh), default=None)


def apply_independent(
    proofs: Iterable[Any],
    structures: dict[str, FilingStructure],
    mode: str,
    group: str | None = None,
) -> dict[str, int]:
    """Record the independent reading on every PROVEN proof that does not carry one. `mode` is the flag's (common/
    rule_flags): off does nothing; dry_run records it, with what `on` would do, and changes no verdict; on turns a
    conflict into DISAGREE. A cell nothing can test stays PROVEN and says no_independent_check. Returns the counts by
    status."""
    counts: dict[str, int] = {}
    if mode == OFF:
        return counts
    for p in proofs:
        if p.verdict != "PROVEN" or RULE_KEY in p.checks:
            continue
        s = p.shown
        if s.is_derived:
            got = _res(
                NO_CHECK,
                "none",
                "a derived period is printed by no column of the filing",
            )
        elif not s.value:
            got = _res(NO_CHECK, "none", "a zero is not testable by arithmetic")
        else:
            st = structures.get(s.accession)
            later = later_filing(st, structures, s.period_grain) if st else None
            got = check(
                st,
                s.data_point_name,
                s.value,
                s.period_end,
                s.period_grain,
                later,
                group,
            )
        conflict = got["status"] == CONFLICT
        got["mode"] = mode
        got["would_verdict"] = "DISAGREE" if conflict else p.verdict
        p.checks[RULE_KEY] = got
        if conflict and mode == ON:
            # only a row whose verdict this rule decided records its version (proof/rules.py): an observation does not,
            # so a later version rewrites only the rows whose reading changes
            p.checks[DECIDED_KEY] = True
        if conflict and mode == ON:
            p.verdict, p.reason_code, p.reason_text = (
                "DISAGREE",
                CONFLICT_REASON,
                got["why"],
            )
        counts[got["status"]] = counts.get(got["status"], 0) + 1
    return counts
