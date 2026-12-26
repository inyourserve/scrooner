"""X252 (rule omitted_lines): a total is not PROVEN while the filing prints a line of it that the claim leaves out
without a recorded reason. A post-pass of the cell proof (2026-12-26).

The component proof adds up the parts the company's map names, so it cannot see a missing one: CACC total_debt
2017-12-31 was PROVEN at 2,528.0M without the face 'Senior notes' of 542.8M, DKS 2018-05-05 at 63.953M without the
280.1M revolver. Two looks, both at the shown value's own filing and column:

  debt face lines  every balance sheet liability line that reads as borrowed money (tag or printed label, independent
                   of the resolver's tag list), for total_debt;
  calc children    every calc child of the printed total of the data point's caption (CAPTION_TOTALS) that the claim
                   adds from.

A line is left out WITH a reason when it is inside (or contains) a claimed line by the calc arcs, when a claimed
including-current or all-debt total holds it, when the face debt lines add up to the shown value anyway, or when it is
by definition not the data point (EXCLUSIONS). Every exclusion is written to checks.omitted_lines. Otherwise the cell
is UNCHECKED (open): the pattern that finds a line can be wrong, so it never says DISAGREE. It only lowers a verdict.
"""

from __future__ import annotations

import re
from decimal import Decimal

from scrooner_pipeline.common.tag_aliases import with_aliases
from scrooner_pipeline.proof.filing_signs import base_name
from scrooner_pipeline.proof.fsn import FilingStructure, PreLine, fsn_ddate
from scrooner_pipeline.proof.prove import (
    GRAIN_QTRS,
    PROVEN,
    UNCHECKED,
    Proof,
    uom_matches,
)

CHECK_KEY = "omitted_lines"

DEBT_TAG = re.compile(
    r"Debt|Borrowing|NotesPayable|SeniorNotes|SeniorLongTermNotes|LongTermNotes|ConvertibleNotes|SubordinatedNotes|"
    r"LinesOfCredit|LineOfCredit|LoansPayable|BankLoans|CommercialPaper|Debenture|BondsPayable|FinanceLease|CapitalLease|"
    r"FederalHomeLoanBankAdvances|SecuredFinancing"
)
DEBT_LABEL = re.compile(
    r"(?i)\b(debt|borrowings?|notes? payable|senior notes|convertible (senior )?notes|subordinated notes|loans? payable|"
    r"term loans?|lines? of credit|revolving|credit facilit(y|ies)|secured financing|mortgages?( notes?| payable| loans?)|"
    r"commercial paper|debentures?|bonds payable|finance lease|capital lease)\b"
)
# (reason, pattern on 'tag | label'): by definition not the data point
EXCLUSIONS: dict[str, tuple[tuple[str, re.Pattern], ...]] = {
    "total_debt": (
        ("operating_lease", re.compile(r"(?i)operating[ -]?lease")),
        (
            "interest_not_principal",
            re.compile(r"(?i)interest ?payable|accrued ?interest"),
        ),
        (
            "not_an_instrument",
            re.compile(
                r"(?i)issuance ?cost|deferred (debt|financing)|discount on|fair ?value|receivable|allowance|derivative"
            ),
        ),
        (
            "secured_funding_like_deposits",
            re.compile(
                r"(?i)federal ?funds ?purchased|securities ?(sold under|loaned)|repurchase agreement"
            ),
        ),
        ("royalty_sale", re.compile(r"(?i)sale ?of (future )?royalt")),
        ("trade_payable", re.compile(r"^AccountsPayable(?!.*NotesPayable)")),
        (
            "equity_not_a_liability",
            re.compile(
                r"^(TemporaryEquity|PreferredStock|CommonStock|AdditionalPaidInCapital)"
            ),
        ),
    ),
    "operating_expenses": (
        (
            "cost_of_revenue_not_operating_expense",
            re.compile(r"^CostOf\w*(Revenue|Sold|Sales|Services|Goods)"),
        ),
        (
            "not_an_operating_expense",
            re.compile(
                r"^(Other)?Nonoperating|^InterestExpense|^InterestAndDebt|^IncomeTax"
            ),
        ),
    ),
}
# data point -> the printed totals of its caption
CAPTION_TOTALS: dict[str, frozenset[str]] = {
    "total_debt": frozenset({"DebtLongtermAndShorttermCombinedAmount", "LongTermDebt"}),
    "operating_expenses": frozenset({"OperatingExpenses", "CostsAndExpenses"}),
    "cost_of_revenue": frozenset({"CostOfRevenue", "CostOfGoodsAndServicesSold"}),
    "sga_expense": frozenset({"SellingGeneralAndAdministrativeExpense"}),
    "depreciation_and_amortization": frozenset(
        {"DepreciationDepletionAndAmortization", "DepreciationAndAmortization"}
    ),
    "accounts_payable": frozenset({"AccountsPayableCurrent"}),
    "revenue": frozenset({"Revenues"}),
}
# a claimed total that holds face lines the calc arcs do not link to it
HOLDS: dict[str, re.Pattern] = {
    "DebtLongtermAndShorttermCombinedAmount": re.compile(r"."),
    "LongTermDebt": re.compile(r"^LongTermDebt(Current|Noncurrent)$"),
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": re.compile(
        r"^(LongTermDebt|FinanceLease|CapitalLease)"
    ),
}


