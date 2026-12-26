"""CLI: python -m scrooner_pipeline.orchestrator <command>   (DATABASE_URL; one autocommit connection per process)

plan    --ranks 1-100 [--base SHA --head SHA] [--dry-run]
          emit the events (new_filing, rank_change, rule_version from a git range) and plan them, then the catch-up
          sweep; prints the matrix of shard indexes for the workers as JSON on the last line
ingest  --ranks 1-100            the single SEC-limited process: stage 1 for items still waiting for it
work    --shard I --shards N     one company-disjoint shard: stages 2-6, then files the certify request
report                           queue depth, dead letters, inflow/outflow, served-lag (stdout)
resolve-dead-letter --id N --by WHO --note TEXT
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import psycopg
from pydantic import ValidationError

from . import (
    certify_status,
    cohort,
    freshness,
    planner,
    producers,
    refusals,
    stages,
    versions,
    worker,
)
from scrooner_pipeline.db.client import open_connection

from .conn import ReconnectingConnection
from .store import emit_event


CONNECT_ATTEMPTS = (
    5  # a full pooler or a dropped handshake usually clears within the 75 s this waits
)
CONNECT_BACKOFF_S = 5  # doubled after each failed attempt
# the planner's longest statement_timeout is 300 s (new_filings, rule usage); a silent server past this is gone
CLIENT_DEADLINE_S = 420


def connect(timeout_ms: int = 120_000) -> psycopg.Connection:
    """One autocommit connection with its statement_timeout set in-session. A connection error is retried a bounded number of
    times (the plan job died on its first attempt when the pooler was full); the last error is raised."""
    url = os.environ.get("SCROONER_DATABASE_URL") or os.environ["DATABASE_URL"]
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            c = open_connection(
                url,
                deadline_s=max(CLIENT_DEADLINE_S, timeout_ms / 1000 + 120),
                autocommit=True,
                connect_timeout=30,
            )
            c.execute(f"set statement_timeout = {timeout_ms}")
            return c
        except psycopg.OperationalError as e:
            if attempt == CONNECT_ATTEMPTS:
                raise
            print(  # stderr: the plan job reads the last stdout line as JSON; the error text is not printed (it can name the host)
                f"WARNING database connect attempt {attempt} of {CONNECT_ATTEMPTS} failed: {type(e).__name__}",
                file=sys.stderr,
            )
            time.sleep(CONNECT_BACKOFF_S * 2 ** (attempt - 1))
    raise AssertionError("unreachable")  # pragma: no cover


def connect_resilient(timeout_ms: int = 120_000) -> ReconnectingConnection:
    return ReconnectingConnection(lambda: connect(timeout_ms))


COUNTS_SQL = """
select verdict, coalesce(reason_code, ''), count(*) from (
  select distinct on (company_id, data_point_name, period_grain, period_start, period_end, basis) verdict, reason_code
  from analytics.cell_proof where company_id = any(%s)
  order by company_id, data_point_name, period_grain, period_start, period_end, basis, proved_at desc, id desc) t
