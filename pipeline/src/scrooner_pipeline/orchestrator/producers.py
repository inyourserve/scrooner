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

import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.common import handoff
from scrooner_pipeline.fsn_store import expectation

from . import cohort, ownership, planner, refusals
from .store import ANNUAL_SINCE, annual_ciks, emit_event, versions_hash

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
ANNUAL_REPORTS = ("10-K", "10-KT", "20-F", "40-F")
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
     and exists (select 1 from fsn.filing y where y.cik = c.cik){expected}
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


def _expected(conn: psycopg.Connection) -> str:
    """Extra WHERE terms: leave out filings with no XBRL and the company's excluded history windows."""
    terms = [expectation.not_classified("f.accession_number")]
    if expectation.has_table(conn, "core.company_history_source"):
        terms.append(expectation.not_excluded("f.company_id", "f.period_of_report"))
    return "".join(f"\n     and {t}" for t in terms)


def classify_expectations(
    conn: psycopg.Connection,
    members,
    *,
    write: bool = True,
    load=None,
    not_planned: dict[str, str] | None = None,
) -> dict:
    """Record why missing filings will not land, before any event asks stage 1 for them. `not_planned` (default: the rank
    source's retired companies) are covered too: no producer ever asks for theirs."""
    out = expectation.classify(
        conn,
        [m.cik for m in members],
        forms=PERIODIC,
        since=SINCE,
        write=write,
        load=load,
        not_planned=cohort.retired() if not_planned is None else not_planned,
    )
    if write:
        out["blocked_explained"] = expectation.explain_blocked(
            conn, forms=ANNUAL_REPORTS, since=ANNUAL_SINCE
        )
    return out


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
    sql = NEW_FILINGS_SQL.format(expected=_expected(conn))
    rows: list = []
    for i in range(0, len(ciks), chunk):
        rows += _read_capped(
            conn,
            sql,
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
                versions={
                    "accessions": list(accs),
                    "from_stage": 1,
                    "ingest": expectation.INGEST_CONTRACT,
                },
                source="collector",
            )
    return new


FIRST_LOAD_CAP = 5  # first FSN loads per plan run (~15 SEC requests per filing at 1 request/second each)
FIRST_LOAD_ATTEMPTS = 3  # asks for one list of filings, then dead letter
FIRST_LOAD_RETRY_HOURS = 24  # between two asks: plan runs come many times a day
FIRST_LOAD_FAILED = "first_load_failed"
FIRST_LOAD_SQL = """select c.cik, array_agg(f.accession_number order by f.accession_number)
   from core.filing f join core.company c on c.id = f.company_id
   where c.cik = any(%s) and f.form = any(%s) and f.period_of_report >= %s
     and not exists (select 1 from fsn.filing y where y.cik = c.cik){expected}
   group by c.cik"""


