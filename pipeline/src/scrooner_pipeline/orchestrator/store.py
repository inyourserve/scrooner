"""Shared constants, hashing and small SQL helpers for the orchestrator (tables: migration 0136)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import psycopg

# PIPELINE.md stage numbers. A worker runs them in this order: stage 5 (certify request) is last.
STAGE_NAMES = {
    1: "ingest",
    2: "know",
    3: "resolve",
    4: "prove",
    5: "certify_request",
    6: "serve",
}
STAGE_ORDER = (1, 2, 3, 4, 6, 5)

CAUSES = ("new_filing", "rule_version", "rank_change", "template_change")
# where a cause enters the chain unless the event's versions carry an explicit "from_stage"
# (stages 3 and 4 run as one flow command, scripts/top100_flow.sh, so a template change enters at 3 too)
DEFAULT_FROM_STAGE = {
    "new_filing": 1,
    "rank_change": 3,
    "rule_version": 3,
    "template_change": 3,
}

# The resolver reads ANNUAL filings only (data-team/tags/line_map/tools/extract*.sql: form in ('10-K','20-F','40-F') and
# period >= '2014-06-01'). A company whose fsn rows are all 10-Qs can never get a resolver/<TICKER>.csv: on 2026-12-20, 121
# such companies sat in blocked_on_resolver, went first in every resolver-data-refresh batch, and every batch since 12-09
# failed ("no filings extracted"), stopping the backlog drain. Stage 3+ therefore waits for its first annual filing.
ANNUAL_FORMS = ("10-K", "20-F", "40-F")
ANNUAL_SINCE = "2014-06-01"
NO_ANNUAL = (
    "no annual filing (10-K/20-F/40-F, period >= 2014-06-01) in fsn.filing yet: the resolver reads annual filings only; "
    "the item is released when one is loaded"
)


def annual_ciks(conn: psycopg.Connection, ciks: list[str] | None = None) -> set[str]:
    """ciks with at least one annual fsn filing the resolver can read (all of them, or only those of `ciks`): under the
    company's own CIK outside its 'exclude' windows, or under a predecessor CIK inside its window. The membership rule of
    common/company_filings.py (the extract's), so a successor registrant with no 10-K of its own is not waiting for one
    (XOM, 2026-12-26: ExxonMobil Holdings 0002115436, annual filings under 0000034088)."""
    if conn.execute("select to_regclass('fsn.filing')").fetchone()[0] is None:
        return set(ciks or [])  # a bare test database: no ingest gate
    params: dict = {"forms": list(ANNUAL_FORMS), "since": ANNUAL_SINCE}
    annual = "f.form = any(%(forms)s) and f.period >= %(since)s::date"
    history = (
        conn.execute("select to_regclass('core.company_history_source')").fetchone()[0]
        is not None
    )
    own = predecessor = ""
    if ciks is not None:
        own, predecessor = " and f.cik = any(%(ciks)s)", " and co.cik = any(%(ciks)s)"
        params["ciks"] = list(ciks)
    sql = f"select distinct f.cik from fsn.filing f where {annual}{own}"
    if history:
        sql += """ and not exists (select 1 from core.company co
                     join core.company_history_source x on x.company_id = co.id and x.relation = 'exclude'
                     where co.cik = f.cik and f.period between x.valid_from and x.valid_to)"""
        sql += f"""
          union
          select co.cik from core.company co
          join core.company_history_source h on h.company_id = co.id and h.relation = 'predecessor'
          join fsn.filing f on f.cik = h.source_cik and f.period between h.valid_from and h.valid_to
          where {annual}{predecessor}"""
    return {r[0] for r in conn.execute(sql, params)}


MAX_ATTEMPTS = 3  # failures per work item before it is dead-lettered (PIPELINE.md "Failure handling")
# dead-letter classes that say nothing about the company's data (pooler drop, timeout, crashed runner): the item may be retried
INFRA_ERROR_CLASSES = ("transient", "db_transient", "lease_expired")
# the sweep re-queues an infrastructure dead letter this many times since the company's last clean run (each new item has
# MAX_ATTEMPTS attempts), and not before it has aged: an outage that killed the item must not also burn its re-queues
MAX_REQUEUES = 2
REQUEUE_AFTER_S = 6 * 3600


# the company itself is the reason: nothing failed (migration 0155 gives these their own status)
REFUSAL_CLASSES = ("cohort_excluded", "cohort_no_ticker")


def closed_status(conn: psycopg.Connection, want: str) -> str:
    """`want` ('refused' | 'superseded') once ops.work_item's status check admits it (migration 0155), else 'dead', the
    only closed-without-done status before it."""
    admitted = conn.execute(
        "select 1 from pg_constraint where conrelid = 'ops.work_item'::regclass and contype = 'c' "
        "and pg_get_constraintdef(oid) like %s",
        (f"%'{want}'%",),
    ).fetchone()
    return want if admitted else "dead"


def versions_hash(versions: dict[str, Any]) -> str:
    """sha256 of the canonical JSON (sorted keys, compact), the idempotency half of (cik, cause, versions)."""
    blob = json.dumps(versions, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def emit_event(
    conn: psycopg.Connection,
    *,
    cik: str,
    cause: str,
    versions: dict[str, Any],
    source: str,
) -> bool:
    """Record one trigger. Returns True when the row is new, False when an identical (cik, cause, versions) exists."""
    if cause not in CAUSES:
        raise ValueError(f"unknown cause {cause!r}")
    cur = conn.execute(
        """insert into ops.pipeline_event (cik, cause, versions, versions_hash, source)
           values (%s, %s, %s::jsonb, %s, %s)
           on conflict (cik, cause, versions_hash) do nothing returning id""",
        (
            cik,
            cause,
            json.dumps(versions, sort_keys=True, default=str),
            versions_hash(versions),
            source,
        ),
    )
    return cur.fetchone() is not None


def stage_index(stage: int) -> int:
    return STAGE_ORDER.index(stage)
