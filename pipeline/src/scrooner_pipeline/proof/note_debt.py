"""Note-only debt is not a pass (rule note_only_debt, Ritwik ruling 2026-12-26 with X244/X252).

A total debt cell that rests on an amount no balance sheet line prints may be PROVEN only when the note of the SAME
filing prints that amount in the period's column, with the sign read from the note's own presentation. The structure
store holds the presentation of the face statements only (proof/fsn.STATEMENTS), so no note print can be read today:
such a cell is UNCHECKED (note_print_not_read), which counts as unproven, never as a pass. A calculation arc of a note
role is not a print. Only ever lowers PROVEN. Pure.
"""

from __future__ import annotations

from decimal import Decimal

from scrooner_pipeline.proof.filing_signs import base_name
from scrooner_pipeline.proof.fsn import FilingStructure, fsn_ddate
from scrooner_pipeline.proof.prove import PROVEN, UNCHECKED, Proof, split_part

CHECK_KEY = "note_only_debt"


def _member_line_is_the_face_line(st: FilingStructure, tag: str, p: Proof) -> bool:
    """A member amount of a balance sheet tag is the face line only when the filing states no undimensioned value of
    that tag for the column; beside one, the member amount is a note breakdown of the printed line."""
    ddate = fsn_ddate(p.shown.period_end)
    return not any(t == tag and d == ddate for t, d, _q in st.num)


def note_only_amounts(st: FilingStructure, p: Proof) -> list[str]:
    """The non-zero amounts under a total debt proof that no balance sheet line of its filing prints."""
    face = {ln.tag for ln in st.lines_on("BS")}
    total = p.checks.get("printed_total") or {}
    if total.get("status") == "pass" and total.get("tag") in face:
        return []  # the shown figure is itself a printed balance sheet line
    parts = p.checks.get("component_parts") or {}
    if "found" not in parts:
        tag = p.position_tag
        return [tag] if tag and p.shown.value != 0 and tag not in face else []
    out: list[str] = []
    for f in parts["found"]:
        if Decimal(f["value"]) == 0:
            continue
        base, segs = split_part(f["tag"])
        printed = base in face and (
            not segs or _member_line_is_the_face_line(st, base, p)
        )
        if f.get("source") or not printed:  # an instance-sourced part is a note fact
            out.append(f["tag"])
    return out


def apply_note_only_debt(
    proofs: list[Proof], structures: dict[str, FilingStructure]
) -> int:
    """Post-pass over a company's proofs (in place). Returns the number of cells left UNCHECKED."""
    n = 0
    for p in proofs:
        if p.verdict != PROVEN or base_name(p.shown.data_point_name) != "total_debt":
            continue
        st = structures.get(p.position_accession or "")
        if st is None:
            continue  # no printed line was read (a stated zero): that rule's own evidence
        amounts = note_only_amounts(st, p)
        if not amounts:
            continue
        p.verdict, p.reason_code = UNCHECKED, None
        p.reason_text = (
            f"note_print_not_read: {amounts} of {st.adsh} is on no balance sheet line; the note's own print of the "
            "column is not stored, so the cell is not proven"
        )
        p.checks[CHECK_KEY] = {"status": "n/a", "note_only": amounts}
        n += 1
    return n
