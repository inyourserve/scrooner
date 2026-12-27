"""Which companies have no 10-K of their own before the template window (replaces the hard-coded NOFILE list in
scripts/top100_flow.sh). DATA-INFERRED rule, built to reproduce the five CIKs the list held for the top 110 on
2026-11-16 (SHOP, GEV, SNDK, ExxonMobil Holdings, BlackRock Inc):

  a company is `no_filing` when
    (a) its first 10-K family filing in core.filing has a period of report on or after `cutoff`
        (SHOP, GEV, SNDK), or
    (b) it has a `predecessor` row in core.company_history_source whose window ends on or after `cutoff`
        (a holding company that re-registered under a new CIK: the years before the window end live under the
        predecessor CIK, so the successor's own CIK has no 10-K before the cutoff).

(b) never applies to a period whose predecessor filings are LOADED (fsn.filing, the shared membership rule of
common/company_filings). BlackRock and ExxonMobil Holdings were listed by (b) with their predecessor's 10-Ks and 10-Qs
stored, so 547 cells said "not yet public" for periods that had a filing (2026-12-27). The reason is now limited to
periods more than two years before the earliest loaded predecessor report (a 10-K prints two prior years): printed as
`CIK:YYYY-MM-DD` (reasons end before that day), and not listed at all when that day is at or before the template floor.

`cutoff` defaults to 2024-01-01 (an input). A company with no core.filing rows at all is `unknown` and never
no_filing. The rule is a stated assumption, not filing-checked: a company it adds or drops changes the docmap load
for that company, so compare the printed list with the previous one before an apply.

Usage: python -m scrooner_pipeline.onboarding.no_filing --company-ids 1,2,3 [--cutoff 2024-01-01] [--explain]
Prints the comma-separated 10-digit CIKs, some as `CIK:YYYY-MM-DD` (an empty line when none) for `--no-filing-ciks`.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date

from scrooner_pipeline.common.company_filings import company_filings
from scrooner_pipeline.mapper.era_extend import FLOOR

PERIODIC_FORMS = (
    "10-K",
    "10-K/A",
    "10-Q",
    "10-Q/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)
DEFAULT_CUTOFF = date(2024, 1, 1)
SQL = """
select c.id, c.cik,
       (select min(f.period_of_report) from core.filing f
         where f.company_id = c.id and f.form like '10-K%%' and f.period_of_report is not null) as first_10k_period,
       (select max(h.valid_to) from core.company_history_source h
         where h.company_id = c.id and h.relation = 'predecessor') as predecessor_to,
       (select count(*) from core.filing f where f.company_id = c.id) as n_filings
from core.company c where c.id = any(%s) order by c.id
"""


def classify(row: dict, cutoff: date = DEFAULT_CUTOFF) -> tuple[str, str]:
    """(verdict, why); verdict is `no_filing`, `has_filing` or `unknown`. Pure."""
    if not row.get("n_filings"):
        return "unknown", "no core.filing rows (run step 1 first)"
    pred, first = row.get("predecessor_to"), row.get("first_10k_period")
    before = no_filing_before(row)
    if before is not None and before <= FLOOR:
        return "has_filing", f"predecessor reports loaded from {row['loaded_from']}"
    if pred is not None and pred >= cutoff:
        if before is not None:
            return "no_filing", f"predecessor filings loaded: only before {before}"
        return "no_filing", f"predecessor window ends {pred} (on or after {cutoff})"
    if first is None:
        return "no_filing", "no 10-K family filing at all"
    if first >= cutoff:
        return "no_filing", f"first 10-K period {first} (on or after {cutoff})"
    return "has_filing", f"first 10-K period {first}"


def no_filing_before(row: dict) -> date | None:
    """The day the reason must end before, given the earliest loaded predecessor report; None when none is loaded."""
    loaded = row.get("loaded_from")
    if loaded is None:
        return None
    return date(loaded.year - 2, loaded.month, min(loaded.day, 28))


def no_filing_ciks(rows: list[dict], cutoff: date = DEFAULT_CUTOFF) -> list[str]:
    out = set()
    for r in rows:
        if classify(r, cutoff)[0] != "no_filing":
            continue
        before = no_filing_before(r)
        out.add(f"{r['cik']}:{before.isoformat()}" if before else r["cik"])
    return sorted(out)


def load_rows(conn, ids: list[int]) -> list[dict]:
    """One row per company for `classify`, with `loaded_from`: the earliest period of a stored predecessor report."""
    cur = conn.execute(SQL, (ids,))
    cols = [d.name for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    loaded: dict[int, date] = {}
    linked = [r["id"] for r in rows if r["predecessor_to"] is not None]
    if linked:
        for f in company_filings(conn, linked, source="fsn", forms=PERIODIC_FORMS):
            if f.via == "predecessor" and f.reason is None and f.period is not None:
                loaded[f.company_id] = min(f.period, loaded.get(f.company_id, f.period))
    return [{**r, "loaded_from": loaded.get(r["id"])} for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--company-ids", required=True)
    ap.add_argument("--cutoff", default=DEFAULT_CUTOFF.isoformat())
    ap.add_argument(
        "--explain", action="store_true", help="one line per company to stderr"
    )
    a = ap.parse_args(argv)
    ids = [int(x) for x in a.company_ids.split(",") if x.strip()]
    if not ids:
        ap.error("--company-ids is empty")
    cutoff = date.fromisoformat(a.cutoff)
    import psycopg

    with psycopg.connect(
        os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"]
    ) as conn:
        conn.execute("set statement_timeout = '5min'")
        rows = load_rows(conn, ids)
    if a.explain:
        for r in rows:
            print(f"{r['id']} {r['cik']} {classify(r, cutoff)}", file=sys.stderr)
    print(",".join(no_filing_ciks(rows, cutoff)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
