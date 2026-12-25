"""Rule derived_parts (Stage 4 Prove, 2026-12-22): a derived FY or instant cell is PROVEN from its parts.

Why: a cell the filing does not print (canonical_fact family company_tag_map:derived_not_printed, badge `derived:...`)
carries no source fact and no accession, so the per-cell proof leaves it UNCHECKED ("no FSN structure for the shown
accession"), and prove_derived only reaches derived QUARTERS. 13,302 badged shown cells (gross profit, total
liabilities, shares outstanding, parent equity) never reached PROVEN, although every one of them is arithmetic over
lines that are themselves proven (census 2026-12-22).

The rule, a post-pass over one company's proofs (after the identities and the perimeter, so the parts' verdicts are
final). For a derived cell it looks for ONE filing whose column proves every part:

  * a cell part (gross profit's revenue and cost of revenue; total liabilities' total assets and equity) must be a
    PROVEN cell of the same period whose proof located it in that filing (position_accession), or whose proven value
    that filing prints, exactly, under the same element at the same column (the C1 host filing, STX FY2016);
  * an element part (L&SE, equity incl. NCI, NCI, temporary equity, shares issued, treasury shares, CI incl. NCI, CI of
    NCI) must be an undimensioned value of that filing at the column; a money element must be a line of a face
    statement of that filing (a share count sits in the balance-sheet parenthetical, which FSN pre does not hold, so a
    share element must be a fact at a balance-sheet date of that filing);
  * the signed sum of the parts must equal the shown value EXACTLY (Decimal; no slack: both sides are the same printed
    numbers).

The candidate filings are the filings of the PROVEN cells of the same period, latest filed first. The formulas are
the mapper's own, never a copy: gross profit is derived_cells C1 (revenue - cost of revenue), total liabilities is
derived_cells._total_liabilities (C2) run on this filing's face values, the pairs are structural_loader.DERIVED_DIRECT.
Anything else leaves the cell UNCHECKED with the reason in reason_text and checks (derived_parts_unproven, or
derived_parts_differ when one filing proves every part and the arithmetic still differs); the rule never lowers a
verdict and never writes a value.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, fsn_ddate
from scrooner_pipeline.proof.prove import (
    PROVEN,
    UNCHECKED,
    Proof,
    on_statement_face,
)

CHECK_KEY = "derived_parts"
# canonical_fact.family of a derived-not-printed value (mapper/derived_cells LABEL; structural_direct DERIVED): such a
# value has no claim row, so shown.stated_family_concepts loads its concept for this rule
DERIVED_NOT_PRINTED_FAMILY = "company_tag_map:derived_not_printed"
UNPROVEN = "derived_parts_unproven"
DIFFERS = "derived_parts_differ"
# data points (base names) this rule derives: the cells it can change (Rule.data_points)
DATA_POINTS = (
    "gross_profit",
    "total_liabilities",
    "shares_outstanding",
    "stockholders_equity",
    "comprehensive_income",
)
GRAINS = {"FY": 4, "I": 0}
# cell parts of gross profit (derived_cells C1: revenue - cost_of_revenue); the proof's names of those cells
REVENUE_NAMES = ("revenue_sanity_resolved", "revenue_resolved")
COST_OF_REVENUE_NAMES = ("cost_of_revenue_resolved",)
FACE = ("BS", "IS", "CI", "CF", "EQ")


def base(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def selects(shown: Any) -> bool:
    """The cell is a derived-not-printed FY or instant cell of a data point this rule derives: no source fact, no tag,
    no accession, and no stated/printed zero (those carry their own evidence). Pure; the rule's `applies` predicate."""
    return (
        getattr(shown, "period_grain", None) in GRAINS
        and base(getattr(shown, "data_point_name", "")) in DATA_POINTS
        and not getattr(shown, "source_fact_ids", ())
        and not getattr(shown, "tags", ())
        and getattr(shown, "accession", None) is None
        and not getattr(shown, "is_derived", False)
        and not getattr(shown, "printed_zero", False)
        and not getattr(shown, "stated_zero", False)
        and not getattr(shown, "text_stated", False)
    )


@dataclass(frozen=True)
class Part:
    sign: int
    name: str  # the data point or the element
    value: Decimal
    how: str  # 'cell' (a PROVEN cell of this filing), 'element' (a value of this filing at the column), or a note
    accession: str


Key = tuple[str, str, date, date]  # (proof data point name, grain, start, end)


def _uom(dp: str) -> str:
    # FilingStructure.value compares the upper-cased uom with this prefix
    return "SHARES" if base(dp) == "shares_outstanding" else "USD"