group by 1, 2"""


def proof_counts(members, chunk: int = 20) -> dict:
    """Newest verdict per cell for these companies, by verdict and reason. Read-only, a NEW short connection per chunk of
    companies (the pooler dropped a long read overnight), statement_timeout 240s each."""
    tot: dict[str, int] = {}
    reasons: dict[str, int] = {}
    ids = [m.company_id for m in members]
    for i in range(0, len(ids), chunk):
        with connect(240_000) as c:
            c.execute("set default_transaction_read_only = on")
            for verdict, reason, n in c.execute(
                COUNTS_SQL, (ids[i : i + chunk],)
            ).fetchall():
                tot[verdict] = tot.get(verdict, 0) + n
                if verdict in ("DISAGREE", "UNCHECKED"):
                    k = f"{verdict}:{reason}"
                    reasons[k] = reasons.get(k, 0) + n
    top = dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:12])
    return {"companies": len(ids), "verdicts": tot, "top_reasons": top}


def cmd_counts(a, conn) -> int:
    members = cohort.resolve(conn, a.ranks)
    if a.tickers:
        want = {t.strip().upper() for t in a.tickers.split(",") if t.strip()}
        members = [m for m in members if m.ticker.upper() in want]
    print(json.dumps(proof_counts(members)))
    return 0


def cmd_reprove(a, conn) -> int:
    """Stage-4-only job: one rule_version event per company {proof_only}, planned for this cohort only."""
    members = cohort.resolve(conn, a.ranks)
    if a.tickers:
        want = {t.strip().upper() for t in a.tickers.split(",") if t.strip()}
        members = [m for m in members if m.ticker.upper() in want]
    new = 0
    for m in members:
        new += emit_event(
            conn,
            cik=m.cik,
            cause="rule_version",
            versions={
                "reprove": a.label,
                "proof_only": True,
                "from_stage": 4,
                **({"only_stale": True} if a.only_stale else {}),
                **({"full": True} if getattr(a, "full", False) else {}),
            },
            source="reprove",
        )
    ciks = {m.cik for m in members}
    if planner.reprove_hold():
        # an explicit dispatch names companies, not rules: nothing to skip, so say what it will still do
        print(
            f"::warning title=REPROVE_HOLD::{sorted(planner.reprove_hold())} is set, but this manual re-prove is not "
            "rule-scoped and still judges these companies' cells with every current rule",
            file=sys.stderr,
        )
    rep = planner.plan_events(conn, None, cohort=ciks, dry_run=a.dry_run)
    pending = conn.execute(
        "select count(*) from ops.work_item where status in ('pending','retry_wait') and dry_run = %s "
        "and versions::text like %s",
        (a.dry_run, '%"proof_only": true%'),
    ).fetchone()[0]
    shards = max(
        1, min(a.shards, 12, pending or 1)
    )  # at most 12 shards (founder 2026-11-30: increase connection; admission keeps total connections <= 70)
    print(
        json.dumps(
            {
                "cohort": len(members),
                "events_new": new,
                "queued": rep.queued,
                "merged": rep.merged,
                "already_done": rep.already_done,
                "pending_items": pending,
                "shards": shards,
                "matrix": {"shard": list(range(shards))},
            }
        )
    )
    return 0


def cmd_plan_tickers(a, conn, members) -> int:
    """Named companies re-run from stage 3 (a resolver refresh or an export said they are ready): one rule_version event
    per company, idempotent per label, planned for exactly those companies. No sweep, no other producer."""
    want = {t.strip().upper() for t in a.tickers.split(",") if t.strip()}
    picked = [m for m in members if m.ticker.upper() in want]
    missing = sorted(want - {m.ticker.upper() for m in picked})
    new = 0
    for m in picked:
        new += emit_event(
            conn,
            cik=m.cik,
            cause="rule_version",
            versions={"manual": a.label, "from_stage": 3},
            source="manual",
        )
    unblocked = planner.unblock_resolved(conn, producers.resolver_ready(picked))
    rep = planner.plan_events(
        conn, None, cohort={m.cik for m in picked}, dry_run=a.dry_run
    )
    pending = conn.execute(
        "select count(*) from ops.work_item where status in ('pending','retry_wait') and dry_run = %s",
        (a.dry_run,),
    ).fetchone()[0]
    out = {
        "tickers": sorted(want),
        "not_in_ranks": missing,
        "events_new": new,
        "unblocked_resolver": unblocked,
        "planned": {
            k: getattr(rep, k)
            for k in ("events", "queued", "merged", "already_done", "blocked_on_ingest")
        },
        "pending_items": pending,
        "resolver_batch": "",
        "resolver_queue": "",
        "matrix": {"shard": list(range(max(1, min(a.shards, pending or 1))))},
    }
    print(json.dumps(out))
    return 0


def connection_lost(conn, e: BaseException) -> bool:
    """The session is gone (server shutdown or restart, terminated backend, dropped socket), as opposed to a statement that
    failed on a live session: nothing more can run on this connection."""
    if not isinstance(e, psycopg.OperationalError):
        return False
    if isinstance(e, (psycopg.errors.AdminShutdown, psycopg.errors.CrashShutdown)):
        return True
    return bool(getattr(conn, "closed", False) or getattr(conn, "broken", False))


def settings_error(e: BaseException) -> bool:
    """common.config.Settings could not be built: the job's env is wrong, so every later run fails the same way."""
    return isinstance(e, ValidationError) and e.title == "Settings"


