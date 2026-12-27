"""X262: the two print rules (common/print_rules) at the tag-map write point, for every source of a cell (map rows,
resolver direct claims, derived quarters). A refused cell is not written; its key gets a reasoned defect blank."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

import psycopg

from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.print_rules import (
    CAPEX_NET_OF_DISPOSALS,
    CAPEX_PURCHASE_ELEMENTS,
    NO_REVENUE_LINE,
    NOT_RESOLVED,
    TOTAL_FAILS_FOOTING,
    authoritative_print,
    calc_fails,
    capex_net_of_disposals,
    period_signs,
    printed_revenue,
    revenue_from_expense,
    separate_purchase_amount,
    ties_balance_identity,
    total_fails_footing,
)

REVENUE_CONCEPTS = {"revenue", "revenue_sanity"}
TOTAL_TAGS = {
    "total_assets": "Assets",
    "current_assets": "AssetsCurrent",
    "total_liabilities": "Liabilities",
    "current_liabilities": "LiabilitiesCurrent",
}


NO_FACE_HELD = "revenue_face_not_held"
_HOLD_TEXT = {
    NO_REVENUE_LINE: "no revenue line is printed for this period",
    NOT_RESOLVED: "the income statement prints revenue that is not one total line (member columns or several lines)",
    NO_FACE_HELD: "the income statement of the cited filing is not held, so its revenue line is not known",
}


def _arcs(conn, accessions: set[str]) -> dict[str, dict[tuple[str, str], Decimal]]:
    out: dict[str, dict[tuple[str, str], Decimal]] = defaultdict(dict)
    if accessions:
        for acc, parent, child, weight in conn.execute(
            """
            select f.accession, pt.tag, ct.tag, a.weight
              from fsn.calc_arc a
              join fsn.filing f on f.id = a.filing_id
              join fsn.tag pt on pt.id = a.parent_tag_id
              join fsn.tag ct on ct.id = a.child_tag_id
             where f.accession = any(%s)
            """,
            (sorted(accessions),),
        ).fetchall():
            out[acc][(parent, child)] = weight
    return out


def _expense_revenue(conn, cells: list[dict]) -> dict[int, str]:
    """cell index -> why, for revenue cells whose EVERY cited fact is an expense element (a sum that also cites a
    revenue element, such as a bank's net interest income plus noninterest income, is left alone)."""
    cited: dict[tuple[str, int], tuple[str, str]] = {}
    core_ids = sorted({i for c in cells for i in c.get("source_fact_ids") or []})
    fsn_ids = sorted({i for c in cells for i in c.get("source_value_ids") or []})
    if core_ids:
        for fid, tag, acc in conn.execute(
            """
            select f.id, c.tag, fi.accession_number
              from core.fact f
              join core.concept c on c.id = f.concept_id
              join core.filing fi on fi.id = f.filing_id
             where f.id = any(%s)
            """,
            (core_ids,),
        ).fetchall():
            cited[("core", fid)] = (tag, acc)
    if fsn_ids:
        for vid, tag, acc in conn.execute(
            """
            select v.id, t.tag, fi.accession
              from fsn.value v
              join fsn.tag t on t.id = v.tag_id
              join fsn.filing fi on fi.id = v.filing_id
             where v.id = any(%s)
            """,
            (fsn_ids,),
        ).fetchall():
            cited[("fsn", vid)] = (tag, acc)
    arcs = _arcs(conn, {acc for _, acc in cited.values()})
    out = {}
    for i, c in enumerate(cells):
        keys = [("core", x) for x in c.get("source_fact_ids") or []]
        keys += [("fsn", x) for x in c.get("source_value_ids") or []]
        got = [cited[k] for k in keys if k in cited]
        if got and all(revenue_from_expense(tag, arcs[acc]) for tag, acc in got):
            names = ", ".join(sorted({f"{tag} ({acc})" for tag, acc in got}))
            out[i] = f"value {c['value']} is read from {names}, an expense element"
    return out


def _cited_periods(conn, column: str, ids: list[int]) -> dict[int, tuple]:
    """fact id -> (value, fsn filing id, period end, quarters) of each cited fact whose filing the FSN store holds."""
    if column == "source_value_ids":
        sql = "select v.id, v.value, v.filing_id, v.ddate, v.qtrs from fsn.value v where v.id = any(%s)"
    else:
        sql = """
            select f.id, f.value, x.id, p.end_date,
                   case when p.period_type = 'instant' then 0 else round((p.end_date - p.start_date) / 91.31)::int end
              from core.fact f
              join core.filing fi on fi.id = f.filing_id
              join fsn.filing x on x.accession = fi.accession_number
              join core.period p on p.id = f.period_id
             where f.id = any(%s)
        """
    return {r[0]: r[1:] for r in conn.execute(sql, (ids,)).fetchall()}


def _face_revenue(conn, filing_id: int, end: date, quarters: int) -> tuple:
    """printed_revenue of the filing's first income-statement report for one period."""
    rows = conn.execute(
        """
        select t.tag, v.dim_id, d.segments, v.value, v.id, v.ddate, l.plabel
          from fsn.line l
          join fsn.tag t on t.id = l.tag_id
          left join fsn.value v
            on v.filing_id = l.filing_id and v.tag_id = l.tag_id and v.qtrs = %s and v.iprx = 0
           and v.ddate between %s::date - 16 and %s::date + 16 and coalesce(v.coreg, '') = '' and v.value is not null
          left join fsn.dim d on d.id = v.dim_id
         where l.filing_id = %s and l.stmt = 'IS' and not l.inpth
           and l.report = (select min(report) from fsn.line where filing_id = %s and stmt = 'IS' and not inpth)
         order by l.line
        """,
        (quarters, end, end, filing_id, filing_id),
    ).fetchall()
    return printed_revenue(
        list(dict.fromkeys((r[0], r[6] or "") for r in rows)),
        [
            (tag, dim != 0, segments or "", value, vid)
            for tag, dim, segments, value, vid, ddate, _label in rows
            if vid and fsn_end_matches(ddate, end)
        ],
    )


def _quarters(start: date, end: date, period_type: str) -> int:
    return 0 if period_type == "instant" else round((end - start).days / 91.31)


def _printed_revenues(
    conn, cells: list[dict], quarters_of: list[int]
) -> dict[int, tuple[str, Decimal | None, list[int]]]:
    """For revenue cells that cited an expense: index -> (hold reason or "", printed value, fsn.value ids). A derived
    quarter takes the same line from each period it cited, signed by the periods (never by the expense's value)."""
    facts: dict[str, dict] = {}
    for column in ("source_fact_ids", "source_value_ids"):
        ids = sorted({x for c in cells for x in c.get(column) or []})
        facts[column] = _cited_periods(conn, column, ids) if ids else {}
    out: dict[int, tuple[str, Decimal | None, list[int]]] = {}
    seen: dict[tuple, tuple] = {}
    for i, c in enumerate(cells):
        keys = [
            (col, x)
            for col in ("source_fact_ids", "source_value_ids")
            for x in c.get(col) or []
        ]
        legs = [facts[col][x] for col, x in keys if x in facts[col]]
        if not legs or len(legs) != len(keys):
            out[i] = (NO_FACE_HELD, None, [])
            continue
        # one read per period: several expense facts of one period are one leg; of two filings, the later one
        periods = {
            (end, q): filing for _v, filing, end, q in sorted(legs, key=lambda x: x[1])
        }
        found = []
        for (end, q), filing_id in periods.items():
            key = (filing_id, end, q)
            if key not in seen:
                seen[key] = _face_revenue(conn, *key)
            found.append(seen[key])
        reasons = [f[0] for f in found if f[0]]
        signs = period_signs(quarters_of[i], list(periods))
        if reasons or signs is None or len({f[1] for f in found}) != 1:
            why = NO_REVENUE_LINE if set(reasons) == {NO_REVENUE_LINE} else NOT_RESOLVED
            out[i] = (why, None, [])
            continue
        value = sum((k * f[2] for k, f in zip(signs, found)), Decimal(0))
        if len(found) > 1 and value < 0:  # a later period restated the earlier one
            out[i] = (NOT_RESOLVED, None, [])
            continue
        out[i] = ("", value, sorted({x for f in found for x in f[3]}))
    return out


def _lines_above(conn, filing_id: int, ddate: date, report: int, line: int) -> list:
    """(element, value) of the balance-sheet lines printed above one line."""
    return conn.execute(
        """
        select t.tag, v.value
          from fsn.line x
          join fsn.tag t on t.id = x.tag_id
          cross join lateral (
                 select case when count(distinct y.value) = 1 then min(y.value) end as value from fsn.value y
                  where y.filing_id = x.filing_id and y.tag_id = x.tag_id and y.ddate = %s and y.qtrs = 0
                    and y.dim_id = 0 and coalesce(y.coreg, '') = '') v
         where x.filing_id = %s and x.stmt = 'BS' and not x.inpth and x.report = %s and x.line < %s
         order by x.line
        """,
        (ddate, filing_id, report, line),
    ).fetchall()


def _unfooted_totals(
    conn, company_id: int, wanted: dict[int, tuple[str, date]]
) -> dict[int, str]:
    """cell index -> why, for balance-sheet total cells whose latest face print does not tie to its own lines.
    wanted: cell index -> (total element, balance-sheet date)."""
    if not wanted:
        return {}
    filings = [
        f
        for (f,) in conn.execute(
            """
            select id from fsn.filing
             where cik in (select cik from core.company where id = %s
                           union select source_cik from core.company_history_source
                            where company_id = %s and relation = 'predecessor')
            """,
            (company_id, company_id),
        ).fetchall()
    ]
    tags = [
        t
        for (t,) in conn.execute(
            "select id from fsn.tag where tag = any(%s)",
            (sorted({tag for tag, _ in wanted.values()}),),
        ).fetchall()
    ]
    # one read of each filing's balance-sheet lines (tag_id + 0 keeps fsn.line off its tag index: a total has dozens of
    # tag versions, each with millions of lines), then the value by its unique key
    rows = conn.execute(
        """
        select f.id, f.accession, f.form, f.filed, t.tag, v.ddate, v.value, l.report, l.line
          from unnest(%s::bigint[]) fi(id)
          cross join lateral (
                 select distinct on (x.tag_id) x.tag_id, x.report, x.line from fsn.line x
                  where x.filing_id = fi.id and x.stmt = 'BS' and not x.inpth and x.tag_id + 0 = any(%s)
                  order by x.tag_id, x.report, x.line) l
          join fsn.filing f on f.id = fi.id
          join fsn.tag t on t.id = l.tag_id
          cross join lateral (
                 select ddate, value from fsn.value x
                  where x.filing_id = fi.id and x.tag_id = l.tag_id and x.qtrs = 0 and x.dim_id = 0
                    and coalesce(x.coreg, '') = '' and x.iprx = 0 and x.value is not null offset 0) v
        """,
        (filings, tags),
    ).fetchall()
    latest: dict[tuple[str, date], tuple] = {}
    for tag, end in set(wanted.values()):
        prints = [r for r in rows if r[4] == tag and fsn_end_matches(r[5], end)]
        acc = authoritative_print([(r[3], r[1], r[2], r[6]) for r in prints if r[3]])
        if acc:  # the face statement is the filing's first BS report: a later one is a VIE or parenthetical table
            latest[(tag, end)] = min(
                (r for r in prints if r[1] == acc), key=lambda r: (r[7], r[8])
            )
    keys = list(latest)
    groups: dict[tuple[str, date], dict[int, list]] = defaultdict(
        lambda: defaultdict(list)
    )
    if keys:  # one query for every total's calc children; face lines are read only for the few that do not add up
        for n, grp, weight, value in conn.execute(
            """
            select k.n, a.grp, a.weight, v.value
              from unnest(%s::int[], %s::bigint[], %s::text[], %s::date[]) k(n, filing_id, tag, ddate)
              cross join lateral (
                     -- one arc per child: a network that repeats an arc (AMD 2023) never adds a line twice
                     select distinct x.grp, x.child_tag_id, x.weight from fsn.calc_arc x
                       join fsn.tag pt on pt.id = x.parent_tag_id and pt.tag = k.tag
                      where x.filing_id = k.filing_id) a
              cross join lateral (
                     select case when count(distinct x.value) = 1 then min(x.value) end as value from fsn.value x
                      where x.filing_id = k.filing_id and x.tag_id = a.child_tag_id and x.ddate = k.ddate
                        and x.qtrs = 0 and x.dim_id = 0 and coalesce(x.coreg, '') = '') v
            """,
            (
                list(range(len(keys))),
                [latest[k][0] for k in keys],
                [latest[k][4] for k in keys],
                [latest[k][5] for k in keys],
            ),
        ).fetchall():
            groups[keys[n]][grp].append((weight, value))
    verdict: dict[tuple[str, date], str] = {}
    for key, per_grp in groups.items():
        filing_id, acc, _form, _filed, tag, ddate, total, report, line = latest[key]
        children = list(per_grp.values())
        if not calc_fails(total, children):
            continue
        # the missing amount is printed on the face under a dimension member (AMD's payables to related parties):
        # the undimensioned values cannot add up, and that is no evidence against the print
        gaps = [
            total - sum(w * v for w, v in g)
            for g in children
            if all(v is not None for _, v in g)
        ]
        if conn.execute(
            "select 1 from fsn.value where filing_id = %s and ddate = %s and qtrs = 0 and dim_id <> 0 "
            "and value = any(%s) limit 1",
            (filing_id, ddate, gaps),
        ).fetchone():
            continue
        above = _lines_above(conn, filing_id, ddate, report, line)
        column = dict(
            conn.execute(
                """
                select t.tag, case when count(distinct x.value) = 1 then min(x.value) end
                  from fsn.value x join fsn.tag t on t.id = x.tag_id
                 where x.filing_id = %s and x.ddate = %s and x.qtrs = 0 and x.dim_id = 0
                   and coalesce(x.coreg, '') = '' and x.value is not null
                 group by t.tag
                """,
                (filing_id, ddate),
            ).fetchall()
        )
        # FSN rounds dates to the month end: two different figures of one element in a column (Dec 30 and Dec 31)
        # are not told apart, so they are no evidence (the total here, a part or a line above)
        if column.get(tag) is None:
            continue
        held = {t: v for t, v in column.items() if v is not None}
        if not ties_balance_identity(tag, total, held) and total_fails_footing(
            total, above, children
        ):
            verdict[key] = (
                f"the latest print of {tag}, {total} on the balance sheet of {acc}, does not tie to its own "
                "lines; an older print is not served in its place (decision 12)"
            )
    return {i: verdict[key] for i, key in wanted.items() if key in verdict}


CAPEX_CONCEPTS = {"capex", "capex_resolved"}


def capex_net_verdicts(
    conn: psycopg.Connection, cells: list[dict], periods: dict
) -> dict[int, tuple[str, dict | None]]:
    """X272. cell index -> (why, replacement) for capex cells whose source line nets property sales against purchases.
    replacement: the fields to serve instead (a purchase amount the same filing prints apart), or None: the cell holds.
    A cell whose filing is not in the FSN store, or whose element is on no cash-flow face line, has no caption to judge
    and is left alone. cells: dicts with source_fact_ids / source_value_ids and period_id. Four batched reads at most."""
    fact_ids = sorted({i for c in cells for i in c.get("source_fact_ids") or []})
    value_ids = sorted({i for c in cells for i in c.get("source_value_ids") or []})
    facts, values = {}, {}
    if fact_ids:
        for i, acc, tag in conn.execute(
            """
            select f.id, g.accession_number, k.tag from core.fact f
              join core.filing g on g.id = f.filing_id join core.concept k on k.id = f.concept_id
             where f.id = any(%s)
            """,
            (fact_ids,),
        ).fetchall():
            facts[i] = (acc, tag)
    if value_ids:
        for i, acc, tag in conn.execute(
            """
            select v.id, f.accession, t.tag from fsn.value v
              join fsn.filing f on f.id = v.filing_id join fsn.tag t on t.id = v.tag_id
             where v.id = any(%s)
            """,
            (value_ids,),
        ).fetchall():
            values[i] = (acc, tag)
    sources = [
        [facts[i] for i in c.get("source_fact_ids") or [] if i in facts]
        + [values[i] for i in c.get("source_value_ids") or [] if i in values]
        for c in cells
    ]
    accessions = sorted({acc for s in sources for acc, _ in s})
    if not accessions:
        return {}
    captions: dict[tuple[str, str], set[str]] = defaultdict(set)
    for acc, tag, label in conn.execute(
        """
        select f.accession, t.tag, l.plabel from fsn.filing f
          join fsn.line l on l.filing_id = f.id and l.stmt = 'CF' and not l.inpth
          join fsn.tag t on t.id = l.tag_id
         where f.accession = any(%s) and t.tag = any(%s)
        """,
        (accessions, sorted({tag for s in sources for _, tag in s})),
    ).fetchall():
        captions[(acc, tag)].add(label or "")
    # a source is a net line when every face caption of its element in that filing nets the two sides
    net = {
        k
        for k, labels in captions.items()
        if all(capex_net_of_disposals(x) for x in labels)
    }
    hit = {i: [k for k in s if k in net] for i, s in enumerate(sources)}
    hit = {i: keys for i, keys in hit.items() if keys}
    if not hit:
        return {}
    printed: dict[str, list[tuple]] = defaultdict(list)
    for acc, tag, value_id, value, ddate, qtrs, label in conn.execute(
        # tag_id + 0 keeps fsn.line off its tag index (the purchase elements are on millions of lines)
        """
        select distinct f.accession, t.tag, v.id, v.value, v.ddate, v.qtrs, l.plabel
          from fsn.filing f
          join fsn.tag t on t.tag = any(%s)
          join fsn.value v on v.filing_id = f.id and v.tag_id = t.id and v.dim_id = 0 and v.iprx = 0
                          and coalesce(v.coreg, '') = '' and v.value is not null
          join fsn.line l on l.filing_id = f.id and l.tag_id + 0 = t.id
         where f.accession = any(%s)
        """,
        (
            list(CAPEX_PURCHASE_ELEMENTS),
            sorted({k[0] for v in hit.values() for k in v}),
        ),
    ).fetchall():
        printed[acc].append((tag, value_id, value, ddate, qtrs, label or ""))
    out: dict[int, tuple[str, dict | None]] = {}
    for i, keys in hit.items():
        acc, tag = keys[0]
        why = f"the cash flow line of {acc} reads '{sorted(captions[(acc, tag)])[0]}'"
        replacement = None
        # a sum that includes a net line is never rebuilt here: it holds
        if len(sources[i]) == 1:
            start, end, _ = periods[cells[i]["period_id"]]
            qtrs = round(((end - start).days + 1) / 91.31) if start else 0
            rows = [
                r
                for r in printed[acc]
                if r[0] != tag and r[4] == qtrs and fsn_end_matches(r[3], end)
            ]
            found = separate_purchase_amount((r[0], r[2], r[5]) for r in rows)
            if found:
                replacement = {
                    "value": found[1],
                    "value_source": "fsn_xbrl",
                    "source_fact_ids": [],
                    "source_value_ids": [
                        min(r[1] for r in rows if (r[0], r[2]) == found)
                    ],
                }
        out[i] = (why, replacement)
    return out


def apply_print_gates(
    conn: psycopg.Connection,
    company_id: int,
    cells: list[dict],
    stats: dict[str, Any],
    periods: dict[int, tuple[date, date, str]],
    concept_info: dict[int, tuple[str, str]],
    grain_of,
    rule_id: str,
) -> None:
    """Remove the refused cells from `cells` (in place) and record each as held with a defect blank."""
    base = [
        concept_info[c["canonical_concept_id"]][0].removesuffix("_resolved")
        for c in cells
    ]
    revenue = [i for i, n in enumerate(base) if n in REVENUE_CONCEPTS]
    expense = _expense_revenue(conn, [cells[i] for i in revenue])
    cited = sorted(expense)
    printed = _printed_revenues(
        conn,
        [cells[revenue[j]] for j in cited],
        [_quarters(*periods[cells[revenue[j]]["period_id"]]) for j in cited],
    )
    refused = {}
    for k, (reason, value, ids) in printed.items():
        i = revenue[cited[k]]
        if reason:
            refused[i] = (reason, f"{expense[cited[k]]}; {_HOLD_TEXT[reason]}")
        else:  # the filing prints revenue: serve that line, never the expense
            cells[i].update(
                value=value,
                value_source="fsn_xbrl",
                source_fact_ids=[],
                source_value_ids=ids,
            )
    capex = [i for i, n in enumerate(base) if n in CAPEX_CONCEPTS]
    for k, (why, replacement) in capex_net_verdicts(
        conn, [cells[i] for i in capex], periods
    ).items():
        if replacement:  # the same filing prints the purchase amount apart: serve it
            cells[capex[k]].update(replacement)
            stats["capex_net_reserved"] = stats.get("capex_net_reserved", 0) + 1
        else:
            refused[capex[k]] = (CAPEX_NET_OF_DISPOSALS, why)
            stats["capex_net_held"] = stats.get("capex_net_held", 0) + 1
    wanted = {
        i: (TOTAL_TAGS[n], periods[cells[i]["period_id"]][1])
        for i, n in enumerate(base)
        if n in TOTAL_TAGS
    }
    for i, why in _unfooted_totals(conn, company_id, wanted).items():
        refused[i] = (TOTAL_FAILS_FOOTING, why)
    for i, (reason, why) in sorted(refused.items()):
        c = cells[i]
        key = (c["canonical_concept_id"], c["period_id"])
        start, end, ptype = periods[c["period_id"]]
        stats["held"].append(
            {"canonical_concept_id": key[0], "period_id": key[1], "reason": reason}
        )
        grain = grain_of(start, end, ptype)
        if grain is None:
            continue
        stats["blanks"] = [
            b
            for b in stats["blanks"]
            if (b.get("canonical_concept_id"), b.get("period_id")) != key
        ] + [
            {
                "canonical_concept_id": key[0],
                "concept_name": concept_info[key[0]][0],
                "period_id": key[1],
                "state": "defect",
                "defect_class": "guard_hidden",
                "owner": "data_engineer_l1",
                "reason_code": reason,
                "reason": why,
                "rule_id": rule_id,
                "period_start": start,
                "period_end": end,
                "grain": grain,
            }
        ]
    cells[:] = [c for i, c in enumerate(cells) if i not in refused]
