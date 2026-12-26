"""Automatic proof of a stored filing (design §5): per statement column, do the filer's own
calculation arcs and the accounting identities hold? Results go to fsn.filing_check; a
served value may only come from a column whose checks all pass (fsn_select).

Column = (stmt, ddate, qtrs) of a filing. Tolerance = Σ 0.5·10^(-dcml) over the terms
(a child with dcml -6 contributes 500,000), with `common.rounding_unit`-style fallback of
one unit of the coarsest decimals when dcml is missing.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Iterable

import psycopg
from scrooner_pipeline.common import filer_xbrl_errors as fxe
from scrooner_pipeline.common import fsn_dropped_facts as fdf
from scrooner_pipeline.fsn_store import checks_version
from scrooner_pipeline.fsn_store.stmt_effective import effective_stmt_sql

STATEMENTS = ("BS", "IS", "CF")
# identities by standard tag (us-gaap), checked when every term is printed in the column
BS_IDENTITIES = (
    (
        "bs_assets_eq_liabilities_equity",
        ("Assets",),
        ("LiabilitiesAndStockholdersEquity",),
    ),
)
CF_CHANGE_TAGS = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
    "CashAndCashEquivalentsPeriodIncreaseDecrease",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
)
CF_PARTS = (
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInInvestingActivities",
    "NetCashProvidedByUsedInFinancingActivities",
)
CF_FX = (
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "EffectOfExchangeRateOnCashAndCashEquivalents",
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
)
IS_GP = ("is_gross_profit", "GrossProfit", "Revenues", "CostOfRevenue")
# fallback operand families when the filer's calc tree has no arcs under the change-in-cash line: the FX
# effect and the change line come in several element names (ASU 2016-18 restricted-cash totals, the
# disposal-group variants MSFT uses since FY2023), so they are matched by family, not by a fixed list
CF_CHANGE_RE = re.compile(r"(?i)^(Cash\w*PeriodIncreaseDecrease\w*)$")
CF_FX_RE = re.compile(r"(?i)^EffectOfExchangeRateOn\w+$")
CF_CONT = (
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations",
    "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations",
)
CF_DISC_RE = re.compile(r"^(Net)?CashProvidedByUsedIn\w*DiscontinuedOperations\w*$")


@dataclass(frozen=True)
class FaceLine:
    """One printed line of a cash-flow face, in one column."""

    report: int
    tag: str
    value: (
        Decimal | None
    )  # the column's duration value, else the value tagged as an instant at its date
    dcml: int | None
    negating: bool
    label: str
    crdr: str | None = None

    def contribution(self) -> Decimal:
        """What the line adds to the change in cash: the printed sign (negating label), inverted again for a
        "Less: ..." line, which the face subtracts (CLF)."""
        value = self.value or Decimal(0)  # a line with no value adds nothing
        v = -value if self.negating else value
        return -v if self.label.strip().lower().startswith("less") else v


@dataclass(frozen=True)
class Print:
    tag: str
    version: str
    value: Decimal
    dcml: int | None
    line: int | None
    shared: bool = (
        False  # copied into this statement's column from the tag's other statement
    )


# FSN writes decimals="INF" (exact) as a sentinel; |dcml| beyond this is exact (no rounding) and
# would otherwise make a tolerance numeric cannot store (cohort run 41490624081: 17 shards failed)
DCML_EXACT = 20


# a filer who prints in whole millions rounds each operand to 10^6 whatever its decimals attribute says
# (MCD: decimals -5 on figures that are whole millions), so the rounding unit of a Print is the coarser
# of its declared decimals and 10^6 when the value is a whole number of millions (nothing narrower or
# wider is inferred from zeros: a round 1,000 at decimals 0 is still exact)
TRAILING_UNIT_CAP = 6


def _unit_exp(item: Print | int | None) -> int | None:
    """Exponent of the rounding unit (10^e), or None when the print is exact."""
    if isinstance(item, Print):
        d, v = item.dcml, item.value
    else:
        d, v = item, None
    d = 0 if d is None else d
    if abs(d) > DCML_EXACT:
        return None  # an exact print adds no rounding slack
    e = -d
    if v is not None and v != 0:
        n = int(v)
        if n == v:
            z = 0
            while n % 10 == 0 and z < TRAILING_UNIT_CAP:
                n //= 10
                z += 1
            if z >= TRAILING_UNIT_CAP:  # whole millions: the filer rounded to 10^6
                e = max(e, z)
    return e


def tol_of(items: Iterable[Print | int | None]) -> Decimal:
    """0.5 x unit per operand; items are Prints (declared decimals and trailing zeros) or bare dcml."""
    t = Decimal(0)
    for it in items:
        e = _unit_exp(it)
        if e is not None:
            t += Decimal(5) * (Decimal(10) ** (e - 1))
    return t


def index_values(
    values: list[tuple], stmt_of: dict, line_of: dict
) -> tuple[dict, dict]:
    """Prints per column. A tag may carry several copies of one column (iprx 0, 1, 2 ...: the face copy, then
    copies that include an adjustment member, ADI RetainedEarnings FY2018: 5,982,697,000 on the face, 6,313,723,000
    at iprx 3): the check reads the FACE copy, the lowest iprx, never the last. Rows come ordered by iprx; the first
    copy of a key wins."""
    flat: dict[tuple[str, date, int], Print] = {}
    by_col: dict[tuple[str, date, int], dict[tuple[str, str], Print]] = defaultdict(
        dict
    )
    for tag, version, ddate, qtrs, value, dcml, iprx in sorted(
        values, key=lambda r: r[6] or 0
    ):
        flat.setdefault(
            (tag, ddate, qtrs), Print(tag, version, Decimal(value), dcml, None)
        )
        stmt = stmt_of.get((tag, version))
        if stmt is None:
            continue
        by_col[(stmt, ddate, qtrs)].setdefault(
            (tag, version),
            Print(tag, version, Decimal(value), dcml, line_of.get((tag, version))),
        )
    return flat, by_col


def index_alts(values: list[tuple], stmt_of: dict) -> dict:
    """Every distinct printed value of a key per column, face copy (lowest iprx) first. A filing can carry a second,
    unrelated copy of one undimensioned fact (DIS 10-Q 0001744489-19-000100, Sep. 29 2018: accounts payable 10,518 at
    iprx 0 from another table, 9,479 at iprx 1 and 2 on the face); the calc check tries the other copies before failing."""
    alts: dict[tuple[str, date, int], dict[tuple[str, str], list[Decimal]]] = (
        defaultdict(dict)
    )
    for tag, version, ddate, qtrs, value, _dcml, _iprx in sorted(
        values, key=lambda r: r[6] or 0
    ):
        stmt = stmt_of.get((tag, version))
        if stmt is None:
            continue
        lst = alts[(stmt, ddate, qtrs)].setdefault((tag, version), [])
        if Decimal(value) not in lst:
            lst.append(Decimal(value))
    return alts


def index_members(rows: list[tuple], stmt_of: dict) -> dict:
    """{(stmt, ddate, qtrs): {dim_id: {(tag, version): value}}} from (tag, version, ddate, qtrs, dim_id, value) rows ordered
    by iprx; the first copy of a key wins."""
    out: dict = defaultdict(lambda: defaultdict(dict))
    for tag, version, ddate, qtrs, dim_id, value in rows:
        stmt = stmt_of.get((tag, version))
        if stmt is not None:
            out[(stmt, ddate, qtrs)][dim_id].setdefault((tag, version), Decimal(value))
    return out


def load_filing(conn: psycopg.Connection, filing_id: int) -> dict[str, Any]:
    """Statement lines, non-dimensional values per (stmt, ddate, qtrs) column, and calc arcs of one filing."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select es, line, tag, version, inpth, report, negating, plabel, crdr from (
                select %s as es, l.report, l.line, t.tag, t.version, l.inpth, l.negating, l.plabel, t.crdr
                from fsn.line l join fsn.tag t on t.id = l.tag_id
                where l.filing_id = %%s
            ) x where es in ('BS', 'IS', 'CF')
            order by es, report, line
            """
            % effective_stmt_sql("l"),
            (filing_id,),
        )
        lines = cur.fetchall()
        cur.execute(
            """
            select t.tag, t.version, v.ddate, v.qtrs, v.value, v.dcml, v.iprx
            from fsn.value v join fsn.tag t on t.id = v.tag_id
            where v.filing_id = %s and v.dim_id = 0 and v.value is not null and v.uom = 'USD'
            order by v.iprx
            """,
            (filing_id,),
        )
        values = cur.fetchall()
        cur.execute(
            """
            select a.grp, a.arc, p.tag, p.version, c.tag, c.version, a.weight
            from fsn.calc_arc a join fsn.tag p on p.id = a.parent_tag_id join fsn.tag c on c.id = a.child_tag_id
            where a.filing_id = %s
            """,
            (filing_id,),
        )
        arcs = cur.fetchall()
        # member rows of calc children (BLK prints a consolidated-VIE block whose rows carry a VIE member; the face totals
        # include them): one value per (tag, column, member), face copy first, the filer's own context only
        cur.execute(
            """
            select t.tag, t.version, v.ddate, v.qtrs, v.dim_id, v.value
            from fsn.value v join fsn.tag t on t.id = v.tag_id
            where v.filing_id = %s and v.dim_id <> 0 and v.value is not null and v.uom = 'USD' and v.coreg = ''
              and v.tag_id in (select child_tag_id from fsn.calc_arc where filing_id = %s)
            order by v.iprx
            """,
            (filing_id, filing_id),
        )
        member_values = cur.fetchall()
    stmt_of: dict[tuple[str, str], str] = {}
    line_of: dict[tuple[str, str], int] = {}
    on: dict[str, set[str]] = defaultdict(
        set
    )  # statement -> tags on it (a tag may sit on two)
    faces: dict[str, list[tuple]] = defaultdict(list)
    also: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)  # stmt -> line
    for stmt, line, tag, version, inpth, report, negating, plabel, crdr in lines:
        if inpth:
            continue
        faces[stmt].append((report, tag, version, negating, plabel or "", crdr))
        also[(tag, version)].setdefault(stmt, line)
        stmt_of.setdefault((tag, version), stmt)
        line_of.setdefault((tag, version), line)
        on[stmt].add(tag)
    flat, by_col = index_values(values, stmt_of, line_of)
    alts = index_alts(values, stmt_of)
    members = index_members(member_values, stmt_of)
    _share_statements(by_col, alts, members, also)
    groups: dict[tuple[str, str, int], list[tuple[str, str, int]]] = defaultdict(list)
    for grp, _arc, ptag, pver, ctag, cver, w in arcs:
        groups[(ptag, pver, grp)].append((ctag, cver, w))
    return {
        "stmt_of": stmt_of,
        "columns": by_col,
        "alts": alts,
        "members": members,
        "groups": groups,
        "on": on,
        "values": flat,
        "faces": faces,
    }


def _share_statements(by_col: dict, alts: dict, members: dict, also: dict) -> None:
    """A tag printed on two statements (ProfitLoss on the income statement and atop the cash-flow statement) belongs
    to BOTH columns of its date: indexed under one only, the other statement's calc group never sees it (ABBV).
    The copy is marked `shared`: it can make a group foot, never make one fail (check_column)."""
    for (stmt, ddate, qtrs), col in list(by_col.items()):
        for key, pr in list(col.items()):
            for other, line in also.get(key, {}).items():
                if other == stmt:
                    continue
                target = (other, ddate, qtrs)
                if target not in by_col:
                    continue  # the other statement has no column at this date
                by_col[target].setdefault(
                    key, Print(pr.tag, pr.version, pr.value, pr.dcml, line, True)
                )
                if key in alts.get((stmt, ddate, qtrs), {}):
                    alts[target].setdefault(key, list(alts[(stmt, ddate, qtrs)][key]))
                for dim, rows in list(members.get((stmt, ddate, qtrs), {}).items()):
                    if key in rows:
                        members[target][dim].setdefault(key, rows[key])


ALT_COMBOS = (
    64  # bound on the alternative-copy combinations tried for one failing calc group
)


def _resolve_calc_failure(
    parent: Print,
    terms: list[tuple[Print, int]],
    keys: list[tuple[str, str]],
    pkey: tuple[str, str],
    alts: dict,
    tol: Decimal,
    members: dict | None = None,
) -> str | None:
    """Why a failing calc group is not a value failure, or None. Two filing-structure causes (successor-check review 2026-11-14):
    alt_copy: another printed copy of the parent or a child (index_alts) makes the group foot;
    filer_double_count: the group foots without one child that another child of the group repeats (DIS CF FY2019 Q2: the
    discontinued-operations line and its subtotal, -35 each; LIN FY2019: PropertyPlantAndEquipmentNet beside the PP&E-plus-ROU tag)."""
    import itertools

    choices = [alts.get(pkey) or [parent.value]] + [
        alts.get(k) or [t.value] for k, (t, _w) in zip(keys, terms)
    ]
    if any(len(c) > 1 for c in choices):
        n = 0
        for combo in itertools.product(*choices):
            n += 1
            if n > ALT_COMBOS:
                break
            if (
                abs(
                    combo[0]
                    - sum((v * w for v, (_t, w) in zip(combo[1:], terms)), Decimal(0))
                )
                <= tol
            ):
                return "alt_copy"
    rhs = sum((t.value * w for t, w in terms), Decimal(0))
    # face_member_rows: the printed total also holds the group's own children under one member (BLK consolidated VIEs:
    # Dec. 31 2013 Liabilities 193,203 = undimensioned children 190,760 + VIE debt 2,369 + VIE other liabilities 74)
    for rows in (members or {}).values():
        extra = sum(
            (rows[k] * w for k, (_t, w) in zip(keys, terms) if k in rows), Decimal(0)
        )
        if extra != 0 and abs(parent.value - rhs - extra) <= tol:
            return "face_member_rows"
    for i, (t, w) in enumerate(terms):
        if abs(parent.value - (rhs - t.value * w)) > tol or t.value == 0:
            continue
        stem = re.sub(r"Net$", "", t.tag)
        for j, (u, wu) in enumerate(terms):
            if j != i and (
                u.value * wu == t.value * w
                or (
                    u.tag != t.tag
                    and u.tag.startswith(stem)
                    and abs(u.value) >= abs(t.value)
                )
            ):
                return "filer_double_count"
    return None


def _is_subtotal(
    v: Decimal, running: Decimal, added: list[Decimal], tol: Decimal
) -> bool:
    """A printed line that repeats the running total, or the sum of the lines just above it."""
    return v != 0 and (
        abs(v - running) <= tol
        or any(
            abs(v - sum(added[-k:], Decimal(0))) <= tol
            for k in range(2, len(added) + 1)
        )
    )


def _face_sums(
    stmt: str,
    face: list[FaceLine],
    parent: Print,
    children: list[str],
    tol: Decimal,
) -> str | None:
    """A calc group that fails (wrong weight or sign, or a partial child list) passes only when the PRINTED lines
    above the parent sum to it in order. The block starts at the top of the face or right after a heading or a
    cash-flow section total, holds every child of the group, and takes every line; subtotals are not added again.
    Signs are never searched: the cash-flow and balance-sheet faces use the printed sign, the income statement the
    balance type of each element against the parent's."""
    for report in sorted({ln.report for ln in face}):
        rows = [ln for ln in face if ln.report == report]
        for end in [i for i, ln in enumerate(rows) if ln.tag == parent.tag]:
            above = {ln.tag for ln in rows[:end]}
            if not set(children) <= above:
                continue
            first = min(i for i, ln in enumerate(rows[:end]) if ln.tag in children)
            starts = [
                i
                for i in range(first + 1)
                if i == 0 or rows[i - 1].value is None or rows[i - 1].tag in CF_PARTS
            ]
            for start in starts:
                added: list[Decimal] = []
                running, used = Decimal(0), [parent]
                for ln in rows[start:end]:
                    if ln.value is None or ln.tag == parent.tag:
                        continue
                    if stmt != "IS":
                        v = ln.contribution()
                    elif ln.value == 0:
                        v = Decimal(0)
                    elif ln.crdr and rows[end].crdr:
                        v = ln.value if ln.crdr == rows[end].crdr else -ln.value
                    else:
                        break  # no balance type: the sign is unknown
                    pr = Print(ln.tag, "", v, ln.dcml, None)
                    if _is_subtotal(v, running, added, tol_of([*used, pr])):
                        continue
                    running += v
                    added.append(v)
                    used.append(pr)
                else:
                    if len(added) >= 2 and abs(parent.value - running) <= tol_of(used):
                        return "face_lines"
    return None


