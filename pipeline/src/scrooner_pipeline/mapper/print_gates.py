"""X262: the two print rules (common/print_rules) at the tag-map write point, for every source of a cell (map rows,
resolver direct claims, derived quarters). A refused cell is not written; its key gets a reasoned defect blank."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import psycopg

from scrooner_pipeline.common.fsn_dates import fsn_end_matches
from scrooner_pipeline.common.printed_captions import read_captions
from scrooner_pipeline.common.print_rules import (
    CAPEX_CAPTION_NOT_PURCHASE,
    CAPEX_NET_OF_DISPOSALS,
    capex_type_caption,
    CAPEX_PURCHASE_ELEMENTS,
    CAPTION_UNREAD,
    caption_sales,
    NO_REVENUE_LINE,
    NOT_RESOLVED,
    TOTAL_FAILS_FOOTING,
    authoritative_print,
    calc_fails,
    capex_net_of_disposals,
    gain_on_sale_caption,
    period_signs,
    printed_revenue,
    purchase_caption,
    revenue_from_expense,
    sale_proceeds_caption,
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


_PPE_NOTE = re.compile(r"(?i)propert|premises|equipment|fixed asset|cash flow")
_UNIT = {"thousand": 1000, "million": 10**6, "billion": 10**9}
_SCALES = {
    -3,
    -6,
    -9,
}  # the statement's scale a bare caption figure is read at (fsn dcml)


def _quarters_of(start: date | None, end: date) -> int:
    return round(((end - start).days + 1) / 91.31) if start else 0


def _capex_sources(conn, cells: list[dict]) -> list[list[dict]]:
    """Per cell, its source lines: accession, element, value, end, quarters, the face captions of the cash flow
    statement ('captions'), those known to be the page's words ('printed': the filing read, else FSN labels that are not
    the element's own), whether only the element's label is held ('unread') and the cited id."""
    fact_ids = sorted({i for c in cells for i in c.get("source_fact_ids") or []})
    value_ids = sorted({i for c in cells for i in c.get("source_value_ids") or []})
    facts, values = {}, {}
    if fact_ids:
        for i, acc, tag, value, start, end in conn.execute(
            """
            select f.id, g.accession_number, k.tag, f.value, p.start_date, p.end_date from core.fact f
              join core.filing g on g.id = f.filing_id join core.concept k on k.id = f.concept_id
              join core.period p on p.id = f.period_id
             where f.id = any(%s)
            """,
            (fact_ids,),
        ).fetchall():
            facts[i] = (acc, tag, value, end, _quarters_of(start, end), "fact", i)
    if value_ids:
        for i, acc, tag, value, ddate, qtrs in conn.execute(
            """
            select v.id, f.accession, t.tag, v.value, v.ddate, v.qtrs from fsn.value v
              join fsn.filing f on f.id = v.filing_id join fsn.tag t on t.id = v.tag_id
             where v.id = any(%s)
            """,
            (value_ids,),
        ).fetchall():
            values[i] = (acc, tag, value, ddate, qtrs, "value", i)
    sources = [
        [facts[i] for i in c.get("source_fact_ids") or [] if i in facts]
        + [values[i] for i in c.get("source_value_ids") or [] if i in values]
        for c in cells
    ]
    accessions = sorted({s[0] for row in sources for s in row})
    if not accessions:
        return [[] for _ in cells]
    captions: dict[tuple[str, str], set[str]] = defaultdict(set)
    printed: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    utility = {
        a
        for (a,) in conn.execute(
            """
            select g.accession_number from core.filing g join core.company c on c.id = g.company_id
             where g.accession_number = any(%s) and c.sic_code >= '4900' and c.sic_code < '4950'
            """,
            (accessions,),
        ).fetchall()
    }
    for acc, tag, label, own_words, heading in conn.execute(
        """
        select f.accession, t.tag, l.plabel,
               t.custom or lower(btrim(l.plabel)) is distinct from lower(btrim(t.tlabel)), h.plabel
          from fsn.filing f
          join fsn.line l on l.filing_id = f.id and l.stmt = 'CF' and not l.inpth
          join fsn.tag t on t.id = l.tag_id
          left join lateral (
               select a.plabel from fsn.line a join fsn.tag g on g.id = a.tag_id
                where a.filing_id = l.filing_id and a.report = l.report and a.line < l.line and g.abstract
                order by a.line desc limit 1) h on true
         where f.accession = any(%s) and t.tag = any(%s)
        """,
        (accessions, sorted({s[1] for row in sources for s in row})),
    ).fetchall():
        captions[(acc, tag)].add(label or "")
        if label and own_words:
            printed[(acc, tag)].add((label, heading or ""))
    out = []
    for row in sources:
        items = []
        for acc, tag, value, end, qtrs, kind, source_id in row:
            face = sorted(captions.get((acc, tag), ()))
            seen = read_captions(acc, tag, value) or sorted(printed.get((acc, tag), ()))
            # capex when any of its captions says so; not when one says not; else the words do not place it
            says = {capex_type_caption(c, h, acc in utility) for c, h in seen}
            items.append(
                {
                    "acc": acc,
                    "tag": tag,
                    "value": value,
                    "end": end,
                    "qtrs": qtrs,
                    "kind": kind,
                    "id": source_id,
                    "captions": face,
                    "printed": [c for c, _ in seen],
                    "capex": True if True in says else False if False in says else None,
                    "unread": not seen and any(face),
                }
            )
        out.append(items)
    return out


def _net_sources(conn, cells: list[dict]) -> dict[int, list[dict]]:
    """cell index -> its sources, each marked 'net', for the cells with a combined line."""
    out = {}
    for i, items in enumerate(_capex_sources(conn, cells)):
        for x in items:
            if CAPEX_CAPTION_GATE:  # landed with X275: the page's words only
                x["captions"] = x["printed"]
            # net only when every face caption of the element in that filing nets the two sides
            x["net"] = bool(x["captions"]) and all(
                map(capex_net_of_disposals, x["captions"])
            )
        if any(x["net"] for x in items):
            out[i] = items
    return out


def _printed_lines(conn, accessions: list[str]) -> dict[str, list[tuple]]:
    """accession -> every printed statement line with its undimensioned USD values."""
    out: dict[str, list[tuple]] = defaultdict(list)
    for row in conn.execute(
        """
        select f.accession, f.fp, f.fye, l.report, l.line, l.inpth, l.stmt, t.tag, l.plabel,
               v.id, v.value, v.ddate, v.qtrs, v.dcml, r.shortname
          from fsn.filing f
          join fsn.line l on l.filing_id = f.id
          join fsn.tag t on t.id = l.tag_id
          join fsn.value v on v.filing_id = f.id and v.tag_id = l.tag_id and v.dim_id = 0 and v.iprx = 0
                          and coalesce(v.coreg, '') = '' and v.value is not null and v.uom = 'USD'
          left join fsn.report r on r.filing_id = f.id and r.report = l.report
         where f.accession = any(%s)
        """,
        (accessions,),
    ).fetchall():
        out[row[0]].append(row[1:])
    return out


def _gross_of(item: dict, lines: list[tuple]) -> tuple[Decimal, str, int | None] | None:
    """The gross purchases behind one combined line of one filing and period: (amount, how, value id of a printed gross
    figure). how: 'printed' (the filing states purchases), 'caption' or 'note' (net outflow + printed sale proceeds).
    None: the filing states neither, or the signs do not make sense."""
    net = item["value"]
    # (fp, fye, report, line, inpth, stmt, tag, plabel, value id, value, ddate, qtrs, dcml, report name)
    now = [
        x
        for x in lines
        if x[11] == item["qtrs"] and fsn_end_matches(x[10], item["end"])
    ]
    own = [x for x in lines if x[5] == "CF" and not x[4] and x[6] == item["tag"]]
    face_report = min((x[2] for x in own), default=None)
    financing = max(
        (
            x[3]
            for x in lines
            if x[2] == face_report
            and not x[4]
            and x[6].startswith("NetCashProvidedByUsedInFinancingActivities")
        ),
        default=None,
    )

    def place(x) -> str | None:
        if x[5] == "CF" and x[4]:
            return "apart"  # a parenthetical of the cash flow statement
        if x[2] == face_report:
            return "apart" if financing and x[3] > financing else "face"
        return "apart" if _PPE_NOTE.search(x[13] or "") else None

    sold: list[Decimal] = []
    noted = {
        x[9]
        for x in now
        if place(x) == "apart" and x[9] > 0 and sale_proceeds_caption(x[7])
    }
    fp_quarters = {"Q1": 1, "Q2": 2, "Q3": 3, "FY": 4}
    in_caption = None
    calendar = (
        own
        and str(own[0][1] or "").startswith("12")
        and item["end"].month % 3 == 0
        and fp_quarters.get(own[0][0]) == item["qtrs"]
    )
    dcml = {x[12] for x in now if x[6] == item["tag"]}
    if calendar and len(dcml) == 1:
        found = {caption_sales(c, item["end"].year) for c in item["captions"]}
        hit = found.pop() if len(found) == 1 else None
        if hit is not None:
            amount, unit = hit
            if unit:
                in_caption = amount * _UNIT[unit]
            elif int(next(iter(dcml))) in _SCALES:
                in_caption = amount * 10 ** -int(next(iter(dcml)))
    if in_caption is not None:
        sold.append(in_caption)
    sold += noted
    sales_seen = any(s > 0 for s in sold) or any(
        x[9] and gain_on_sale_caption(x[7]) for x in now
    )
    printed = {
        x[9]: x[8]
        for x in now
        if x[9] > 0
        and x[9] >= net
        and x[6] != item["tag"]
        and purchase_caption(x[7])
        and (
            place(x) == "apart"
            or (place(x) == "face" and x[6] in CAPEX_PURCHASE_ELEMENTS)
        )
        and not (x[9] == net and sales_seen)
    }
    if len(printed) == 1:
        value, value_id = next(iter(printed.items()))
        return value, "printed", value_id
    # proceeds are added to the net only for an element whose positive value is an outflow
    if printed or not item["tag"].startswith("Payments"):
        return None
    if in_caption is not None:
        if in_caption < 0 or (noted and noted != {in_caption}):
            return None
        sales, how = in_caption, "caption"
    elif len(noted) == 1:
        sales, how = next(iter(noted)), "note"
    else:
        return None
    gross = net + sales
    return (gross, how, None) if gross > 0 and gross >= net else None


# X272 landing ruling (coordinator, 2026-12-27): the rule merges hold-complete. A gross figure DERIVED from a net line is
# not served until every lane can derive it (the FY resolver and the quarter lane only hold); until then this is off and
# such a cell holds. A gross purchases figure the filing itself prints is not a derivation and is not affected.
CAPEX_NET_SERVE_DERIVED = False


def capex_net_verdicts(
    conn: psycopg.Connection, cells: list[dict], periods: dict
) -> dict[int, tuple[str, dict | None, str]]:
    """X272. cell index -> (why, replacement, how) for capex cells with a source line that nets property sales against
    purchases. how: 'printed' | 'caption' | 'note' (replacement holds the fields to serve) or 'held' (None).
    A derived quarter is rebuilt from EVERY input filing of its subtraction, each with its own period's figures.
    A cell whose filing is not in the FSN store, or whose caption is not the filing's printed one, is left alone."""
    hit = _net_sources(conn, cells)
    if not hit:
        return {}
    lines = _printed_lines(
        conn, sorted({x["acc"] for row in hit.values() for x in row if x["net"]})
    )
    out: dict[int, tuple[str, dict | None, str]] = {}
    for i, items in hit.items():
        cell = cells[i]
        start, end, _ = periods[cell["period_id"]]
        net_item = next(x for x in items if x["net"])
        why = (
            f"the cash flow line of {net_item['acc']} reads '{net_item['captions'][0]}'"
        )
        out[i] = (why, None, "held")
        signs = [1]
        if len(items) == 2:  # a quarter by subtraction: the later year-to-date first
            items = sorted(items, key=lambda x: x["end"], reverse=True)
            big, small = items
            if not (
                _quarters_of(start, end) == 1
                and fsn_end_matches(big["end"], end)
                and start is not None
                and fsn_end_matches(small["end"], start - timedelta(days=1))
                and big["qtrs"] == small["qtrs"] + 1
            ):
                continue
            signs = [1, -1]
        elif len(items) != 1:  # a sum that holds a net line is never rebuilt here
            continue
        # the other input of a quarter needs a printed caption too, or it is not known to be gross
        if any(not x["net"] and not x["captions"] for x in items):
            continue
        found = [
            _gross_of(x, lines[x["acc"]])
            if x["net"]
            else (x["value"], "as_printed", None)
            for x in items
        ]
        parts = [p for p in found if p is not None]
        if len(parts) != len(items):
            continue
        gross = sum((s * p[0] for s, p in zip(signs, parts)), Decimal(0))
        net = sum((s * x["value"] for s, x in zip(signs, items)), Decimal(0))
        if cell.get("value") not in (net, gross) or gross <= 0 or gross < net:
            continue
        hows = {p[1] for p in parts}
        how = (
            "note" if "note" in hows else "caption" if "caption" in hows else "printed"
        )
        note = "gross purchases: " + "; ".join(
            f"{x['acc']} {p[1]} {p[0]} (net line {x['value']}, '{(x['captions'] or [''])[0]}')"
            for x, p in zip(items, parts)
        )
        if how == "printed" and len(items) == 1:  # a printed figure, cited itself
            fields = {
                "value_source": "fsn_xbrl",
                "source_fact_ids": [],
                "source_value_ids": [parts[0][2]],
            }
        else:  # derived: the net lines stay the cited sources
            fields = {
                "value_source": "derived_quarter"
                if len(items) == 2
                else "derived_not_printed"
            }
        if fields["value_source"] != "fsn_xbrl" and not CAPEX_NET_SERVE_DERIVED:
            continue  # stays held
        out[i] = (why, {"value": gross, "serve_note": note, **fields}, how)
    return out


