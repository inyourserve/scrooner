"""Component sums whose missing part the shown filing never presents (rule component_part_not_presented).

A component cell (operating expenses, other income, total debt, D&A as a sum of the parts the company's map names) is
UNCHECKED 'component sum not provable' when one of its parts has no value in the shown filing's column. When the part is
no line on ANY face statement of that filing (no income statement, balance sheet or cash-flow line under the tag or
its aliases, and no value at the column), the filing does not present the item that year: it contributes nothing to
what the filing prints. The cell is then re-proved with that part as an absent part (prove_component's absent-part
path) and the result is taken ONLY when it is PROVEN: the shown value equals the signed sum of the parts the filing
does print, within their printed rounding. Anything else leaves the cell exactly as it was (the rule never demotes).

Examples (top-1000 OPEN cells 2026-12-21): AMD FY2016 operating expenses 1,375M = the printed parts, the litigation and
intangible-impairment parts of the map not presented that year; KSS FY2024 total debt 1,154M with the
LongTermDebtAndCapitalLeaseObligations* parts of another era not presented.
"""

from __future__ import annotations

from dataclasses import fields, replace

from scrooner_pipeline.common.tag_aliases import with_aliases
from scrooner_pipeline.proof.fsn import FilingStructure
from scrooner_pipeline.proof.prove import (
    NOTE_STMTS,
    PROVEN,
    UNCHECKED,
    Proof,
    prove_component,
)

CHECK_KEY = "component_part_not_presented"


def not_presented_parts(st: FilingStructure, p: Proof) -> tuple[str, ...] | None:
    """The missing parts of an UNCHECKED component proof when EVERY one is a plain tag the filing prints on no face
    statement (aliases included), at least one part was found and none is off its statement; else None. Pure."""
    cp = p.checks.get("component_parts") or {}
    missing = list(cp.get("missing") or [])
    if (
        p.verdict != UNCHECKED
        or not missing
        or cp.get("not_on_statement")
        or not cp.get("found")
        or cp.get("why")
    ):
        return None
    face = {ln.tag for ln in st.pre if ln.stmt not in NOTE_STMTS}
    for tag in missing:
        if "[" in tag or any(alt in face for alt in with_aliases(tag)):
            return None
    return tuple(missing)


def apply_absent_parts(
    proofs: list[Proof], structures: dict[str, FilingStructure]
) -> int:
    """Post-pass over a company's proofs (in place), before the identities. Returns the number of cells turned PROVEN."""
    n = 0
    for p in proofs:
        sh = p.shown
        if sh.claim is None or sh.claim.kind != "component":
            continue
        st = structures.get(p.position_accession or "")
        if st is None:
            continue
        absent = not_presented_parts(st, p)
        if absent is None:
            continue
        again = prove_component(
            replace(sh, zero_parts=tuple(sh.zero_parts) + absent),
            st,
            Proof(shown=sh, verdict=UNCHECKED),
        )
        if again.verdict != PROVEN:
            continue
        again.checks["component_parts"]["evidence"] = "part_not_presented_in_filing"
        again.checks[CHECK_KEY] = {"parts": list(absent), "accession": st.adsh}
        for f in fields(Proof):
            if f.name != "shown":
                setattr(p, f.name, getattr(again, f.name))
        n += 1
    return n
