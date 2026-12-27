"""Shared cell rules (ONE-PATH step 2): the rules that decide WHICH copy of a cell is served, written once.

Authority rule, decision 12 (2026-11-29): the cell shows the value of the LATEST filing that prints its period as a FACE COLUMN,
badge `restated`. The face test is not written here: it is display_cert.restate_decisions (the face statement's own total at the date
inside the later filing's face window, at the coarser precision, signed multi-part sums, the data point's identity when the later
filing lacks a part). The certificate census (restate_findings) and this resolver rule read the same decision, so they cannot drift.

A note-only figure never changes a cell (MRK FY2019 goodwill: the later filing prints it only in a note, no face filing, no decision).
Pure apart from the source's reads; Decimal end to end.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Iterable

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import tag_equivalence as teq
from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.common.print_rules import CAPEX_NET_OF_DISPOSALS
from scrooner_pipeline.metrics.registry import (  # noqa: F401 (the resolver reads them here)
    COMBINED_INTEREST_BADGE,
    EQUITY_METHOD_BADGE as EQUITY_METHOD_BADGE,
    EXCLUDES_INTEREST_BADGE as EXCLUDES_INTEREST_BADGE,
    COMBINED_INTEREST_EQUITY_BADGE as COMBINED_INTEREST_EQUITY_BADGE,
    EXCLUDES_INTEREST_EQUITY_BADGE as EXCLUDES_INTEREST_EQUITY_BADGE,
    EXCLUDES_INTEREST_EQUITY_FLAG as EXCLUDES_INTEREST_EQUITY_FLAG,
    INTEREST_SPLIT_BADGE,
)

RESTATED = "restated"
BADGE_FLAG = "restated"  # serve_note marker; the stored display badge needs a registry kind plus a migration (not in this change)
# the resolver's authority read is ONE batch per company (every served cell's keys; PSX 594 keys, ~25s on the shared pooler): the
# certificate source's 15s per-read cap (display_cert.SqlFactSource) cancelled it, and tagmap-plan rolled the whole company back,
# so no top-110 canonical_fact write landed after 2026-11-30 (exception queue, 2026-12-06). The resolver's own statement_timeout
# (900s in top100_flow.sh) stays the outer bound; the source restores it after the read.
AUTHORITY_READ_TIMEOUT_MS = 300_000


# ---------------------------------------------------------------------------------------------------------------------------------
# The reporting-currency column (X269 (3), Dhairya 2026-12-27): for a dual-presentation filer the reporting-currency column wins;
# a foreign column is never selected when the reporting-currency column exists for the same line (concept and period). Every
# resolver that reads core.fact asks foreign_column_ids and leaves those facts out BEFORE it picks a filing, tag or vintage.
# The twin counts even when it is not authoritative: the line is then held, never served from the foreign column.
# ---------------------------------------------------------------------------------------------------------------------------------

DUAL_CURRENCY_FACTS_SQL = """
with dual as (
    select distinct x.company_id, x.concept_id, x.period_id
    from core.fact x join core.unit ux on ux.id = x.unit_id
    where ux.unit_name ~* '^[a-z]{{3}}(/shares?)?$' and ux.unit_name !~* '^usd' and {scope}
)
select f.id, f.company_id, f.concept_id, f.period_id, u.unit_name
from dual d
join core.fact f on f.company_id = d.company_id and f.concept_id = d.concept_id and f.period_id = d.period_id
join core.unit u on u.id = f.unit_id
"""


def unit_currency(unit_name: str | None) -> str | None:
    """The currency of a money or per-share unit ('CHF', 'chf/shares' -> 'CHF'); None for shares, pure and other ratios. Pure."""
    head, _, per = (unit_name or "").strip().upper().partition("/")
    return rcur.currency_of_uom(head) if per in ("", "SHARE", "SHARES") else None


def foreign_columns(
    columns: Iterable[tuple[Any, Any, str | None]], reporting: str
) -> set:
    """columns: (ref, line, unit_name). The refs in another currency on a line that also has a `reporting` column. A line
    with no reporting-currency column is left alone. Pure."""
    cols = [(ref, line, unit_currency(u)) for ref, line, u in columns]
    have = {line for _, line, c in cols if c == reporting}
    return {ref for ref, line, c in cols if line in have and c not in (None, reporting)}


ANCHOR_PERIODS_SQL = """
select c.cid, u.unit_name, count(distinct f.period_id)
from unnest(%(ids)s::bigint[]) as c(cid)
cross join lateral (
    select fl.id from core.filing fl where fl.company_id = c.cid and fl.form = any(%(forms)s)
    order by fl.period_of_report desc nulls last, fl.filing_date desc nulls last limit 1
) l
cross join lateral (select * from core.fact x where x.filing_id = l.id offset 0) f
join core.concept k on k.id = f.concept_id and k.tag = any(%(tags)s)
join core.unit u on u.id = f.unit_id
group by c.cid, u.unit_name
"""


def resolver_currencies(conn, company_ids: Iterable[int]) -> dict[int, str]:
    """company_id -> the column a resolver keeps, for those where it is not USD: a non-USD reporter (common/usd_guard),
    or one whose USD figures are a convenience translation beside its statement currency (printed statement currency
    wins, X269)."""
    ids = sorted(set(company_ids))
    found = dict(usd_guard.non_usd_companies(conn, ids))
    rest = [i for i in ids if i not in found]
    periods: dict[int, dict[str, int]] = {}
    with conn.cursor() as cur:
        for i in range(0, len(rest), 5):
            cur.execute(
                ANCHOR_PERIODS_SQL,
                {
                    "ids": rest[i : i + 5],
                    "forms": list(rcur.ANNUAL_FORMS),
                    "tags": list(rcur.ANCHOR_TAGS),
                },
            )
            for cid, unit, n in cur.fetchall():
                periods.setdefault(cid, {})[unit] = n
    for cid, by_unit in periods.items():
        code = rcur.translated_statement_currency(by_unit)
        if code:
            found[cid] = code
    return found


def foreign_column_ids(
    conn,
    company_ids: Iterable[int] | None = None,
    concept_ids: Iterable[int] | None = None,
) -> list[int]:
    """core.fact ids that no resolver may select (see above), for these companies and/or concepts (at least one scope).
    The currency is read only for a company that prints a line in two currencies."""
    scopes = {"x.company_id": company_ids, "x.concept_id": concept_ids}
    params = {
        c.split(".")[1]: sorted(set(v)) for c, v in scopes.items() if v is not None
    }
    if not params or not all(params.values()):
        return []
    scope = " and ".join(f"x.{k} = any(%({k})s)" for k in params)
    with conn.cursor() as cur:
        cur.execute(DUAL_CURRENCY_FACTS_SQL.format(scope=scope), params)
        rows = cur.fetchall()
    by_company: dict[int, list[tuple]] = {}
    for fact_id, company_id, concept_id, period_id, unit_name in rows:
        by_company.setdefault(company_id, []).append(
            (fact_id, (concept_id, period_id), unit_name)
        )
    dual = {
        c: cols
        for c, cols in by_company.items()
        if len({unit_currency(u) for _, _, u in cols} - {None}) > 1
    }
    if not dual:
        return []
    currency = resolver_currencies(
        conn, dual
    )  # a non-USD reporter keeps its own currency, everyone else USD
    return sorted(
        i
        for c, cols in dual.items()
        for i in foreign_columns(cols, currency.get(c, "USD"))
    )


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


# ---------------------------------------------------------------------------------------------------------------------------------
# The same basis for a comparison with the resolver row (decision 12): a resolver row names the value of ITS OWN filing's column;
# the cell shows the latest filing's column. A shown value taken from a STRICTLY LATER filing is therefore not judged against the
# resolver's number but against what that later filing prints for the resolver's line.
# ---------------------------------------------------------------------------------------------------------------------------------

# data point of a current subtotal -> (the balance-sheet total's element, the total's data point)
_SUBTOTAL_TOTAL = {
    "current_liabilities": ("Liabilities", "total_liabilities"),
    "current_assets": ("Assets", "total_assets"),
}
_PERIMETER = ("ContinuingOperations", "DiscontinuedOperations")
_MAX_SIGNED_PARTS = 8

Prints = dict  # element -> (value, dcml): one filing's undimensioned facts at the cell's date and duration


def _signed_parts(
    claim: list[tuple[str, Decimal]], total: Decimal
) -> list[tuple[str, int]] | None:
    """The signs with which the resolver's printed nodes add up to its value, else None. Pure."""
    if not claim or len(claim) > _MAX_SIGNED_PARTS:
        return None
    for mask in range(1 << len(claim)):
        signs = [-1 if mask >> i & 1 else 1 for i in range(len(claim))]
        if sum((s * v for s, (_t, v) in zip(signs, claim)), Decimal(0)) == total:
            return [(t, s) for s, (t, _v) in zip(signs, claim)]
    return None