def check_column(
    stmt: str,
    col: dict[tuple[str, str], Print],
    groups: dict,
    stmt_of: dict,
    alts: dict | None = None,
    members: dict | None = None,
    face: list[FaceLine] | None = None,
) -> list[dict[str, Any]]:
    """Checks of one column: every calc parent with all children printed in this column, plus the identities.
    alts: index_alts() of this column (optional). A calc group that fails is not a failure when another group of the same
    parent foots in this column (the filing's other calc trees: DIS/BLK, 81 of 99 'partial_group' failures, review 2026-11-14),
    when another printed copy makes it foot, when the face total also holds member rows of the group's children, or when the
    filer's calc counts one line twice (_resolve_calc_failure). members: index_members() of this column (optional)."""
    out: list[dict[str, Any]] = []
    alts = alts or {}
    # calc arcs: parent = Σ weight·child, when parent and every child are printed on this statement column
    for (ptag, pver, grp), children in groups.items():
        parent = col.get((ptag, pver))
        if parent is None or len(children) < 2:
            continue
        terms = [(t, w) for c, v, w in children if (t := col.get((c, v))) is not None]
        if len(terms) < len(children):
            continue
        rhs = sum((t.value * w for t, w in terms), Decimal(0))
        tol = tol_of([parent, *(t for t, _ in terms)])
        ok = abs(parent.value - rhs) <= tol
        detail: dict[str, Any] = {
            "parent": ptag,
            "children": [[c, w] for c, _v, w in children],
        }
        if not ok:
            why = _resolve_calc_failure(
                parent,
                terms,
                [(c, v) for c, v, _w in children],
                (ptag, pver),
                alts,
                tol,
                members,
            )
            if not why and face and not CF_CHANGE_RE.match(ptag):
                why = _face_sums(stmt, face, parent, [c for c, _v, _w in children], tol)
            if why:
                ok, detail["resolved_by"] = True, why
        out.append(
            {
                "shared": parent.shared or any(t.shared for t, _ in terms),
                "check_id": f"calc:{ptag}:{grp}",
                "ok": ok,
                "lhs": parent.value,
                "rhs": rhs,
                "tol": tol,
                "detail": detail,
            }
        )
    footed = {
        r["detail"]["parent"]: r["check_id"]
        for r in out
        if r["ok"] and "resolved_by" not in r["detail"]
    }
    for r in out:
        if not r["ok"] and r["detail"]["parent"] in footed:
            r["ok"], r["detail"]["resolved_by"] = (
                True,
                f"parent_foots_in_{footed[r['detail']['parent']]}",
            )
    if stmt == "BS":
        for check_id, lhs_tags, rhs_tags in BS_IDENTITIES:
            lhs = [p for (t, _v), p in col.items() if t in lhs_tags]
            rhs = [p for (t, _v), p in col.items() if t in rhs_tags]
            if lhs and rhs:
                l, r = lhs[0], rhs[0]
                tol = tol_of([l, r])
                out.append(
                    {
                        "check_id": check_id,
                        "ok": abs(l.value - r.value) <= tol,
                        "lhs": l.value,
                        "rhs": r.value,
                        "tol": tol,
                        "detail": {},
                    }
                )
    if stmt == "CF":
        rec = cf_change_check(col, groups, face)
        if rec is not None:
            out.append(rec)
            # a change-in-cash calc group is judged by cf_parts_eq_change, never by a plain sum of the face
            # (which would add the change subtotals in again)
            for r in out:
                if (
                    rec["ok"]
                    and not r["ok"]
                    and r["check_id"].startswith("calc:")
                    and CF_CHANGE_RE.match(r["detail"]["parent"])
                ):
                    r["ok"], r["detail"]["resolved_by"] = True, "cf_parts_eq_change"
    if stmt == "IS":
        gp = {t: p for (t, _v), p in col.items() if t in IS_GP[1:]}
        if len(gp) == 3:
            rhs = gp["Revenues"].value - gp["CostOfRevenue"].value
            tol = tol_of(list(gp.values()))
            out.append(
                {
                    "check_id": IS_GP[0],
                    "ok": abs(gp["GrossProfit"].value - rhs) <= tol,
                    "lhs": gp["GrossProfit"].value,
                    "rhs": rhs,
                    "tol": tol,
                    "detail": {},
                    "shared": any(p.shared for p in gp.values()),
                }
            )
    # a group or identity evaluated here only through a shared copy never adds a failure to the column
    out = [r for r in out if not (r.pop("shared", False) and not r["ok"])]
    return out


