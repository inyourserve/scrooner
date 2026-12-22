"""Shared cell rules (ONE-PATH step 2): the rules that decide WHICH copy of a cell is served, written once.

Authority rule, decision 12 (2026-11-29): the cell shows the value of the LATEST filing that prints its period as a FACE COLUMN,
badge `restated`. The face test is not written here: it is display_cert.restate_decisions (the face statement's own total at the date
inside the later filing's face window, at the coarser precision, signed multi-part sums, the data point's identity when the later
filing lacks a part). The certificate census (restate_findings) and this resolver rule read the same decision, so they cannot drift.

A note-only figure never changes a cell (MRK FY2019 goodwill: the later filing prints it only in a note, no face filing, no decision).
Pure apart from the source's reads; Decimal end to end.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable

from scrooner_pipeline.certification import display_cert as dc

RESTATED = "restated"
BADGE_FLAG = "restated"  # serve_note marker; the stored display badge needs a registry kind plus a migration (not in this change)
# the resolver's authority read is ONE batch per company (every served cell's keys; PSX 594 keys, ~25s on the shared pooler): the
# certificate source's 15s per-read cap (display_cert.SqlFactSource) cancelled it, and tagmap-plan rolled the whole company back,
# so no top-110 canonical_fact write landed after 2026-11-30 (exception queue, 2026-12-06). The resolver's own statement_timeout
# (900s in top100_flow.sh) stays the outer bound; the source restores it after the read.
AUTHORITY_READ_TIMEOUT_MS = 300_000


@dataclass(frozen=True)
class AuthoritativeCopy:
    key: tuple  # (data_point, fiscal_year, period_end, qtrs, base accession)
    accession: str  # the latest face-column filing
    value: Decimal  # signed like the shown value
    shown: Decimal
    used: tuple  # ((tag, sign), ...) the later filing's parts that rebuild it
    detail: str

    @property
    def note(self) -> str:
        parts = " ".join(f"{'+' if s > 0 else '-'}{t}" for t, s in self.used)
        return (
            f"{RESTATED}: the latest filing printing the period as a face column, {self.accession}, gives {self.value:f} "
            f"({parts}); the as-first-filed {self.shown:f} ({self.key[4]}) is history, never shown (decision 12)"
        )


def authoritative_copies(
    cells: Iterable[tuple], source: Any
) -> dict[tuple, AuthoritativeCopy]:
    """cells: display_cert.restate_findings input (data_point, fiscal_year, period_end, qtrs, accession, [(tag, dims, sign)], shown).
    Returns, per cell whose shown value differs from the latest face-column filing's, that filing's copy. Cells that agree, have no
    face filing, a dimensioned part, or that no identity rebuilds (REVIEW) are absent: the shown value stays."""
    out: dict[tuple, AuthoritativeCopy] = {}
    for d in dc.restate_decisions(list(cells), source):
        if d.severity == "FAIL" and d.later is not None:
            out[d.key] = AuthoritativeCopy(
                d.key, d.later_acc, d.later, d.shown, d.used, d.detail
            )
    return out


FSN_IDS_SQL = """
select t.tag, v.id
from fsn.filing f
join fsn.value v on v.filing_id = f.id and v.ddate = %(ddate)s::date and v.qtrs = %(qtrs)s
                and v.dim_id = 0 and coalesce(v.coreg, '') = '' and v.value is not null
join fsn.tag t on t.id = v.tag_id
where f.accession = %(acc)s and t.tag = any(%(tags)s)
order by v.dcml desc nulls last, v.iprx
"""


def fsn_value_ids(conn, copy: AuthoritativeCopy) -> list[int]:
    """fsn.value ids of the later filing's rebuilding parts (one best row per tag: coarsest-precision rule of RESTATE_PRINTS_SQL)."""
    _dp, _fy, pe, q, _acc = copy.key
    with conn.cursor() as cur:
        cur.execute(
            FSN_IDS_SQL,
            {
                "acc": copy.accession,
                "tags": sorted({t for t, _ in copy.used}),
                "ddate": pe,
                "qtrs": q,
            },
        )
        first: dict[str, int] = {}
        for tag, vid in cur.fetchall():
            first.setdefault(tag, vid)
    return sorted(first.values())


# ---------------------------------------------------------------- other income: the nonoperating band (population audit 2026-12-21)
@dataclass(frozen=True)
class BandLine:
    tag: str
    kind: str  # IE, II, netint, mixed, other, IEcap (resolve_is.kind)
    value: Decimal  # the fact as filed
    weight: (
        Decimal | None
    )  # calc weight toward pretax, None when the filer's calc does not reach the line
    labelled: bool = (
        False  # the filer labels the line other income/expense (resolve_is.OTHER_IE_LB)
    )


def band_signs(
    oi: Decimal, pretax: Decimal, lines: list[BandLine], tolerance: Decimal
) -> tuple[list[Decimal], str]:
    """Signed effect of each band line on pretax. A line takes its calc weight; a line the calc does not reach takes
    the fact's sign, unless exactly one such line, flipped, makes operating income + the band = pretax (SMR 2023
    warrants -23,627 is a gain; SITE 2019 'Interest and other non-operating expenses' 33,400 is an expense): the
    printed identity decides the sign, never the element's balance. Returns the signs and a note ('' when none flipped)."""
    signs = [ln.weight if ln.weight is not None else Decimal(1) for ln in lines]

    def foots(sg: list[Decimal]) -> bool:
        return (
            abs(
                oi
                + sum((s * ln.value for s, ln in zip(sg, lines)), Decimal(0))
                - pretax
            )
            <= tolerance
        )

    if foots(signs):
        return signs, ""
    hits = []
    for i, ln in enumerate(lines):
        if ln.weight is None and ln.value:
            sg = list(signs)
            sg[i] = -sg[i]
            if foots(sg):
                hits.append((i, sg))
    if len(hits) == 1:
        i, sg = hits[0]
        return sg, f"sign of {lines[i].tag} from operating income + band = pretax"
    return signs, ""


def other_income_band(
    oi: Decimal, pretax: Decimal, lines: list[BandLine], tolerance: Decimal
) -> tuple[str, Decimal, list[BandLine], str] | None:
    """ONE rule for other_income_expense_net from the lines printed between operating income and pretax (ruling
    2026-11-21 d: all non-operating, non-interest lines). Returns (status, value, lines used, note) or None when the
    band holds no non-interest line.
      - every 'other' line counts;
      - a line that mixes interest with other items makes the cell combined (the mixed and other lines together),
        unless the filer prints its own labelled other line beside it: then that line is the data point (Ritwik draw
        2026-11-16, MO FY2015 'Other income, net' beside 'Interest and other debt expense, net');
      - each line enters with its signed effect on pretax (band_signs)."""
    signs, note = band_signs(oi, pretax, lines, tolerance)
    signed = [(s * ln.value, ln) for s, ln in zip(signs, lines)]
    mixed = [(v, ln) for v, ln in signed if ln.kind == "mixed"]
    other = [(v, ln) for v, ln in signed if ln.kind == "other"]
    if mixed and sum(1 for _, ln in other if ln.labelled) == 1:
        use = [(v, ln) for v, ln in other if ln.labelled]
        status = "mapped"
    elif mixed:
        use = mixed + other
        status = "combined"
    elif other:
        use = other
        status = "mapped" if len(other) == 1 else "component_sum"
    else:
        return None
    return status, sum((v for v, _ in use), Decimal(0)), [ln for _, ln in use], note