def restated_column(
    data_point: str,
    shown: Decimal,
    shown_tag: str,
    claim: list[tuple[str, Decimal]],
    resolver_value: Decimal,
    base: Prints,
    later: Prints,
    base_lines: dict[str, list[teq.FaceLine]],
    later_lines: dict[str, list[teq.FaceLine]],
    base_total: Decimal | None = None,
    base_components: dict[str, set] | None = None,
    later_components: dict[str, set] | None = None,
) -> bool:
    """True when `shown` is the later filing's restated column of the resolver's line. `claim`: the resolver row's (element,
    printed value) nodes in its own filing; `base` / `later`: that filing's and the serving filing's prints.
    - the serving filing prints every resolver element: their sum, signed as the resolver signed them, is the shown value;
    - it prints none of a one-element claim's element: the shown element is the same printed face line under another name
      (tag_equivalence.face_successor), never a narrower perimeter (a continuing-operations element replacing the total is
      not ruled);
    - never a current subtotal that moved while the balance-sheet total stands (a current / non-current reclassification is
      read in the filing before it is accepted).
    Anything else: False, the cell stays judged against the resolver row. Pure."""
    parts = _signed_parts(claim, resolver_value)
    if parts is None:
        return False
    total_tag = _SUBTOTAL_TOTAL.get(data_point, ("",))[0]
    if total_tag in later:
        was = base[total_tag][0] if total_tag in base else base_total
        now, d = later[total_tag]
        if was is not None and dc._same_at_precision(now, was, d):
            mine = [later[t] for t, _ in parts if t in later]
            if len(mine) != 1 or not dc._same_at_precision(
                mine[0][0], resolver_value, mine[0][1]
            ):
                return False
    if all(t in later for t, _ in parts):
        # X256, the restate's own rule: an unprinted part repeating a printed part's amount is not an addend
        gone = dc.unprinted_duplicates(
            {t: (s * later[t][0], later[t][1]) for t, s in parts}, later_lines
        )
        counted = [(t, s) for t, s in parts if t not in gone]
        # X259, the restate's own rule: a part that no longer sums the same elements is another line
        if len(parts) > 1 and not dc.same_components(
            base_components or {},
            later_components or {},
            [(t, t) for t, _ in counted],
        ):
            return False
        value = sum((s * later[t][0] for t, s in counted), Decimal(0))
        return dc._same_at_precision(shown, value, min(later[t][1] for t, _ in counted))
    if len(parts) != 1 or shown_tag not in later:
        return False
    old, sign = parts[0]
    if any(x in shown_tag and x not in old for x in _PERIMETER):
        return False
    if teq.face_successor(old, [shown_tag], base_lines, later_lines) != shown_tag:
        return False
    value, d = later[shown_tag]
    return dc._same_at_precision(shown, sign * value, d)


def subtotal_total_data_point(data_point: str) -> str:
    return _SUBTOTAL_TOTAL.get(data_point, ("", ""))[1]


def subtotal_total_tag(data_point: str) -> str:
    return _SUBTOTAL_TOTAL.get(data_point, ("", ""))[0]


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


# ---------------------------------------------------------------------------------------------------------------------------------
# The authority gate: the ONE check every resolver cell passes right before analytics.canonical_fact is written
# (company_tag_map.resolve_for_company calls it after one_cell_per_key; nothing is written around it).
#
# Rule 1 (CLAUDE.md hard rule): core.fact.is_authoritative = false is a hard filter. A cell that cites a non-authoritative fact is
#   re-cited to the authoritative copy of the same (company, concept, unit, period) when that copy prints the SAME number. When the
#   key has no authoritative copy only because Stage 2e saw a rounding difference (every periodic copy is one number, in full or
#   rounded), the finest print is served from the filing's own XBRL print (fsn.value) and no core.fact is cited. Any other cited
#   non-authoritative copy (WY cash FY2015: 1,012M then 1,011M, every copy false) is the face print of the filing the resolver
#   pinned (the decision-12 face check already ran): it is served from that filing's fsn.value print, never by citing the
#   non-authoritative core.fact row. With no such print the cell is HELD ("no authoritative fact" is a valid null).
# Rule 3 (decision 12 precision): the latest face-column print wins, but a coarser-rounded comparative is NOT a restatement. When the
#   authoritative copy equals an own-period periodic print at the authoritative copy's precision and that print is finer (OKTA net
#   income FY2022: -848,000,000 in the FY2024 10-K, -848,411,000 in the FY2022 10-K), the cell serves the finer print. It still
#   cites the authoritative fact (source_fact_ids) and adds the finer print's fsn.value id (source_value_ids).
# ---------------------------------------------------------------------------------------------------------------------------------

HOLD_NO_AUTHORITATIVE = "no_authoritative_fact"
HOLD_NOT_AUTHORITATIVE_VALUE = "cites_non_authoritative_value"
PERIODIC_FORMS = ("10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F")
_MAX_INFERRED = 6  # a filing reports at most in millions (XBRL decimals -6)


@dataclass(frozen=True)
class FactCopy:
    id: int
    key: tuple  # (company_id, concept_id, unit_id, period_id)
    value: Decimal
    authoritative: bool
    derived: bool
    accession: str
    form: str
    filed: Any  # filing date (orders copies)
    tag: str
    end: Any  # period end date
    qtrs: int  # 0 instant, else whole quarters
    currency: str | None = (
        None  # of the fact's unit: an fsn print serves it only in the same currency
    )


def inferred_decimals(v: Decimal) -> int:
    """XBRL-style decimals read from the value itself (core.fact carries none): -k for k trailing zeros of a whole value (capped
    at millions), the fractional digits otherwise. Pure."""
    v = Decimal(v)
    if v != v.to_integral_value():
        exp = v.normalize().as_tuple().exponent
        return max(0, -exp) if isinstance(exp, int) else 0
    n, k = abs(int(v)), 0
    while n and n % 10 == 0 and k < _MAX_INFERRED:
        n //= 10
        k += 1
    return -k


def is_coarser_print(coarse: Decimal, fine: Decimal, d: int | None = None) -> bool:
    """Rule 3: `coarse` is `fine` rounded to `coarse`'s precision d (its XBRL decimals, else inferred) and `fine` is strictly
    finer. Under two significant digits left the rounding proves nothing (False). Pure."""
    coarse, fine = Decimal(coarse), Decimal(fine)
    if coarse == fine:
        return False
    d = inferred_decimals(coarse) if d is None else d
    if d >= 0 or inferred_decimals(fine) <= d:
        return False
    if abs(coarse) < Decimal(10) ** (-d + 1):
        return False
    return dc._same_at_precision(coarse, fine, d)


def _periodic(c: FactCopy) -> bool:
    return not c.derived and (c.form or "").split("/")[0] in PERIODIC_FORMS


def _first(copies: list[FactCopy]) -> FactCopy:
    return min(copies, key=lambda c: (c.filed is None, c.filed or 0, c.id))


def _agrees_with(fine: FactCopy, copies: list[FactCopy], dcml_of) -> bool:
    """Every periodic copy prints `fine`'s number, in full or rounded at its own precision (its filing's XBRL decimals, else
    inferred). A later filing that prints another number at ITS precision (BMY taxes paid FY2019: 1,503M in the FY2019 10-K,
    1,500M at decimals -6 in the FY2020 10-K) restated it: no copy is "the same number". Pure."""
    return all(
        o.value == fine.value or is_coarser_print(o.value, fine.value, dcml_of(o))
        for o in copies
    )


