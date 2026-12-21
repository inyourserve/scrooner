"""Event producers (PIPELINE.md section 3): each turns something that changed into rows of ops.pipeline_event.

  new_filing       core.filing periodic filings of a cohort company that fsn.filing does not hold yet (stage 1 first)
  rule_version     a git range's resolver/rules changes, per company, through scripts/ci/top100_changed.py (the same diff
                   rule the auto trigger uses: resolver_version ignored); shared rules carry no company key, so they go in
                   as a '*' event the planner scopes through the rule usage index (unscoped, nothing queued, when none)
  rank_change      cohort members with no served versions yet (they just entered the rank set)
  template_change  a template seed version for a set of companies (explicit, from the template seeding job)
  display_contract cohort companies whose stored analytics.cell_display_state breaks the CURRENT writer contract (a SHOWN_VALUE
                   row without a badge, migration 0140): a stage-4 re-prove whose display refresh rewrites them

Every producer is idempotent (events are unique on cik, cause, versions) and returns how many events were NEW.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import psycopg

from .store import annual_ciks, emit_event

ROOT = Path(__file__).resolve().parents[4]
PERIODIC = (
    "10-K",
    "10-K/A",
    "10-KT",
    "10-Q",
    "10-Q/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
)
SINCE = "2014-01-01"
SHARED_RULES = re.compile(r"^data-team/tags/line_map/rules/([^/]+)$")


# new_filings reads core.filing x fsn.filing for the whole cohort. At ranks 1-5000 one statement under the planner's 120s
# session cap was cancelled (run 47646221452, 2026-12-06, a busy pooler) and the traceback stopped the plan before
# unblock_resolved, leaving 1,638 items blocked_on_resolver. Now the cohort is read in chunks, each under its own cap; the
# caller's statement_timeout is restored after every chunk (the 535041d03 pattern), never left at this producer's value.
NEW_FILINGS_CHUNK = 500
NEW_FILINGS_TIMEOUT_MS = 300_000
NEW_FILINGS_SQL = """select c.cik, array_agg(f.accession_number order by f.accession_number)
   from core.filing f join core.company c on c.id = f.company_id
   where c.cik = any(%s) and f.form = any(%s) and f.period_of_report >= %s
     and not exists (select 1 from fsn.filing x where x.accession = f.accession_number)
     and exists (select 1 from fsn.filing y where y.cik = c.cik)
   group by c.cik"""


def _read_capped(conn: psycopg.Connection, sql: str, params, timeout_ms: int) -> list:
    """One read under its own statement_timeout; the caller's value is restored afterwards (autocommit connection)."""
    prev = conn.execute("select current_setting('statement_timeout')").fetchone()[0]
    conn.execute(
        "select set_config('statement_timeout', %s, false)", (str(timeout_ms),)
    )
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.execute("select set_config('statement_timeout', %s, false)", (prev,))


def new_filings(
    conn: psycopg.Connection,
    members,
    since: str = SINCE,
    *,
    chunk: int = NEW_FILINGS_CHUNK,
    timeout_ms: int = NEW_FILINGS_TIMEOUT_MS,
) -> int:
    """One new_filing event per company that HAS an FSN load and periodic filings in core.filing that fsn.filing lacks (an incremental
    load). A company with no FSN load at all is the bulk loader's job (pipeline-fsn-load-bulk, SEC bulk sets): it waits as
    blocked_on_ingest instead of costing ~15 SEC requests per filing at 1 request/second (4,379 companies would take days)."""
    ciks = sorted({m.cik for m in members})
    rows: list = []
    for i in range(0, len(ciks), chunk):
        rows += _read_capped(
            conn,
            NEW_FILINGS_SQL,
            (ciks[i : i + chunk], list(PERIODIC), since),
            timeout_ms,
        )
    new = 0
    with conn.transaction():
        for cik, accs in rows:
            new += emit_event(
                conn,
                cik=cik,
                cause="new_filing",
                versions={"accessions": list(accs), "from_stage": 1},
                source="collector",
            )
    return new


FIRST_LOAD_CAP = 5  # first FSN loads per plan run (~15 SEC requests per filing at 1 request/second each)
FIRST_LOAD_SQL = """select c.cik, array_agg(f.accession_number order by f.accession_number)
   from core.filing f join core.company c on c.id = f.company_id
   where c.cik = any(%s) and f.form = any(%s) and f.period_of_report >= %s
     and not exists (select 1 from fsn.filing y where y.cik = c.cik)
   group by c.cik"""