def sync_exception_queue(conn) -> dict:
    """Every plan run refreshes ops.exception_queue from the repo files (loads, reopens, and closes what the sources no longer list)."""
    from scrooner_pipeline.certification import exception_queue as eq

    try:
        return eq.sync(conn)
    except Exception as e:  # noqa: BLE001 -- the refresh is reporting, not planning: a statement timeout in its restate scan
        # (2026-12-05) must not stop the plan, the canary and the sweep. It is loud (stderr + the plan JSON), and the
        # "Exceptions queue refresh" job at the end of the run repeats it.
        if connection_lost(conn, e) or settings_error(e):
            raise
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        print(
            f"WARNING exception_queue sync failed: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return {"error": f"{type(e).__name__}: {e}"[:300]}


def guarded_producer(name: str, run, conn):
    return timed(name, lambda: _guarded(name, run, conn))


def _guarded(name: str, run, conn):
    """A producer that READS for events (new_filings) is retried by the next plan run; a statement timeout in it must not stop
    the plan, the unblock and the sweep. Loud: stderr and {"error": ...} in the plan JSON, never a silent 0. EVERY exception is
    guarded, not only the database's: a settings ValidationError raised by an import inside stale_resolves killed every full
    plan from 2026-12-21 to 2026-12-25 (runs 51658107377, 51745958010), so no sweep, new filing or rule event was planned.
    Two exceptions are raised, not guarded: a lost connection (run_plan reconnects and runs the plan once more) and a Settings
    error (the job's env is wrong; run 51834589105 planned without classify_expectations' events)."""
    try:
        try:
            return run()
        except psycopg.errors.QueryCanceled as e:
            # a busy DB: one retry (producers are idempotent) before its events wait for the next run
            conn.rollback()
            print(f"WARNING producer {name} cancelled, retrying: {e}", file=sys.stderr)
            return run()
    except Exception as e:  # noqa: BLE001 -- one producer's failure must not stop the others or the planning
        if connection_lost(conn, e) or settings_error(e):
            raise
        try:
            conn.rollback()
        except psycopg.Error:
            pass
        print(
            f"WARNING producer {name} failed: {type(e).__name__}: {e}", file=sys.stderr
        )
        # a GitHub annotation, so a green plan job still shows that this producer's events are missing from the run
        print(
            f"::error title=producer {name} failed::{type(e).__name__}; its events are not in this plan",
            file=sys.stderr,
        )
        return {"error": f"{type(e).__name__}: {e}"[:300]}


def _rows(result) -> str:
    """The row count of a phase's result, for its timing line."""
    if isinstance(result, bool) or result is None:
        return "-"
    if isinstance(result, int):
        return str(result)
    if isinstance(result, (list, set, frozenset)):
        return str(len(result))
    if isinstance(result, dict):
        if "error" in result:
            return "error"
        return ",".join(
            f"{k}:{v}" for k, v in result.items() if isinstance(v, int)
        ) or str(len(result))
    return "-"


def timed(name: str, run):
    """`run()` with a timing line, also when it raises."""
    started, rows = time.monotonic(), "error"
    try:
        result = run()
        rows = _rows(result)
        return result
    finally:
        planner.log_phase(name, started, rows)


def cmd_plan(a, conn) -> int:
    members = timed("cohort", lambda: cohort.resolve(conn, a.ranks))
    queue_sync = (
        None
        if a.dry_run
        else timed("exception_queue", lambda: sync_exception_queue(conn))
    )  # every plan run, tickers runs included
    if getattr(a, "tickers", ""):
        return cmd_plan_tickers(a, conn, members)
    if getattr(a, "stale_proofs_full", False):
        # the one-off seed alone, for a quiet database: its events are planned by the next plan run
        seed = producers.stale_proofs_full(
            conn, members, scope=a.ranks, write=not a.dry_run
        )
        print(json.dumps({"ranks": a.ranks, "stale_proofs_full": seed}))
        return 0
    out: dict = {
        "cohort": len(members),
        "ranks": a.ranks,
        "exception_queue": queue_sync,
    }
    # first, from repo files only: a later producer failing must never keep resolved companies blocked (run 47646221452
    # stopped in new_filings and 1,638 items stayed blocked_on_resolver while main held 856 resolver files)
    out["unblocked_resolver"] = timed(
        "unblock_resolved",
        lambda: planner.unblock_resolved(conn, producers.resolver_ready(members)),
    )
    # never planned again (excluded or no ticker): close their queued items and dead letters instead of letting them wait
    out["retired_excluded"] = timed(
        "retire_excluded", lambda: planner.retire_excluded(conn, cohort.retired())
    )
    # only-10-Q companies wait for their first annual filing, not for a resolver batch that can never write their file
    out["reblocked_no_annual"] = timed(
        "reblock_without_annual", lambda: planner.reblock_without_annual(conn)
    )
    out["templates"] = timed(
        "seed_templates",
        lambda: producers.seed_templates(conn, members, write=not a.dry_run),
    )
    out["proof_rule_events"], cur_rules, selectorless = timed(
        "proof_rule_versions", lambda: producers.proof_rule_versions(conn)
    )
    hold = planner.hold_report(cur_rules)
    out["reprove_hold"] = hold
    if planner.reprove_hold():
        print(
            f"REPROVE_HOLD: skipped {len(hold['skipped_rules'])} rule re-prove events {hold['skipped_rules']}; "
            f"entries matching no registered rule: {hold['unmatched']}",
            file=sys.stderr,
        )
    if getattr(a, "canary_label", ""):
        out["canary"] = timed(
            "canary_events",
            lambda: producers.canary_events(conn, members, a.canary_label),
        )
    # first record the missing filings that have no XBRL; a company not classified this run gets no ingest event yet
    expected = guarded_producer(
        "classify_expectations",
        lambda: producers.classify_expectations(conn, members, write=not a.dry_run),
        conn,
    )
    if "error" in expected:
        out["expectations"] = expected
    else:
        held = expected["held"]
        out["expectations"] = {**expected, "held": len(held)}
        askable = [m for m in members if m.cik not in held]
        out["new_filing_events"] = guarded_producer(
            "new_filings", lambda: producers.new_filings(conn, askable), conn
        )
        out["first_load_events"] = guarded_producer(
            "first_loads", lambda: producers.first_loads(conn, askable), conn
        )
    out["rank_change_events"] = timed(
        "rank_changes", lambda: producers.rank_changes(conn, members, a.ranks)
    )
    out["display_contract_events"] = guarded_producer(
        "display_contract",
        lambda: producers.display_contract_lag(conn, members),
        conn,
    )
    # served data built under an older template or resolver file (canonical_fact lacks a data point both serve): re-plan
    # stage 3, rank order, at most --stale-cap new companies per plan run
    out["stale_resolve"] = guarded_producer(
        "stale_resolve",
        lambda: producers.stale_resolves(
            conn, members, cap=getattr(a, "stale_cap", producers.STALE_RESOLVE_CAP)
        ),
        conn,
    )
    # served values can be right while their proof row is stale: re-plan stage 3, same cap and order as stale_resolve
    out["stale_proof"] = guarded_producer(
        "stale_proof",
        lambda: producers.stale_proofs(
            conn,
            members,
            scope=a.ranks,
            cap=getattr(a, "stale_cap", producers.STALE_RESOLVE_CAP),
            write=not a.dry_run,
        ),
        conn,
    )
    if a.base and a.head:
        out["rule_changes"] = timed(
            "rule_changes",
            lambda: producers.rule_changes(conn, members, a.base, a.head),
        )
    ciks = {m.cik for m in members}
    out["awaiting_first_annual"] = guarded_producer(
        "awaiting_first_annual",
        lambda: len(cohort.awaiting_first_annual(conn, members)),
        conn,
    )
    miss = timed("resolver_missing", lambda: producers.resolver_missing(conn, members))
    out["resolver_missing"] = len(miss)
    # then every company resolved under an older rules release (guarded: its failure must not drop the missing ones)
    behind = guarded_producer(
        "resolver_behind", lambda: producers.resolver_behind(conn, members), conn
    )
    if isinstance(behind, dict):
        out["resolver_behind"] = behind
    else:
        out["resolver_behind"] = len(behind)
        miss = miss + behind
    # ONE batch per dispatch, in rank order: resolver-data-refresh commits once per batch, never once per company, and drains
    # resolver_queue itself, one batch after another (the orchestrator no longer paces the backlog)
    out["resolver_batch"], out["resolver_queue"] = producers.resolver_dispatch(
        miss,
        a.resolver_batch,
        waiting=producers.resolver_waiting(conn),
        refused=refusals.entries(),
    )
    # its own guarded step: a failed plan_events (a timed-out rule-usage read) must not skip the sweep and the dead-letter
    # re-queue below. Its events stay unplanned and the job still fails, after the sweep
    plan_failure: Exception | None = None
    try:
        started = time.monotonic()
        rep = planner.plan_events(
            conn,
            planner.ProofRuleUsage(
                conn, cur_rules, planner.DbRuleUsage(conn), selectorless=selectorless
            ),
            cohort=ciks,
            dry_run=a.dry_run,
        )
        planner.log_phase("plan_events", started, rep.events)
        out["planned"] = {
            k: getattr(rep, k)
            for k in (
                "events",
                "queued",
                "merged",
                "already_done",
                "unscoped",
                "no_companies",
                "blocked_on_ingest",
                "held",
            )
        }
    except Exception as e:  # noqa: BLE001 -- raised again after the sweep
        if connection_lost(conn, e) or settings_error(e):
            raise
        conn.rollback()
        plan_failure = e
        out["planned"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        print(
            f"::error title=plan_events failed::{type(e).__name__}; its events stay unplanned, the sweep still runs",
            file=sys.stderr,
        )
    current = timed("versions_current", lambda: versions.current(conn, members))
    started = time.monotonic()
    sw = planner.sweep(conn, current, dry_run=a.dry_run)
    planner.log_phase("sweep", started, sw.events)
    out["sweep"] = {
        "queued": sw.queued,
        "merged": sw.merged,
        "already_done": sw.already_done,
        "requeued": sw.requeued,
        "deferred": sw.deferred,
    }
    out["pending_items"] = conn.execute(
        "select count(*) from ops.work_item where status in ('pending','retry_wait') and dry_run = %s",
        (a.dry_run,),
    ).fetchone()[0]
    out["matrix"] = {"shard": list(range(min(a.shards, max(out["pending_items"], 1))))}
    print(json.dumps(out))
    if plan_failure is not None:
        raise plan_failure
    return 0


def run_plan(a) -> int:
    """The plan on its own connection; when that connection is lost (Postgres restarted under run 51834589105 while a planner
    query ran) the WHOLE plan runs once more on a new one, then fails. Safe to repeat: events are unique on cik, cause,
    versions and plan_events commits per chunk. The counts in the JSON are the second pass's; pending_items is read from the DB."""
    for attempt in (1, 2):
        conn = connect()
        try:
            return cmd_plan(a, conn)
        except psycopg.OperationalError as e:
            if attempt == 2 or not connection_lost(conn, e):
                raise
            print(  # stderr: the plan job reads the last stdout line as JSON
                f"::warning title=plan connection lost::{type(e).__name__}; running the plan once more on a new connection",
                file=sys.stderr,
            )
        finally:
            conn.close()
    raise AssertionError("unreachable")  # pragma: no cover


def _runner(a, conn, members):
    return stages.FlowRunner(
        conn,
        {m.cik: m for m in members},
        Path(a.out),
        run_url=os.environ.get("RUN_URL", ""),
    )


def _claim_ciks(a, members) -> list[str]:
    """--canary only: the 10 canary companies (the gate's first pass); exclude: everyone else (after the gate passed)."""
    mode = getattr(a, "canary", "any")
    if mode == "any":
        return [m.cik for m in members]
    canary = set(cohort.canary_company_ids())
    want = mode == "only"
    return [m.cik for m in members if (m.company_id in canary) == want]


def _canary_exit(a, conn, members, tally: dict) -> int:
    """--canary only: non-zero, with the reason printed, when this shard leaves canary items without evidence."""
    if getattr(a, "canary", "any") != "only":
        return 0
    why = worker.canary_stranded(
        conn, tally, ciks=_claim_ciks(a, members), dry_run=a.dry_run
    )
    if why is None:
        return 0
    print(f"::error::canary shard {a.shard}: {why}", flush=True)
    return worker.CANARY_NO_EVIDENCE_EXIT


def cmd_work(a, conn, ingest: bool = False) -> int:
    if not ingest and not getattr(a, "dry_run", False) and not worker.admit(conn):
        # adaptive shard start: the connection budget (70, doc 02) has no room for this shard; its items stay queued
        print(
            json.dumps(
                {
                    "tally": {"not_admitted": 1},
                    "shard": a.shard,
                    "peak_connections": worker.PEAK["connections"],
                }
            )
        )
        if getattr(a, "canary", "any") != "only":
            return 0
        return _canary_exit(a, conn, cohort.resolve(conn, a.ranks), {"not_admitted": 1})
    members = cohort.resolve(conn, a.ranks)
    runner = _runner(a, conn, members)
    by_cik = {m.cik: m for m in members}

    def served(cik: str):
        return versions.current(conn, [by_cik[cik]])[cik]

    t_end = (
        time.monotonic() + a.wall_clock
    )  # one wall clock for the item loop AND the proof loop (was 2x)
    stages.WALL_DEADLINE = t_end
    tally = worker.work_loop(
        conn,
        runner,
        proof_only=getattr(a, "proof_only", False) and not ingest,
        stop_check=None if (a.dry_run or ingest) else freshness.should_stop,
        ciks=_claim_ciks(
            a, members
        ),  # never claim an item outside this run's rank set (it has no member row)
        shard=0 if ingest else a.shard,
        shards=1 if ingest else a.shards,
        ingest_only=ingest,
        dry_run=a.dry_run,
        served_versions=served,
        wall_clock_s=a.wall_clock,
    )
    proof_tally = None
    if (
        not ingest
        and not getattr(a, "proof_only", False)
        and getattr(a, "canary", "any")
        != "only"  # the canary gate must not wait behind proof-rule re-proves
        and a.shard < 4
    ):
        # proof-rule re-proves planned by this run's events (stage 4 only): at most 4 shards, modulus 4
        proof_tally = worker.work_loop(
            conn,
            runner,
            stop_check=None if a.dry_run else freshness.should_stop,
            proof_only=True,
            ciks=[m.cik for m in members],
            shard=a.shard,
            shards=min(12, a.shards),
            dry_run=a.dry_run,
            served_versions=None,
            wall_clock_s=max(0, int(t_end - time.monotonic())),
        )
    print(
        json.dumps(
            {
                "tally": tally,
                "peak_connections": worker.PEAK["connections"],
                "proof_tally": proof_tally,
                "shard": a.shard,
                "ingest": ingest,
            }
        )
    )
    return 0 if ingest else _canary_exit(a, conn, members, tally)


def cmd_report(a, conn) -> int:
    q = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
    print(
        "work items by status:",
        dict(q("select status, count(*) from ops.work_item group by 1")),
    )
    print(
        "done in last 24h:",
        q(
            "select count(*) from ops.work_item where status='done' and finished_at > now() - interval '24 hours'"
        )[0][0],
    )
    dl = q(
        "select id, cik, stage, error_class, attempts, created_at::date from ops.work_dead_letter where resolved_at is null order by id"
    )
    print(f"open dead letters: {len(dl)}")
    for r in dl:
        print("  ", *r)
    print(
        "certify requests filed:", q("select count(*) from ops.certify_request")[0][0]
    )
    repo = Path(__file__).resolve().parents[4]
    reg = repo / certify_status.REGISTRY
    if reg.is_file():  # mirror the approver's verdicts into ops.certify_request.status (migration 0138)
        print("certify_request status:", certify_status.sync(conn, reg, repo))
    c = cohort.certification_count(conn)
    print(
        f"certified companies: {c['certified']} / {c['launch']} (launch denominator; "
        f"awaiting first annual {c['awaiting_first_annual']}, excluded {c['excluded']})"
    )
    print(
        f"partially certified companies: {c['partial']} (some cell certificates withdrawn or shown cells uncovered, not counted as certified)"
    )
    print(
        f"withdrawn companies: {c['withdrawn']} (every cell certificate withdrawn; awaiting re-certification)"
    )
    print(f"PASS without a loaded certificate: {c['unloaded']}")
    print(
        "served companies:", q("select count(*) from ops.company_served_version")[0][0]
    )
    print(
        "dead letters older than 24h (SLO 0):",
        q(
            "select count(*) from ops.work_dead_letter where resolved_at is null and created_at < now() - interval '24 hours'"
        )[0][0],
    )
    return 0


def cmd_resolve(a, conn) -> int:
    n = conn.execute(
        "update ops.work_dead_letter set resolved_at = now(), resolution = %s where id = %s and resolved_at is null",
        (f"{a.by}: {a.note}", a.id),
    ).rowcount
    print("resolved" if n else "no open dead letter with that id")
    return 0 if n else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "ingest", "work"):
        p = sub.add_parser(name)
        p.add_argument("--ranks", default="1-100")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--shards", type=int, default=8)
        p.add_argument("--shard", type=int, default=0)
        p.add_argument("--base")
        p.add_argument("--head")
        p.add_argument("--out", default=".runs/orchestrator")
        p.add_argument("--proof-only", action="store_true")
        p.add_argument("--tickers", default="")
        p.add_argument("--label", default="manual")
        p.add_argument("--canary-label", default="")
        p.add_argument("--canary", choices=("any", "only", "exclude"), default="any")
        p.add_argument("--resolver-batch", type=int, default=25)
        p.add_argument("--stale-cap", type=int, default=producers.STALE_RESOLVE_CAP)
        p.add_argument("--stale-proofs-full", action="store_true")
        p.add_argument("--wall-clock", type=int, default=19000)
    sub.add_parser("report")
    for name in ("reprove", "proof-counts"):
        p = sub.add_parser(name)
        p.add_argument("--ranks", default="101-1000")
        p.add_argument("--label", default="reprove")
        p.add_argument("--tickers", default="")
        p.add_argument("--only-stale", action="store_true")
        p.add_argument("--full", action="store_true")
        p.add_argument("--shards", type=int, default=4)
        p.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("resolve-dead-letter")
    r.add_argument("--id", type=int, required=True)
    r.add_argument("--by", required=True)
    r.add_argument("--note", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        return run_plan(a)
    conn = connect_resilient() if a.cmd in ("work", "ingest") else connect()
    if a.cmd == "reprove":
        return cmd_reprove(a, conn)
    if a.cmd == "proof-counts":
        return cmd_counts(a, conn)
    if a.cmd == "ingest":
        return cmd_work(a, conn, ingest=True)
    if a.cmd == "work":
        return cmd_work(a, conn)
    if a.cmd == "report":
        return cmd_report(a, conn)
    return cmd_resolve(a, conn)


if __name__ == "__main__":
    sys.exit(main())