def finer_print(
    auth: FactCopy, copies: Iterable[FactCopy], dcml_of=lambda c: None
) -> FactCopy | None:
    """The finer own-period print of the authoritative copy's number (rule 3), or None. Candidates: underived copies of the same
    key from periodic filings that the authoritative copy rounds to; they must print one number, and every periodic copy must be
    that number in full or rounded (_agrees_with). Pure."""
    per = [c for c in copies if c.key == auth.key and _periodic(c)]
    cands = [
        c
        for c in per
        if c.id != auth.id and is_coarser_print(auth.value, c.value, dcml_of(auth))
    ]
    if not cands or len({c.value for c in cands}) != 1:
        return None
    fine = _first(cands)  # the own-period (first) print
    return (
        fine
        if _agrees_with(fine, [c for c in per if c.id != auth.id], dcml_of)
        else None
    )


def rounding_only_print(
    copies: Iterable[FactCopy], dcml_of=lambda c: None
) -> FactCopy | None:
    """A key with NO authoritative copy: when every periodic copy is one number, printed in full or rounded (OKTA accounts payable
    FY2022: 20,203,000 in its own 10-K, 20,000,000 in a later one), there is no conflict, only precision: the finest print (its
    first filing). Two numbers that are not roundings of one (WY cash FY2015: 1,012M then 1,011M) are a real conflict: None. Pure."""
    per = [c for c in copies if _periodic(c)]
    finest = {c.value for c in per if _agrees_with(c, per, dcml_of)}
    if len(finest) != 1:
        return None
    (v,) = finest
    return _first([c for c in per if c.value == v])


@dataclass
class GateResult:
    cells: list[dict]
    held: list[dict]  # {canonical_concept_id, period_id, reason, detail}
    recited: int = (
        0  # non-authoritative ids swapped for the authoritative copy of the same number
    )
    refined: list[dict] | None = None  # rule-3 cells: {key, was, now, accession}
    fsn_served: int = 0  # rounding-only keys served from the filing's own print


def gate_cells(
    cells: list[dict],
    copies: dict[int, FactCopy],
    siblings: dict[tuple, list[FactCopy]],
    fsn_prints: dict[tuple, list[tuple[Decimal, int | None, int]]],
) -> GateResult:
    """Rules 1 and 3 on resolved cells. copies: fact id -> FactCopy for every cited id; siblings: key -> every copy of that key;
    fsn_prints: (accession, tag, end, qtrs) -> [(value, dcml, fsn.value id)]. Pure (the reads are authority_inputs)."""
    out: list[dict] = []
    held: list[dict] = []
    refined: list[dict] = []
    recited = fsn_served = 0

    def auth_of(key: tuple) -> FactCopy | None:
        a = [s for s in siblings.get(key, ()) if s.authoritative]
        return a[0] if len(a) == 1 else None

    def fsn_of(c: FactCopy) -> tuple[int | None, int | None]:
        """(dcml, fsn.value id) of the filing's own print of this copy's number, or (None, None)."""
        for v, d, vid in fsn_prints.get((c.accession, c.tag, c.end, c.qtrs), ()):
            if Decimal(v) == c.value:
                return d, vid
        return None, None

    def dcml_of(c: FactCopy) -> int | None:
        return fsn_of(c)[0]

    for c in cells:
        ids = list(c.get("source_fact_ids") or [])
        if not ids or any(i not in copies for i in ids):
            out.append(c)  # an fsn-only or derived cell cites no core.fact
            continue
        key = (c["canonical_concept_id"], c["period_id"])
        single = len(ids) == 1
        f0 = copies[ids[0]]
        value = Decimal(c["value"])
        sign = value / f0.value if single and f0.value != 0 else None
        if sign not in (Decimal(1), Decimal(-1)):
            sign = None
        new_ids: list[int] = []
        extra_vids: list[int] = []
        bad = None
        fsn_only: int | None = None
        fsn_vids: list[
            int
        ] = []  # parts served from their own filing's XBRL print (no core.fact cited)
        for i in ids:
            f = copies[i]
            if f.authoritative:
                new_ids.append(i)
                continue
            a = auth_of(f.key)
            if a is None:
                fine = rounding_only_print(siblings.get(f.key, ()), dcml_of)
                vid = fsn_of(fine)[1] if fine is not None else None
                if single and sign is not None and vid is not None and fine is not None:
                    fsn_only = vid
                    if fine.value * sign != value:
                        refined.append(
                            {
                                "key": key,
                                "was": value,
                                "now": fine.value * sign,
                                "accession": fine.accession,
                            }
                        )
                        value = fine.value * sign
                    continue
            elif a.value == f.value:
                new_ids.append(a.id)
                recited += 1
                continue
            else:
                a_dcml, _ = fsn_of(a)
                _d, vid = fsn_of(f)
                if (
                    single
                    and sign is not None
                    and vid is not None
                    and is_coarser_print(a.value, f.value, a_dcml)
                    and _agrees_with(
                        f,
                        [
                            o
                            for o in siblings.get(f.key, ())
                            if _periodic(o) and o.id != a.id
                        ],
                        dcml_of,
                    )
                ):
                    new_ids.append(a.id)
                    extra_vids.append(vid)
                    refined.append(
                        {
                            "key": key,
                            "was": a.value * sign,
                            "now": value,
                            "accession": f.accession,
                        }
                    )
                    continue
            # no authoritative copy of this number: the decision-12 face check (apply_authoritative_copy) already ran, so the
            # number is the face print of the filing the resolver pinned. It is served from that filing's own XBRL print
            # (fsn.value), never from the non-authoritative core.fact row; with no such print the cell is HELD.
            _d, vid = fsn_of(f)
            if vid is not None:
                fsn_vids.append(vid)
                continue
            bad = (
                (
                    HOLD_NO_AUTHORITATIVE,
                    f"fact {f.id} ({f.accession}) is not authoritative, the key has no authoritative copy and the filing has no XBRL print of it",
                )
                if a is None
                else (
                    HOLD_NOT_AUTHORITATIVE_VALUE,
                    f"fact {f.id} ({f.accession}) prints {f.value:f}; the authoritative copy {a.id} ({a.accession}) prints {a.value:f}; no XBRL print of the cited copy",
                )
            )
            break
        if bad:
            held.append(
                {
                    "canonical_concept_id": key[0],
                    "period_id": key[1],
                    "reason": bad[0],
                    "detail": bad[1],
                }
            )
            continue
        if fsn_vids:
            fsn_served += 1
            out.append(
                {
                    **c,
                    "value": value,
                    "value_source": c.get("value_source") if new_ids else "fsn_xbrl",
                    "source_fact_ids": new_ids,
                    "source_value_ids": sorted(
                        set(c.get("source_value_ids") or [])
                        | set(fsn_vids)
                        | set(extra_vids)
                    ),
                }
            )
            continue
        if fsn_only is not None:
            fsn_served += 1
            out.append(
                {
                    **c,
                    "value": value,
                    "value_source": "fsn_xbrl",
                    "source_fact_ids": [],
                    "source_value_ids": [fsn_only],
                }
            )
            continue
        if (
            single
            and sign is not None
            and not extra_vids
            and c.get("value_source") == "sec_api"
        ):
            a = next((s for s in siblings.get(f0.key, ()) if s.id == new_ids[0]), None)
            fine = (
                finer_print(a, siblings.get(a.key, ()), dcml_of)
                if a is not None
                else None
            )
            vid = fsn_of(fine)[1] if fine is not None else None
            if vid is not None and fine is not None:
                extra_vids.append(vid)
                refined.append(
                    {
                        "key": key,
                        "was": value,
                        "now": fine.value * sign,
                        "accession": fine.accession,
                    }
                )
                value = fine.value * sign
        if new_ids != ids or extra_vids:
            c = {
                **c,
                "value": value,
                "source_fact_ids": new_ids,
                "source_value_ids": sorted(
                    set(c.get("source_value_ids") or []) | set(extra_vids)
                ),
            }
        out.append(c)
    return GateResult(out, held, recited, refined, fsn_served)


