"""Pure decisions for a Reviewer Desk change: no database, no files, Decimal end to end.

A reviewer's word never becomes a value (hard rule): every verdict here is a comparison with what the FILING prints
(FSN value of the line's tag at the cell's period, at the filer's own scale and sign). Evidence label: FILING-CHECKED
when the structure came from fsn.* rows of the accession the reviewer named; this module only compares.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine, fsn_ddate

INTAKE_VERSION = "review_intake@1"
SYNC_VERSION = "review_sync@1"

# reporting grain -> duration quarters in the FSN value (instant 0)
GRAIN_QTRS = {"FY": 4, "I": 0, "Q": 1}


@dataclass(frozen=True)
class Decision:
    status: str
    detail: str
    filing_value: Decimal | None = None
    new_value: Decimal | None = None
    rule_id: str | None = None
    extra: dict[str, Any] = field(
        default_factory=dict
    )  # goes into versions (cell key, matched sign)


def tolerance(dcml: int | None) -> Decimal:
    """Half a unit of the filer's own rounding: a filing reported in millions (dcml -6) prints 4,374 for 4,374,123,000."""
    if dcml is None or dcml >= 0:
        return Decimal(0)
    return Decimal(5) * Decimal(10) ** (-dcml - 1)


def money(v: Decimal) -> str:
    return f"{v:,.0f}" if v == v.to_integral_value() else f"{v:,f}"


def find_line(
    s: FilingStructure, report: int | None, line: int | None, tag: str | None
) -> PreLine | None:
    """The statement line the reviewer named: (report, line) wins; otherwise the first line of that tag."""
    if report is not None and line is not None:
        for p in s.pre:
            if p.report == report and p.line == line:
                return p
        return None
    if tag:
        return next((p for p in s.pre if p.tag == tag), None)
    return None


def filing_values(
    s: FilingStructure, tag: str, period_end: date, grain: str
) -> list[NumValue]:
    """Distinct undimensioned values of `tag` at the cell's period (FSN ddate) and duration."""
    qtrs = GRAIN_QTRS.get(grain)
    if qtrs is None:
        return []
    seen: dict[tuple[Decimal, int | None], NumValue] = {}
    for v in s.num.get((tag, fsn_ddate(period_end), qtrs), []):
        seen.setdefault((v.value, v.dcml), v)
    return list(seen.values())


def decide_value_wrong(
    *,
    line: PreLine | None,
    values: list[NumValue],
    proposed: Decimal | None,
    served: Decimal | None,
    where: str,
) -> Decision:
    """value_wrong: confirmed_wrong when the filing equals the reviewer's reading and differs from what we served;
    proof_failed when the filing does not support it; needs_human when the machine cannot place the cell."""
    if proposed is None:
        return Decision(
            "needs_human",
            "The change has no value the reviewer read in the filing, so there is nothing to check; add the value and resubmit.",
        )
    if line is None:
        return Decision(
            "needs_human",
            f"The filing line named for {where} is not in the stored statement structure of that filing, so the value cannot be checked by machine; the data team must locate the line.",
        )
    if not values:
        return Decision(
            "needs_human",
            f"The filing has no stored value for {line.tag} at that period ({where}), so the check cannot be made by machine; the data team must read the filing page.",
        )
    distinct = {v.value for v in values}
    if len(distinct) > 1:
        shown = ", ".join(money(x) for x in sorted(distinct))
        return Decision(
            "needs_human",
            f"The filing stores several different values for {line.tag} at that period ({shown}); the data team must say which one is the printed line.",
        )
    v = values[0]
    tol = tolerance(v.dcml)
    raw = v.value
    printed = -raw if line.negating else raw
    matched: Decimal | None = None
    for cand in (printed, raw):
        if abs(cand - proposed) <= tol:
            matched = cand
            break
    prints = money(printed)
    if matched is None:
        return Decision(
            "proof_failed",
            f"The filing does not support this: line {line.tag} ({where}) prints {prints}, not {money(proposed)}.",
            filing_value=printed,
        )
    if served is not None and abs(served - matched) <= tol:
        return Decision(
            "proof_failed",
            f"The filing prints {money(matched)} for {line.tag} ({where}), which is the value we serve; nothing to correct.",
            filing_value=matched,
        )
    sv = f" while we serve {money(served)}" if served is not None else ""
    return Decision(
        "confirmed_wrong",
        f"Confirmed: the filing prints {money(matched)} for {line.tag} ({where}){sv}; the cell is now an exception item to fix at its root cause.",
        filing_value=matched,
        new_value=matched,
    )


def company_rule_id(ticker: str, tag: str) -> str:
    return f"company.{ticker}.{tag}"