# X275 landing: off until the population count is reviewed. A sum without its non-capex line is a DERIVED figure and, as
# with CAPEX_NET_SERVE_DERIVED, is not served until every lane can derive it: until then the cell holds.
CAPEX_CAPTION_GATE = False
CAPEX_CAPTION_SERVE_DERIVED = False


def _without_lines(
    cell: dict, items: list[dict], bad: list[dict], quarters: int
) -> tuple[dict, list[dict]] | None:
    """The cell less its non-capex lines: (fields to serve, the lines kept). None: the cell is not the plain signed sum
    of its cited lines, a kept line has no printed capex caption, or nothing positive is left."""
    legs = sorted({(x["end"], x["qtrs"]) for x in items})
    signs = period_signs(quarters, legs)
    kept = [x for x in items if x not in bad]
    if signs is None or not kept or any(x["capex"] is not True for x in kept):
        return None
    sign = dict(zip(legs, signs))

    def total(rows: list[dict]) -> Decimal:
        return sum((sign[x["end"], x["qtrs"]] * x["value"] for x in rows), Decimal(0))

    value = total(kept)
    if cell.get("value") != total(items) or value <= 0:
        return None
    note = "capex lines: " + "; ".join(
        f"{x['acc']} {x['value']} '{x['printed'][0]}'" for x in kept
    )
    note += "; not capex: " + "; ".join(
        f"{x['acc']} {x['value']} '{x['printed'][0]}'" for x in bad
    )
    return {
        "value": value,
        "value_source": "derived_quarter" if len(legs) > 1 else "derived_not_printed",
        "source_fact_ids": [x["id"] for x in kept if x["kind"] == "fact"],
        "source_value_ids": [x["id"] for x in kept if x["kind"] == "value"],
        "serve_note": note,
    }, kept