def face_column(
    lines: list[tuple],
    col: dict[tuple[str, str], Print],
    values: dict[tuple[str, date, int], Print],
    ddate: date | None,
) -> list[FaceLine]:
    """lines: (report, tag, version, negating, label[, crdr]) of one statement. ddate: also take a value the filer
    tagged as an instant at that date (cash-flow faces only)."""
    out = []
    for report, tag, version, negating, label, *crdr in lines:
        pr = col.get((tag, version)) or (values.get((tag, ddate, 0)) if ddate else None)
        out.append(
            FaceLine(
                report,
                tag,
                pr.value if pr else None,
                pr.dcml if pr else None,
                negating,
                label,
                crdr[0] if crdr else None,
            )
        )
    return out


def cf_change_check(
    col: dict[tuple[str, str], Print],
    groups: dict,
    face: list[FaceLine] | None = None,
) -> dict[str, Any] | None:
    """cf_parts_eq_change: the change in cash equals its parts.

    1. The filer's own calc tree: when the change line is a calc parent whose children are all printed
       in this column, the identity is that arithmetic (FX, discontinued flows, restricted cash all come
       in because the filer put them in the tree). When the tree does not tie but the printed numbers do
       by step 2 (a defect in the linkbase, e.g. CFO weighted -1), the column passes and the detail
       records calc_tree_failed.
    2. No arcs: CFO + CFI + CFF (totals, else continuing + discontinued) + the FX effect against the
       printed change line (the ASU 2016-18 cash-plus-restricted-cash total when printed). Whether the
       change line includes FX is the filer's layout (HD prints the change before FX): the column ties if
       it ties either way; an "Excluding" change line never includes FX.
    3. The face itself: the section totals plus every line printed between the last of them and the change
       line, whatever its tag or period type (held-for-sale and discontinued-operations cash lines).
    """
    changes = [p for (t, _v), p in col.items() if CF_CHANGE_RE.match(t)]
    if not changes:
        return None
    # prefer the cash-plus-restricted-cash total including FX, then any other printed change line
    changes.sort(
        key=lambda p: ("RestrictedCash" not in p.tag, "Excluding" in p.tag, len(p.tag))
    )
    tree = _cf_tree(col, groups, changes)
    if tree is not None and tree["ok"]:
        return tree
    fb = _cf_fallback(col, changes)
    if fb is not None and not fb["ok"] and face:
        fb = _cf_face(face, changes) or fb
    if tree is None:
        return fb
    if fb is not None and fb["ok"]:
        # the printed numbers tie; the filer's calc linkbase does not (a weight or rounding defect in the
        # tree, e.g. CFO weighted -1): the column passes, the tree defect is recorded
        fb["detail"]["calc_tree_failed"] = {
            "diff": str(tree["lhs"] - tree["rhs"]),
            "children": tree["detail"]["children"],
        }
        return fb
    return tree


