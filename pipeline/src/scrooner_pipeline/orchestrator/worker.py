"""Worker (PIPELINE.md section 3): one company at a time, per-stage checkpoints, bounded retries, dead letters.

A worker claims a work item (skip locked, a lease), runs its stages in STAGE_ORDER from the item's `from_stage`, and
writes one ops.work_item_stage row per finished stage in the same transaction that extends the lease, so a crash
resumes at the first unfinished stage (a stage already checkpointed done/skipped is never run again). Stage 5 is last
and only FILES a certify request; this module never records a verdict, a registry row or a certificate.

Failures: a Transient error (SEC 5xx, pooler drop, statement timeout ...) puts the item in retry_wait with exponential
backoff; after MAX_ATTEMPTS failures, or on the first Permanent error, the item is dead: an ops.work_dead_letter row
(owner data_engineer) and an ops.exception_queue DEAD_LETTER row. A dead company never blocks another one: the claim
skips it (an infrastructure dead letter only until a newer item is planned: DEAD_LETTER_OPEN). When a later run of the same company finishes clean, its open dead letter is resolved ("rerun passes").

Shards are company-disjoint (cik modulo the shard count) and `ingest_only` workers (the single SEC-limited process)
take only items still waiting for stage 1.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from .store import (
    INFRA_ERROR_CLASSES,
    MAX_ATTEMPTS,
    REFUSAL_CLASSES,
    STAGE_NAMES,
    STAGE_ORDER,
    closed_status,
    stage_index,
)

# a stage (the flow of a large company, JPM about 50 minutes) can run longer than a short lease; another worker's reap_expired then
# re-queued an item that was still running (MS, 2026-11-29). A crashed worker's item waits this long; workflow jobs time out at 6 h.
LEASE_SECONDS = 3 * 3600
BACKOFF_BASE_SECONDS = 60


def has_flag(versions: Any, flag: str) -> bool:
    """True when any event merged into the item carries {flag: true}."""
    if isinstance(versions, dict):
        return versions.get(flag) is True or any(
            has_flag(v, flag) for v in versions.values()
        )
    if isinstance(versions, list):
        return any(has_flag(v, flag) for v in versions)
    return False


def is_proof_only(versions: Any) -> bool:
    """True when any event merged into the item says {"proof_only": true}: a stage-4-only job (re-prove), which never
    runs the loader/flow, never writes served values and never touches served versions or dead letters."""
    if isinstance(versions, dict):
        return versions.get("proof_only") is True or any(
            is_proof_only(v) for v in versions.values()
        )
    if isinstance(versions, list):
        return any(is_proof_only(v) for v in versions)
    return False


class LeaseLost(Exception):
    """This worker no longer owns the item (its lease expired and another worker reaped or re-claimed it): write nothing."""


class StageError(Exception):
    error_class = "error"

    def __init__(
        self, message: str, error_class: str | None = None, stage: int | None = None
    ):
        super().__init__(message)
        if error_class:
            self.error_class = error_class
        self.stage = stage


class Transient(StageError):
    """Retry later (up to MAX_ATTEMPTS): the same input may pass."""

    error_class = "transient"


class Permanent(StageError):
    """Dead-letter at once: retrying the same input cannot help."""

    error_class = "permanent"


class Blocked(StageError):
    """The item cannot run yet and no retry would help: it waits in `status` (blocked_on_ingest | blocked_on_resolver).
    Not a failure: no attempt is counted, no dead letter is written; the planner releases it when its input exists."""

    error_class = "blocked"

    def __init__(self, message: str, status: str = "blocked_on_resolver"):
        super().__init__(message, status)
        self.status = status


@dataclass
class StageResult:
    status: str = "done"  # done | skipped
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class Item:
    id: int
    cik: str
    from_stage: int
    causes: list[str]
    versions: dict[str, Any]
    dry_run: bool
    attempts: int
    locked_by: str | None = (
        None  # the worker that claimed it; every later write requires it still to hold the item
    )


class Runner(Protocol):
    def run(self, stage: int, item: Item) -> StageResult: ...


CLAIM = """
with c as (
    select w.id from ops.work_item w
    where w.status in ('pending', 'retry_wait') and w.next_attempt_at <= now()
      and w.dry_run = %(dry)s
      and mod(w.cik::bigint, %(n)s) = %(i)s
      and {dead_letter_open}
      and not exists (select 1 from ops.work_item r where r.cik = w.cik and r.status = 'running')
      and ({stage_filter})
      and ((w.versions::text like %(pat)s) = %(proof)s)
      and (%(ciks)s::text[] is null or w.cik = any(%(ciks)s::text[]))
    order by w.id limit 1 for update skip locked)