def first_loads(
    conn: psycopg.Connection,
    members,
    since: str = SINCE,
    *,
    cap: int = FIRST_LOAD_CAP,
    timeout_ms: int = NEW_FILINGS_TIMEOUT_MS,
) -> int:
    """new_filing events (from stage 1) for at most `cap` cohort companies that have periodic filings in core.filing but NO
    fsn.filing row. new_filings leaves them to the manual bulk loader, so their items waited in blocked_on_ingest with no
    owner (14 items since 2026-11-29). Companies with a waiting item go first, then rank order; the cap bounds the SEC cost
    per run, and the event is idempotent per accession list, so a later run takes the next ones."""
    ciks = sorted({m.cik for m in members})
    rows: list = []
    for i in range(0, len(ciks), NEW_FILINGS_CHUNK):
        rows += _read_capped(
            conn,
            FIRST_LOAD_SQL,
            (ciks[i : i + NEW_FILINGS_CHUNK], list(PERIODIC), since),
            timeout_ms,
        )
    if not rows:
        return 0
    waiting = {
        r[0]
        for r in conn.execute(
            "select distinct cik from ops.work_item where status = 'blocked_on_ingest'"
        )
    }
    tried = {  # a first load already asked for (running, done or dead-lettered) never holds a cap slot again
        r[0]
        for r in conn.execute(
            "select distinct cik from ops.pipeline_event where cause = 'new_filing' and versions ? 'first_load'"
        )
    }
    rows = [r for r in rows if r[0] not in tried]
    rank = {m.cik: m.rank for m in members}
    rows.sort(key=lambda r: (r[0] not in waiting, rank.get(r[0], 10**9), r[0]))
    new = 0
    with conn.transaction():
        for cik, accs in rows[:cap]:
            new += emit_event(
                conn,
                cik=cik,
                cause="new_filing",
                versions={
                    "accessions": list(accs),
                    "from_stage": 1,
                    "first_load": True,
                },
                source="collector",
            )
    return new