def claimed_tags(p: Proof) -> set[str]:
    c = p.shown.claim
    raw = {*p.shown.tags} if c is None else {*c.tags, *(t for _s, t in c.parts)}
    if (
        p.position_tag
    ):  # a concept proof's located line; a component sum's tags joined by '+'
        raw |= set(p.position_tag.split("+"))
    return {a for t in raw for a in with_aliases(t.split("[")[0])}


def _value(st: FilingStructure, tag: str, ddate, qtrs: int) -> Decimal | None:
    for v in st.num.get((tag, ddate, qtrs), []):
        if uom_matches(v.uom, "money", st.currency):
            return v.value
    return None


def _below(st: FilingStructure, tag: str) -> set[str]:
    seen: set[str] = set()
    todo = [tag]
    while todo:
        for child, _neg in st.calc_children.get(todo.pop(), ()):
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return seen


def _above(st: FilingStructure, tag: str) -> set[str]:
    seen: set[str] = set()
    todo = [tag]
    while todo:
        for parent in st.calc_parents.get(todo.pop(), ()):
            if parent not in seen:
                seen.add(parent)
                todo.append(parent)
    return seen


def _liability_line(st: FilingStructure, line: PreLine, face: list[PreLine]) -> bool:
    """A balance sheet line of the liability side: by its calc ancestors, else (no arcs) after the total assets line."""
    above = _above(st, line.tag) - {"LiabilitiesAndStockholdersEquity"}
    if above:
        if any(a.startswith("StockholdersEquity") for a in above):
            return False
        if any(a.startswith("Liabilities") for a in above):
            return True
        if any(a.startswith("Assets") for a in above):
            return False
    ends = [ln.line for ln in face if ln.tag == "Assets" and ln.report == line.report]
    return bool(ends) and line.line > max(ends)


def _why_left_out(
    st: FilingStructure, name: str, tag: str, label: str, claimed: set[str]
) -> str | None:
    if (_below(st, tag) | _above(st, tag)) & claimed:
        return "inside_claimed_line"
    for total, holds in HOLDS.items():
        if total in claimed and holds.search(tag):
            return f"inside_claimed_total:{total}"
    for reason, pattern in EXCLUSIONS.get(name, ()):
        if pattern.search(tag) or pattern.search(f"{tag} | {label}"):
            return reason
    return None