update ops.work_item w set status = 'running', locked_by = %(who)s, updated_at = now(),
       lease_expires_at = now() + make_interval(secs => %(lease)s)
from c where w.id = c.id
returning w.id, w.cik, w.from_stage, w.causes, w.versions, w.dry_run, w.attempts, w.locked_by
"""
# An open dead letter blocks its company until its owner resolves it, EXCEPT an infrastructure one (transient error or
# expired lease, nothing wrong with the company's data) against an item planned AFTER it: a new event (a canary, a new
# filing, a rule release) is a new attempt. JPM's 2026-12-08 tagmap-plan statement timeout kept every later JPM item
# pending unclaimed, so the canary gate failed on 2026-12-19 and 2026-12-20 with "no flow result line" (runs 50469355169,
# 50606996192). The sweep still skips dead-lettered companies (planner.sweep), so this is never a retry loop.
DEAD_LETTER_OPEN = (
    "not exists (select 1 from ops.work_dead_letter d where d.cik = w.cik and d.resolved_at is null"
    f" and not (d.error_class in {INFRA_ERROR_CLASSES} and w.created_at > d.created_at))"
)
_STAGE1_DONE = "exists (select 1 from ops.work_item_stage s where s.work_item_id = w.id and s.stage = 1)"
FILTER_SHARD = f"w.from_stage <> 1 or {_STAGE1_DONE}"
FILTER_INGEST = f"w.from_stage = 1 and not {_STAGE1_DONE}"


PAUSE_ABOVE = 80  # doc 02 (founder 2026-11-13): pause while pg_stat_activity exceeds this; data loads stay within 70


ADMIT_LIMIT = 70  # doc 02 (founder 2026-11-13 and 2026-11-30 "increase connection"): all our jobs together stay at 70 or below
SHARD_CONNS = 4  # one orchestrator connection plus the flow/proof subprocess connections of one company
PEAK = {
    "connections": 0
}  # highest pg_stat_activity count any check of this process saw (reported at the end of a run)


def _client_backends(conn) -> int:
    n = conn.execute(
        "select count(*) from pg_stat_activity where backend_type = 'client backend'"
    ).fetchone()[0]
    PEAK["connections"] = max(PEAK["connections"], n)
    return n


def admit(
    conn,
    *,
    shard_conns: int = SHARD_CONNS,
    limit: int = ADMIT_LIMIT,
    sleep: Callable[[float], None] = time.sleep,
    wait_s: float = 30,
    max_waits: int = 120,
) -> bool:
    """Adaptive shard start: begin only when client backends + this shard's connections stay within the budget; otherwise wait
    (bounded). False = never admitted: the shard exits and its items stay queued for the next run."""
    for attempt in range(max_waits + 1):
        if _client_backends(conn) + shard_conns <= limit:
            return True
        if attempt < max_waits:
            sleep(wait_s)
    return False


def backpressure(
    conn,
    *,
    limit: int = PAUSE_ABOVE,
    sleep: Callable[[float], None] = time.sleep,
    wait_s: float = 60,
    max_waits: int = 60,
) -> int:
    """Block (bounded) while client backends exceed the pause threshold. Returns how many waits it took."""
    waits = 0
    while waits < max_waits:
        n = _client_backends(conn)
        if n <= limit:
            break
        waits += 1
        sleep(wait_s)
    return waits


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{os.environ.get('GITHUB_RUN_ID', 'local')}"


QUEUED = ("pending", "retry_wait", "blocked_on_ingest", "blocked_on_resolver")


def _merge_versions(a: dict, b: dict) -> dict:
    out = {k: list(v) if isinstance(v, list) else v for k, v in a.items()}
    for k, v in b.items():
        if isinstance(v, list):
            cur = out.setdefault(k, [])
            for x in v:
                if x not in cur:
                    cur.append(x)
            cur.sort(key=lambda d: json.dumps(d, sort_keys=True))
        else:
            out.setdefault(k, v)
    return out


def _fold(conn, wid: int) -> int | None:
    """A company has ONE queued item (index work_item_one_queued_per_cik). When this item would become a second one (a re-dispatch
    while a queued item exists, a reaped or failed item whose company was re-planned), its labels and stages are merged into the
    queued one and this item is retired as `superseded` (dead, no dead letter): never a crash, never a lost request."""
    from .store import versions_hash

    me = conn.execute(
        "select cik, dry_run, from_stage, causes, versions from ops.work_item where id = %s",
        (wid,),
    ).fetchone()
    if me is None:
        return None
    cik, dry, stage, causes, vers = me
    sib = conn.execute(
        """select id, from_stage, causes, versions from ops.work_item
           where cik = %s and dry_run = %s and id <> %s and status = any(%s) order by id limit 1 for update""",
        (cik, dry, wid, list(QUEUED)),
    ).fetchone()
    if sib is not None:
        sid, sstage, scauses, svers = sib
        merged = _merge_versions(svers, vers)
        new_stage = min(sstage, stage, key=stage_index)
        conn.execute(
            "update ops.work_item set versions = %s::jsonb, versions_hash = %s, from_stage = %s, causes = %s, updated_at = now() where id = %s",
            (
                json.dumps(merged, sort_keys=True),
                versions_hash(merged),
                new_stage,
                sorted(set(scauses) | set(causes)),
                sid,
            ),
        )
    conn.execute(
        """update ops.work_item set status = %s, error_class = 'superseded', last_error = %s, locked_by = null,
              lease_expires_at = null, finished_at = now(), updated_at = now() where id = %s""",
        (
            closed_status(conn, "superseded"),
            f"folded into queued item {sib[0] if sib else '?'}",
            wid,
        ),
    )
    return sib[0] if sib else None


def _guarded(conn, wid: int, update: Callable[[], Any]) -> str | None:
    """Run a status update that may make this item a second queued one; fold on the unique violation. None = it applied."""
    try:
        with conn.transaction():
            update()
        return None
    except psycopg.errors.UniqueViolation:
        _fold(conn, wid)
        return "superseded"


def reap_expired(conn: psycopg.Connection) -> int:
    """A running item whose lease ran out (crashed worker) counts as one failed attempt and goes back to the queue (or is folded
    into the queued item the company already has)."""
    ids = [
        r[0]
        for r in conn.execute(
            "select id from ops.work_item where status = 'running' and lease_expires_at < now() order by id"
        ).fetchall()
    ]
    n = 0
    for wid in ids:
        row: dict[str, Any] = {}

        def upd(wid=wid, row=row):
            r = conn.execute(
                """update ops.work_item set
                      status = case when attempts + 1 >= %s then 'dead' else 'retry_wait' end,
                      attempts = attempts + 1, locked_by = null, lease_expires_at = null, updated_at = now(),
                      last_error = 'lease expired (worker crashed or timed out)', error_class = 'lease_expired',
                      next_attempt_at = now()
                   where id = %s and status = 'running' and lease_expires_at < now() returning cik, status, attempts""",
                (MAX_ATTEMPTS, wid),
            ).fetchone()
            row["r"] = r

        if _guarded(conn, wid, upd) is None and row.get("r"):
            cik, status, attempts = row["r"]
            if status == "dead":
                _dead_letter(
                    conn,
                    wid,
                    cik,
                    None,
                    "lease_expired",
                    "lease expired (worker crashed or timed out)",
                    attempts,
                )
        n += 1
    conn.commit()
    return n


def _need_autocommit(conn) -> None:
    # every function here runs its own `with conn.transaction()` blocks and single statements; an implicit outer
    # transaction would turn them into savepoints that never commit
    if not conn.autocommit:
        raise RuntimeError("the orchestrator needs an autocommit connection")


def claim(
    conn,
    *,
    who: str,
    shard: int = 0,
    shards: int = 1,
    ingest_only: bool = False,
    dry_run: bool = False,
    proof_only: bool = False,
    ciks: list[str] | None = None,
    lease_s: int = LEASE_SECONDS,
) -> Item | None:
    _need_autocommit(conn)
    reap_expired(conn)
    sql = CLAIM.format(
        stage_filter=FILTER_INGEST if ingest_only else FILTER_SHARD,
        dead_letter_open=DEAD_LETTER_OPEN,
    )
    row = conn.execute(
        sql,
        {
            "dry": dry_run,
            "n": shards,
            "i": shard,
            "who": who,
            "lease": lease_s,
            "pat": '%"proof_only": true%',
            "proof": proof_only,
            "ciks": ciks,
        },
    ).fetchone()
    conn.commit()
    if row is None:
        return None
    return Item(*row)


def _update_owned(conn, item: Item, assignments: str, params: tuple = ()) -> str | None:
    """Release or re-status a claimed item, only while this worker still holds it. None = applied."""
    rows: list[int] = []
    res = _guarded(
        conn,
        item.id,
        lambda: rows.append(
            conn.execute(
                f"update ops.work_item set {assignments}, updated_at = now() where id = %s and locked_by is not distinct from %s",
                (*params, item.id, item.locked_by),
            ).rowcount
        ),
    )
    if res is None and not rows[0]:
        return "lease_lost"
    return res


def _checkpoint(
    conn, item: Item, stage: int, res: StageResult, lease_s: int = LEASE_SECONDS
) -> None:
    with conn.transaction():
        # first, so a lost lease writes no stage row (the row lock also holds off a concurrent reap until commit)
        if not conn.execute(
            "update ops.work_item set lease_expires_at = now() + make_interval(secs => %s), updated_at = now() "
            "where id = %s and locked_by is not distinct from %s",
            (lease_s, item.id, item.locked_by),
        ).rowcount:
            raise LeaseLost(f"work item {item.id}: lease lost at stage {stage}")
        conn.execute(
            """insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, detail)
               values (%s, %s, %s, %s, %s, %s::jsonb)
               on conflict (work_item_id, stage) do update set status = excluded.status, attempt = excluded.attempt,
                    detail = excluded.detail, finished_at = now()""",
            (
                item.id,
                stage,
                STAGE_NAMES[stage],
                res.status,
                item.attempts,
                json.dumps(res.detail, default=str),
            ),
        )


def _done_stages(conn, item: Item) -> set[int]:
    return {
        r[0]
        for r in conn.execute(
            "select stage from ops.work_item_stage where work_item_id = %s", (item.id,)
        )
    }


def _dead_letter(
    conn,
    wid: int,
    cik: str,
    stage: int | None,
    error_class: str,
    error: str,
    attempts: int,
) -> None:
    conn.execute(
        """insert into ops.work_dead_letter (work_item_id, cik, stage, error_class, error, attempts, owner)
           values (%s, %s, %s, %s, %s, %s, 'data_engineer') on conflict (work_item_id) do nothing""",
        (wid, cik, stage, error_class, error[:4000], attempts),
    )


def _queue_row(
    conn, wid: int, cik: str, stage: int | None, error_class: str, error: str
) -> None:
    from scrooner_pipeline.certification import exception_queue as eq

    tk = None
    try:  # the ticker is a convenience; the orchestrator tests run without core.company
        r = conn.execute(
            "select primary_ticker from core.company where cik = %s", (cik,)
        ).fetchone()
        tk = r[0] if r else None
    except psycopg.Error:
        conn.rollback()
    eq.load(
        conn,
        [
            eq.Row(
                idempotency_key=f"DEAD_LETTER|{cik}|{wid}",
                kind="DEAD_LETTER",
                cell_key=f"cik:{cik}",
                root_cause_family=f"orchestrator:{error_class}",
                owner_lane="data_engineer",
                cik=cik,
                ticker=tk,
                detail=f"work item {wid}, stage {stage}: {error[:500]}",
            )
        ],
        True,
    )


def fail(
    conn,
    item: Item,
    exc: Exception,
    stage: int | None,
    *,
    backoff_base: int = BACKOFF_BASE_SECONDS,
) -> str:
    """Record a failed attempt. Returns 'retry_wait', 'dead' or 'refused' ('superseded' or 'lease_lost': nothing to
    record). A refusal keeps its dead-letter and queue rows like any permanent error; only the item's status differs."""
    attempts = item.attempts + 1
    cls = getattr(exc, "error_class", "error")
    transient = isinstance(exc, Transient)
    dead = (not transient) or attempts >= MAX_ATTEMPTS
    status = "dead" if dead else "retry_wait"
    delay = backoff_base * 4 ** (attempts - 1)
    conn.rollback()
    if dead and cls in REFUSAL_CLASSES:
        status = closed_status(conn, "refused")
    res = _update_owned(
        conn,
        item,
        "status = %s, attempts = %s, last_error = %s, error_class = %s, locked_by = null, lease_expires_at = null, "
        "finished_at = case when %s then now() else null end, next_attempt_at = now() + make_interval(secs => %s)",
        (status, attempts, str(exc)[:4000], cls, dead, delay),
    )
    if res:
        return res  # superseded: this item's labels now live in the queued one; lease_lost: another worker owns it
    if dead:
        _dead_letter(conn, item.id, item.cik, stage, cls, str(exc), attempts)
    conn.commit()
    if dead:
        _queue_row(conn, item.id, item.cik, stage, cls, str(exc))
    return status