AUTHORITY_COPIES_SQL = """
with cited as (
    select distinct company_id, concept_id, unit_id, period_id from core.fact where id = any(%(ids)s)
)
select f.id, f.company_id, f.concept_id, f.unit_id, f.period_id, f.value, f.is_authoritative, f.is_derived,
       fl.accession_number, coalesce(fl.form, ''), fl.filing_date, c.tag, p.start_date, p.end_date, p.period_type,
       u.unit_name
from cited k
join core.fact f on f.company_id = k.company_id and f.concept_id = k.concept_id and f.unit_id is not distinct from k.unit_id
                and f.period_id = k.period_id
join core.filing fl on fl.id = f.filing_id
join core.concept c on c.id = f.concept_id
join core.period p on p.id = f.period_id
left join core.unit u on u.id = f.unit_id
"""

AUTHORITY_FSN_SQL = """
select f.accession, t.tag, v.ddate, v.qtrs, v.value, v.dcml, v.id, v.uom
from fsn.filing f
join fsn.value v on v.filing_id = f.id and v.dim_id = 0 and coalesce(v.coreg, '') = '' and v.value is not null
join fsn.tag t on t.id = v.tag_id
where f.accession = any(%(acc)s) and t.tag = any(%(tags)s) and v.ddate = any(%(ends)s)
"""


def _qtrs(start, end, ptype) -> int:
    if start is None or ptype == "instant" or start == end:
        return 0
    return max(1, round(((end - start).days + 1) / 91.31))


def authority_inputs(conn, cells: list[dict]):
    """The gate's reads: two batch queries per company (every copy of each cited key; the fsn prints of those copies)."""
    from scrooner_pipeline.common.fsn_dates import nearest_month_ends

    ids = sorted({i for c in cells for i in (c.get("source_fact_ids") or [])})
    copies: dict[int, FactCopy] = {}
    siblings: dict[tuple, list[FactCopy]] = {}
    fsn_prints: dict[tuple, list] = {}
    if not ids:
        return copies, siblings, fsn_prints
    wanted = set(ids)
    with conn.cursor() as cur:
        cur.execute(AUTHORITY_COPIES_SQL, {"ids": ids})
        for r in cur.fetchall():
            fc = FactCopy(
                r[0], (r[1], r[2], r[3], r[4]), Decimal(r[5]), bool(r[6]), bool(r[7]),
                r[8], r[9], r[10], r[11], r[13], _qtrs(r[12], r[13], r[14]), unit_currency(r[15]),
            )  # fmt: skip
            siblings.setdefault(fc.key, []).append(fc)
            if fc.id in wanted:
                copies[fc.id] = fc
        allc = [x for v in siblings.values() for x in v]
        if not allc:
            return copies, siblings, fsn_prints
        ends = sorted({e for x in allc for e in {x.end} | nearest_month_ends(x.end)})
        cur.execute(
            AUTHORITY_FSN_SQL,
            {
                "acc": sorted({x.accession for x in allc}),
                "tags": sorted({x.tag for x in allc}),
                "ends": ends,
            },
        )
        by: dict[tuple, list] = {}
        for acc, tag, dd, q, v, d, vid, uom in cur.fetchall():
            by.setdefault((acc, tag, q), []).append((dd, Decimal(v), d, vid, uom))
    for x in allc:
        k = (x.accession, x.tag, x.end, x.qtrs)
        if k not in fsn_prints:
            near = {x.end} | nearest_month_ends(x.end)
            fsn_prints[k] = [
                (v, d, vid)
                for dd, v, d, vid, uom in by.get((x.accession, x.tag, x.qtrs), ())
                if dd in near
                and (x.currency is None or unit_currency(uom) == x.currency)
            ]
    return copies, siblings, fsn_prints


def authority_gate(conn, cells: list[dict], stats: dict) -> list[dict]:
    """Rules 1 and 3 at the write point: returns the cells to write; held keys go to stats['held'] (reason) and
    stats['authority_held'] (detail); stats['authority_recited'], ['authority_fsn_served'], ['precision_refined'] report the rest."""
    res = gate_cells(cells, *authority_inputs(conn, cells))
    stats.setdefault("held", []).extend(
        {k: h[k] for k in ("canonical_concept_id", "period_id", "reason")}
        for h in res.held
    )
    stats["authority_held"] = res.held
    stats["authority_recited"] = res.recited
    stats["authority_fsn_served"] = res.fsn_served
    stats["precision_refined"] = res.refined or []
    return res.cells


# ---------------------------------------------------------------- other income: the nonoperating band (population audit 2026-12-21)
@dataclass(frozen=True)
class BandLine:
    tag: str
    kind: str  # IE, II, netint, mixed, other, IEcap, IEcost (resolve_is.kind)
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
        # X203 (population audit 2026-12-21, SSRM FY2020: 'Other income (expense)' 2,605 served without the printed 'Foreign
        # exchange loss' -3,755): every other non-interest line beside the labelled one counts too. Equity-method earnings stay
        # out (MO FY2015, Ritwik draw 2026-11-16: the labelled line beside SABMiller equity earnings is the data point).
        use = [
            (v, ln)
            for v, ln in other
            if ln.labelled or (ln.value and "EquityMethod" not in ln.tag)
        ]
        status = "mapped"
    elif mixed:
        use = mixed + other
        status = "combined"
    elif other:
        use = other
        status = "mapped"
    else:
        return None
    if status == "mapped" and len(use) > 1:
        # a sum of two or more printed lines is never as_printed: badge derived:sum(printed nonoperating lines) with its
        # parts (Ritwik condition 2026-12-24, work/audit-other-income)
        status = "component_sum"
    return status, sum((v for v, _ in use), Decimal(0)), [ln for _, ln in use], note


# ---- accounts_receivable / cf_ar_change: trade receivables only (population audit 2026-12-21, read 2026-12-22)
# The registry definition (data_points.csv accounts_receivable) is trade accounts receivable, net; fallback step 2 (X16) is
# the narrow receivable fact of the same filing. Two errors of one class: a face line that holds more than trade receivables
# served whole (SIRI 'Receivables, net' AccountsNotesAndLoansReceivableNetCurrent 722M beside AccountsReceivableNetCurrent
# 626M; WES AccountsAndOtherReceivablesNetCurrent; III 'Accounts receivable and contract assets'), and a receivable line
# that is not a trade receivable served by its label (PFLT 'Receivable for investments sold', DBB 'LME commodity futures
# contracts receivable', CG 'other receivables held at Consolidated Funds', OSBC 'accrued interest receivable and other
# assets'; MO 2022 'Receivable from the sale of IQOS System commercialization rights').
NARROW_TRADE_AR = "AccountsReceivableNetCurrent"
NON_TRADE_RECEIVABLE = re.compile(
    r"(?i)\b(investments?|securities) sold\b|from the sale of|commercialization rights|\bfutures\b|\bderivative"
    r"|accrued interest|\binterest receivable|consolidated funds|income tax|\bbrokerage\b|\bbrokers?\b|clearing"
    # PFLT 2022-09-30 (BDC): 'Distribution receivable' is investment income due from portfolio companies, never a trade receivable
    r"|^\s*(dividends? (and )?)?distributions? receivable|^\s*dividends? receivable"
)


def non_trade_receivable(label: str | None) -> bool:
    """True when a line's own label names a receivable that is not a trade receivable: it never serves accounts_receivable
    or cf_ar_change, whatever its element or the role's custom-label match."""
    return bool(NON_TRADE_RECEIVABLE.search(label or ""))


# X243: the reason of a D&A cell whose note fact nothing structural shows to cover the intangible amortization. The resolver
# flags the row with it and the display gate (top100_coverage) shows the cell as not yet verified, never a number or a blank.
X243_HOLD = "x243_no_structural_evidence"
# X243 / D1: the D&A figure is a cash-flow line that names impairment or a write-down, and nothing in the filings shows the
# long-lived impairment of that year was zero (a tagged zero or a filing read of the nil statement) or prints the D&A total
# without it.
X243_IMPAIRMENT = "da_impairment_in_line"
# fail closed: whether the figure holds an impairment cannot be told (no cited filing or line, no operating cash-flow total, no
# figure for the year, or another figure than the impairment-named line's).
X243_UNVERIFIED = "x243_impairment_unverified"
_DA_WORD = re.compile(r"(?i)depreciation|depletion|amorti[sz]ation")
_IMPAIRMENT_WORD = re.compile(r"(?i)impair|write[- ]?(down|off)")
_ASSET_WORD = re.compile(r"(?i)depreciation|depletion|intangible")
_DEBT_WORD = re.compile(r"(?i)debt|financing|loan")