def element_value(
    st: FilingStructure, tag: str, ddate: date, qtrs: int, uom: str
) -> NumValue | None:
    """The undimensioned value of `tag` that filing `st` prints at the column, or None. A money element must be a line of
    a face statement of the filing (on_statement_face); a share count must sit at a balance-sheet date of the filing (its
    parenthetical is not in FSN pre). Pure."""
    nv = st.value(tag, ddate, qtrs, uom)
    if nv is None:
        return None
    if uom == "SHARES":
        ok, _why = on_statement_face(st, "BS", nv)
        return nv if ok else None
    for stmt in dict.fromkeys(p.stmt for p in st.pre if p.tag == tag):
        if stmt in FACE and on_statement_face(st, stmt, nv)[0]:
            return nv
    return None


def _cell_part(
    st: FilingStructure,
    by_key: dict[Key, Proof],
    names: tuple[str, ...],
    grain: str,
    start: date,
    end: date,
) -> tuple[Part | None, str]:
    """A cell part in filing `st`: a PROVEN cell located in this filing, or one whose proven value this filing prints
    under the same element at the same column. (part, '') or (None, why)."""
    p = next(
        (
            by_key[(n, grain, start, end)]
            for n in names
            if (n, grain, start, end) in by_key
        ),
        None,
    )
    label = base(names[0])
    if p is None:
        return None, f"no {label} cell for the period"
    if p.verdict != PROVEN:
        return None, f"{label} is {p.verdict}, not PROVEN"
    v = p.shown.value
    if p.position_accession == st.adsh:
        return Part(1, label, v, "cell", st.adsh), ""
    if p.position_tag and "+" not in p.position_tag:
        nv = st.value(p.position_tag, fsn_ddate(end), GRAINS[grain], "USD")
        if (
            nv is not None
            and nv.value == v
            and element_value(st, p.position_tag, nv.ddate, nv.qtrs, "USD")
        ):
            return Part(1, label, v, "cell", st.adsh), ""
    return (
        None,
        f"{label} is PROVEN in {p.position_accession}, and {st.adsh} does not print {v} for it",
    )


def gross_profit_parts(
    st: FilingStructure, by_key: dict[Key, Proof], shown: Any
) -> tuple[list[Part] | None, str]:
    """derived_cells C1: revenue - cost_of_revenue, both PROVEN cells of filing `st`. Pure."""
    g, s, e = shown.period_grain, shown.period_start, shown.period_end
    rev, why = _cell_part(st, by_key, REVENUE_NAMES, g, s, e)
    if rev is None:
        return None, why
    cor, why = _cell_part(st, by_key, COST_OF_REVENUE_NAMES, g, s, e)
    if cor is None:
        return None, why
    return [rev, Part(-1, cor.name, cor.value, cor.how, cor.accession)], ""


def total_liabilities_parts(
    st: FilingStructure, by_key: dict[Key, Proof], shown: Any
) -> tuple[list[Part] | None, str]:
    """derived_cells C2 (_total_liabilities, the mapper's own function) run on filing `st`: L&SE - equity (incl. NCI)
    - temporary equity, with total assets and stockholders' equity PROVEN cells of `st` and every element a face value
    of `st`. Pure apart from the import."""
    from scrooner_pipeline.mapper import derived_cells as dcl

    g, s, e = shown.period_grain, shown.period_start, shown.period_end
    cells: dict[str, Part] = {}
    for dp in ("total_assets", "stockholders_equity"):
        part, why = _cell_part(st, by_key, (f"{dp}_resolved",), g, s, e)
        if part is None:
            return None, why
        cells[dp] = part
    dd = fsn_ddate(e)
    pid = 0
    operands: dict[tuple[str, int], dict[str, Decimal]] = {}
    for tag in dcl.OPERAND_TAGS:
        nv = element_value(st, tag, dd, 0, "USD")
        if nv is not None:
            operands[(tag, pid)] = {st.adsh: nv.value}
    by_base = {
        (dp, pid): {"_accession": st.adsh, "value": p.value} for dp, p in cells.items()
    }
    face_rows = [
        (st.adsh, x.report, x.line, x.tag, x.label, dd, nv.value if nv else None)
        for x in st.pre
        if x.stmt == "BS"
        for nv in (st.value(x.tag, dd, 0, "USD"),)
    ]
    mezz = dcl.face_mezz_from_rows(face_rows, {pid: (e, e, "instant")}).get(pid)
    value, note = dcl._total_liabilities(
        pid, by_base, operands, lambda _b, _c: True, mezz
    )
    if value is None:
        return (
            None,
            f"{st.adsh} does not print an L&SE equal to the proven total assets with its equity operands",
        )
    # the arithmetic is the mapper's (C2); its note names every operand it read from this filing's face
    return [Part(1, "total_liabilities", value, note, st.adsh)], ""