def finish(
    conn, item: Item, served_versions: dict[str, Any] | None, resolve_dead: bool = True
) -> None:
    """Mark done; a real (non-dry) run records the versions it served and resolves an open dead letter."""
    from .store import versions_hash

    with conn.transaction():
        if not conn.execute(
            """update ops.work_item set status = 'done', finished_at = now(), updated_at = now(), locked_by = null,
                  lease_expires_at = null where id = %s and locked_by is not distinct from %s""",
            (item.id, item.locked_by),
        ).rowcount:
            raise LeaseLost(f"work item {item.id}: lease lost before finish")
        if not item.dry_run:
            if served_versions is not None:
                conn.execute(
                    """insert into ops.company_served_version (cik, versions, versions_hash, work_item_id)
                       values (%s, %s::jsonb, %s, %s)
                       on conflict (cik) do update set versions = excluded.versions, versions_hash = excluded.versions_hash,
                            work_item_id = excluded.work_item_id, served_at = now()""",
                    (
                        item.cik,
                        json.dumps(served_versions, sort_keys=True),
                        versions_hash(served_versions),
                        item.id,
                    ),
                )
            if resolve_dead:
                conn.execute(
                    """update ops.work_dead_letter set resolved_at = now(), resolution = 'rerun_passed'
                       where cik = %s and resolved_at is null""",
                    (item.cik,),
                )


