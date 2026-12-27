"""Rule company_tag_map.era_tail@1: a map era that holds the last annual period covers the 10-Qs filed after it.

The map is read from 10-Ks, so every era ends at the last 10-K period end; the quarters of the current fiscal year
were outside every era and the tag-map write never wrote them (2026-12-27). The rows that describe the newest 10-K
keep describing its 10-Qs: same tag, sign, statement and parts. Value rows only. A status row (not_presented /
not_in_template) is a claim about filings that were read, so it is never carried to a filing nobody read.

One definition for the mapper (company_tag_map._load_rows) and the proof (proof/shown.py)."""

from __future__ import annotations

from datetime import date

import psycopg

from scrooner_pipeline.common.company_filings import core_filings_cte
from scrooner_pipeline.common.fsn_dates import era_holds
from scrooner_pipeline.common.periodic_forms import ANNUAL_FORMS_ALL, QUARTERLY_FORMS

# decisions that describe a printed line (an 'excluded' alternate tag keeps raising its reasoned blank)
TAIL_DECISIONS = frozenset({"concept", "component", "combined", "excluded"})


def tail_bounds(conn: psycopg.Connection, company_id: int) -> tuple[date, date] | None:
    """(last annual period end, last quarterly period end after it) of the company's filings; None without both."""
    with conn.cursor() as cur:
        cur.execute(
            "with "
            + core_filings_cte("co.id = %s")
            + """
            select max(period_of_report) filter (where form = any(%s)),
                   max(period_of_report) filter (where form = any(%s))
            from core.filing
            where id in (select id from company_core_filings)
            """,
            (company_id, list(ANNUAL_FORMS_ALL), list(QUARTERLY_FORMS)),
        )
        row = cur.fetchone()
    if not row or row[0] is None or row[1] is None or row[1] <= row[0]:
        return None
    return row[0], row[1]


def tail_era_to(
    decision: str,
    era_from: date,
    era_to: date | None,
    bounds: tuple[date, date] | None,
) -> date | None:
    """The row's era_to, moved to the last 10-Q period end when the era holds the last annual period end."""
    if bounds is None or era_to is None or decision not in TAIL_DECISIONS:
        return era_to
    last_annual, last_quarterly = bounds
    if era_to >= last_quarterly or not era_holds(era_from, era_to, last_annual):
        return era_to
    return last_quarterly
