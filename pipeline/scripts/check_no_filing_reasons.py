#!/usr/bin/env python3
"""Post-backfill gate (Dhairya 2026-12-27): 0 stored "no filing" blank reasons where core.filing has a filing for that
period. Read-only. Exit 0 = gate passes; 1 = false reasons found (counts by rule and code, then examples).

    python scripts/check_no_filing_reasons.py [--company-ids 373,1432]"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import Counter

from scrooner_pipeline.common.periodic_forms import ANNUAL_FORMS_ALL, QUARTERLY_FORMS
from scrooner_pipeline.db.connection import connect

ANNUAL_ONLY = "no_10k_presents_period"
CODES = (
    "no_filed_column_for_period",
    "gap_period_not_in_filings",
    "no_public_filing_for_period",
    "gap_before_first_xbrl_filing",
    ANNUAL_ONLY,
)

# the newest stored reason of each cell (the one in force; older runs' rows are history)
FALSE_REASONS_SQL = """
with latest as (
    select distinct on (r.company_id, r.data_point_name, r.period_grain, r.period_end)
           r.company_id, r.data_point_name, r.period_end, r.rule_id, r.reason_code
      from analytics.cell_blank_reason r
     where %(cids)s::bigint[] is null or r.company_id = any(%(cids)s::bigint[])
     order by r.company_id, r.data_point_name, r.period_grain, r.period_end, r.created_at desc, r.id desc
)
select l.rule_id, l.reason_code, l.company_id, l.data_point_name, l.period_end
  from latest l
 where l.reason_code = any(%(codes)s)
   and exists (select 1 from core.filing f
                where f.company_id = l.company_id and f.period_of_report = l.period_end
                  and f.form = any(case when l.reason_code = %(annual_code)s then %(annual)s::text[]
                                        else %(periodic)s::text[] end))
"""


def false_reasons(conn, company_ids: list[int] | None = None) -> list[tuple]:
    """(rule_id, reason_code, company_id, data_point_name, period_end) of every false "no filing" reason."""
    return conn.execute(
        FALSE_REASONS_SQL,
        {
            "cids": company_ids,
            "codes": list(CODES),
            "annual_code": ANNUAL_ONLY,
            "annual": sorted(ANNUAL_FORMS_ALL),
            # 40-F, 20-F and 6-K filers have a filing for the period (Dhairya 2026-12-27)
            "periodic": sorted(
                set(ANNUAL_FORMS_ALL) | set(QUARTERLY_FORMS) | {"6-K", "6-K/A"}
            ),
        },
    ).fetchall()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--company-ids", help="comma-separated; default every company")
    ap.add_argument("--statement-timeout", default="10min")
    ap.add_argument("--csv", help="write every false reason to this file")
    args = ap.parse_args(argv)
    ids = [int(x) for x in args.company_ids.split(",")] if args.company_ids else None
    conn = connect(os.environ["DATABASE_URL"], connect_timeout=30)
    try:
        conn.read_only = True
        conn.execute(f"set statement_timeout = '{args.statement_timeout}'")
        rows = false_reasons(conn, ids)
    finally:
        conn.close()
    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(
                ("rule_id", "reason_code", "company_id", "data_point", "period_end")
            )
            w.writerows(sorted(rows, key=str))
    print(f"false 'no filing' reasons: {len(rows)}")
    for (rule, code), n in sorted(Counter((r[0], r[1]) for r in rows).items()):
        print(f"  {rule} {code}: {n}")
    for r in sorted(rows, key=str)[:20]:
        print(f"  e.g. company {r[2]} {r[3]} {r[4]} {r[1]}")
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