def run_item(
    conn,
    item: Item,
    runner: Runner,
    served_versions: Callable[[str], dict[str, Any]] | None = None,
    *,
    only_through: int | None = None,
    backoff_base: int = BACKOFF_BASE_SECONDS,
) -> str:
    """Run one claimed item. Returns done | released | retry_wait | dead | superseded | lease_lost | blocked_*."""
    order = STAGE_ORDER[stage_index(item.from_stage) :]
    done = _done_stages(conn, item)
    stage = None
    try:
        for stage in order:
            if stage not in done:
                try:
                    res = runner.run(stage, item)
                except StageError as e:
                    e.stage = e.stage or stage
                    raise
                _checkpoint(conn, item, stage, res)
            if only_through is not None and stage == only_through:
                released = _update_owned(
                    conn,
                    item,
                    "status = 'pending', locked_by = null, lease_expires_at = null",
                )
                conn.commit()
                return released or "released"
        po = is_proof_only(
            item.versions
        )  # a re-prove writes proofs only: no served versions, no dead-letter resolution
        finish(
            conn,
            item,
            None if po or not served_versions else served_versions(item.cik),
            resolve_dead=not po,
        )
        return "done"
    except Blocked as e:
        blocked_status, blocked_error = e.status, str(e)[:4000]
        blocked = _update_owned(
            conn,
            item,
            "status = %s, locked_by = null, lease_expires_at = null, last_error = %s",
            (blocked_status, blocked_error),
        )
        return blocked or blocked_status
    except LeaseLost:
        return "lease_lost"
    except StageError as e:
        return fail(conn, item, e, e.stage or stage, backoff_base=backoff_base)
    except (
        psycopg.OperationalError
    ) as e:  # pooler drop, timeout: the same item may pass later
        return fail(
            conn,
            item,
            Transient(str(e), "db_transient"),
            stage,
            backoff_base=backoff_base,
        )
    except Exception as e:  # noqa: BLE001 - anything else is a bug: dead-letter with its class, never crash the shard
        return fail(
            conn,
            item,
            Permanent(f"{type(e).__name__}: {e}", "worker_bug"),
            stage,
            backoff_base=backoff_base,
        )


