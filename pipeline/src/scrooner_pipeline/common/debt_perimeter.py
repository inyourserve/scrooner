"""ONE total_debt perimeter decision for the resolver (data-team/tags/line_map/tools/total_debt.py) and the proof
(proof/perimeter.py). Stdlib only, so the line_map tools import it too.

Founder decision 2026-11-04 (doc 02, item 5): total debt includes finance leases, note ones too. A note finance lease
is therefore owed unless the filing places it inside a debt line the total already carries (the 6da603da0 guard: by
name, value or calc arc). `note_lease_inside` is that decision; both callers pass the evidence they hold and act on
the answer. An unknown location is not evidence: the lease is added (the company's own location list in its other
filings is evidence: IBM 2021-23 'in').

The filer's location list (FinanceLease*StatementOfFinancialPositionExtensibleList) is an instance fact FSN does not
keep: the resolver reads it from the instance and writes the answer as a flag on its row (`flag`); the proof reads it
back from that row (`extensible_list_in_flags`), so both decide from the same evidence.

`current_inside_total`: a face current-debt line beside a claimed figure that includes current maturities
(LongTermDebt, LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities) is inside that figure when the face
current line plus a face noncurrent line add up to it (VST FY2022: 38 + 11,933 = 11,971).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple

# evidence kind -> flag text the resolver writes (and the proof matches)
INSIDE_FLAGS: dict[str, str] = {
    "extensible_list": "finance lease inside a debt line (ExtensibleList 'in'): not added",
    "calc_parent": "finance lease inside a debt line (calc parent): not added",
    "ltd_tie": "finance lease inside long-term debt (face LTD = note LongTermDebt + lease): not added",
    "company_extensible_list": "finance lease inside a debt line in the company's other filings (ExtensibleList 'in'): not added",
    "equals_debt_line": "finance lease equals a face debt line: inside it, not added",
    "debt_and_lease_total": "a debt-and-finance-lease total exists: not added",
}
OUTSIDE_EXTENSIBLE_LIST = "ExtensibleList: out"
# a debt-AND-lease total (LongTermDebtAndFinanceLease*), not the lease schedule (FinanceLeaseLiabilityPaymentsDue*)
DEBT_AND_LEASE_TOTAL = re.compile(
    r"^(DebtCurrentAndFinanceLease|LongTermDebtAndFinanceLease)\w*$"
)


def note_lease_inside(
    *,
    extensible_list: str | None,
    calc_parents: Iterable[str],
    debt_lines: Iterable[str],
    ltd_tie: bool = False,
    equals_debt_line: bool = False,
    debt_and_lease_total: bool = False,
    company_extensible_list: bool = False,
) -> str | None:
    """The evidence kind placing a note finance lease inside a debt line the total carries, else None (the lease is
    owed and added). `extensible_list` is the filer's location answer ('in', 'out' or None); `calc_parents` the
    lease's calc parents; `debt_lines` the debt lines the total carries; `company_extensible_list` the company's own
    location list says 'in' in its other filings (sample 2026-12-22, seed 20261222: 13 of 32 such filings state the
    lease inside a debt line in their own words, 1 outside: the evidence holds)."""
    parents = set(calc_parents)
    debt = set(debt_lines)
    if extensible_list == "out":
        return None
    if extensible_list is None and parents and not parents & debt:
        return None  # a calc arc under a non-debt line: outside
    if extensible_list == "in":
        return "extensible_list"
    if parents & debt:
        return "calc_parent"
    if ltd_tie:
        return "ltd_tie"
    if company_extensible_list:
        return "company_extensible_list"
    if equals_debt_line:
        return "equals_debt_line"
    if debt_and_lease_total:
        return "debt_and_lease_total"
    return None


def flag(kind: str) -> str:
    return INSIDE_FLAGS[kind]


def company_extensible_list_in_flags(flags: str | None) -> bool:
    """The resolver row records that the company's other filings place the lease inside a debt line."""
    return INSIDE_FLAGS["company_extensible_list"] in (flags or "")


def extensible_list_in_flags(flags: str | None) -> str | None:
    """The filer's location answer recorded on a resolver row: 'in', 'out' or None."""
    text = flags or ""
    if INSIDE_FLAGS["extensible_list"] in text:
        return "in"
    if OUTSIDE_EXTENSIBLE_LIST in text:
        return "out"
    return None


def current_inside_total(
    current: Decimal, noncurrent: Iterable[Decimal], total: Decimal, tol: Decimal
) -> bool:
    """The face current line is inside `total` (a figure including current maturities): current plus one face
    noncurrent line equals it within `tol`."""
    return any(abs(current + n - total) <= tol for n in noncurrent)


# X249: a component already inside a printed parent line of the same filing is not added again. ONE decision for the
# company tag map's component sum, the structural resolver (line_map/tools/total_debt.py) and the proof.
class Part(NamedTuple):
    """One component of a sum: `on_face` = the filing prints it as its own balance-sheet line."""

    tag: str
    value: Decimal
    on_face: bool


_LEASE_PART = re.compile(r"^(FinanceLeaseLiability|CapitalLeaseObligations)")
_LEASE_ELEMENT = re.compile(
    r"^(LongTermDebtAndCapitalLeaseObligations|DebtAndCapitalLeaseObligations|LongTermDebtAndFinanceLease"
    r"|DebtCurrentAndFinanceLease|LongTermDebtCurrentAndFinanceLease)"
)
_LEASE_WORDS = re.compile(
    r"(?i)\b(finance|financing|capital)[- ]leases?\b|\blease obligations?\b"
)
_LEASE_EXCLUDED = re.compile(r"(?i)\b(exclud\w+|net of|less)\b[^,;()]*\blease")
_LEASE_CAPTION = re.compile(r"(?i)\bleases?\b")
_OPERATING = re.compile(r"(?i)\boperating\b|right[- ]of[- ]use")
_DEBT_WORDS = re.compile(r"(?i)\b(debt|borrowings?|notes?|loans?)\b")
_NONCURRENT_LABEL = re.compile(
    r"(?i)non-?current|\b(net of|less|excluding|after|due after)\b[^,;]*\b(current|one year)|^\W*long[- ]term"
)
_CURRENT_PORTION = re.compile(r"(?i)\bcurrent (portion|maturit\w+|installments?)\b")
_CURRENT_LABEL = re.compile(r"(?i)\bcurrent\b|\bshort[- ]term\b|due within one year")