def omitted_lines(
    st: FilingStructure, p: Proof
) -> tuple[list[dict[str, str]], list[dict[str, str]]] | None:
    """(omitted without a reason, left out with one), or None when the rule has nothing to look at. Pure."""
    shown = p.shown
    name = base_name(shown.data_point_name)
    qtrs = GRAIN_QTRS.get(shown.period_grain)
    if name not in CAPTION_TOTALS or qtrs is None:
        return None
    ddate = fsn_ddate(shown.period_end)
    claimed = claimed_tags(p)
    lines: dict[str, str] = {}  # tag -> where it was seen
    labels: dict[str, str] = {}
    face: dict[str, Decimal] = {}
    looked = False
    if name == "total_debt" and qtrs == 0:
        bs = st.lines_on("BS")
        for ln in bs:
            if not (DEBT_TAG.search(ln.tag) or DEBT_LABEL.search(ln.label)):
                continue
            v = _value(st, ln.tag, ddate, qtrs)
            if v is None or not _liability_line(st, ln, bs):
                continue
            looked = True
            face[ln.tag] = v
            labels[ln.tag] = ln.label
            if v != 0:
                lines[ln.tag] = "face_line"
    for total in CAPTION_TOTALS[name]:
        if total in claimed:
            continue
        # a PRINTED total and its printed lines only: a note's calc tree (maturities, discounts, gross to net) is no
        # caption of the statement
        stmts = {ln.stmt for ln in st.pre if ln.tag == total}
        printed = {ln.tag for ln in st.pre if ln.stmt in stmts}
        kids = [c for c, _n in st.calc_children.get(total, ()) if c in printed]
        if not any(k in claimed for k in kids):
            continue
        looked = True
        for k in kids:
            if _value(st, k, ddate, qtrs):
                lines.setdefault(k, f"calc_child_of:{total}")
    if not looked:
        return None
    omitted: list[dict[str, str]] = []
    excluded: list[dict[str, str]] = []
    # the face debt lines (no subtotal counted twice, excluded ones out) already add up to the shown value
    countable = (
        [
            t
            for t in face
            if not (_below(st, t) & set(face))
            and not any(
                r.search(f"{t} | {labels[t]}") for _why, r in EXCLUSIONS["total_debt"]
            )
        ]
        if face
        else []
    )
    tol = Decimal("1.5") * Decimal(10) ** shown.presentation_scale
    ties = (
        bool(countable)
        and abs(sum((face[t] for t in countable), Decimal(0)) - shown.value) <= tol
    )
    for tag, where in lines.items():
        if tag in claimed or any(a in claimed for a in with_aliases(tag)):
            continue
        value = str(_value(st, tag, ddate, qtrs))
        why = _why_left_out(st, name, tag, labels.get(tag, ""), claimed)
        if why is None and _value(st, tag, ddate, qtrs) == shown.value:
            why = "equals_shown_value"
        if why is None and ties and where == "face_line":
            why = "face_lines_tie_to_shown"
        row = {"tag": tag, "value": value, "where": where}
        if why is None:
            omitted.append(row)
        else:
            excluded.append({**row, "reason": why})
    return omitted, excluded


def apply_omitted_lines(
    proofs: list[Proof], structures: dict[str, FilingStructure]
) -> int:
    """Post-pass over a company's proofs (in place). Returns the number of PROVEN cells left open."""
    n = 0
    for p in proofs:
        if p.verdict != PROVEN:
            continue
        st = structures.get(p.position_accession or "")
        if st is None:
            continue
        got = omitted_lines(st, p)
        if got is None:
            continue
        omitted, excluded = got
        p.checks[CHECK_KEY] = {
            "status": "fail" if omitted else "pass",
            "omitted": omitted,
            "excluded": excluded,
        }
        if not omitted:
            continue
        p.verdict, p.reason_code = UNCHECKED, None
        p.reason_text = (
            "omitted_lines: the filing prints "
            + ", ".join(f"{o['tag']} {o['value']} ({o['where']})" for o in omitted)
            + " that the claim leaves out without a reason"
        )
        n += 1
    return n