CANARY_NO_EVIDENCE_EXIT = 3


def canary_stranded(
    conn, tally: dict, *, ciks: list[str], dry_run: bool = False
) -> str | None:
    """Why a canary shard must FAIL, or None. A shard that claims nothing (or stops early) while canary items still wait left
    the gate without evidence; run 51961182695 did that in all five shards and every job said success. A shard that finds
    nothing waiting (another shard or the first attempt took it all) is fine. A shard that was not admitted fails only when
    no canary item is being worked either."""
    waiting, running = conn.execute(
        """select count(*) filter (where status in ('pending', 'retry_wait')), count(*) filter (where status = 'running')
             from ops.work_item where cik = any(%s::text[]) and dry_run = %s and (versions::text like %s) = false""",
        (ciks, dry_run, '%"proof_only": true%'),
    ).fetchone()
    conn.commit()
    if not waiting:
        return None
    stale = bool(tally.get("stopped_stale_code"))
    refused = bool(tally.get("not_admitted"))
    claimed = sum(
        n for k, n in tally.items() if k not in ("stopped_stale_code", "not_admitted")
    )
    if refused:
        if running:
            return None
        why = "not admitted (connection budget full)"
    elif stale:
        why = "stale checkout: main's proof code moved, or the nightly refresh started"
    elif not claimed:
        why = "nothing was claimable (dead letter or stage 1 pending)"
    else:
        return None
    head = (
        "no items claimed" if not claimed else f"stopped after {claimed} claimed items"
    )
    return f"{head}: {waiting} canary work items still waiting; {why}"