def _cf_tree(
    col: dict[tuple[str, str], Print], groups: dict, changes: list[Print]
) -> dict[str, Any] | None:
    for change in changes:
        for (ptag, _pver, _grp), children in groups.items():
            if ptag != change.tag or len(children) < 2:
                continue
            maybe = [(col.get((c, v)), w) for c, v, w in children]
            terms = [(t, w) for t, w in maybe if t is not None]
            if len(terms) != len(maybe):
                continue
            rhs = sum((t.value * w for t, w in terms), Decimal(0))
            tol = tol_of([change, *(t for t, _ in terms)])
            double = _counts_change_twice(terms, tol)
            if double:
                rhs -= double
            return {
                "check_id": "cf_parts_eq_change",
                "ok": abs(change.value - rhs) <= tol,
                "lhs": change.value,
                "rhs": rhs,
                "tol": tol,
                "detail": {
                    "change_tag": change.tag,
                    "form": "calc_tree",
                    "children": [[c, str(w)] for c, _v, w in children],
                },
            }
    return None


def _counts_change_twice(terms: list[tuple[Print, int]], tol: Decimal) -> Decimal:
    """The amount a change-in-cash calc tree counts twice: its children hold the three section totals AND
    change-in-cash subtotals that add up to the same amount (HSIC 0001000228-20-000018 R8: the sections and FX
    give 112,277, the tree adds the continuing 115,335 and discontinued (3,058) changes again and foots the
    misprinted 224,554). Zero when the tree does not do that."""
    subs = [t.value * w for t, w in terms if CF_CHANGE_RE.match(t.tag)]
    rest = [(t, t.value * w) for t, w in terms if not CF_CHANGE_RE.match(t.tag)]
    tags = {t.tag for t, _ in rest}
    if not subs or not all(x in tags or y in tags for x, y in zip(CF_PARTS, CF_CONT)):
        return Decimal(0)
    again = sum(subs, Decimal(0))
    once = sum((v for _, v in rest), Decimal(0))
    return again if again != 0 and abs(again - once) <= tol else Decimal(0)