def da_line_names_impairment(label: str | None, tag: str | None) -> bool:
    """True for a D&A line whose printed label or element name also names impairment or a write-down."""
    words = f"{label or ''} {tag or ''}"
    # the amortization and write-off of debt costs is not a D&A line (WTI); one naming depreciation or intangibles always is
    if _DEBT_WORD.search(words) and not _ASSET_WORD.search(words):
        return False
    return bool(_DA_WORD.search(words) and _IMPAIRMENT_WORD.search(words))


# X260 (Dhairya ruling 2026-12-26): amortization or write-off of debt-issuance costs and of debt discount is interest, never D&A.
# Judged from the element the line is tagged with and from its printed label; a clause saying the line leaves it out is dropped.
X260_HOLD = "x260_debt_cost_not_da"
_DEBT_ELEMENT = re.compile(
    r"DebtDiscount|DiscountOnDebt|DebtIssu|DebtPremium|DebtCost|DebtRelatedCost|DebtFinancingCost|DeferredDebt|"
    r"FinancingCost|FinancingFee|DeferredFinanc|LoanCost|OriginalIssueDiscount|WriteOff\w*Debt|Debt\w*WriteOff|DiscountOn\w*Notes(?!Receivable)",
    re.I,
)
_DEBT_LABEL = re.compile(
    r"(?i)\bdebt\b[^,;]*?\b(discount|issu|cost|premium|fee)|\b(discount|premium|issuance cost|fee)s?\b[^,;]{0,40}?\b(debt|notes?|loans?|debentures?|borrowings?|"
    r"credit (facility|agreement)|convertible)\b|financing (cost|fee|charge)|deferred (debt|financing)|loan (cost|fee|issuance)|original issue discount|"
    r"\boid\b|\b(notes?|loan) discount|beneficial conversion|^\s*amorti[sz]ation of (the )?discounts?\s*$|debt amorti"
)
_DEBT_NOT = re.compile(
    r"(?i)debt securit\w*|(discount|premium)s?( \w+)? (on|of) (\w+ )?(notes?|loans?) receivable|stock issuance costs?|loan origination \w+"
)
_LEFT_OUT = re.compile(
    r"(?i)\(?\b(excluding|exclusive of|except|other than|net of(?= amorti)|less(?= amorti))\b[^)]*\)?"
)
# the same in an element name (BSRR '...OtherThanAmortizationOfIntangibleAssetsDebtIssuanceCostsAndDiscounts', TSQ '...LessAmortizationof...')
_LEFT_OUT_ELEMENT = re.compile(
    r"(?i)(excluding|exclusiveof|otherthan|except|(netof|less)(?=amorti|debt|deferred)).*$"
)
_DA_CONTENT = re.compile(
    r"(?i)depreciation|depletion|intangible|software|propert|equipment|right[- ]?of[- ]?use"
)


def _debt_words(label):
    return _DEBT_NOT.sub(" ", _LEFT_OUT.sub(" ", (label or "").replace("%2C", ",")))


def da_debt_cost_label(label):
    """True when the printed label itself names debt cost or debt discount. An element alone is not proof: filers misuse the
    financing-cost elements (LOOP tags patent amortization AmortizationOfFinancingCosts)."""
    return bool(_DEBT_LABEL.search(_debt_words(label)))


def da_debt_cost(label, tag=""):
    """What a line says about debt cost: None (nothing), 'debt' (debt cost or debt discount only), 'mixed_da' (debt cost together
    with depreciation, depletion or an asset's amortization) or 'mixed_other' (together with unnamed other items)."""
    element = _LEFT_OUT_ELEMENT.sub("", tag or "")
    words = _debt_words(label)
    named = _DEBT_LABEL.search(words)
    if not (named or (_DEBT_ELEMENT.search(element) and "DebtSecurit" not in element)):
        return None
    # a label that itself names the debt cost says what else is in the line; the filer's D&A element then adds nothing
    # (ZDPY 'Amortization of debt discount' tagged OtherDepreciationAndAmortization is debt cost only)
    if _DA_CONTENT.search(words) or (
        "Intangible" in element if named else _DA_CONTENT.search(element)
    ):
        return "mixed_da"
    return (
        "mixed_other"
        if re.search(r"(?i)\band other\b|\bother (amortization|non)", words)
        else "debt"
    )


# a depreciation-only figure released by X260 while the same filing reports amortization outside it (AVGO FY2020); X266 corrects it
DA_INCOMPLETE = "da_incomplete"
# amortization of prepaid expenses (insurance, R&D, licences) is neither D&A nor debt cost (CDT FY2025)
DA_PREPAID = "da_prepaid_amortization"


def da_prepaid(label, tag=""):
    """True when a D&A addend's label or element names a prepaid expense; a clause saying the line leaves it out is dropped."""
    return bool(
        re.search(r"(?i)prepaid", _LEFT_OUT.sub(" ", label or ""))
        or "Prepaid" in _LEFT_OUT_ELEMENT.sub("", tag or "")
    )


X243_REASONS = {
    DA_PREPAID: "this D&A figure holds amortization of prepaid expenses, which is not D&A",
    DA_INCOMPLETE: "this D&A figure is depreciation only and the filing reports amortization outside it",
    X260_HOLD: "this D&A figure holds, or cannot be completed without, amortization of debt cost or debt discount, which is interest",
    X243_HOLD: "the filing structure does not show that this D&A figure holds the separately reported intangible amortization",
    X243_IMPAIRMENT: "the filing's D&A line also names impairment or a write-down, and the filing does not show it was zero",
    X243_UNVERIFIED: "it cannot be told from the filing whether this D&A figure holds an impairment or write-down",
}


# X253 (Dhairya 2026-12-26): an other-income or interest cell the X253 rules cannot settle is held as not yet verified.
LATEST_PRINT_UNAVAILABLE = "latest_print_unavailable"
X253_AFUDC_NOT_SPLIT = "x253_afudc_not_split"
X253_INTEREST_NOT_PLACED = "x253_interest_not_placed"
X253_ONLY_INTEREST_LINE = "x253_only_interest_line"
X253_REASONS = {
    LATEST_PRINT_UNAVAILABLE: "a later annual report gives another figure for this year that cannot be served yet, so the first-reported figure is not shown",
    X253_AFUDC_NOT_SPLIT: "the capitalized-financing line holds equity AFUDC and the filing's figures do not split it",
    X253_INTEREST_NOT_PLACED: "the filing does not show whether this line holds the separately reported interest income",
    X253_ONLY_INTEREST_LINE: "the only other-income line in the filing is the one reported as interest income",
}
# X272 (2026-12-27): capex net of disposals. The rule itself is common/print_rules.capex_net_of_disposals.
X272_REASONS = {
    CAPEX_NET_OF_DISPOSALS: "the filing prints property and equipment purchases only netted against sales, not as a separate purchase amount",
}
# every hold the display gate shows as not yet verified
HELD_REASONS = {**X243_REASONS, **X253_REASONS, **X272_REASONS}


# X242: a cash-flow change line led by trade receivables stays the cf_ar_change line when the only other thing it names is
# interest or income tax (CQP 'Accounts and interest receivable', BCO '... accounts receivable and income taxes receivable',
# STT '... accrued interest and fees receivable'). Brokerage and every other non-trade term still bar it.
_TRADE_NAMED = re.compile(
    r"(?i)\baccounts?(\s+and\s+(accrued\s+)?(interest|other|notes))?\s+receivables?\b|\btrade\b[\w ,]*\breceivables?\b|\bfees?\s+receivables?\b"
)
_BESIDE_TRADE = re.compile(
    r"(?i)accrued interest|\binterest receivable|income tax(es)?"
)