def work_loop(
    conn,
    runner: Runner,
    *,
    shard: int = 0,
    shards: int = 1,
    ingest_only: bool = False,
    dry_run: bool = False,
    proof_only: bool = False,
    ciks: list[str] | None = None,
    stop_check: Callable[[], bool] | None = None,
    served_versions: Callable[[str], dict[str, Any]] | None = None,
    wall_clock_s: int = 19000,
    max_items: int | None = None,
    backoff_base: int = BACKOFF_BASE_SECONDS,
    idle_wait_s: int = 30,
    log: Callable[[str], None] = lambda m: print(m, flush=True),
) -> dict[str, int]:
    """Take items until none is due (or the wall clock / item cap ends the loop). Items waiting in retry_wait are
    waited for while the clock allows, so a transient failure is retried within the same run."""
    t0 = time.monotonic()
    tally = {
        "done": 0,
        "released": 0,
        "retry_wait": 0,
        "dead": 0,
        "refused": 0,
        "blocked_on_ingest": 0,
        "blocked_on_resolver": 0,
        "superseded": 0,
        "lease_lost": 0,
    }
    who = worker_id()
    n = 0
    while time.monotonic() - t0 < wall_clock_s and (max_items is None or n < max_items):
        if stop_check is not None and stop_check():
            tally["stopped_stale_code"] = (
                1  # main's proof rules moved on: write nothing more with this checkout's rules
            )
            log(
                "stopping: main's proof rules or detector are newer than this checkout; items stay queued"
            )
            break
        backpressure(conn)
        item = claim(
            conn,
            who=who,
            shard=shard,
            shards=shards,
            ingest_only=ingest_only,
            dry_run=dry_run,
            proof_only=proof_only,
            ciks=ciks,
        )
        if item is None and shards > 1 and not ingest_only:
            # work stealing: this shard's modulus is empty while other shards still have a queue (a static modulus left one shard
            # with a 60-minute tail, 2026-11-29). The claim stays company-disjoint (skip locked, one running item per company).
            item = claim(
                conn,
                who=who,
                shard=0,
                shards=1,
                ingest_only=False,
                dry_run=dry_run,
                proof_only=proof_only,
                ciks=ciks,
            )
        if item is None:
            # wait only for an item THIS worker could claim (same eligibility as the claim): an ingest worker waiting on another
            # phase's retry_wait item sat idle for hours (2026-11-29), and so would a worker on an item with an open dead letter
            nxt = conn.execute(
                f"""select extract(epoch from min(w.next_attempt_at) - now()) from ops.work_item w
                   where w.status = 'retry_wait' and w.dry_run = %s and ((w.versions::text like %s) = %s)
                     and (%s::text[] is null or w.cik = any(%s::text[]))
                     and {DEAD_LETTER_OPEN}
                     and ({FILTER_INGEST if ingest_only else FILTER_SHARD})""",
                (dry_run, '%"proof_only": true%', proof_only, ciks, ciks),
            ).fetchone()[0]
            conn.commit()
            if (
                nxt is None
                or time.monotonic() - t0 + max(float(nxt), 0) >= wall_clock_s
            ):
                break
            time.sleep(max(float(nxt), 0) + 1 if nxt > 0 else idle_wait_s)
            continue
        n += 1
        log(
            f"work item {item.id} cik {item.cik}: started"
        )  # a stage can run for an hour; show it is alive
        out = run_item(
            conn,
            item,
            runner,
            served_versions,
            only_through=1 if ingest_only else None,
            backoff_base=backoff_base,
        )
        tally[out] += 1
        log(f"work item {item.id} cik {item.cik}: {out}")
    return tally
