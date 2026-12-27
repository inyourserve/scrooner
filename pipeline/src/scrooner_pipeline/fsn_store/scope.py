"""Which companies the FSN store must hold, independent of the rank source.

The rank source (universe_5000.csv) is a 5,000-row cut by market cap; a company without one is ordered by its 10-K/10-Q
count, so a 20-F or 40-F filer counts as zero and falls off the end. Extract, bulk load and nightly all took their CIKs
from that file, so 260 active companies of the company master (NXT Energy, 20-F; Recon Technology, 10-K then 20-F) never
got a presentation line (2026-12-27). Ranking decides launch and certification; it does not decide what stage 1 ingests.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from scrooner_pipeline.fsn_store.company_dir import PERIODIC_FORMS

PERIOD_FLOOR = "2014-01-01"

UNCOVERED_SQL = """
select c.cik from core.company c
where c.status = 'active'
  and exists (select 1 from core.filing f where f.company_id = c.id and f.form = any(%(forms)s)
              and f.period_of_report >= %(floor)s::date)
  and not exists (select 1 from fsn.filing x where x.company_id = c.id)
  and not exists (select 1 from fsn.filing x where x.cik = c.cik)
order by c.cik
"""


def uncovered_ciks(conn: Any) -> list[str]:
    """Active companies with periodic filings and not one fsn.filing row, ranked or not. Read-only."""
    params = {"forms": sorted(PERIODIC_FORMS), "floor": PERIOD_FLOOR}
    return [r[0] for r in conn.execute(UNCOVERED_SQL, params).fetchall()]


def nightly_ciks(conn: Any, ranked: Iterable[str]) -> list[str]:
    """The rank source plus every company whose history is loaded (fsn.company_load, written only by a full load), so a
    company outside the ranks keeps getting its new filings. Not before its history: an increment alone would give it an
    fsn row and take it out of `uncovered_ciks`."""
    loaded = conn.execute("select cik from fsn.company_load").fetchall()
    return sorted({*ranked, *(r[0] for r in loaded)})