def _side(tag: str, label: str = "") -> str | None:
    """'current' | 'noncurrent' | 'total' | None (unknown) of a debt or lease line, by element, else by its label."""
    if "IncludingCurrentMaturities" in tag or tag == "DebtAndCapitalLeaseObligations":
        return "total"
    if tag.endswith("Noncurrent") or tag == "LongTermDebtAndCapitalLeaseObligations":
        return "noncurrent"
    if tag.endswith("Current") or tag == "DebtCurrent":
        return "current"
    if _LEASE_PART.match(tag):
        return "total"
    if _NONCURRENT_LABEL.search(label):
        return "noncurrent"
    return "current" if _CURRENT_LABEL.search(label) else None


def parts_inside_parents(
    parts: Sequence[Part],
    bs_labels: Mapping[str, str],
    arcs: Iterable[tuple[str, str]],
    extensible_list: str | None = None,
) -> dict[int, tuple[str, str]]:
    """{index of a part: (evidence, parent tag)} for the parts another part of the sum already contains. All inputs are
    one filing's: `bs_labels` {tag: printed label} of its balance sheet, `arcs` its ADDING calc arcs (parent, child).

      calc_child       the part is a calculation descendant of another part;
      label            a NOTE finance/capital lease and a claimed line of the same side whose label names the lease
                       ('... including finance lease obligations');
      element          the same, the line's element being a debt-AND-lease element, on a balance sheet that prints no
                       separate lease caption (LSTR: 67,289 noncurrent lease inside 'Long-term debt' 137,289);
      current_portion  a NOTE LongTermDebtCurrent and a claimed current debt line carrying the same figure, or stating
                       it holds the current portion (WST: 'Notes payable and other current debt' 2,200).

    A line smaller than the part cannot hold it. A lease the filer's location list puts 'out', or a calc arc puts under
    a line outside the sum, is never inside. No evidence: the part is added as before."""
    kids: dict[str, set[str]] = {}
    parents: dict[str, set[str]] = {}
    for p, c in arcs:
        kids.setdefault(p, set()).add(c)
        parents.setdefault(c, set()).add(p)

    def below(tag: str) -> set[str]:
        seen: set[str] = set()
        stack = [tag]
        while stack:
            for c in kids.get(stack.pop(), ()):
                if c not in seen:
                    seen.add(c)
                    stack.append(c)
        return seen

    out: dict[int, tuple[str, str]] = {}
    under = {q.tag: below(q.tag) for q in parts}
    for i, x in enumerate(parts):
        for j, q in enumerate(parts):
            if (
                i == j
                or x.tag == q.tag
                or x.tag not in under[q.tag]
                or q.tag in under[x.tag]
            ):
                continue
            sides = {
                _side(x.tag, bs_labels.get(x.tag, "")),
                _side(q.tag, bs_labels.get(q.tag, "")),
            }
            # fsn keeps no role per arc: a note's roll-up can put current debt under a noncurrent element (CBRE FY2019)
            if sides != {"current", "noncurrent"} and q.value >= x.value:
                out[i] = ("calc_child", q.tag)
    separate_lease_caption = any(
        _LEASE_CAPTION.search(lb)
        and not _DEBT_WORDS.search(lb)
        and not _OPERATING.search(lb)
        for lb in bs_labels.values()
    )
    for i, x in enumerate(parts):
        if i in out or x.on_face:
            continue
        lease = bool(_LEASE_PART.match(x.tag))
        if not lease and x.tag != "LongTermDebtCurrent":
            continue
        claimed = {q.tag for q in parts}
        if lease and (
            extensible_list == "out"
            or any(
                p not in claimed and not _LEASE_PART.match(p)
                for p in parents.get(x.tag, ())
            )
        ):
            continue
        side = _side(x.tag)
        for j, q in enumerate(parts):
            if i == j or j in out or not q.on_face or q.value < x.value or not x.value:
                continue
            label = bs_labels.get(q.tag, "")
            if lease:
                if _LEASE_PART.match(q.tag) or _side(q.tag, label) not in (
                    side,
                    "total",
                ):
                    continue
                if _LEASE_WORDS.search(label) and not _LEASE_EXCLUDED.search(label):
                    out[i] = ("label", q.tag)
                elif _LEASE_ELEMENT.match(q.tag) and not separate_lease_caption:
                    out[i] = ("element", q.tag)
            elif _side(q.tag, label) == "current" and (
                q.value == x.value
                or (_CURRENT_PORTION.search(label) and _DEBT_WORDS.search(label))
            ):
                out[i] = ("current_portion", q.tag)
            if i in out:
                break
    return out


def could_be_inside(tags: Iterable[str]) -> bool:
    """Cheap pre-filter: only a lease part or the current portion beside another part can be inside by X249."""
    ts = list(tags)
    return len(ts) > 1 and any(
        _LEASE_PART.match(t) or t == "LongTermDebtCurrent" for t in ts
    )


def inside_flag(tag: str, evidence: str, parent: str) -> str:
    return f"X249: {tag} is already inside {parent} ({evidence}): not added"