def non_trade_ar_change(label: str | None) -> bool:
    """True when a change line's label names a receivable that is brokerage, client-money or otherwise not trade: it never
    serves cf_ar_change, on a standard element either. A line that also names trade receivables is excused its interest and
    income-tax words only."""
    text = label or ""
    if _TRADE_NAMED.search(text):
        text = _BESIDE_TRADE.sub(" ", text)
    return non_trade_receivable(text)


# ---- capex: a counted line's LABEL must name a PP&E-type asset (Verifier v18: BAM "Other assets" 127M is not capex). One test
# for the quarter path (scripts/slot_records/cf_da_capex_variants) and the FY resolver (line_map/tools/resolve_cf, X241).
ASSET_NAMED = re.compile(
    r"propert|plant|equipment|premises|capital|construction|building|land\b|vessel|aircraft|fleet|\brigs?\b|tower|software|"
    r"leas|rental|drilling|completion|\bwells?\b|gathering|water|facilit|infrastructure|network|fixed asset|instrument|tooling|"
    r"\bstores?\b|restaurant|productive asset|capex|field service|midstream|pipeline|terminal|\bmines?\b|mineral|furniture|"
    r"computer|technology|improvement|development|machinery|vehicle|truck|railcar|satellite|data center|\boil\b|\bgas\b|"
    r"containers|revenue equipment|operating assets|renewals and replacements|turnaround|maintenance|catalyst|dry.?dock",
    re.I,
)


def names_capex_asset(label: str | None) -> bool:
    """True when a line's own label names a property, plant or equipment type asset."""
    return bool(ASSET_NAMED.search(label or ""))


def _unit(v: Decimal) -> int:
    """The power of ten a filed figure is rounded to (722000000 -> 6; 192606000 -> 3)."""
    v = abs(v)
    if v == 0 or v != v.to_integral_value():
        return 0
    n, k = int(v), 0
    while n % 10 == 0:
        n //= 10
        k += 1
    return k


def narrow_trade_receivable(
    face_tag: str, face_value: Decimal, notes: dict[str, Decimal]
) -> tuple[str, Decimal] | None:
    """X16 for accounts_receivable: when the face line serving the cell is not the narrow trade element and the same
    filing reports AccountsReceivableNetCurrent undimensioned at the balance-sheet date, smaller than the face line, the
    face line holds more than trade receivables and the narrow fact is the data point. Guards (as X16): a part is never
    larger than its line, never equal to it (then the face line is the trade line), never coarser-rounded than the line.
    Returns (element, value) or None (the face line stands)."""
    if face_tag == NARROW_TRADE_AR:
        return None
    v = notes.get(NARROW_TRADE_AR)
    if v is None or v <= 0 or face_value is None or face_value <= 0:
        return None
    if v >= face_value or _unit(v) > _unit(face_value):
        return None
    return NARROW_TRADE_AR, v


# ---- other_income_expense_net / interest_income: what is interest (Dhairya ruling 2026-12-25, doc 02)
# Only a line whose own label says interest is interest. An 'Investment-related income' / 'Investment income' line (AP FY2016
# InvestmentIncomeInterestAndDividend, GCMG) is inside the other-income band, whatever its element. A single band line that holds
# interest income (its label names interest, WHR 'Interest and sundry (income) expense'; or the filing reports an interest-income
# fact the face prints on no line of its own, SHAK 'Other income, net' with InvestmentIncomeInterest 77) is served with the
# registry's combined step, combined:includes interest income (population audit 2026-12-21).
INTEREST_WORD = re.compile(r"(?i)\binterest\b")


def names_interest(label: str | None) -> bool:
    """True when a line's own label says interest."""
    return bool(INTEREST_WORD.search(label or ""))


def band_line_holds_interest(
    label: str | None,
    interest_note_value: Decimal | None,
    face_prints_interest_income: bool,
) -> bool:
    """A single other-income band line holds interest income: its label names interest, or the filing reports a nonzero
    undimensioned interest-income fact and the face prints no interest-income line of its own."""
    if names_interest(label):
        return True
    return bool(interest_note_value) and not face_prints_interest_income


def split_from_combined_line(
    pretax: Decimal,
    oi: Decimal,
    interest_expense: Decimal,
    interest_income: Decimal,
    line: Decimal,
    tolerance: Decimal,
) -> tuple[Decimal, int] | None:
    """X218 (Dhairya ruling 2026-12-25): a printed other-income line that holds interest income, whose interest income the same
    filing splits out, is served ex-interest (formula step ahead of the printed combined line), but only when
    pretax - OI + interest expense - interest income ties to the line less the split. `interest_expense` is the magnitude
    printed on a face line of its own (0 when none). `line` may be unsigned: the tie decides its sign. Returns
    (line less interest income, sign of the line) or None when it does not tie."""
    formula = pretax - oi + abs(interest_expense) - abs(interest_income)
    hits = [
        (s * line - abs(interest_income), s)
        for s in (1, -1)
        if abs(formula - (s * line - abs(interest_income))) <= tolerance
    ]
    return hits[0] if len(hits) == 1 else None


# ---- X245 (Dhairya 2026-12-26): interest income is taken out of a combined other-income line ONLY when the SAME filing prints a
# breakdown that reconciles to that line (interest + the other part(s) = the printed amount, one note table or the face). The
# table is read from the filing's own calculation linkbase; a tagged interest-income fact alone proves nothing about what part
# of the line it is (LOPE, SSII, SHAK: 5 wrong values, filing check 2026-12-26). No breakdown: the printed line, badged combined.
def reconciling_breakdown(
    arcs: str | None,
    line: Decimal,
    element: str,
    amount: Decimal,
    tolerance: Callable[..., Decimal],
    never_a_part: Callable[[str], object],
) -> bool:
    """`arcs`: 'grp|parent|child|weight|parent value|child value~...' for the calculation groups holding an interest-income
    child (values of this filing and period; empty when none). True when, in one group, a total equal to `line` is the sum of
    its parts (nested subtotals each summing too), one part is `element` with `amount`, and another part is nonzero. A group
    with a `never_a_part` element (a noncontrolling-interest line) inside that total never counts."""
    groups: dict[str, dict[str, list[tuple[str, Decimal, Decimal | None]]]] = {}
    values: dict[tuple[str, str], Decimal] = {}
    for item in (arcs or "").split("~"):
        x = item.split("|")
        if len(x) != 6:
            continue
        grp, parent, child, weight, pv, cv = x
        kids = groups.setdefault(grp, {}).setdefault(parent, [])
        kids.append((child, Decimal(weight), Decimal(cv) if cv else None))
        if pv:
            values[(grp, parent)] = Decimal(pv)

    def walk(grp: str, node: str, seen: frozenset[str]) -> tuple[bool, int] | None:
        """(element found, other nonzero parts) under a node whose parts sum to it, else None."""
        kids = groups[grp][node]
        total = sum((w * v for _, w, v in kids if v is not None), Decimal(0))
        if abs(total - values[(grp, node)]) > tolerance(values[(grp, node)], total):
            return None
        found, others = False, 0
        for child, _, v in kids:
            if never_a_part(child):
                return None
            if v is None:
                continue
            if child == element and abs(v) == abs(amount):
                found = True
                continue
            if child in groups[grp] and child not in seen and (grp, child) in values:
                below = walk(grp, child, seen | {child})
                if below and below[0]:
                    found, others = True, others + below[1]
                    continue
            others += 1 if v else 0
        return found, others

    for grp, tree in groups.items():
        for node in tree:
            v = values.get((grp, node))
            if v is None or abs(v) != abs(line):
                continue
            got = walk(grp, node, frozenset({node}))
            if got and got[0] and got[1]:
                return True
    return False