def capex_caption_verdicts(
    conn: psycopg.Connection, cells: list[dict], periods: dict
) -> dict[int, tuple[str, dict | None, str]]:
    """X275. cell index -> (why, replacement, how) for capex cells citing a line whose printed caption is not
    capex-type, or is not known. how: 'derived' (replacement: the sum of the other lines), 'held' or 'unread' (None).
    'unread': the store holds only the element's label and nobody has read the page. A line with no cash flow face
    caption at all (filing not held, or not a face line) is not judged."""
    if not CAPEX_CAPTION_GATE:
        return {}
    out: dict[int, tuple[str, dict | None, str]] = {}
    for i, items in enumerate(_capex_sources(conn, cells)):
        # a zero line adds nothing, whatever it is called
        judged = [x for x in items if x["value"] != 0] or items
        bad = [x for x in judged if x["printed"] and x["capex"] is False]
        if not bad:
            unplaced = [x for x in judged if x["printed"] and x["capex"] is None]
            if unplaced:
                out[i] = (
                    f"the cash flow line of {unplaced[0]['acc']} reads '{unplaced[0]['printed'][0]}' under no heading "
                    "that places it",
                    None,
                    "held",
                )
                continue
            unread = [x for x in judged if x["unread"]]
            if unread:
                out[i] = (
                    f"the printed caption of {unread[0]['tag']} in {unread[0]['acc']} has not been read",
                    None,
                    "unread",
                )
            continue
        why = f"the cash flow line of {bad[0]['acc']} reads '{bad[0]['printed'][0]}'"
        out[i] = (why, None, "held")
        start, end, _ = periods[cells[i]["period_id"]]
        rest = _without_lines(cells[i], items, bad, _quarters_of(start, end))
        if rest and CAPEX_CAPTION_SERVE_DERIVED:
            out[i] = (why, rest[0], "derived")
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
    for k, (why, replacement, how) in capex_net_verdicts(
        conn, [cells[i] for i in capex], periods
    ).items():
        if replacement:  # gross purchases, printed or derived from printed sales
            # the write path runs the gates twice: a cell already rewritten is not counted again
            if not str(cells[capex[k]].get("serve_note")).startswith(
                "gross purchases:"
            ):
                stats[f"capex_net_{how}"] = stats.get(f"capex_net_{how}", 0) + 1
            cells[capex[k]].update(replacement)
        else:
            refused[capex[k]] = (CAPEX_NET_OF_DISPOSALS, why)
            stats["capex_net_held"] = stats.get("capex_net_held", 0) + 1
    # X275 after X272: a net line already held or rebuilt is not judged again
    rest = [i for i in capex if i not in refused]
    for k, (why, replacement, how) in capex_caption_verdicts(
        conn, [cells[i] for i in rest], periods
    ).items():
        if str(cells[rest[k]].get("serve_note")).startswith("gross purchases:"):
            continue
        if replacement:
            cells[rest[k]].update(replacement)
        else:
            reason = CAPTION_UNREAD if how == "unread" else CAPEX_CAPTION_NOT_PURCHASE
            refused[rest[k]] = (reason, why)
        stats[f"capex_caption_{how}"] = stats.get(f"capex_caption_{how}", 0) + 1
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