def first_loads(
    conn: psycopg.Connection,
    members,
    since: str = SINCE,
    *,
    cap: int = FIRST_LOAD_CAP,
    retry_after_hours: int = FIRST_LOAD_RETRY_HOURS,
    timeout_ms: int = NEW_FILINGS_TIMEOUT_MS,
) -> int:
    """new_filing events (from stage 1) for at most `cap` cohort companies that have periodic filings in core.filing but NO
    fsn.filing row. new_filings leaves them to the manual bulk loader, so their items waited in blocked_on_ingest with no
    owner (14 items since 2026-11-29). Companies with a waiting item go first, then rank order; the cap bounds the SEC cost
    per run. A load that left no fsn row is asked again after retry_after_hours, FIRST_LOAD_ATTEMPTS times in all for the
    same list of filings, then the company's item is dead-lettered; a new filing reopens it."""
    ciks = sorted({m.cik for m in members})
    sql = FIRST_LOAD_SQL.format(expected=_expected(conn))
    rows: list = []
    for i in range(0, len(ciks), NEW_FILINGS_CHUNK):
        rows += _read_capped(
            conn,
            sql,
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
    in_flight = {
        r[0]
        for r in conn.execute(
            "select cik from ops.work_item where status in ('pending', 'running', 'retry_wait') and not dry_run"
            " union select cik from ops.pipeline_event where cause = 'new_filing' and versions ? 'first_load'"
            " and planned_at is null and versions->>'ingest' = %s",
            (str(expectation.INGEST_CONTRACT),),
        )
    }
    dead = dict(
        conn.execute(
            "select cik, bool_and(error_class = %s) from ops.work_dead_letter where resolved_at is null group by cik",
            (FIRST_LOAD_FAILED,),
        ).fetchall()
    )
    rank = {m.cik: m.rank for m in members}
    rows.sort(key=lambda r: (r[0] not in waiting, rank.get(r[0], 10**9), r[0]))
    new = 0
    for cik, accs in rows:
        # attempts count per list of missing filings: a new filing starts a new budget
        tried, recent = conn.execute(
            "select count(*), coalesce(max(occurred_at) > now() - make_interval(hours => %s), false)"
            " from ops.pipeline_event where cause = 'new_filing' and versions ? 'first_load'"
            " and cik = %s and versions->>'ingest' = %s and versions->'accessions' = %s::jsonb",
            (
                retry_after_hours,
                cik,
                str(expectation.INGEST_CONTRACT),
                json.dumps(list(accs)),
            ),
        ).fetchone()
        if cik in dead:
            # only our own dead letter is reopened, and only by a filing that was never asked for
            if tried or not dead[cik]:
                continue
        elif cik in in_flight or recent:
            continue
        if tried >= FIRST_LOAD_ATTEMPTS:
            _dead_letter_first_load(conn, cik, accs, tried)
            continue
        if new >= cap:
            continue
        versions = {
            "accessions": list(accs),
            "from_stage": 1,
            "first_load": True,
            "ingest": expectation.INGEST_CONTRACT,
        }
        if tried:
            versions["attempt"] = tried + 1
        with conn.transaction():
            if cik in dead:
                conn.execute(
                    "update ops.work_dead_letter set resolved_at = now(), resolution = 'new_filing_reopens'"
                    " where cik = %s and error_class = %s and resolved_at is null",
                    (cik, FIRST_LOAD_FAILED),
                )
            new += emit_event(
                conn,
                cik=cik,
                cause="new_filing",
                versions=versions,
                source="collector",
            )
    return new


def _dead_letter_first_load(
    conn: psycopg.Connection, cik: str, accessions, attempts: int
) -> None:
    """The waiting item of a company whose first load never produced an fsn row becomes a visible dead letter."""
    from .worker import _dead_letter, _queue_row

    error = (
        f"first FSN load asked {attempts} times and fsn.filing still has no row for this company; missing: "
        + ", ".join(accessions)
    )
    with conn.transaction():
        row = conn.execute(
            """update ops.work_item set status = 'dead', error_class = %s, last_error = %s, attempts = %s,
                      finished_at = now(), updated_at = now()
               where cik = %s and status = 'blocked_on_ingest' and not dry_run returning id""",
            (FIRST_LOAD_FAILED, error[:4000], attempts, cik),
        ).fetchone()
        if row is None:
            return  # already dead-lettered, or no waiting item
        _dead_letter(conn, row[0], cik, 1, FIRST_LOAD_FAILED, error, attempts)
    _queue_row(conn, row[0], cik, 1, FIRST_LOAD_FAILED, error)


SERVED_POPULATION = 5000


def rule_changes(
    conn: psycopg.Connection, members, base: str, head: str, root: Path = ROOT
) -> dict[str, int]:
    """rule_version events for the companies whose resolver rows changed between two git shas (read-only git)."""
    out = subprocess.run(
        [
            sys.executable,
            "-I",
            "scripts/ci/top100_changed.py",
            "companies",
            base,
            head,
            # the script's default cap is the flow matrix's limit (256). The planner only queues items, and this producer
            # raising killed the whole plan: 2026-12-25, 277 changed companies, every full plan from 14:46 on stopped
            # before the sweep, so no dead letter was re-queued
            "--max",
            str(sys.maxsize),
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if out.returncode not in (0,):
        raise RuntimeError(
            f"top100_changed.py exit {out.returncode}: {out.stderr.strip()[:300]}"
        )
    ids = {int(x) for x in out.stdout.strip().split(",") if x}
    if (
        len(ids) > SERVED_POPULATION
    ):  # a warning only: it points at a wrong diff base, and the events are still planned
        print(
            f"WARNING rule_changes: {len(ids)} changed companies exceeds the served population {SERVED_POPULATION}",
            file=sys.stderr,
        )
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
    hold = planner.reprove_hold()
    selectorless = {rid for rid, r in rules.RULES.items() if r.applies is None}
    new = 0
    with conn.transaction():
        for rid, v in cur.items():
            if planner.is_held(rid, v, hold):
                continue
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
DISPLAY_LAG_CHUNK = 250
# one probe per company in chunks: a single DISTINCT over 5,000 companies read the whole 944 MB table and hit the
# statement timeout (2026-12-25). Migration 0153 adds the partial index that makes each probe index-only.
DISPLAY_LAG_SQL = """select c.id from unnest(%s::bigint[]) as c(id) cross join lateral
   (select 1 from analytics.cell_display_state s
    where s.company_id = c.id and s.display = 'SHOWN_VALUE' and s.badge is null limit 1) hit"""
BADGE_COLUMN_SQL = """select 1 from information_schema.columns
   where table_schema = 'analytics' and table_name = 'cell_display_state' and column_name = 'badge'"""


def display_contract_lag(
    conn: psycopg.Connection, members, *, chunk: int = DISPLAY_LAG_CHUNK
) -> int:
    """One proof-only (stage 4) rule_version event per cohort company holding a SHOWN_VALUE row without a badge. Stage 4's
    display refresh rewrites the company's rows (delete then insert): a badge on every SHOWN cell, or the cell demoted to
    OPEN with an exceptions-queue row. Nothing to do (0) before migration 0140 adds the badge column."""
    if not conn.execute(BADGE_COLUMN_SQL).fetchone():
        return 0
    by_id = {m.company_id: m for m in members}
    ids = sorted(by_id)
    lag = []
    for i in range(0, len(ids), chunk):
        lag += _read_capped(
            conn, DISPLAY_LAG_SQL, (ids[i : i + chunk],), DISPLAY_LAG_TIMEOUT_MS
        )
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


# Served data built under an older resolver or template (2026-12-22). The sweep compares detector, resolver rows and filings;
# the plan reacts to new filings, rank entries and rule-file diffs. Nothing compared what canonical_fact HOLDS with what the
# company's current resolver file and template say it should hold, so a company whose stage 3 last wrote under an older
# template, a silently failed tagmap-plan (a46353d6a: PCAR "done" 2026-12-09 with no canonical_fact row) or an older loader
# was never re-resolved. This producer re-plans stage 3 for them, highest rank first, `cap` new events per plan run.
STALE_RESOLVE_CAP = 150
# Time-budgeted, not a full pass: on a busy DB one company's cold heap reads cost ~2 s (2026-12-25), so 500-company chunks
# under a 300 s cap ran the producer for ~40 minutes and then dropped every event (run 51801945964). Now small chunks are
# checked and their events emitted chunk by chunk until the budget is spent. Each checked company is stamped, and a run takes
# the never-checked and then the oldest-checked first, so N candidates are all reached within ceil(N / chunk) runs even when
# a run finishes only one chunk ("checked" of "candidates" in the plan JSON).
STALE_RESOLVE_CHUNK = 25
STALE_RESOLVE_TIMEOUT_MS = 90_000
STALE_RESOLVE_BUDGET_S = 240.0
# The stamp is one ops.pipeline_event row per company (occurred_at = last checked), stored already planned so the planner
# never takes it: the same pattern as proof/marker.py, and no new table.
STALE_CHECKED_SOURCE = "stale_resolve.checked"
STALE_CHECKED_SQL = f"""insert into ops.pipeline_event
     (cik, cause, versions, versions_hash, source, planned_at, plan_outcome)
   select c, 'rule_version', v, encode(sha256(convert_to(v::text, 'UTF8')), 'hex'), '{STALE_CHECKED_SOURCE}', now(),
          'no_companies'
   from unnest(%s::text[]) as c, (select '{{"stale_checked": true}}'::jsonb as v) x
   on conflict (cik, cause, versions_hash) do update set occurred_at = now()"""
SERVING_DECISIONS = frozenset({"mapped", "component_sum", "derived_not_printed"})
DATA_WINDOW_START = "2015-01-01"  # invariant I11: the loader writes nothing earlier, so an earlier-only value is not a gap
TEMPLATE_SQL = """select company_id, max(template_version), array_agg(distinct data_point) from analytics.company_data_point_template
   where in_template and company_id = any(%s) group by company_id"""
# one index probe per (company, concept) on canonical_fact's (company_id, canonical_concept_id, period_id) key (the lateral
# LIMIT 1 forces it): ~27 s per 500 companies. A group-by, or a plain EXISTS (planned as a seq scan and sort of all ~8M rows),
# took 200-370 s for 1,000 companies (2026-12-22).
CONCEPTS_SQL = """select c.id, cc.name from unnest(%s::bigint[]) as c(id) cross join analytics.canonical_concept cc
   cross join lateral (select 1 from analytics.canonical_fact f
                       where f.company_id = c.id and f.canonical_concept_id = cc.id limit 1) hit"""
RANK_BANDS = (100, 250, 500, 1000, 2000, 5000)


def rank_band(rank: int) -> str:
    lo = 1
    for hi in RANK_BANDS:
        if rank <= hi:
            return f"{lo}-{hi}"
        lo = hi + 1
    return f"{lo}+"


# canonical_concept names a template data point is written under: the same list as mapper/company_tag_map_plan._candidates
# (a parity test pins it). Not imported from there: that module loads common.config, whose Settings require env vars the
# plan job does not set, so the import failed the whole plan step (run 51745958010, 2026-12-25).
CONCEPT_ALIASES = {
    "revenue": ["revenue_sanity_resolved"],
    "revenue_sanity": ["revenue_sanity_resolved"],
}


def concept_candidates(dp: str) -> list[str]:
    return [dp, dp + "_resolved", *CONCEPT_ALIASES.get(dp, [])]


def resolver_served_points(ticker: str, root: Path = ROOT) -> set[str]:
    """Data points the company's current resolver file serves a value for, inside the data window (decision in
    SERVING_DECISIONS, value non-empty, period_end >= DATA_WINDOW_START). Empty when the file is absent."""
    import csv

    p = handoff.ensure(root / f"data-team/tags/line_map/resolver/{ticker}.csv")
    if not p.is_file():
        return set()
    with p.open(newline="", encoding="utf-8") as fh:
        return {
            r["data_point"]
            for r in csv.DictReader(fh)
            if r.get("decision") in SERVING_DECISIONS
            and (r.get("value") or "").strip()
            and (r.get("period_end") or "") >= DATA_WINDOW_START
        }


END_TOLERANCE_DAYS = 7  # a resolver period_end vs canonical period end_date: the FSN month-end rounding of a 52/53-week year
# lateral + offset 0 force one index range scan per company and one pkey probe per period: with `f.company_id = any(500 ids)`
# the planner read the whole (family, company_id) index and hash-joined all FY periods, once per chunk (2026-12-25)
VALUE_DRIFT_SQL = """select x.id, c.name, p.end_date, f.value, f.family
   from unnest(%s::bigint[]) as x(id)
   cross join lateral (select canonical_concept_id, period_id, value, family from analytics.canonical_fact
                       where company_id = x.id offset 0) f
   join analytics.canonical_concept c on c.id = f.canonical_concept_id and c.name = any(%s)
   cross join lateral (select end_date from core.period
                       where id = f.period_id and fiscal_period = 'FY' and end_date >= %s offset 0) p"""


# canonical_fact families whose proof reads the CURRENT resolver row's own evidence (quote and locator), by resolver flag
# (mapper/structural_loader.STATED_FLAGS; not imported for the same settings reason as CONCEPT_ALIASES, a parity test pins it)
STATED_KINDS = ("stated_zero", "text_stated")


def _stated_kind(decision: str, flags: str) -> str:
    fl = {f.strip() for f in flags.replace(",", ";").split(";")}
    return next((k for k in STATED_KINDS if decision == "mapped" and k in fl), "")


def resolver_source_kinds(
    ticker: str, root: Path = ROOT
) -> list[tuple[str, date, str]]:
    """(data_point, period_end, stated kind or "") of every value row of the current resolver file, FY and instant rows
    inside the data window."""
    import csv

    p = handoff.ensure(root / f"data-team/tags/line_map/resolver/{ticker}.csv")
    if not p.is_file():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [
            (
                r["data_point"],
                date.fromisoformat(r["period_end"]),
                _stated_kind(r.get("decision") or "", r.get("flags") or ""),
            )
            for r in csv.DictReader(fh)
            if (r.get("grain") or "FY") in ("FY", "A", "I")
            and (r.get("period_end") or "") >= DATA_WINDOW_START
            and r.get("decision") in SERVING_DECISIONS
            and (r.get("value") or "").strip()
        ]


def kind_drift(served: dict[str, list[tuple]], rows, template: set[str]) -> list[str]:
    """Cells stored under a stated source kind (family company_tag_map:text_stated / :stated_zero) that the current
    resolver file now sources another way, "dp@end": the number can be unchanged (BMY accounts_receivable 2015-2025:
    text_stated -> note fact), so value_drift never sees it, while the proof looks for a stated row that is gone.
    `served`: data_point -> [(period end, value, family)]."""
    out = set()
    for dp, end, kind in rows:
        if dp not in template:
            continue
        stored = {
            f.partition(":")[2]
            for e, _v, f in served.get(dp, ())
            if abs((e - end).days) <= END_TOLERANCE_DAYS and f
        }
        if any(k in STATED_KINDS and k != kind for k in stored):
            out.add(f"{dp}@{end}")
    return sorted(out)


def resolver_fy_rows(
    ticker: str, root: Path = ROOT
) -> list[tuple[str, date, str, str]]:
    """(data_point, period_end, decision, value) of the company's current resolver file, FY rows inside the data window."""
    import csv

    p = handoff.ensure(root / f"data-team/tags/line_map/resolver/{ticker}.csv")
    if not p.is_file():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [
            (
                r["data_point"],
                date.fromisoformat(r["period_end"]),
                r.get("decision") or "",
                (r.get("value") or "").strip(),
            )
            for r in csv.DictReader(fh)
            if (r.get("grain") or "FY") in ("FY", "A")
            and (r.get("period_end") or "") >= DATA_WINDOW_START
        ]


def value_drift(
    served: dict[str, list[tuple[date, Decimal]]], rows, template: set[str]
) -> list[str]:
    """Cells where canonical_fact holds an OLDER serving than the current resolver file says (stage 3 has not re-run since):
    "dp@end" for (a) a serving row whose value differs from the stored value of the same period (LRCX weighted_basic_shares:
    the resolver re-based x10, canonical_fact kept the as-printed count) and (b) a `combined` row (the line is the company's
    own, no value) while a value is still stored (GM depreciation_amortization, CTAS cost_of_revenue). A cell with no stored
    value is the `missing` check's business. `served`: data_point -> [(period end, value)] under every concept-name candidate."""
    out = set()
    for dp, end, decision, value in rows:
        if dp not in template:
            continue
        stored = [
            v
            for e, v, *_ in served.get(dp, ())
            if abs((e - end).days) <= END_TOLERANCE_DAYS
        ]
        if not stored:
            continue
        if decision in SERVING_DECISIONS and value:
            if all(Decimal(value) != v for v in stored):
                out.add(f"{dp}@{end}")
        elif decision == "combined":
            out.add(f"{dp}@{end}")
    return sorted(out)


def stale_resolves(
    conn: psycopg.Connection,
    members,
    root: Path = ROOT,
    *,
    cap: int = STALE_RESOLVE_CAP,
    chunk: int = STALE_RESOLVE_CHUNK,
    timeout_ms: int = STALE_RESOLVE_TIMEOUT_MS,
    budget_s: float = STALE_RESOLVE_BUDGET_S,
) -> dict[str, Any]:
    """One stage-3 rule_version event per SERVED cohort company whose canonical_fact lacks a data point that is both in its
    current template (analytics.company_data_point_template, in_template) and served by its current resolver file, or holds
    an older value (value_drift) or a stated source kind the file no longer has (kind_drift). Members with a queued or running item or an open dead letter are left alone (that item or
    its owner comes first). The event is keyed on (template version, resolver rows sha, the missing data points), so a
    re-resolve that cannot close a gap with the same inputs is never planned again; a new resolver file, template or gap
    re-opens it. At most `cap` NEW events per call, about `budget_s` seconds of checking: chunks of the never-checked, then
    oldest-checked companies (rank order among equals), events emitted and companies stamped per chunk. A cancelled chunk is
    retried smaller; a single company cancelled twice stops the sweep with "error", and it goes to the back of the queue so
    it cannot block the others. A lagging company left out by `cap` is not stamped. Returns {"stale", "events",
    "missing_points", "by_rank", "checked", "candidates"}; stale counts the lagging members among the checked."""
    from .versions import resolver_rows_sha

    out: dict[str, Any] = {"stale": 0, "events": 0, "missing_points": 0, "by_rank": {}}
    if any(
        conn.execute("select to_regclass(%s)", (t,)).fetchone()[0] is None
        for t in (
            "analytics.company_data_point_template",
            "analytics.canonical_fact",
            "analytics.canonical_concept",
        )
    ):
        return out  # a bare database: nothing served to compare
    deadline = time.monotonic() + budget_s
    served = {r[0] for r in conn.execute("select cik from ops.company_served_version")}
    busy = {
        r[0]
        for r in conn.execute(
            """select cik from ops.work_dead_letter where resolved_at is null
               union select cik from ops.work_item where not dry_run
                 and status in ('pending','retry_wait','running','blocked_on_ingest','blocked_on_resolver')"""
        )
    }
    cands = sorted(
        (
            m
            for m in members
            if m.cik in served
            and m.cik not in busy
            and m.ticker.strip()
            and handoff.exists(
                root / f"data-team/tags/line_map/resolver/{m.ticker}.csv"
            )
        ),
        key=lambda m: m.rank,
    )
    last = dict(
        conn.execute(
            "select cik, occurred_at from ops.pipeline_event where source = %s",
            (STALE_CHECKED_SOURCE,),
        ).fetchall()
    )
    cands.sort(
        key=lambda m: (m.cik in last, last[m.cik].timestamp() if m.cik in last else 0.0)
    )
    drift = _has_values(conn)
    stale, new, points, changed_cells, checked = 0, 0, 0, 0, 0
    by_rank: dict[str, int] = {}
    pos, size, attempt = 0, chunk, 1
    while pos < len(cands):
        if checked and time.monotonic() >= deadline:
            break
        part = cands[pos : pos + size]
        try:
            tmpl, have, stored = _stale_inputs(
                conn, [m.company_id for m in part], drift, timeout_ms
            )
        except psycopg.errors.QueryCanceled as e:
            print(
                f"WARNING stale_resolve chunk of {len(part)} cancelled: {e}",
                file=sys.stderr,
            )
            if len(part) > 1:
                size = max(1, len(part) // 5)
                continue
            if attempt == 1:
                attempt = 2
                continue
            _stamp_checked(
                conn, [part[0].cik]
            )  # to the back: never the head of every run
            out["error"] = f"QueryCanceled: {e}"[:300]
            print(
                f"::error title=stale_resolve incomplete::{part[0].ticker} cancelled twice after {checked} of "
                f"{len(cands)} companies",
                file=sys.stderr,
            )
            break
        pos, attempt = pos + len(part), 1
        done: list[str] = []
        for m in part:
            checked += 1
            if m.company_id not in tmpl:
                done.append(m.cik)
                continue  # no template: seed_templates' job, not a re-resolve
            tv, dps = tmpl[m.company_id]
            names = have.get(m.company_id, set())
            want = set(dps) & resolver_served_points(m.ticker, root)
            missing = sorted(
                d for d in want if not any(c in names for c in concept_candidates(d))
            )
            changed: list[str] = []
            if drift:
                mine = stored.get(m.company_id, {})
                changed = sorted(
                    set(value_drift(mine, resolver_fy_rows(m.ticker, root), set(dps)))
                    | set(
                        kind_drift(
                            mine, resolver_source_kinds(m.ticker, root), set(dps)
                        )
                    )
                )
            if not missing and not changed:
                done.append(m.cik)
                continue
            changed_cells += len(changed)
            stale += 1
            points += len(missing)
            band = rank_band(m.rank)
            by_rank[band] = by_rank.get(band, 0) + 1
            if new >= cap:
                continue  # not stamped: it stays at the front for the next run
            done.append(m.cik)
            with conn.transaction():
                new += emit_event(
                    conn,
                    cik=m.cik,
                    cause="rule_version",
                    versions={
                        "stale_resolve": {
                            "template": tv,
                            "resolver_rows": resolver_rows_sha(m.ticker, root),
                            "missing": missing,
                            **({"changed": changed} if changed else {}),
                        },
                        "from_stage": 3,
                    },
                    source="stale_resolve",
                )
        _stamp_checked(conn, done)
        if new >= cap:
            break
    out.update(
        stale=stale,
        events=new,
        missing_points=points,
        by_rank=by_rank,
        checked=checked,
        candidates=len(cands),
    )
    if changed_cells:
        out["changed_cells"] = changed_cells
    return out


def _stamp_checked(conn, ciks: list[str]) -> None:
    if ciks:
        with conn.transaction():
            conn.execute(STALE_CHECKED_SQL, (ciks,))


def _has_values(conn) -> bool:
    """False when the database has no value column / core.period (a bare test database): value drift is then not checked."""
    return bool(
        conn.execute("select to_regclass('core.period')").fetchone()[0] is not None
        and conn.execute(
            "select 1 from information_schema.columns where table_schema='analytics' and table_name='canonical_fact' "
            "and column_name='value'"
        ).fetchone()
    )


def _stale_inputs(conn, ids, drift: bool, timeout_ms: int):
    """For one chunk: template per company, concept names it holds in canonical_fact, and (drift) its stored FY values as
    company_id -> data_point -> [(period end, value, family)]."""
    tmpl: dict[int, tuple[str, list[str]]] = {}
    have: dict[int, set[str]] = {}
    for cid, tv, dps in _read_capped(conn, TEMPLATE_SQL, (ids,), timeout_ms):
        tmpl[cid] = (tv, dps)
    for cid, name in _read_capped(conn, CONCEPTS_SQL, (ids,), timeout_ms):
        have.setdefault(cid, set()).add(name)
    stored: dict[int, dict[str, list]] = {}
    if drift and tmpl:
        owner = {
            c: d for _, ds in tmpl.values() for d in ds for c in concept_candidates(d)
        }
        for cid, name, end, value, family in _read_capped(
            conn,
            VALUE_DRIFT_SQL,
            (ids, sorted(owner), DATA_WINDOW_START),
            timeout_ms,
        ):
            if value is not None:
                stored.setdefault(cid, {}).setdefault(owner[name], []).append(
                    (end, value, family)
                )
    return tmpl, have, stored


# Stale proof rows (2026-12-25). stale_resolves compares VALUES (canonical_fact vs the resolver file), so a cell whose served
# value is already right but whose stored analytics.cell_proof row is stale was never planned again (DASH FY2019 diluted
# EPS: proof -3.088 against served -15.44). A row is stale when (a) an older detector wrote it and the cell is still
# served (runner.purge_unserved keeps rows of unserved cells, which a stage 3 re-run never rewrites), (b) canonical_fact now
# serves another value than the one it judged, or (c) it quarantines the cell on a fsn.filing_check verdict that may be
# older than the current checker. fsn.filing_check carries no timestamp or checker version, so (c) is: the cited check no
# longer fails, or the row was judged before FILING_CHECK_REFRESHED, when stage 3 began re-running the current checker
# before the proof (483a4efcf).
FILING_CHECK_REFRESHED = "2026-12-21 17:29:00+00"
# The plan step is INCREMENTAL: the full read took 999 s for the top 1,000 (2026-12-25), and no column it could filter on is
# indexed (cell_proof.proved_at, canonical_fact.resolved_at) or exists (fsn.filing_check has no check time). So a run reads
# only the companies the pipeline wrote since its watermark: a finished stage 3/4 (ops.work_item_stage) or an applied mapper
# run (analytics.rule_run), oldest first, each company's proofs by idx_cell_proof_company. A writer that leaves no such row
# (a hand-run `fsn_store.checks --apply`) is seen only by `plan --stale-proofs-full`.
# A row-level watermark would need (not applied, no migration filed):
#   create index concurrently idx_cell_proof_proved_at on analytics.cell_proof (proved_at, company_id);
#   alter table fsn.filing_check add column checked_at timestamptz not null default now();
#   create index concurrently idx_filing_check_checked_at on fsn.filing_check (checked_at);
STALE_PROOF_CHUNK = 5  # companies per statement: ~45 s cold on a loaded database
STALE_PROOF_TIMEOUT_MS = 180_000
STALE_PROOF_BUDGET_S = 300  # of the plan job's 90 min; what is left stays behind the watermark for the next run
STALE_PROOF_FIRST_LOOKBACK = "24 hours"  # no watermark yet
STALE_PROOF_OVERLAP = "2 minutes"  # a row committed after a later-stamped one
STALE_PROOF_FULL_CHUNK = (
    1000  # one bitmap scan; 100-id statements (random reads) missed 300 s
)
STALE_PROOF_FULL_TIMEOUT_MS = 1_500_000
STATE_SOURCE = "stale_proof_watermark"  # one ops.pipeline_event row per rank set, born planned: the planner never reads it
CHANGED_STAGES_SQL = """select w.cik, s.finished_at as at from ops.work_item_stage s join ops.work_item w on w.id = s.work_item_id
   where s.stage in (3, 4) and not w.dry_run and s.finished_at > %(since)s"""
CHANGED_RUNS_SQL = """select u.cik, r.finished_at from analytics.rule_run r cross join lateral unnest(r.ciks) as u(cik)
   where r.mode = 'apply' and r.finished_at > %(since)s"""
# one query per chunk of companies, both sides read through their company index (a bitmap heap scan for a large id list)
# and hash-joined (a lateral probe per proof row did not finish 100 companies in 300 s on 2026-12-25); checks jsonb is read only for the quarantined rows,
# and the cited check is probed by key (LATERAL LIMIT 1; NOT EXISTS was planned as a scan of all 1.6M filing_check rows)
# No covering index (ruled 2026-12-26: nothing needs one, each run stays inside its caps without it);
# checks jsonb is fetched by primary key for the quarantined rows alone. No sequential scan either way (EXPLAIN ANALYZE,
# one company cold 2.5-3.4 s, ~2 s of it random reads of cell_proof heap pages; 35 ms cached).
STALE_PROOF_SQL = """with p as materialized (
    select id, company_id, data_point_name, period_grain, period_start, period_end, shown_value,
           detector_version <> %(detector)s as old_detector,
           case when verdict = 'DISAGREE' and reason_code = 'filer_arithmetic_fails' then proved_at end as quarantined_at
      from analytics.cell_proof
     where company_id = any(%(ids)s::bigint[]) and basis = 'latest' and rule_id = 'proof.cell_proof@1'
       and period_end >= %(floor)s
), served as materialized (
    select f.company_id, c.name, pr.start_date, pr.end_date, pr.period_type, array_agg(f.value) as served_values
      from analytics.canonical_fact f
      join analytics.canonical_concept c on c.id = f.canonical_concept_id
      join core.period pr on pr.id = f.period_id
     where f.company_id = any(%(ids)s::bigint[]) and f.value is not null and pr.end_date >= %(floor)s
     group by 1, 2, 3, 4, 5
), judged as (
    select p.company_id, p.data_point_name, p.period_grain, p.period_start, p.period_end, p.shown_value,
           p.old_detector and v.served_values is not null as old_detector,
           coalesce(p.shown_value <> all (v.served_values), false) as value_drift,
           -- no probe runs for a row judged before the cut, so it is stale whatever the stored check says now
           p.quarantined_at is not null and k.still_fails is null as old_check
      from p
      left join lateral (select true as still_fails
                           from analytics.cell_proof q
                           join fsn.filing f on f.accession = q.checks->'identity'->>'accession'
                           join fsn.filing_check fc on fc.filing_id = f.id
                          where p.quarantined_at >= %(refreshed)s::timestamptz and q.id = p.id
                            and fc.check_id = q.checks->'identity'->>'check_id' and fc.ddate = p.period_end and not fc.ok limit 1) k on true
      left join served v on v.company_id = p.company_id and v.name = p.data_point_name
           and v.start_date = p.period_start and v.end_date = p.period_end
           and v.period_type = case p.period_grain when 'I' then 'instant' else 'duration' end
)
select * from judged where old_detector or value_drift or old_check"""
STALE_PROOF_TABLES = (
    "analytics.cell_proof",
    "analytics.canonical_fact",
    "analytics.canonical_concept",
    "core.period",
    "fsn.filing_check",
)


def stale_proof_cells(
    conn: psycopg.Connection,
    ids: list[int],
    detector: str,
    *,
    chunk: int = STALE_PROOF_CHUNK,
    timeout_ms: int = STALE_PROOF_TIMEOUT_MS,
) -> dict[int, list[tuple]]:
    """company_id -> its stale proof rows (STALE_PROOF_SQL columns after company_id). Read-only."""
    out: dict[int, list[tuple]] = {}
    for i in range(0, len(ids), chunk):
        params = {
            "ids": ids[i : i + chunk],
            "detector": detector,
            "refreshed": FILING_CHECK_REFRESHED,
            "floor": DATA_WINDOW_START,
        }
        for cid, *cell in _read_capped(conn, STALE_PROOF_SQL, params, timeout_ms):
            out.setdefault(cid, []).append(tuple(cell))
    return out


def _stale_proof_candidates(conn: psycopg.Connection, members) -> list:
    """SERVED members with no queued or running item and no open dead letter, in rank order."""
    served = {r[0] for r in conn.execute("select cik from ops.company_served_version")}
    busy = {
        r[0]
        for r in conn.execute(
            """select cik from ops.work_dead_letter where resolved_at is null
               union select cik from ops.work_item where not dry_run
                 and status in ('pending','retry_wait','running','blocked_on_ingest','blocked_on_resolver')"""
        )
    }
    return sorted(
        (m for m in members if m.cik in served and m.cik not in busy),
        key=lambda m: m.rank,
    )


def _stale_proof_event(
    conn: psycopg.Connection, m, cells: list[tuple], det: str, out: dict[str, Any]
) -> None:
    """Count a company's stale cells and emit its stage-3 event (stage 3 re-runs the filing checks and re-serves before the
    proof), keyed on the detector version and the cells, so rows a re-run cannot replace are planned once."""
    out["stale"] += 1
    out["cells"] += len(cells)
    for i, key in enumerate(("old_detector", "value_drift", "old_check"), 5):
        out[key] += sum(1 for c in cells if c[i])
    sha = hashlib.sha256(repr(sorted(map(str, cells))).encode()).hexdigest()[:16]
    with conn.transaction():
        out["events"] += emit_event(
            conn,
            cik=m.cik,
            cause="rule_version",
            versions={
                "stale_proof": {"detector": det, "cells_sha": sha, "cells": len(cells)},
                "from_stage": 3,
            },
            source="stale_proof",
        )


def _stale_proof_out() -> dict[str, Any]:
    return dict.fromkeys(
        ("stale", "events", "cells", "old_detector", "value_drift", "old_check"), 0
    ) | {"scanned": 0, "unscanned": 0}


def _has_tables(conn: psycopg.Connection, tables) -> bool:
    return all(
        conn.execute("select to_regclass(%s)", (t,)).fetchone()[0] is not None
        for t in tables
    )


def read_watermark(conn: psycopg.Connection, scope: str) -> dict[str, Any] | None:
    row = conn.execute(
        "select versions from ops.pipeline_event where source = %s and versions->>'ranks' = %s order by id desc limit 1",
        (STATE_SOURCE, scope),
    ).fetchone()
    return row[0] if row else None


def write_watermark(
    conn: psycopg.Connection, scope: str, watermark: str, det: str
) -> None:
    versions = {"ranks": scope, "watermark": watermark, "detector": det}
    blob = json.dumps(versions, sort_keys=True)
    with conn.transaction():
        updated = conn.execute(
            """update ops.pipeline_event set versions = %s::jsonb, versions_hash = %s, occurred_at = now()
               where source = %s and versions->>'ranks' = %s""",
            (blob, versions_hash(versions), STATE_SOURCE, scope),
        ).rowcount
        if not updated:
            conn.execute(
                """insert into ops.pipeline_event (cik, cause, versions, versions_hash, source, planned_at, plan_outcome)
                   values ('*', 'rule_version', %s::jsonb, %s, %s, now(), 'no_companies')""",
                (blob, versions_hash(versions), STATE_SOURCE),
            )


def stale_proofs(
    conn: psycopg.Connection,
    members,
    root: Path = ROOT,
    *,
    scope: str = "",
    cap: int = STALE_RESOLVE_CAP,
    chunk: int = STALE_PROOF_CHUNK,
    timeout_ms: int = STALE_PROOF_TIMEOUT_MS,
    budget_s: float = STALE_PROOF_BUDGET_S,
    write: bool = True,
) -> dict[str, Any]:
    """The plan step's run: the stale proof rows of the companies written since this rank set's watermark, oldest change
    first, until the cap of NEW events or `budget_s`. The watermark moves past a company only once it is handled (planned,
    clean, busy or outside the set; a busy one comes back when its item finishes) and is saved after every chunk, so a
    timeout loses one chunk. write=False (dry run) leaves it where it is. A detector bump needs no full read: the sweep
    re-runs every company and each comes back here. "unscanned" companies are picked up by the next run."""
    from .versions import detector_version

    out = _stale_proof_out()
    if not _has_tables(conn, (*STALE_PROOF_TABLES, "ops.work_item_stage")):
        return out  # a bare database: no proofs to compare
    det = detector_version(root)
    state = read_watermark(conn, scope) or {}
    now = conn.execute("select clock_timestamp()::text").fetchone()[0]
    since = conn.execute(
        "select coalesce(%s::timestamptz - %s::interval, %s::timestamptz - %s::interval)::text",
        (state.get("watermark"), STALE_PROOF_OVERLAP, now, STALE_PROOF_FIRST_LOOKBACK),
    ).fetchone()[0]
    src = CHANGED_STAGES_SQL
    if _has_tables(conn, ("analytics.rule_run",)):
        src += " union all " + CHANGED_RUNS_SQL
    changed = _read_capped(
        conn,
        f"select cik, max(at)::text from ({src}) x group by cik order by max(at), cik",
        {"since": since},
        timeout_ms,
    )
    cands = {m.cik: m for m in _stale_proof_candidates(conn, members)}
    todo = [(cands.get(cik), at) for cik, at in changed]
    started, done = time.monotonic(), 0
    mark = state.get("watermark") or since
    while done < len(todo):
        if out["events"] >= cap or time.monotonic() - started >= budget_s:
            break
        batch: list[Any] = []
        end = done
        while end < len(todo) and len(batch) < chunk:
            if todo[end][0] is not None:
                batch.append(todo[end][0])
            end += 1
        cells = stale_proof_cells(
            conn,
            [m.company_id for m in batch],
            det,
            chunk=chunk,
            timeout_ms=timeout_ms,
        )
        for m, at in todo[done:end]:
            if m is not None and m.company_id in cells:
                if out["events"] >= cap:
                    break
                _stale_proof_event(conn, m, cells[m.company_id], det, out)
            done, mark = done + 1, at
            out["scanned"] += m is not None
        if write:
            write_watermark(conn, scope, mark, det)
    out["unscanned"] = sum(m is not None for m, _ in todo[done:])
    if write:
        write_watermark(conn, scope, now if done == len(todo) else mark, det)
    out["since"] = since
    return out


def stale_proofs_full(
    conn: psycopg.Connection,
    members,
    root: Path = ROOT,
    *,
    scope: str = "",
    chunk: int = STALE_PROOF_FULL_CHUNK,
    timeout_ms: int = STALE_PROOF_FULL_TIMEOUT_MS,
    write: bool = True,
) -> dict[str, Any]:
    """The one-off seed (`plan --stale-proofs-full`, for a quiet database; never part of a plan run): every candidate's
    proofs, one event per stale company with no cap, and the watermark set to the start of the read."""
    from .versions import detector_version

    out = _stale_proof_out()
    if not _has_tables(conn, STALE_PROOF_TABLES):
        return out
    det = detector_version(root)
    now = conn.execute("select clock_timestamp()::text").fetchone()[0]
    cands = _stale_proof_candidates(conn, members)
    cells = stale_proof_cells(
        conn, [m.company_id for m in cands], det, chunk=chunk, timeout_ms=timeout_ms
    )
    for m in cands:
        if m.company_id in cells:
            _stale_proof_event(conn, m, cells[m.company_id], det, out)
    out["scanned"] = len(cands)
    if write:
        write_watermark(conn, scope, now, det)
    return out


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
        and not handoff.exists(
            root / f"data-team/tags/line_map/resolver/{m.ticker}.csv"
        )
    ]


def resolver_behind(conn: psycopg.Connection, members, root: Path = ROOT) -> list:
    """Cohort members whose resolver file must be resolved again: first those whose filings changed owner
    (ownership.moved: the file cites a filing that is no longer the company's, or now owns one that left another), then
    those built under an older rules release than the current one, each in rank order. They join the resolver batch after
    the companies with no file, so a rule release reaches every company. The refresh records each company it ran
    (versions.record_checked), which takes it off the rules list until the next release. Same annual-filing condition as
    resolver_missing (the extract reads annual filings only)."""
    from .versions import behind_rules

    tickers = {m.ticker for m in members if m.ticker.strip()}
    behind = behind_rules(tickers, root)
    resolver = root / "data-team/tags/line_map/resolver"
    files = {
        m.ticker: (m.cik, path)
        for m in members
        if m.ticker in tickers
        and (path := handoff.ensure(resolver / f"{m.ticker}.csv")).is_file()
    }
    moved = set(ownership.moved(ownership.load(conn), files)) if files else set()
    have_fsn = annual_ciks(conn, [m.cik for m in members if m.ticker in behind | moved])
    return [
        m
        for m in sorted(members, key=lambda m: (m.ticker not in moved, m.rank))
        if m.ticker in behind | moved and m.cik in have_fsn
    ]


RESOLVER_QUEUE_CAP = 3000  # tickers handed to resolver-data-refresh as its drain queue (~6 chars each, one dispatch input)


def resolver_dispatch(
    miss,
    batch: int,
    cap: int = RESOLVER_QUEUE_CAP,
    waiting: frozenset[str] = frozenset(),
    refused: dict[str, dict] | None = None,
) -> tuple[str, str]:
    """(first batch, the rest) of resolver_missing's rank-ordered list, as comma lists: resolver-data-refresh runs the batch and
    then dispatches itself for the next one from the rest (the backlog drain, 2026-12-06), so the backlog no longer waits one
    orchestrator run per batch. Companies whose work items already wait in blocked_on_resolver (`waiting`, ciks) go first,
    rank order kept within each group. Companies the refresh gate refused (`refused`, refusals.entries) go behind all others,
    in smaller batches, and drop out after refusals.MAX_REFUSALS. The rest is capped at `cap` tickers; whatever is past it
    waits for the next plan."""
    tickers = [m.ticker for m in sorted(miss, key=lambda m: m.cik not in waiting)]
    first, rest = refusals.split(tickers, batch, refused or {})
    return ",".join(first), ",".join(rest[:cap])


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
        if handoff.exists(root / f"data-team/tags/line_map/resolver/{m.ticker}.csv")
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