# ---- X228 recast rule (X87 vs X140): X87 picks the FILING (the latest 10-K column that prints the year, decision 12); X140 asks
# whether that column's line is the same concept as OUR definition of the data point - not whether it carries the same element.
# Only the filing-checked element pairs are listed (resolver freeze D1); any other element change keeps the original print (X140).
# data point -> (own element, the later filing's element that is our definition, own element must be absent from that column,
# the later filing's own resolution of the data point must name it)
RECAST_PAIRS = {
    # PFE FY2020: total revenue re-tagged 'Revenues' by the FY2022 10-K (41,651, discontinued operations recast)
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        True,
        True,
    ),
    # GILD FY2018-19: acquired IPR&D moved to its own line, so it is outside R&D by our definition (4,055 + 5,051 = 9,106)
    "research_and_development": (
        "ResearchAndDevelopmentExpense",
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
        True,
        True,
    ),
    # MA FY2016: the cash-flow add-back (registry step 1, 149) beats the note expense the own filing forced (148)
    "sbc": (
        "AllocatedShareBasedCompensationExpense",
        "ShareBasedCompensation",
        False,
        True,
    ),
    # PFE FY2016-17: our definition is DECLARED (1.22 / 1.30), never cash paid (1.20 / 1.28)
    "dividends_per_share": (
        "CommonStockDividendsPerShareCashPaid",
        "CommonStockDividendsPerShareDeclared",
        False,
        False,
    ),
}
# Cash-flow section totals: (total, continuing operations, discontinued operations). Our cfo / cfi / cff is the TOTAL.
SECTION_TOTALS = {
    dp: (
        f"NetCashProvidedByUsedIn{a}Activities",
        f"NetCashProvidedByUsedIn{a}ActivitiesContinuingOperations",
        f"CashProvidedByUsedIn{a}ActivitiesDiscontinuedOperations",
    )
    for dp, a in (
        ("cfo", "Operating"),
        ("cash_flow_investing", "Investing"),
        ("cash_flow_financing", "Financing"),
    )
}
SECTION_SUM_BADGE = "derived:sum(continuing+discontinued lines)"
# decision 12: a section total taken from a later 10-K column that prints it as one line (no discontinued line printed)
LATEST_PRINT_BADGE = "as_printed:latest print"
_RESTATED_WORD = re.compile(r"\b(restated|recast)\b", re.I)
_NOT_RESTATED = re.compile(r"\b(not|no)\b[^.]{0,40}\b(restated|recast)\b", re.I)


def column_labelled_restated(footnotes: Iterable[str]) -> bool:
    """A later column is labelled restated when a footnote on one of its income-statement or cash-flow facts of the year says it was restated or recast."""
    return any(
        _RESTATED_WORD.search(t) and not _NOT_RESTATED.search(t) for t in footnotes
    )


def recast_parts(
    dp: str,
    own_tag: str,
    later_tags: Iterable[str],
    column_tags,
    cont_is_total: bool = False,
    cont_completes: bool = False,
) -> tuple[list[str], str | None] | None:
    """The elements of the latest 10-K column that ARE the data point by our definition when the own element is not, with the
    badge the cell then carries (None: as printed). column_tags: elements with one value for the year in that column.
    later_tags: the elements the later filing itself resolves the data point with. None: no recast, the existing latest-print
    cases decide. A section total the column does not print is continuing + discontinued, both from that column, whatever
    the own print was (MRK FY2019 8,884 + 4,556 = 13,440; FY2021 13,122 + 987 = 14,109); with either part missing the
    original filing's total stays (X140). For a section total, column_tags holds the discontinued element only when
    section_parts_printed."""
    if dp in SECTION_TOTALS:
        total, cont, disc = SECTION_TOTALS[dp]
        if cont_is_total and cont in column_tags and own_tag in (total, cont):
            # section_line_holds_disc: the line tagged 'continuing' is the statement's total
            return [cont], None
        if cont_completes and cont in column_tags:
            # section_print_is_complete (decision 12): a printed line, never a sum; the caller badges it
            return [cont], None
        if total in column_tags:
            return ([total], None) if own_tag == cont else None
        if cont in column_tags and disc in column_tags:
            return [cont, disc], SECTION_SUM_BADGE
        return None
    pair = RECAST_PAIRS.get(dp)
    if not pair:
        return None
    own, later, own_absent, resolved = pair
    if (
        own_tag != own
        or later not in column_tags
        or (own_absent and own in column_tags)
    ):
        return None
    if resolved and later not in set(later_tags):
        return None
    return [later], None


def section_parts_printed(
    dp: str, face_lines: dict[str, tuple[int, int]], calc_children: set[tuple[str, str]]
) -> bool:
    """X228: the cash-flow statement PRINTS continuing and discontinued as two parts and no total line. face_lines:
    element -> (report, line) on that statement; calc_children: (parent, child) arcs. A calc child of the continuing line
    is already inside it: never added. A discontinued line above the continuing line is a part only when the calc sums both
    into one parent (FTFT FY2019). A discontinued line printed below the cash-change line, summed by no calc parent and
    with no discontinued subtotal on the statement, is a memo figure (BGMS FY2014: 75 ties the cash change, 384 does not).
    A calc that merely omits it is not enough (GFF, TFX, OSPN leave the real part out of the calc)."""
    total, cont, disc = SECTION_TOTALS[dp]
    if total in face_lines or cont not in face_lines or disc not in face_lines:
        return False
    if face_lines[disc][0] != face_lines[cont][0] or (cont, disc) in calc_children:
        return False
    sums_cont = {p for p, c in calc_children if c == cont}
    sums_disc = {p for p, c in calc_children if c == disc}
    memo = (
        not sums_disc
        and "NetCashProvidedByUsedInDiscontinuedOperations" not in face_lines
        and any(
            "PeriodIncreaseDecrease" in t and at < face_lines[disc]
            for t, at in face_lines.items()
        )
    )
    if memo:
        return False
    return face_lines[disc][1] > face_lines[cont][1] or bool(sums_cont & sums_disc)


def section_print_is_complete(
    dp: str, values: dict[str, Decimal], face_lines: dict[str, tuple[int, int]]
) -> bool:
    """Decision 12 (ruling 2026-12-26, DSGR FY2015, LDOS FY2016): the later column prints no discontinued line for this
    section and its printed lines tie to the cash change of that same column, so its continuing line is the complete total.
    values: element -> the column's one value for the year. No tie, or no cash-change figure: False."""
    total, cont, disc = SECTION_TOTALS[dp]
    if total in face_lines or disc in face_lines or cont not in face_lines:
        return False
    return cash_tie(values, face_lines) is not None


def _fx_lines(
    values: dict[str, Decimal], face_lines: dict[str, tuple[int, int]]
) -> list[str]:
    fx = [
        t for t in face_lines if t.startswith("EffectOfExchangeRateOn") and t in values
    ]
    whole = [
        t
        for t in fx
        if not t.endswith(("ContinuingOperations", "DiscontinuedOperations"))
    ]
    return whole or fx


def net_change_line(
    values: dict[str, Decimal],
    face_lines: dict[str, tuple[int, int]],
    calc_children: AbstractSet[tuple[str, str]] = frozenset(),
) -> tuple[str, bool] | None:
    """(the statement's net-change-in-cash line, whether it includes FX). Chosen by structure: not an
    excluding-FX subtotal, then the calc parent, then the last such line before the cash roll. A line is
    excluding FX when its name says so, or when an FX line is printed after it and the calc does not add FX into it."""
    named = [
        t
        for t in face_lines
        if t.startswith("Cash")
        and "PeriodIncreaseDecrease" in t
        and "Discontinued" not in t
        and t in values
    ]
    parts = ("ContinuingOperations", "DisposalGroup", "HeldforSale", "HeldForSale")
    candidates = [t for t in named if not any(p in t for p in parts)] or named
    if not candidates:
        return None
    parents = {
        p
        for p, c in calc_children
        if c in candidates or c.startswith("EffectOfExchangeRateOn")
    }

    def rank(t: str):
        return (
            "ExcludingExchangeRateEffect" not in t and "BeforeEffect" not in t,
            t in parents,
            face_lines[t],
        )

    line = max(candidates, key=rank)
    if "IncludingExchangeRateEffect" in line:
        return line, True
    if "ExcludingExchangeRateEffect" in line or "BeforeEffect" in line:
        return line, False
    later = any(
        face_lines[t][0] == face_lines[line][0]
        and face_lines[t][1] > face_lines[line][1]
        and (line, t) not in calc_children
        for t in _fx_lines(values, face_lines)
    )
    return line, not later


# a face line naming the exchange-rate effect, us-gaap or the filer's own element
_FX_LINE = re.compile(
    r"^(Effect|Impact)[A-Za-z]*?(ExchangeRate|ForeignExchange|ForeignCurrency|CurrencyExchange|CurrencyTranslation)"
)


