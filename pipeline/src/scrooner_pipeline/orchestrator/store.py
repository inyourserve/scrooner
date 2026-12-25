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
ANNUAL_EXISTS = "exists (select 1 from fsn.filing f where f.cik = {cik} and f.form = any(%s) and f.period >= %s::date)"
NO_ANNUAL = (
    "no annual filing (10-K/20-F/40-F, period >= 2014-06-01) in fsn.filing yet: the resolver reads annual filings only; "
    "the item is released when one is loaded"
)


def annual_ciks(conn: psycopg.Connection, ciks: list[str] | None = None) -> set[str]:
    """ciks with at least one annual fsn filing the resolver can read (all of them, or only those of `ciks`)."""
    if conn.execute("select to_regclass('fsn.filing')").fetchone()[0] is None:
        return set(ciks or [])  # a bare test database: no ingest gate
    sql = "select distinct cik from fsn.filing where form = any(%s) and period >= %s::date"
    params: tuple = (list(ANNUAL_FORMS), ANNUAL_SINCE)
    if ciks is not None:
        sql += " and cik = any(%s)"
        params += (list(ciks),)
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