def _cf_face(face: list[FaceLine], changes: list[Print]) -> dict[str, Any] | None:
    """The face foots: section totals + every line between the last section total and the change line. A line that
    repeats the running total, or the sum of the lines just above it, is a subtotal and is not added again; a
    change line that excludes FX takes no FX line. None when no report's face ties."""
    for c in changes:
        for report in sorted({ln.report for ln in face}):
            rows = [ln for ln in face if ln.report == report]
            at = [i for i, ln in enumerate(rows) if ln.tag == c.tag]
            if not at:
                continue
            end = at[-1]
            sections: list[tuple[int, FaceLine]] = []
            for total, cont in zip(CF_PARTS, CF_CONT):
                hit = [
                    (i, ln)
                    for tag in (total, cont)
                    for i, ln in enumerate(rows[:end])
                    if ln.tag == tag and ln.value is not None
                ]
                if not hit:
                    break
                sections.append(hit[0])
            if len(sections) < 3:
                continue
            start = max(i for i, _ in sections)
            used = [
                Print(ln.tag, "", ln.value or Decimal(0), ln.dcml, None)
                for _, ln in sections
            ]
            running = sum((p.value for p in used), Decimal(0))
            # a continuing-operations layout keeps discontinued flows on their own lines among the sections
            if any(ln.tag in CF_CONT for _, ln in sections):
                for ln in rows[:start]:
                    if ln.value is not None and CF_DISC_RE.match(ln.tag):
                        used.append(Print(ln.tag, "", ln.value, ln.dcml, None))
                        running += ln.value
            added: list[Decimal] = []
            between: list[str] = []
            subs: list[
                Print
            ] = []  # other change-in-cash lines: subtotal or addend, decided at the end
            for ln in rows[start + 1 : end]:
                if ln.value is None or ln.tag == c.tag:
                    continue
                if "Excluding" in c.tag and CF_FX_RE.match(ln.tag):
                    continue
                v = ln.contribution()
                pr = Print(ln.tag, "", v, ln.dcml, None)
                if CF_CHANGE_RE.match(ln.tag):
                    subs.append(pr)
                    continue
                tol = tol_of([*used, pr])
                if _is_subtotal(v, running, added, tol):
                    continue
                used.append(pr)
                added.append(v)
                between.append(ln.tag)
                running += v
            # change-in-cash lines that together repeat the running total are subtotals (HSIC's continuing and
            # discontinued changes); otherwise they are addends
            again = sum((p.value for p in subs), Decimal(0))
            if subs and not (
                again != 0 and abs(again - running) <= tol_of([*used, *subs])
            ):
                used.extend(subs)
                between.extend(p.tag for p in subs)
                running += again
            tol = tol_of([c, *used])
            if between and abs(c.value - running) <= tol:
                return {
                    "check_id": "cf_parts_eq_change",
                    "ok": True,
                    "lhs": c.value,
                    "rhs": running,
                    "tol": tol,
                    "detail": {
                        "change_tag": c.tag,
                        "form": "face_lines",
                        "between": between,
                    },
                }
    return None


def _cf_fallback(
    col: dict[tuple[str, str], Print], changes: list[Print]
) -> dict[str, Any] | None:
    tags = {t: p for (t, _v), p in col.items()}
    parts = [tags[t] for t in CF_PARTS if t in tags]
    form_parts = "totals"
    if len(parts) < 3:
        cont = [tags[t] for t in CF_CONT if t in tags]
        if len(cont) + len(parts) < 3:
            return None
        parts = parts + cont
        form_parts = "continuing"
    disc = (
        [p for t, p in tags.items() if CF_DISC_RE.match(t)]
        if form_parts == "continuing"
        else []
    )
    # the whole EffectOfExchangeRate* family, a total (with discontinued operations) before continuing-only
    fx = sorted(
        (p for t, p in tags.items() if CF_FX_RE.match(t)),
        key=lambda p: p.tag.endswith("ContinuingOperations"),
    )
    base = sum((p.value for p in parts + disc), Decimal(0))
    # several change or FX elements can sit in one column: try every (change, FX) pairing in priority
    # order; the column passes if any ties and the detail records which did (6b0b4355)
    cands: list[tuple[Print, Print | None, Decimal, Decimal]] = []
    for c in changes:
        tol_no = tol_of([c, *parts, *disc])
        if "Excluding" not in c.tag:
            for fxp in fx:
                cands.append((c, fxp, base + fxp.value, tol_no + tol_of([fxp])))
        cands.append((c, None, base, tol_no))
    c, fx_used, rhs, tol = next(
        (x for x in cands if abs(x[0].value - x[2]) <= x[3]), cands[0]
    )
    return {
        "check_id": "cf_parts_eq_change",
        "ok": abs(c.value - rhs) <= tol,
        "lhs": c.value,
        "rhs": rhs,
        "tol": tol,
        "detail": {
            "change_tag": c.tag,
            "form": f"fallback_{form_parts}",
            "fx_included": fx_used is not None,
            "fx_tag": fx_used.tag if fx_used is not None else None,
            "discontinued": [p.tag for p in disc],
        },
    }


# NI incl. NCI - NCI = NI attributable to the parent (IS column)
NI_TOTAL, NI_NCI, NI_PARENT = (
    "ProfitLoss",
    "NetIncomeLossAttributableToNoncontrollingInterest",
    "NetIncomeLoss",
)
NI_TAGS = (NI_TOTAL, NI_PARENT)
NCI_RE = re.compile(
    r"(?i)(IncomeLoss|ProfitLoss|Earnings)\w*(Noncontrolling|MinorityInterest)"
)
NCI_NOT_RE = re.compile(r"(?i)Including|Before|PerShare|Comprehensive|EquityMethod")
NI_DISC = (
    "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
    "IncomeLossFromDiscontinuedOperationsNetOfTax",
)
CF_CASH_TOTAL = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
BS_CASH = (
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsAndShortTermInvestments",
    "Cash",
)
BS_RESTRICTED = (
    "RestrictedCash",
    "RestrictedCashCurrent",
    "RestrictedCashNoncurrent",
    "RestrictedCashAndCashEquivalentsAtCarryingValue",
    "RestrictedCashAndCashEquivalentsNoncurrent",
    "RestrictedCashAndInvestmentsCurrent",
)


def _row(
    check_id: str, lhs: Print, rhs_terms: list[Print], detail: dict
) -> dict[str, Any]:
    rhs = sum((p.value for p in rhs_terms), Decimal(0))
    tol = tol_of([lhs, *rhs_terms])
    return {
        "check_id": check_id,
        "ok": abs(lhs.value - rhs) <= tol,
        "lhs": lhs.value,
        "rhs": rhs,
        "tol": tol,
        "detail": detail,
    }


def _nci_sets(lines: list[Print]) -> list[list[Print]]:
    """The NCI lines an income statement prints, all together, or without the one that is the others' subtotal."""
    if not lines:
        return []
    out = [lines]
    for i, p in enumerate(lines):
        rest = lines[:i] + lines[i + 1 :]
        if len(rest) > 1 and p.value == sum((r.value for r in rest), Decimal(0)):
            out.append(rest)
    return out


def _neg(p: Print) -> Print:
    return Print(p.tag, p.version, -p.value, p.dcml, None)


def _nci_lines(on: dict, values: dict, ddate: date, qtrs: int) -> list[Print]:
    return [
        values[(t, ddate, qtrs)]
        for t in sorted(on.get("IS", ()))
        if NCI_RE.search(t) and not NCI_NOT_RE.search(t) and (t, ddate, qtrs) in values
    ]


def _ni_rebuilt(
    on: dict, values: dict, ddate: date, qtrs: int, cf: Print, parent: Print
) -> dict[str, Any] | None:
    """The cash-flow statement starts from total net income the income statement does not tag as ProfitLoss: parent
    net income plus the NCI lines (BRT, RGLD, FLR), less discontinued operations when it starts from continuing."""
    disc = next(
        (
            values[(t, ddate, qtrs)]
            for t in NI_DISC
            if t in on.get("IS", ()) and (t, ddate, qtrs) in values
        ),
        None,
    )
    sets = _nci_sets(_nci_lines(on, values, ddate, qtrs))
    tries = [[parent, *s] for s in sets]
    if disc is not None and disc.value != 0:
        tries += [[parent, *s, _neg(disc)] for s in [*sets, []]]
    for terms in tries:
        row = _row(
            "cross_cf_ni_eq_is_ni",
            cf,
            terms,
            {"cf_tag": cf.tag, "is_tags": [p.tag for p in terms]},
        )
        if row["ok"]:
            return row
    return None