def rule_changes(
    conn: psycopg.Connection, members, base: str, head: str, root: Path = ROOT
) -> dict[str, int]:
    """rule_version events for the companies whose resolver rows changed between two git shas (read-only git)."""
    out = subprocess.run(
        [sys.executable, "-I", "scripts/ci/top100_changed.py", "companies", base, head],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if out.returncode not in (0,):
        raise RuntimeError(
            f"top100_changed.py exit {out.returncode}: {out.stderr.strip()[:300]}"
        )
    ids = {int(x) for x in out.stdout.strip().split(",") if x}
    by_id = {m.company_id: m for m in members}
    per_company = 0
    with conn.transaction():
        for cid in sorted(ids & set(by_id)):
            per_company += emit_event(
                conn,
                cik=by_id[cid].cik,
                cause="rule_version",
                versions={
                    "rule": f"resolver:{by_id[cid].ticker}",
                    "range": f"{base[:12]}..{head[:12]}",
                    "from_stage": 3,
                },
                source="git",
            )
        shared = 0
        names = subprocess.run(
            [
                "git",
                "diff",
                "--name-only",
                base,
                head,
                "--",
                "data-team/tags/line_map/rules",
            ],
            cwd=root,
            capture_output=True,
            text=True,
        ).stdout.split()
        for n in names:
            m = SHARED_RULES.match(n)
            if m:
                shared += emit_event(
                    conn,
                    cik="*",
                    cause="rule_version",
                    versions={"rule": m.group(1), "range": head[:12]},
                    source="git",
                )
    return {
        "company_events": per_company,
        "shared_events": shared,
        "outside_cohort": len(ids - set(by_id)),
    }


def proof_rule_versions(
    conn: psycopg.Connection, root: Path = ROOT
) -> tuple[int, dict[str, int], set[str]]:
    """One rule_version event per registered proof rule at its CURRENT version (idempotent per version: a bump is a new
    event, an unchanged rule adds nothing). The event is company-agnostic ('*') and a proof-only, full re-prove (stage 4:
    a proof rule changes verdicts, never resolver output, so no flow runs and no served value is written); the planner
    scopes it through planner.ProofRuleUsage. Returns (new events, versions, rule ids without a stored-cell selector)."""
    from scrooner_pipeline.proof import rules

    cur = {rid: r.version for rid, r in sorted(rules.RULES.items())}
    selectorless = {rid for rid, r in rules.RULES.items() if r.applies is None}
    new = 0
    with conn.transaction():
        for rid, v in cur.items():
            new += emit_event(
                conn,
                cik="*",
                cause="rule_version",
                versions={
                    "rule": f"proof:{rid}",
                    "version": v,
                    "from_stage": 4,
                    "proof_only": True,
                    "full": True,
                },
                source="proof_rules",
            )
    return new, cur, selectorless


def canary_events(
    conn: psycopg.Connection, members, label: str, root: Path = ROOT
) -> dict[str, Any]:
    """A rule_version event for every canary company in the cohort, whether or not it changed: the canary gate compares
    all 10 before/after and a canary with no run has no evidence, which is never a pass. Idempotent per label."""
    from . import cohort

    ids = set(cohort.canary_company_ids(root))
    picked = [m for m in members if m.company_id in ids]
    new = 0
    with conn.transaction():
        for m in picked:
            new += emit_event(
                conn,
                cik=m.cik,
                cause="rule_version",
                versions={"canary": label, "from_stage": 3},
                source="canary",
            )
    return {
        "canaries": len(picked),
        "missing": sorted(ids - {m.company_id for m in picked}),
        "events_new": new,
    }


def rank_changes(conn: psycopg.Connection, members, rank_set: str) -> int:
    """Members that have never been served (they entered the rank set) get a rank_change event."""
    served = {
        r[0]
        for r in conn.execute("select cik from ops.company_served_version").fetchall()
    }
    new = 0
    with conn.transaction():
        for m in members:
            if m.cik not in served:
                new += emit_event(
                    conn,
                    cik=m.cik,
                    cause="rank_change",
                    versions={"rank_set": rank_set},
                    source="rank_job",
                )
    return new


# The display writer's contract (mapper/cell_display_state.write_display_state). The sweep compares detector, resolver rows
# and filings only, so a writer contract change re-wrote nothing: 2026-12-21, 56 served companies (24,491 SHOWN rows, ranks
# 1-115) still held their 2026-12-05 rows without a badge, because none of their inputs had changed since. Bump the label
# when the contract changes; the event is idempotent per (company, label).
DISPLAY_CONTRACT = "0140:shown_has_badge"
DISPLAY_LAG_TIMEOUT_MS = 120_000
DISPLAY_LAG_SQL = """select distinct company_id from analytics.cell_display_state
   where company_id = any(%s) and display = 'SHOWN_VALUE' and badge is null"""
BADGE_COLUMN_SQL = """select 1 from information_schema.columns
   where table_schema = 'analytics' and table_name = 'cell_display_state' and column_name = 'badge'"""


def display_contract_lag(conn: psycopg.Connection, members) -> int:
    """One proof-only (stage 4) rule_version event per cohort company holding a SHOWN_VALUE row without a badge. Stage 4's
    display refresh rewrites the company's rows (delete then insert): a badge on every SHOWN cell, or the cell demoted to
    OPEN with an exceptions-queue row. Nothing to do (0) before migration 0140 adds the badge column."""
    if not conn.execute(BADGE_COLUMN_SQL).fetchone():
        return 0
    by_id = {m.company_id: m for m in members}
    lag = _read_capped(conn, DISPLAY_LAG_SQL, (sorted(by_id),), DISPLAY_LAG_TIMEOUT_MS)
    new = 0
    with conn.transaction():
        for (cid,) in sorted(lag):
            new += emit_event(
                conn,
                cik=by_id[cid].cik,
                cause="rule_version",
                versions={
                    "display_contract": DISPLAY_CONTRACT,
                    "from_stage": 4,
                    "proof_only": True,
                },
                source="display_contract",
            )
    return new


def seed_templates(
    conn: psycopg.Connection, members, root: Path = ROOT, *, write: bool = True
) -> dict[str, Any]:
    """Seed the sector_default template (mapper/sector_templates.py, the catalog plan) for cohort members that have FSN filings and no
    analytics.company_data_point_template row, then emit one template_change event each. A company with no template cannot
    be proved or gated (scrooner-36, M6-PREP: ranks 1,001-5,000 are unseeded). One transaction, batched (write_plan); a
    company whose sector group has no template definition is reported in `failed` and gets no event. write=False (dry run)
    only reports who would be seeded."""
    from scrooner_pipeline.mapper import sector_templates as st

    have = {
        r[0]
        for r in conn.execute(
            "select distinct company_id from analytics.company_data_point_template"
        )
    }
    # only companies that HAVE filings in the FSN store can run stages 3-5; a company waiting for ingest is seeded when it lands
    # (a 5,000-company sweep must not write ~100 template rows for each of 4,000 companies that cannot be proved yet)
    with_fsn = {
        r[0]
        for r in conn.execute(
            "select distinct cik from fsn.filing where cik = any(%s)",
            ([m.cik for m in members],),
        )
    }
    todo = [m for m in members if m.company_id not in have and m.cik in with_fsn]
    sics = dict(
        conn.execute(
            "select id, sic_code from core.company where id = any(%s)",
            ([m.company_id for m in todo],),
        ).fetchall()
    )
    concepts = st.load_catalog(root / st.CATALOG_PATH)
    plan, failed, ok = [], {}, []
    for m in todo:
        sic = sics.get(m.company_id)
        rc = st.RankedCompany(
            m.rank,
            m.company_id,
            m.cik,
            m.ticker,
            int(sic) if sic and str(sic).isdigit() else None,
        )
        try:
            plan += st.build_catalog_plan(concepts, [rc])
            ok.append(m)
        except st.TemplateError as e:
            failed[m.ticker] = str(e)[:200]
    out: dict[str, Any] = {
        "missing": len(todo),
        "seeded": 0,
        "failed": failed,
        "events": 0,
    }
    if write and plan:
        st.write_plan(conn, plan)
        out["seeded"] = len(ok)
        out["events"] = template_change(conn, [m.cik for m in ok], st.CATALOG_VERSION)
    return out


def resolver_missing(conn: psycopg.Connection, members, root: Path = ROOT) -> list:
    """Cohort members that have an ANNUAL FSN filing but no resolver/<TICKER>.csv, in rank order (the resolver batch's
    input). A company with only 10-Qs is not a resolver job: the extract reads annual filings only, so a batch holding it
    fails "no filings extracted" and stops the drain (store.ANNUAL_FORMS; every refresh 2026-12-09..12-20)."""
    have_fsn = annual_ciks(conn, [m.cik for m in members])
    return [
        m
        for m in sorted(members, key=lambda m: m.rank)
        if m.cik in have_fsn
        and m.ticker.strip()  # no ticker: stage 3 dead-letters it (cohort_no_ticker); a batch slot would be wasted
        and not (root / f"data-team/tags/line_map/resolver/{m.ticker}.csv").is_file()
    ]


RESOLVER_QUEUE_CAP = 3000  # tickers handed to resolver-data-refresh as its drain queue (~6 chars each, one dispatch input)


def resolver_dispatch(
    miss,
    batch: int,
    cap: int = RESOLVER_QUEUE_CAP,
    waiting: frozenset[str] = frozenset(),
) -> tuple[str, str]:
    """(first batch, the rest) of resolver_missing's rank-ordered list, as comma lists: resolver-data-refresh runs the batch and
    then dispatches itself for the next one from the rest (the backlog drain, 2026-12-06), so the backlog no longer waits one
    orchestrator run per batch. Companies whose work items already wait in blocked_on_resolver (`waiting`, ciks) go first,
    rank order kept within each group. The rest is capped at `cap` tickers; whatever is past it waits for the next plan."""
    tickers = [m.ticker for m in sorted(miss, key=lambda m: m.cik not in waiting)]
    return ",".join(tickers[:batch]), ",".join(tickers[batch : batch + cap])


def resolver_waiting(conn: psycopg.Connection) -> frozenset[str]:
    """ciks with a work item in blocked_on_resolver (read-only, indexed by status)."""
    return frozenset(
        r[0]
        for r in conn.execute(
            "select distinct cik from ops.work_item where status = 'blocked_on_resolver'"
        )
    )


def resolver_ready(members, root: Path = ROOT) -> set[str]:
    return {
        m.cik
        for m in members
        if (root / f"data-team/tags/line_map/resolver/{m.ticker}.csv").is_file()
    }


def template_change(
    conn: psycopg.Connection,
    ciks: list[str],
    template: str,
    extra: dict[str, Any] | None = None,
) -> int:
    new = 0
    with conn.transaction():
        for cik in ciks:
            new += emit_event(
                conn,
                cik=cik,
                cause="template_change",
                versions={"template": template, **(extra or {})},
                source="template_seed",
            )
    return new
