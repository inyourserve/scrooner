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
from scrooner_pipeline.orchestrator.cohort import no_source_data_ciks

PERIOD_FLOOR = "2014-01-01"

UNCOVERED_SQL = """
select c.cik, c.cik = any(%(no_source)s::text[]) from core.company c
where c.status = 'active'
  and exists (select 1 from core.filing f where f.company_id = c.id and f.form = any(%(forms)s)
              and f.period_of_report >= %(floor)s::date)
  and not exists (select 1 from fsn.filing x where x.company_id = c.id)
  and not exists (select 1 from fsn.filing x where x.cik = c.cik)
order by c.cik
"""


def uncovered(conn: Any) -> tuple[list[str], int]:
    """(CIKs, skipped): active companies with periodic filings and not one fsn.filing row, ranked or not, less the
    `skipped` ones the rank source excludes because SEC has no XBRL for them (cohort.no_source_data_ciks): the store can
    never hold those, so they would keep the list from ever reaching zero. Read-only."""
    params = {
        "forms": sorted(PERIODIC_FORMS),
        "floor": PERIOD_FLOOR,
        "no_source": no_source_data_ciks(),
    }
    rows = conn.execute(UNCOVERED_SQL, params).fetchall()
    ciks = [cik for cik, skip in rows if not skip]
    return ciks, len(rows) - len(ciks)


def uncovered_ciks(conn: Any) -> list[str]:
    return uncovered(conn)[0]


# Filing-level gaps: a company the store holds can still lack single filings, or nearly all of them (one co-registrant or
# nightly filing takes it out of UNCOVERED_SQL). "Has core facts" is the XBRL test: a filing with none (pre-XBRL BDC and
# first-time filers, amendments without financials) is in no SEC FSN set. An `exclude` window of
# core.company_history_source is another entity's history and is absent on purpose; FSN rounds a period to a month end.
GAP_FLOOR = "2015-01-01"

# `offset 0`: the fact test stays a probe per missing filing. Flattened, the planner joins core.fact and times out.
GAP_SQL = """
select m.cik, m.accession_number from (
  select c.cik, f.accession_number, f.id from core.filing f join core.company c on c.id = f.company_id
  where c.id = any(%(ids)s) and c.status = 'active' and f.form = any(%(forms)s)
    and f.period_of_report >= %(floor)s::date
    and not exists (select 1 from fsn.filing x where x.accession = f.accession_number)
    and (exists (select 1 from fsn.filing x where x.company_id = c.id)
         or exists (select 1 from fsn.filing x where x.cik = c.cik))
    and not exists (select 1 from core.company_history_source h
                    where h.company_id = c.id and h.relation = 'exclude'
                      and (date_trunc('month', f.period_of_report + 15) - interval '1 day')::date
                          between h.valid_from and h.valid_to)
  offset 0) m
where exists (select 1 from core.fact a where a.filing_id = m.id limit 1)
order by 1, 2
"""
GAP_BATCH = 25  # companies per query: 100 passed a 25 s statement cap


def filing_gaps(conn: Any) -> list[tuple[str, str]]:
    """(cik, accession) of periodic XBRL filings missing from the store at companies it already holds. Read-only."""
    ids = [
        r[0] for r in conn.execute("select id from core.company order by id").fetchall()
    ]
    params = {"forms": sorted(PERIODIC_FORMS), "floor": GAP_FLOOR}
    out: list[tuple[str, str]] = []
    for i in range(0, len(ids), GAP_BATCH):
        batch = {**params, "ids": ids[i : i + GAP_BATCH]}
        out += [tuple(r) for r in conn.execute(GAP_SQL, batch).fetchall()]
    return sorted(out)


def nightly_ciks(conn: Any, ranked: Iterable[str]) -> list[str]:
    """The rank source plus every company whose history is loaded (fsn.company_load, written only by a full load), so a
    company outside the ranks keeps getting its new filings. Not before its history: an increment alone would give it an
    fsn row and take it out of `uncovered_ciks`."""
    loaded = conn.execute("select cik from fsn.company_load").fetchall()
    return sorted({*ranked, *(r[0] for r in loaded)})
