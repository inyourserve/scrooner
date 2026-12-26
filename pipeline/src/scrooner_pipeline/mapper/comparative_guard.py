"""Comparative-column guard for no-filing reasons (Ritwik, GEV final draw 2026-11-15).

A reason `no_public_filing_for_period` / `no_10k_presents_period` says no periodic filing shows the period. That is
false when ANY accepted annual filing of the company (its own year's 10-K or a later one) prints a column for the
period on a statement: fsn.value rows (undimensioned, in a statement line, not a parenthetical) with that period end
and duration. GEV's FY2024 10-K prints IS and CF for 2024/2023/2022 and the BS at Dec 31 2024 and 2023, so every
2022-23 IS/CF cell and the 2023 balance-sheet cells are presented even though the company's first 10-K is FY2024.

The guard is statement-level on purpose (the resolver decides the line from the column): a refused reason leaves the
cell open (UNCHECKED, never served as a reason) for the resolver to fill from that comparative column.

Two codes, one meaning each:
  no_10k_presents_period       no annual filing presents the period; a registration statement (Form 10, S-1) may have.
  no_public_filing_for_period  nothing at all was public for the period (an excluded wrong-entity window, a company not
                               yet public). Never produced for a company that registered; core.filing holds no Form
                               10 or S-1 (checked 2026-11-16: only 10-K/10-Q/20-F/40F, 424B5), so the structural
                               loader cannot prove "nothing at all" and always writes no_10k_presents_period.

Read-only. Pure helpers are unit-tested; the one DB read is `read_columns` (batched).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

from scrooner_pipeline.common.fsn_dates import fsn_end_matches

NO_FILING_REASON = "no_public_filing_for_period"
NO_10K_REASON = "no_10k_presents_period"
# every code that claims no filing presents the period; the guard applies to all of them
NO_FILING_CODES = frozenset({NO_FILING_REASON, NO_10K_REASON})

ANNUAL_FORMS = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-KT/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)
FACE_STMTS = ("IS", "BS", "CF", "CI", "EQ")
# A column is PRINTED when at least this share of the statement's valued tags carry a value at that date. A tag that
# sits on both the balance sheet and the equity roll-forward or cash-flow opening balance has a stray value at an
# earlier date (GEV Dec 31 2022 on the FY2024 10-K): a handful of tags, not a column. Found 2026-11-16 (GEV BS 2022).
MIN_COLUMN_SHARE = 0.5
# fsn qtrs of a fiscal-year duration column (a 52/53-week year is 4 as well); an instant has 0
ANNUAL_QTRS = 4
# companies per read_columns statement. One statement over 100 companies scanned all of fsn.line and passed the 10 minute
# statement_timeout (coverage export run 51968217822, 2026-12-26)
COLUMN_BATCH = 5


@dataclass(frozen=True)
class Column:
    """One column a filing prints on a statement: (accession, form, statement, FSN end date, qtrs, lowest report)."""

    accession: str
    form: str
    stmt: str
    ddate: date
    qtrs: int
    report: int | None = None
    n_tags: int = 0  # statement tags with a value in this column
    total_tags: int = (
        0  # statement tags with a value in any column of the filing's statement
    )


def presenting(
    columns: Iterable[Column],
    period_end: date,
    instant: bool,
    stmts: Iterable[str] | None = None,
) -> list[Column]:
    """The columns that present the fiscal period ending `period_end`: same end (FSN month-end rounding included),
    duration 4 quarters (annual) or 0 (instant), on one of `stmts` (any face statement when None). Pure."""
    want = ANNUAL_QTRS if not instant else 0
    allowed = set(stmts) if stmts else set(FACE_STMTS)
    return sorted(
        (
            c
            for c in columns
            if c.qtrs == want
            and c.stmt in allowed
            and (c.total_tags == 0 or c.n_tags >= MIN_COLUMN_SHARE * c.total_tags)
            and fsn_end_matches(c.ddate, period_end)
        ),
        key=lambda c: (c.accession, FACE_STMTS.index(c.stmt), c.report or 0),
    )


def refuse_no_filing_reason(
    columns: Iterable[Column],
    period_end: date,
    instant: bool,
    stmts: Iterable[str] | None = None,
) -> str | None:
    """None when no filing presents the period (the no-filing reason may stand); else why it is refused. Pure."""
    hit = presenting(columns, period_end, instant, stmts)
    if not hit:
        return None
    h = hit[0]
    return (
        f"filing {h.accession} ({h.form}) presents a {h.stmt} column for the period"
        + (f" on R{h.report}" if h.report else "")
        + f" ({len(hit)} such column(s)); the cell stays open for the resolver"
    )


# Read filing by filing (lateral on filing_id), so the cost follows the asked companies: joining lines to values across
# every filing at once let the planner scan all of fsn.line, and probed fsn.value once per line. A tag printed on
# several reports of a statement counts once, on its lowest report.
_COLUMNS_SQL = """
with got as (
  select f.company_id, f.id fid, f.accession, f.form, x.stmt, x.tag_id, x.report, x.ddate, x.qtrs
  from fsn.filing f
  cross join lateral (
    select l.stmt, l.tag_id, l.report, v.ddate, v.qtrs
    from (select stmt, tag_id, min(report) report from fsn.line
          where filing_id = f.id and stmt = any(%(stmts)s) and not inpth
          group by stmt, tag_id) l
    join (select tag_id, ddate, qtrs from fsn.value
          where filing_id = f.id and dim_id = 0 and iprx = 0 and coreg = '' and value is not null
            and qtrs in (0, %(annual)s)
          offset 0) v on v.tag_id = l.tag_id
  ) x
  where f.company_id = any(%(ids)s) and f.form = any(%(forms)s)),
tot as (select fid, stmt, count(distinct tag_id) n from got group by fid, stmt)
select b.company_id, b.accession, b.form, b.stmt, b.ddate, b.qtrs, min(b.report), count(distinct b.tag_id), t.n
from got b join tot t on t.fid = b.fid and t.stmt = b.stmt
group by b.company_id, b.accession, b.form, b.stmt, b.ddate, b.qtrs, t.n
"""


def read_columns(
    conn: Any, company_ids: list[int], forms: Iterable[str] = ANNUAL_FORMS
) -> dict[int, list[Column]]:
    """company id -> every statement column its stored filings of `forms` print (annual filings by default; the hide
    audit passes 10-Q forms too). Read-only, one query per COLUMN_BATCH companies (a column belongs to one company, so
    batching cannot change a result)."""
    out: dict[int, list[Column]] = defaultdict(list)
    ids = sorted(set(company_ids))
    form_list = list(forms)
    for i in range(0, len(ids), COLUMN_BATCH):
        params = {
            "stmts": list(FACE_STMTS),
            "annual": ANNUAL_QTRS,
            "ids": ids[i : i + COLUMN_BATCH],
            "forms": form_list,
        }
        for cid, acc, form, stmt, ddate, qtrs, rep, n, total in conn.execute(
            _COLUMNS_SQL, params
        ).fetchall():
            out[cid].append(
                Column(acc, form, stmt, ddate, int(qtrs), rep, int(n), int(total))
            )
    return out
