"""THE unit choice: which currency column (unit) of a line a resolver may read (X269 (3), Dhairya 2026-12-27).

A line is one concept and period. For a dual-presentation filer the reporting-currency column wins: a foreign column is
never selected when the reporting-currency column exists for the line. Every path that picks or adds money values from
core.fact or fsn.value asks here (`excluded_columns` / `foreign_column_ids`) and leaves the other columns out BEFORE it
picks a filing, tag or vintage. The answer depends on the set of columns only, never on the order rows arrive in.

Which currency is the reporting one is read with common/reporting_currency and common/usd_guard (the definition the hide
uses), plus one case they do not decide: a US$ convenience translation keeps the statement currency.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common import usd_guard


def unit_currency(unit_name: str | None) -> str | None:
    """The currency of a money or per-share unit ('CHF', 'chf/shares' -> 'CHF'; USN is the US dollar); None for shares,
    pure and other ratios. Pure."""
    head, _, per = (unit_name or "").strip().upper().partition("/")
    if per not in ("", "SHARE", "SHARES"):
        return None
    code = rcur.currency_of_uom(head)
    return "USD" if code in usd_guard.USD_UNITS else code


def excluded_columns(
    columns: Iterable[tuple[Any, Any, str | None, Any, bool]], reporting: str
) -> set:
    """columns: (ref, line, unit_name, value, authoritative). The refs no resolver may select. Pure.

    Per line: the currency is `reporting` when the line has it, else USD, else the only currency there; two foreign
    currencies and neither of those exclude the whole line. Two units of the chosen currency ('usd', 'usd/shares') that
    carry different authoritative values exclude the whole line too (never pick one); with one value, the unit holding
    the highest ref is kept, so a sum never adds the same figure twice. A column that is not authoritative still counts
    as existing: the line is then held, never served from the foreign column."""
    lines: dict[Any, list[tuple]] = {}
    for ref, line, unit_name, value, authoritative in columns:
        currency = unit_currency(unit_name)
        if currency is not None:
            lines.setdefault(line, []).append(
                (ref, (unit_name or "").lower(), currency, value, authoritative)
            )
    out: set = set()
    for cols in lines.values():
        have = {c[2] for c in cols}
        chosen = (
            reporting
            if reporting in have
            else "USD"
            if "USD" in have
            else min(have)
            if len(have) == 1
            else None
        )
        same = [c for c in cols if c[2] == chosen]
        keep = None
        if len({c[3] for c in same if c[4]}) <= 1 and same:
            keep = max(same, key=lambda c: (c[4], c[0]))[1]
        out.update(c[0] for c in cols if c[1] != keep)
    return out


def translated_statement_currency(periods_by_unit: Mapping[str, int]) -> str | None:
    """The statement currency behind a US$ convenience translation: the latest annual report's anchors carry USD and
    exactly one other currency, and that one covers strictly more periods (a translation prints the latest column or two:
    CNY 5 periods beside USD 2). Else None. Pure."""
    n: dict[str, int] = {}
    for unit_name, periods in periods_by_unit.items():
        currency = unit_currency(unit_name)
        if currency is not None:
            n[currency] = max(periods, n.get(currency, 0))
    other = [c for c in n if c != "USD"]
    if "USD" in n and len(other) == 1 and n[other[0]] > n["USD"]:
        return other[0]
    return None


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


def resolver_currencies(conn: Any, company_ids: Iterable[int]) -> dict[int, str]:
    """company_id -> the column a resolver keeps (USD for most). A convenience translator keeps its statement currency;
    a filer with USD anchors otherwise keeps USD (also where the hide, which fails closed, holds it: a stray EUR fact
    must not turn its columns into EUR); a filer with no USD anchor keeps usd_guard's currency."""
    ids = sorted(set(company_ids))
    periods: dict[int, dict[str, int]] = {}
    with conn.cursor() as cur:
        for i in range(0, len(ids), 5):
            cur.execute(
                ANCHOR_PERIODS_SQL,
                {
                    "ids": ids[i : i + 5],
                    "forms": list(rcur.ANNUAL_FORMS),
                    "tags": list(rcur.ANCHOR_TAGS),
                },
            )
            for cid, unit_name, n in cur.fetchall():
                periods.setdefault(cid, {})[unit_name] = n
    out: dict[int, str] = {}
    for cid, by_unit in periods.items():
        code = translated_statement_currency(by_unit)
        if code:
            out[cid] = code
        elif "USD" in {unit_currency(u) for u in by_unit}:
            out[cid] = "USD"
    rest = [i for i in ids if i not in out]
    own = usd_guard.non_usd_companies(conn, rest)
    out.update({i: own.get(i, "USD") for i in rest})
    return out


DUAL_CURRENCY_FACTS_SQL = """
with dual as materialized (
    select distinct x.company_id, x.concept_id, x.period_id
    from core.fact x join core.unit ux on ux.id = x.unit_id
    where ux.unit_name ~* '^[a-z]{{3}}(/shares?)?$' and lower(ux.unit_name) <> 'usd' and {scope}
)
select f.id, f.company_id, f.concept_id, f.period_id, u.unit_name, f.value, f.is_authoritative
from dual d
join core.fact f on f.company_id = d.company_id and f.concept_id = d.concept_id and f.period_id = d.period_id
join core.unit u on u.id = f.unit_id
"""


COMPANY_CHUNK = 250


def foreign_column_ids(
    conn: Any,
    company_ids: Iterable[int] | None = None,
    concept_ids: Iterable[int] | None = None,
) -> list[int]:
    """excluded_columns over core.fact: the ids, for these companies and/or concepts (at least one scope). Only lines that hold a unit
    other than plain 'usd' are read (a line without one has nothing to choose). The currency is read only for a company
    with two currencies."""
    scopes = {"company_id": company_ids, "concept_id": concept_ids}
    params = {k: sorted(set(v)) for k, v in scopes.items() if v is not None}
    if not params or not all(params.values()):
        return []
    scope = "x.company_id = any(%(company_id)s)"
    if "concept_id" in params:
        scope += " and x.concept_id = any(%(concept_id)s)"
    rows: list[tuple] = []
    with conn.cursor() as cur:
        companies = params.get("company_id")
        if (
            companies is None
        ):  # a population-wide read: in company chunks, so no statement outruns its timeout
            cur.execute("select id from core.company order by id")
            companies = [r[0] for r in cur.fetchall()]
        for i in range(0, len(companies), COMPANY_CHUNK):
            cur.execute(
                DUAL_CURRENCY_FACTS_SQL.format(scope=scope),
                {**params, "company_id": companies[i : i + COMPANY_CHUNK]},
            )
            rows.extend(cur.fetchall())
    by_company: dict[int, list[tuple]] = {}
    for (
        fact_id,
        company_id,
        concept_id,
        period_id,
        unit_name,
        value,
        authoritative,
    ) in rows:
        by_company.setdefault(company_id, []).append(
            (fact_id, (concept_id, period_id), unit_name, value, authoritative)
        )
    if not by_company:
        return []
    mixed = [
        c
        for c, cols in by_company.items()
        if len({unit_currency(col[2]) for col in cols}) > 1
    ]
    currency = resolver_currencies(conn, mixed) if mixed else {}
    return sorted(
        i
        for c, cols in by_company.items()
        for i in excluded_columns(cols, currency.get(c, "USD"))
    )
