"""Read-only census: SHOWN_VALUE cells whose badge describes a value the cell does not hold.

A cell counts when its stored badge starts with 'combined:', or when the CURRENT resolver row (files on disk, the same
rows top100_coverage.attach_badges reads) names no value (decision combined) or another value than the stored one
(top100_coverage.stale_value_issue, the shared definition). Also reports the split_rebased subset and how many of the
cells sit at certified companies (a valid row in analytics.display_cell_certificate, invalidated_at is null).
Nothing is written: one connection, default_transaction_read_only, statement_timeout per query, companies in chunks.

    python scripts/stale_shown_cells.py [--chunk 200] [--timeout-ms 120000]
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date

from scrooner_pipeline.db.connection import get_connection
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.orchestrator import cohort

SQL = """select s.company_id, l.ticker, s.data_point, s.period_end, s.badge, s.value
 from analytics.cell_display_state s
 join (select company_id, min(ticker) as ticker from core.listing group by company_id) l using (company_id)
 where s.display = 'SHOWN_VALUE' and s.grain = 'FY' and s.company_id = any(%s)"""


# loose index scan over the (company_id, ...) key: a plain select distinct over the table times out
IDS_SQL = """with recursive t as (
  (select company_id from analytics.cell_display_state order by company_id limit 1)
  union all
  select (select company_id from analytics.cell_display_state where company_id > t.company_id order by company_id limit 1)
  from t where t.company_id is not null)
select company_id from t where company_id is not null"""


def classify(badge, value, cands, end):
    """Reason string (empty when the cell is consistent). cands: [(resolver period_end, row)] of the data point."""
    hit = next((v for d, v in cands if d == end), None) or next(
        (v for d, v in cands if t100.fsn_end_matches(d, end)), None
    )
    issue = t100.stale_value_issue(value, hit)
    if issue:
        return "stale_value"
    return "combined_badge_only" if str(badge or "").startswith("combined:") else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunk", type=int, default=25)
    ap.add_argument("--timeout-ms", type=int, default=60000)
    a = ap.parse_args()
    steps = t100.load_resolver_steps()
    rank = {cid: rk for rk, _tk, cid in cohort.summary_members()}
    out, per_company = Counter(), Counter()
    with get_connection() as conn:
        conn.autocommit = True  # one statement per transaction: no AccessShare lock held between chunks (blocked 0148)
        conn.execute("set default_transaction_read_only = on")
        conn.execute(f"set statement_timeout = {int(a.timeout_ms)}")
        ids = [r[0] for r in conn.execute(IDS_SQL)]
        cert = {r[0] for r in conn.execute("select distinct company_id from analytics.display_cell_certificate where invalidated_at is null")}
        for i in range(0, len(ids), a.chunk):
            for cid, tk, dp, end, badge, value in conn.execute(SQL, (ids[i : i + a.chunk],)):
                out["shown_fy_cells"] += 1
                why = classify(badge, value, steps.get((tk, dp), ()), end)
                if not why:
                    continue
                kind = [why]
                if str(badge or "").startswith("combined:"):
                    kind.append("badge_combined")
                if str(badge or "").startswith("derived:split_rebased("):
                    kind.append("badge_split_rebased")
                band = "certified" if cid in cert else "top1000" if rank.get(cid, 10**9) <= 1000 else "rest"
                for k in kind + ["any"]:
                    out[k] += 1
                    out[f"{k}@{band}"] += 1
                per_company[(tk, band)] += 1
    for k, v in sorted(out.items()):
        print(f"{k}: {v}")
    print("companies affected:", len(per_company), dict(Counter(b for _, b in per_company)))
    for (tk, band), n in per_company.most_common(20):
        print(f"top: {tk} {band} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