def ties(a: Decimal, b: Decimal, unit: Decimal | None = None) -> bool:
    """Equal within rounding: at most one unit of the printed precision (independently rounded figures can miss by
    that much, never by more). unit: the statement's, else the finer of the two figures'."""
    if unit is None:
        unit = Decimal(10) ** min(min((_unit(v) for v in (a, b) if v), default=0), 6)
    return abs(a - b) <= unit


def full_net_change(
    excluding_fx: Decimal,
    fx_printed: bool,
    fx: Decimal | None,
    rolls: Iterable[Decimal] = (),
    section_sums: Iterable[Decimal] = (),
) -> Decimal | None:
    """One column's net change including FX, from its excluding-FX line. No FX line printed in the column: that line is
    the whole change (filers tag it with the excluding element all the same). An FX line printed: the column's own
    figures say whether the line already holds it (POST FY2017). rolls: ending less beginning cash; section_sums: what
    the three sections (with any other line above the net change) add to. The line ties a roll, or sections plus FX:
    it is the whole change. Line plus FX ties a roll, or the line ties the sections: FX is added. None when FX cannot
    be added from the column, or neither or both readings tie."""
    if not fx_printed:
        return excluding_fx
    if fx is None:
        return None
    full = excluding_fx + fx
    if ties(excluding_fx, full):
        return full
    rolls, sums = list(rolls), list(section_sums)
    holds_fx = any(ties(r, excluding_fx) for r in rolls) or any(
        ties(s + fx, excluding_fx) for s in sums
    )
    before_fx = any(ties(r, full) for r in rolls) or any(
        ties(s, excluding_fx) for s in sums
    )
    if holds_fx == before_fx:
        return None
    return excluding_fx if holds_fx else full


def printed_net_change(
    values: dict[str, Decimal],
    face_lines: dict[str, tuple[int, int]],
    calc_children: AbstractSet[tuple[str, str]] = frozenset(),
) -> Decimal | None:
    """The net change including FX that one column prints: its including-FX line, else its excluding-FX line, plus
    its FX line when the column prints one. None when it has no net-change line or its FX line cannot be added."""
    found = net_change_line(values, face_lines, calc_children)
    if found is None:
        return None
    line, includes_fx = found
    if includes_fx:
        return values[line]
    fx = _fx_lines(values, face_lines)
    printed = any(values.get(t) for t in face_lines if _FX_LINE.match(t))
    parts = section_parts(values, face_lines, line)
    return full_net_change(
        values[line],
        printed,
        sum((values[t] for t in fx), Decimal(0)) if fx else None,
        section_sums=[]
        if parts is None
        else [sum(parts[0], Decimal(0)), sum(parts[0] + parts[1], Decimal(0))],
    )


def section_parts(
    values: dict[str, Decimal], face_lines: dict[str, tuple[int, int]], change: str
) -> tuple[list[Decimal], list[Decimal]] | None:
    """(the three section totals of one column, the other lines printed on the same statement between the last section
    total and the net-change line). None: a section is missing."""
    parts, used = [], []
    for t, c, d in SECTION_TOTALS.values():
        if t in face_lines and t in values:
            parts.append(values[t])
            used.append(t)
        elif c in face_lines and c in values:
            parts.append(values[c])
            used.append(c)
            if d in face_lines and d in values:
                parts.append(values[d])
                used.append(d)
        else:
            return None
    report = face_lines[change][0]
    last = max(
        (face_lines[t][1] for t in used if face_lines[t][0] == report), default=None
    )
    between = [
        values[t]
        for t, (rep, line) in face_lines.items()
        if last is not None
        and rep == report
        and last < line < face_lines[change][1]
        and t in values
        and t not in used
        and not t.startswith("EffectOfExchangeRateOn")
    ]
    return parts, between


def cash_tie(
    values: dict[str, Decimal],
    face_lines: dict[str, tuple[int, int]],
    calc_children: AbstractSet[tuple[str, str]] = frozenset(),
) -> Decimal | None:
    """The printed net change in cash of one column, when that column ties to it: the three section totals, FX, and any
    other line printed on the same cash-flow statement between the last section total and the net-change line (ruling
    2026-12-26, DBRG FY2015 "Cash held by investment entities consolidated"). values: element -> the column's one value
    for the year. None: no net-change line, a section missing, or no tie."""
    found = net_change_line(values, face_lines, calc_children)
    if found is None:
        return None
    change, includes_fx = found
    found_parts = section_parts(values, face_lines, change)
    if found_parts is None:
        return None
    parts, between = found_parts
    if includes_fx:
        parts += [values[t] for t in _fx_lines(values, face_lines)]
    for extra in ([], between) if between else ([],):
        printed = [v for v in [*parts, *extra, values[change]] if v]
        unit = Decimal(10) ** min((_unit(v) for v in printed), default=0)
        if abs(sum(parts) + sum(extra) - values[change]) * 2 <= unit * (
            len(parts) + len(extra)
        ):
            return values[change]
    return None


def section_sum_is_printed(dp: str, nodes: str | None) -> bool:
    """The sum badge is true only for a cell whose own nodes carry the discontinued element at a printed statement line."""
    disc = SECTION_TOTALS[dp][2]
    return bool(re.search(rf"(^|; ){disc}=-?[\d.]+ \[R\d+\.htm:\d+", nodes or ""))


def section_line_holds_disc(
    dp: str, face_lines: dict[str, tuple[int, int]], calc_children: set[tuple[str, str]]
) -> bool:
    """X228: the line tagged 'continuing operations' is the section TOTAL: the discontinued line is printed above it, on
    the same statement, and the calc adds it into that line (ANG-PD FY2023: 1,186 includes -3 and ties the cash change)."""
    total, cont, disc = SECTION_TOTALS[dp]
    if total in face_lines or cont not in face_lines or disc not in face_lines:
        return False
    return (
        (cont, disc) in calc_children
        and face_lines[disc][0] == face_lines[cont][0]
        and face_lines[disc][1] < face_lines[cont][1]
    )


def finest_print(values: Iterable[Decimal]) -> Decimal | None:
    """X229: one column holding the same figure twice at two precisions (face 167,381 beside narrative 167,000; 2,740 beside
    2,700): the finest value, when every other one is a rounded copy of it. None when the values truly differ."""
    vs = sorted(set(values), key=_unit)
    if not vs:
        return None
    fine = vs[0]
    for v in vs[1:]:
        if _unit(v) <= _unit(fine) or abs(v - fine) * 2 > Decimal(10) ** _unit(v):
            return None
    return fine


def latest_finest_print(prints: list[tuple]) -> tuple | None:
    """The print that states a figure (decision 12 with ruling 15). prints: (value, any, column values), latest first. The
    latest print, else an older finer print of the same figure; a different older figure ends the search (the figure was
    restated since). X230: a coarser figure on a statement that prints as finely is a restatement, not a rounding."""

    def rounded(of: Decimal, value: Decimal, column: list[Decimal]) -> bool:
        return value == of or (
            finest_print([of, value]) == of
            and not printed_at_statement_scale(column, of)
        )

    best = None
    for p in prints:
        if best is None:
            best = p
        elif p[0] != best[0] and rounded(p[0], best[0], best[2]):
            best = p
        elif not rounded(best[0], p[0], p[2]):
            break
    return best


def printed_at_statement_scale(
    statement_values: Iterable[Decimal], own: Decimal
) -> bool:
    """X230: a later FACE figure ending in a zero (4,740 after 4,741) is a restatement, not a rounded copy, when the later
    statement prints other figures as finely as the own print. statement_values: that statement's money values in the column."""
    units = [
        _unit(v)
        for v in statement_values
        if v == v.to_integral_value() and abs(v) >= 1000
    ]
    return bool(units) and min(units) <= _unit(own)


def interest_income_held_by_band(
    label: str | None, tag: str, band_tags: Iterable[str]
) -> bool:
    """X231 (doc 02, Dhairya ruling 2026-12-25): a line whose label does not say interest ('Investment income', MA) and that
    other_income_expense_net counts is not also served as interest_income: one amount, one data point."""
    return not names_interest(label) and tag in set(band_tags)