def pair_parts(
    st: FilingStructure, by_key: dict[Key, Proof], shown: Any
) -> tuple[list[Part] | None, str]:
    """structural_loader.DERIVED_DIRECT: one plus element minus one minus element, both undimensioned values of filing
    `st` at the column. Pure apart from the import."""
    from scrooner_pipeline.mapper.structural_loader import DERIVED_DIRECT

    spec = DERIVED_DIRECT.get(base(shown.data_point_name))
    if spec is None:
        return None, "no ruled derivation"
    _flag, plus, minus = spec
    dd = fsn_ddate(shown.period_end)
    qtrs, uom = GRAINS[shown.period_grain], _uom(shown.data_point_name)
    out: list[Part] = []
    for sign, tags in ((1, plus), (-1, minus)):
        hit = next(
            (
                (t, nv)
                for t in sorted(tags)
                if (nv := element_value(st, t, dd, qtrs, uom)) is not None
            ),
            None,
        )
        if hit is None:
            return (
                None,
                f"{st.adsh} prints no undimensioned {' or '.join(sorted(tags))} at {dd}",
            )
        out.append(Part(sign, hit[0], hit[1].value, "element", st.adsh))
    return out, ""


FORMULAS: dict[str, Callable[..., tuple[list[Part] | None, str]]] = {
    "gross_profit": gross_profit_parts,
    "total_liabilities": total_liabilities_parts,
    "shares_outstanding": pair_parts,
    "stockholders_equity": pair_parts,
    "comprehensive_income": pair_parts,
}


def total(parts: list[Part]) -> Decimal:
    return sum((p.sign * p.value for p in parts), Decimal(0))


def candidates(
    p: Proof,
    by_period: dict[tuple[str, date, date], list[Proof]],
    structures: dict[str, FilingStructure],
) -> list[FilingStructure]:
    """The filings of the PROVEN cells of the same period, latest filed first. Pure."""
    s = p.shown
    accs = {
        q.position_accession
        for q in by_period.get((s.period_grain, s.period_start, s.period_end), [])
        if q.verdict == PROVEN and q.position_accession
    }
    sts = [structures[a] for a in accs if a in structures]
    return sorted(sts, key=lambda st: (st.filed or date.min, st.adsh), reverse=True)


def prove_derived_parts(
    p: Proof,
    by_key: dict[Key, Proof],
    by_period: dict[tuple[str, date, date], list[Proof]],
    structures: dict[str, FilingStructure],
) -> bool:
    """In place: PROVEN when one filing proves every part and the signed sum equals the shown value exactly; else the
    cell stays UNCHECKED with the reason. Returns True when the cell turned PROVEN."""
    s = p.shown
    formula = FORMULAS[base(s.data_point_name)]
    whys: list[str] = []
    differ: tuple[FilingStructure, list[Part], Decimal] | None = None
    for st in candidates(p, by_period, structures):
        parts, why = formula(st, by_key, s)
        if parts is None:
            whys.append(why)
            continue
        got = total(parts)
        if got == s.value:
            p.verdict, p.reason_code, p.reason_text = PROVEN, None, None
            p.position_value, p.position_accession = got, st.adsh
            p.position_source = "fsn_pre_calc"
            p.position_is_expected_line = (
                True  # 0114: a PROVEN row names its position; here the parts' filing
            )
            p.checks[CHECK_KEY] = {
                "status": "pass",
                "accession": st.adsh,
                "value": str(got),
                "parts": [
                    {
                        "sign": x.sign,
                        "part": x.name,
                        "value": str(x.value),
                        "how": x.how,
                    }
                    for x in parts
                ],
            }
            return True
        if differ is None:
            differ = (st, parts, got)
    p.verdict = UNCHECKED
    if differ is not None:
        st, parts, got = differ
        p.reason_text = (
            f"{DIFFERS}: production shows {s.value}; the parts {st.adsh} proves give {got} ("
            + " ".join(f"{'+' if x.sign > 0 else '-'}{x.name} {x.value}" for x in parts)
            + ")"
        )
        status = "differ"
    else:
        p.reason_text = (
            f"{UNPROVEN}: no filing proves every part of the derived cell: "
            + "; ".join(dict.fromkeys(whys))
            if whys
            else f"{UNPROVEN}: no PROVEN cell of the period names a filing to read the parts from"
        )
        status = "unproven"
    # an UNCHECKED row carries no reason_code (0114 check: reason_code only on DISAGREE / NOT_PRESENTED)
    p.reason_code = None
    p.checks[CHECK_KEY] = {"status": status, "why": p.reason_text}
    return False


def apply_derived_parts(
    proofs: list[Proof], structures: dict[str, FilingStructure]
) -> int:
    """Post-pass over one company's proofs (in place). Returns the number of cells turned PROVEN."""
    by_key: dict[Key, Proof] = {}
    by_period: dict[tuple[str, date, date], list[Proof]] = {}
    for q in proofs:
        s = q.shown
        by_key[(s.data_point_name, s.period_grain, s.period_start, s.period_end)] = q
        by_period.setdefault((s.period_grain, s.period_start, s.period_end), []).append(
            q
        )
    n = 0
    for q in proofs:
        if q.verdict == UNCHECKED and selects(q.shown):
            n += prove_derived_parts(q, by_key, by_period, structures)
    return n