def check_ties(
    on: dict[str, set[str]], values: dict[tuple[str, date, int], Print]
) -> list[tuple[str, date, int, dict[str, Any]]]:
    """Ties across lines and statements of ONE filing (design §5), as (stmt, ddate, qtrs, check):
    IS: ProfitLoss - NCI = NetIncomeLoss when all three sit on the IS;
    CF: the net income line the CF starts from equals the same-named IS line;
    CF: closing cash incl. restricted = BS cash + the restricted-cash lines the BS prints
    (decided only when the BS prints restricted cash or the CF total is cash alone)."""
    out: list[tuple[str, date, int, dict[str, Any]]] = []
    cols = {(d, q) for (_t, d, q) in values}
    for ddate, qtrs in sorted(cols):

        def v(tag: str, stmt: str) -> Print | None:
            return values.get((tag, ddate, qtrs)) if tag in on.get(stmt, ()) else None

        if qtrs > 0:
            total, nci, parent = v(NI_TOTAL, "IS"), v(NI_NCI, "IS"), v(NI_PARENT, "IS")
            if total and nci and parent:
                row = _row(
                    "is_ni_total_minus_nci_eq_parent",
                    parent,
                    [total, _neg(nci)],
                    {},
                )
                if not row["ok"]:
                    # redeemable and other NCI lines are deducted too (UDR, KKR)
                    for lines_ in _nci_sets(_nci_lines(on, values, ddate, qtrs)):
                        alt = _row(
                            "is_ni_total_minus_nci_eq_parent",
                            parent,
                            [total, *map(_neg, lines_)],
                            {"nci_tags": [p.tag for p in lines_]},
                        )
                        if alt["ok"]:
                            row = alt
                            break
                out.append(("IS", ddate, qtrs, row))
            for tag in NI_TAGS:
                cf = v(tag, "CF")
                if cf is None:
                    continue
                is_ = [p for t in NI_TAGS if (p := v(t, "IS")) is not None]
                if is_:
                    best = min(is_, key=lambda p: abs(p.value - cf.value))
                    row = _row(
                        "cross_cf_ni_eq_is_ni",
                        cf,
                        [best],
                        {"cf_tag": tag, "is_tag": best.tag},
                    )
                    own = v(NI_PARENT, "IS")
                    if not row["ok"] and tag == NI_TOTAL and own:
                        row = _ni_rebuilt(on, values, ddate, qtrs, cf, own) or row
                    out.append(("CF", ddate, qtrs, row))
                break
        else:
            cf_total = v(CF_CASH_TOTAL, "CF")
            cash = next((p for t in BS_CASH if (p := v(t, "BS")) is not None), None)
            if cf_total is None or cash is None:
                continue
            restricted = [p for t in BS_RESTRICTED if (p := v(t, "BS")) is not None]
            if not restricted and cf_total.value != cash.value:
                continue  # restricted cash held in another BS line: not decidable here
            out.append(
                (
                    "CF",
                    ddate,
                    qtrs,
                    _row(
                        "cross_cf_closing_cash_eq_bs_cash",
                        cf_total,
                        [cash, *restricted],
                        {"bs_tags": [cash.tag, *(p.tag for p in restricted)]},
                    ),
                )
            )
    return out


def _supply(
    data: dict[str, Any], tag: str, qtrs: int, value: Decimal
) -> tuple[str, date, int] | None:
    """Add an untagged / dropped undimensioned fact to the filing's own latest column of the tag's statement and qtrs
    (in place). Returns the column key, or None when the tag is on no statement, no column exists, or a value is there."""
    for ver in sorted({v for (t, v) in data["stmt_of"] if t == tag}):
        stmt = data["stmt_of"][(tag, ver)]
        cols = [k for k in data["columns"] if k[0] == stmt and k[2] == qtrs]
        if not cols:
            continue
        key = max(cols, key=lambda k: k[1])
        ddate = key[1]
        if (tag, ver) in data["columns"][key] or (tag, ddate, qtrs) in data["values"]:
            return None  # the filer did tag it: nothing to supply
        pr = Print(tag, ver, value, None, None)
        data["columns"][key][(tag, ver)] = pr
        data.setdefault("alts", {}).setdefault(key, {})[(tag, ver)] = [value]
        data["values"][(tag, ddate, qtrs)] = pr
        return key
    return None


def apply_dropped(
    data: dict[str, Any], facts: list[fdf.DroppedFact]
) -> dict[tuple[str, date, int], list[fdf.DroppedFact]]:
    """Apply a filing's FSN-dropped facts (common/fsn_dropped_facts) IN PLACE as supplied values: an undimensioned one
    like a supplying correction; a dimensioned one as a member row of its tag's statement column (a calc child with
    member rows, check_column's `members`). Same return shape as apply_corrections."""
    used: dict[tuple[str, date, int], list[fdf.DroppedFact]] = defaultdict(list)
    for f in facts:
        if not f.segment:
            key = _supply(data, f.tag, f.qtrs, f.value)
        else:
            key = None
            for ver in sorted({v for (t, v) in data["stmt_of"] if t == f.tag}):
                stmt = data["stmt_of"][(f.tag, ver)]
                cols = [k for k in data["columns"] if k[0] == stmt and k[2] == f.qtrs]
                if cols:
                    key = max(cols, key=lambda k: k[1])
                    data.setdefault("members", {}).setdefault(key, defaultdict(dict))[
                        ("dropped", f.segment)
                    ].setdefault((f.tag, ver), f.value)
                    break
        if key is not None:
            used[key].append(f)
            used[("", key[1], f.qtrs)].append(f)
    return used


def apply_corrections(
    data: dict[str, Any], corrections: list[fxe.Correction]
) -> dict[tuple[str, date, int], list[fxe.Correction]]:
    """Apply a filing's filer XBRL corrections to load_filing() output IN PLACE, before any check runs.
    A correcting row replaces the Print whose value equals its xbrl_value (that tag and qtrs, every column holding the
    wrong value: only the printed column matches); a supplying row (no xbrl_value) adds the Print the filer left
    untagged to the filing's own latest column of that statement and qtrs, when the tag sits on a statement.
    Returns {(ddate-keyed column) -> corrections used}: (stmt, ddate, qtrs) for column checks and ('', ddate, qtrs)
    for the cross-line ties. Printed values keep the decimals of the Print they replace (a supplied one has none)."""
    used: dict[tuple[str, date, int], list[fxe.Correction]] = defaultdict(list)
    for c in corrections:
        tag, qtrs = c.tag, c.qtrs
        if c.supplies:
            key = _supply(data, tag, qtrs, c.printed_value)
            if key is not None:
                used[key].append(c)
                used[("", key[1], qtrs)].append(c)
            continue
        for key, col in data["columns"].items():
            if key[2] != qtrs:
                continue
            for (t, ver), pr in list(col.items()):
                if t == tag and pr.value == c.xbrl_value:
                    npr = Print(t, ver, c.printed_value, pr.dcml, pr.line, pr.shared)
                    col[(t, ver)] = npr
                    data.get("alts", {}).get(key, {})[(t, ver)] = [c.printed_value]
                    data["values"][(t, key[1], qtrs)] = npr
                    used[key].append(c)
                    used[("", key[1], qtrs)].append(c)
    return used


def check_filing(
    conn: psycopg.Connection, filing_id: int, *, write: bool = True
) -> dict[str, int]:
    """Run every column check of one filing; replace its fsn.filing_check rows. Returns counts.
    The filing's filer XBRL corrections (common/filer_xbrl_errors) are applied first; a check on a corrected column
    carries them in detail['filer_xbrl_corrections'] (accession, tag, xbrl and printed value, evidence)."""
    rows, counts = filing_check_rows(conn, filing_id)
    if write:
        with conn.cursor() as cur:
            cur.execute(
                "select id, accession from fsn.filing where id = %s",
                (filing_id,),
            )
            meta = cur.fetchall()
        stamp = check_stamp(meta[0][1]) if meta else None
        _replace_rows(conn, filing_id, rows, stamp)
    return counts


# The code whose output a stored row is (tests/unit/test_checker_version_pin.py pins it to CHECKER_VERSION).
CHECKER_SOURCES = (
    "fsn_store/checks.py",
    "fsn_store/stmt_effective.py",
    "common/filer_xbrl_errors.py",
    "common/fsn_dropped_facts.py",
)


def check_stamp(accession: str) -> dict[str, Any]:
    """detail->'stamp' of a filing's rows: the checker and register versions of the checkout that wrote them, and a
    digest of this filing's own register rows. The rows belong to one load of the filing (a reload deletes the filing
    and, by cascade, its rows); a job adding values to a loaded filing marks them `dirty` (dim_note)."""
    own = [
        [c.as_detail() for c in fxe.for_accession(accession)],
        [f.as_detail() for f in fdf.for_accession(accession)],
    ]
    digest = hashlib.sha256(json.dumps(own, sort_keys=True, default=str).encode())
    return {
        "v": checks_version.CHECKER_VERSION,
        "r": checks_version.REGISTER_VERSION,
        "fix": digest.hexdigest()[:16],
    }


def stamp_state(held: list, current: dict[str, Any]) -> str:
    """'newer' (a newer checkout wrote them: never overwrite), 'stale' (strictly older: re-check) or 'current', for the
    stored stamps of one filing. Rows with no stamp object are older than any stamped row."""
    stamps = [h for h in held if isinstance(h, dict)]
    if any(h["v"] > current["v"] or h["r"] > current["r"] for h in stamps):
        return "newer"
    if len(stamps) < len(held) or any(
        h["v"] < current["v"]
        or h.get("dirty")
        or (h["r"] < current["r"] and h["fix"] != current["fix"])
        for h in stamps
    ):
        return "stale"
    return "current"


def _replace_rows(
    conn: psycopg.Connection, filing_id: int, rows: list[tuple], stamp: dict | None
) -> bool:
    """Replace one filing's check rows, unless a newer checkout wrote the stored ones (False: nothing written)."""
    if stamp:
        rows = [(*r[:-1], {**r[-1], "stamp": stamp}) for r in rows]
    with conn.cursor() as cur:
        cur.execute(
            "select distinct detail->'stamp' from fsn.filing_check where filing_id = %s",
            (filing_id,),
        )
        held = [r[0] for r in cur.fetchall()]
        if stamp and stamp_state(held, stamp) == "newer":
            return False
        cur.execute("delete from fsn.filing_check where filing_id = %s", (filing_id,))
        cur.executemany(
            "insert into fsn.filing_check (filing_id, stmt, ddate, qtrs, check_id, ok, lhs, rhs, tol, detail) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
            [(*r[:9], json.dumps(r[9], default=str)) for r in rows],
        )
    return True


def filing_check_rows(
    conn: psycopg.Connection, filing_id: int
) -> tuple[list[tuple], dict[str, int]]:
    """The fsn.filing_check rows the current checker gives one filing (nothing written), and their counts."""
    data = load_filing(conn, filing_id)
    with conn.cursor() as cur:
        cur.execute("select accession from fsn.filing where id = %s", (filing_id,))
        got = cur.fetchone()
    fixes = fxe.for_accession(got[0]) if got else []
    used = apply_corrections(data, fixes) if fixes else {}
    dropped = fdf.for_accession(got[0]) if got else []
    used_dropped = apply_dropped(data, dropped) if dropped else {}

    def stamp(stmt: str, ddate, qtrs, detail: dict) -> dict:
        hit = used.get((stmt, ddate, qtrs), [])
        if hit:
            detail = {
                **detail,
                "filer_xbrl_corrections": [c.as_detail() for c in hit],
            }
        hit_d = used_dropped.get((stmt, ddate, qtrs), [])
        if hit_d:
            detail = {**detail, "fsn_dropped_facts": [f.as_detail() for f in hit_d]}
        return detail

    rows = []
    for (stmt, ddate, qtrs), col in data["columns"].items():
        key = (stmt, ddate, qtrs)
        for c in check_column(
            stmt,
            col,
            data["groups"],
            data["stmt_of"],
            data.get("alts", {}).get(key),
            data.get("members", {}).get(key),
            face_column(
                data["faces"].get(stmt, []),
                col,
                data["values"],
                ddate if stmt == "CF" else None,
            ),
        ):
            rows.append(
                (
                    filing_id,
                    stmt,
                    ddate,
                    qtrs,
                    c["check_id"],
                    c["ok"],
                    c["lhs"],
                    c["rhs"],
                    c["tol"],
                    stamp(stmt, ddate, qtrs, c["detail"]),
                )
            )
    for stmt, ddate, qtrs, c in check_ties(data["on"], data["values"]):
        rows.append(
            (
                filing_id,
                stmt,
                ddate,
                qtrs,
                c["check_id"],
                c["ok"],
                c["lhs"],
                c["rhs"],
                c["tol"],
                stamp("", ddate, qtrs, c["detail"]),
            )
        )
    counts = {
        "checks": len(rows),
        "failed": sum(1 for r in rows if not r[5]),
        "columns": len(data["columns"]),
        "corrections_used": len({c.key for cs in used.values() for c in cs}),
        "dropped_used": len({f.key for fs in used_dropped.values() for f in fs}),
    }
    return rows, counts


def check_company(conn: psycopg.Connection, company_id: int) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute(
            "select id from fsn.filing where company_id = %s order by accepted",
            (company_id,),
        )
        ids = [r[0] for r in cur.fetchall()]
    tot: dict[str, int] = defaultdict(int)
    for fid in ids:
        for k, v in check_filing(conn, fid).items():
            tot[k] += v
    tot["filings"] = len(ids)
    return dict(tot)


def _kids(detail) -> tuple[str, ...]:
    return tuple(str(k[0]) for k in ((detail or {}).get("children") or []) if k)


def _verdicts(rows) -> dict[tuple, tuple[bool, tuple[str, ...]]]:
    """(stmt, ddate, qtrs, check_id) -> (ok, calc children): what the proof reads (identities.load_filing_checks)."""
    return {
        (str(r[1]), str(r[2]), int(r[3]), r[4]): (bool(r[5]), _kids(r[9])) for r in rows
    }


def refresh_company(
    conn: psycopg.Connection,
    company_id: int,
    *,
    apply: bool = False,
    full: bool = False,
) -> dict[str, int]:
    """Re-run the checker over a company's STALE filings and replace their check rows.

    fsn.filing_check was written once, at FSN load, by the checker of that day; the per-company flow never re-ran
    it, so a checker improvement (e.g. the filer's own calc tree for cf_parts_eq_change, with FX, restricted cash
    and discontinued flows inside it) never reached the stored rows the proof reads: 5,562 cf_parts_eq_change
    rows failed under the old fallback, ~2,000 top-1,000 cells OPEN on them (2026-12-21).

    Stale = the filing prints a statement and has no check row, or its rows are strictly OLDER than this checkout's
    (stamp_state: older checker, older register with other rows for this filing, values added since, or written before
    stamps). Rows a newer checkout wrote are never touched, `full` included (filings_newer counts them). A company with no stale filing costs two queries
    and writes nothing. `full` re-checks every filing. Returns counts, including fail_to_ok / ok_to_fail per check so
    a dry run shows what a refresh would move."""
    with conn.cursor() as cur:
        cur.execute(
            "select id, accession from fsn.filing where company_id = %s order by accepted",
            (company_id,),
        )
        filings = cur.fetchall()
        cur.execute(
            "select c.filing_id, c.detail->'stamp' from fsn.filing_check c "
            "join fsn.filing f on f.id = c.filing_id where f.company_id = %s group by 1, 2",
            (company_id,),
        )
        held: dict[int, list] = defaultdict(list)
        for fid, got in cur.fetchall():
            held[fid].append(got)
        stamps = {fid: check_stamp(acc) for fid, acc in filings}
        state = {
            fid: stamp_state(held[fid], stamps[fid]) if fid in held else "none"
            for fid in stamps
        }
        ids = [
            fid
            for fid, got in state.items()
            if got in ("none", "stale") or (full and got != "newer")
        ]
        unchecked = [fid for fid in ids if fid not in held]
        if unchecked and not full:
            # a filing with no statement line (a 10-K/A of Part III only) gives no check row: not stale for lack of one
            cur.execute(
                "select distinct filing_id from fsn.line where filing_id = any(%s) and stmt in ('IS', 'BS', 'CF', 'CI')",
                (unchecked,),
            )
            printed = {r[0] for r in cur.fetchall()}
            ids = [fid for fid in ids if fid in held or fid in printed]
        stored: dict[int, dict[tuple, tuple[bool, tuple[str, ...]]]] = defaultdict(dict)
        if ids:
            cur.execute(
                "select filing_id, stmt, ddate, qtrs, check_id, ok, detail from fsn.filing_check "
                "where filing_id = any(%s)",
                (ids,),
            )
            for fid, stmt, dd, q, cid, ok, det in cur.fetchall():
                stored[fid][(stmt, str(dd), int(q), cid)] = (bool(ok), _kids(det))
    out: dict[str, int] = defaultdict(int)
    out["filings"] = len(filings)
    out["filings_stale"] = len(ids)
    if newer := sum(got == "newer" for got in state.values()):
        out["filings_newer"] = newer
    for fid in ids:
        rows, _ = filing_check_rows(conn, fid)
        new = _verdicts(rows)
        old = stored.get(fid, {})
        # a stale filing is rewritten even with equal verdicts: lhs / rhs / tol and the stamp are stored too
        if apply and (rows or old):
            _replace_rows(conn, fid, rows, stamps[fid])
        if new == old:
            continue
        out["filings_changed"] += 1
        for k in new.keys() | old.keys():
            a = old[k][0] if k in old else None
            b = new[k][0] if k in new else None
            if a is False and b is True:
                out[f"fail_to_ok:{k[3].split(':')[0]}"] += 1
            elif a is True and b is False:
                out[f"ok_to_fail:{k[3].split(':')[0]}"] += 1
            elif a is None and b is not None:
                out["added" if b else f"added_fail:{k[3].split(':')[0]}"] += 1
            elif b is None and a is not None:
                out["removed"] += 1
    return dict(out)


def main(argv: list[str] | None = None) -> int:
    """python -m scrooner_pipeline.fsn_store.checks (--company-ids 1,2 | --ciks ..) [--apply]: refresh stale filing
    checks (dry run by default: prints what would move). One connection and transaction per company; a company that
    fails does not stop the others, and the exit code is 1. --ok-out gets each refreshed company as it finishes: a
    caller proves those and no others."""
    import argparse
    import os

    ap = argparse.ArgumentParser()
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--company-ids")
    who.add_argument("--ciks")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument(
        "--full", action="store_true", help="re-check every filing, not only stale ones"
    )
    ap.add_argument("--ok-out", help="append each refreshed id / CIK, one per line")
    ap.add_argument("--statement-timeout", default="10min")
    a = ap.parse_args(argv)
    dsn = os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"]
    failed = []
    for name in (x.strip() for x in (a.ciks or a.company_ids).split(",")):
        if not name:
            continue
        try:
            with psycopg.connect(dsn) as conn:
                conn.execute(f"set statement_timeout = '{a.statement_timeout}'")
                if a.ciks:
                    row = conn.execute(
                        "select id from core.company where cik = %s", (name,)
                    ).fetchone()
                    if row is None:
                        raise LookupError(f"no core.company row for CIK {name}")
                    cid = row[0]
                else:
                    cid = int(name)
                got = refresh_company(conn, cid, apply=a.apply, full=a.full)
                conn.commit()
        except Exception as e:  # noqa: BLE001 - reported and returned as exit 1
            failed.append(name)
            print(f"filing-check refresh FAILED {name}: {type(e).__name__}: {e}")
            continue
        print(f"filing-check refresh {cid}: " + json.dumps(got, sort_keys=True))
        if a.ok_out:
            with open(a.ok_out, "a") as fh:
                fh.write(f"{name}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
