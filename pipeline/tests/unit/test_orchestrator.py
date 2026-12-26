"""Orchestrator (PIPELINE.md M4): event log, planner, sweep, worker, stage runner. DB tests run on Postgres 16
(SCROONER_TEST_DATABASE_URL; CI: postgres:16) over migrations 0135 and 0136 on a throwaway database copy."""

import argparse
import itertools
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.orchestrator import __main__ as orchestrator_cli
from scrooner_pipeline.orchestrator import (
    certify_status,
    cohort,
    planner,
    producers,
    stages,
    store,
    versions,
    worker,
)
from scrooner_pipeline.orchestrator.worker import has_flag

DB = Path(__file__).parents[2] / "db"
SQL135 = (DB / "migrations/0135_exception_queue.sql").read_text()
SQL136 = (DB / "migrations/0136_pipeline_event_work_items.sql").read_text()


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        # The copy carries every migration (CI: postgres:16 over pipeline/db/migrations), so `core`, `fsn` and `analytics` exist.
        # Each test owns its lake: drop them and give the planner's ingest gate (planner._has_fsn) a real fsn.filing
        # with the companies these tests queue already ingested; `lake` below adds its own companies and filings.
        c.execute("drop schema if exists ops, core, fsn, analytics cascade")
        c.execute(SQL135)
        c.execute(SQL136)
        c.execute(
            # form/period: the ingest gate counts ANNUAL filings only (store.ANNUAL_FORMS); a 3-column insert is a 10-K
            "create schema fsn; create table fsn.filing (id bigint primary key, cik text, accession text, "
            "form text not null default '10-K', period date default '2025-12-31')"
        )
        c.execute(
            "insert into fsn.filing select 1000 + n, cik, 'ingested-' || cik "
            "from unnest(array['1','2','3','10','20']) with ordinality as t(cik, n)"
        )
        c.commit()
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        yield c


def ev(conn, cik="1", cause="rule_version", **v):
    assert store.emit_event(
        conn, cik=cik, cause=cause, versions=v or {"rule": "r1"}, source="test"
    ) in (True, False)


def items(conn, where="true"):
    return conn.execute(
        f"select cik, from_stage, status, causes, dry_run from ops.work_item where {where} order by id"
    ).fetchall()


# ---- migration ---------------------------------------------------------------------------------------------------
def test_event_idempotent_and_star_scope(conn):
    assert (
        store.emit_event(
            conn, cik="1", cause="rule_version", versions={"a": 1}, source="t"
        )
        is True
    )
    assert (
        store.emit_event(
            conn, cik="1", cause="rule_version", versions={"a": 1}, source="t"
        )
        is False
    )
    with pytest.raises(psycopg.errors.CheckViolation):  # new_filing must name a company
        store.emit_event(
            conn, cik="*", cause="new_filing", versions={"a": 1}, source="t"
        )
    with pytest.raises(ValueError):
        store.emit_event(conn, cik="1", cause="nope", versions={}, source="t")


def test_one_queued_and_one_running_per_company(conn):
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) values ('1',3,'{}','{}',repeat('a',64))"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) values ('1',3,'{}','{}',repeat('b',64))"
        )
    with pytest.raises(psycopg.errors.CheckViolation):  # running needs a lease
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status) values ('2',3,'{}','{}',repeat('a',64),'running')"
        )


# ---- planner -----------------------------------------------------------------------------------------------------
def test_duplicate_and_overlapping_events_collapse_to_one_item_with_earliest_stage(
    conn,
):
    ev(conn, "1", "rule_version", rule="a")
    ev(conn, "1", "rule_version", rule="a")  # duplicate: the event row is not repeated
    ev(conn, "1", "new_filing", accessions=["x"], from_stage=1)
    rep = planner.plan_events(conn)
    assert rep.events == 2 and rep.queued == 1 and rep.merged == 1
    (row,) = items(conn)
    assert (
        row[1] == 1
        and row[2] == "pending"
        and sorted(row[3]) == ["new_filing", "rule_version"]
    )
    assert conn.execute("select count(*) from ops.work_item_event").fetchone()[0] == 2
    assert planner.plan_events(conn).events == 0  # planned events are not planned again


class Usage:
    def __init__(self, m):
        self.m = m

    def companies(self, rule_id):
        return self.m.get(rule_id)


def test_rule_event_targets_only_affected_companies_and_never_fans_out(conn):
    ev(conn, "*", "rule_version", rule="R1")
    ev(conn, "*", "rule_version", rule="R2")
    rep = planner.plan_events(conn, Usage({"R1": ["10", "20"], "R2": None}))
    assert items(conn) == [
        ("10", 3, "pending", ["rule_version"], False),
        ("20", 3, "pending", ["rule_version"], False),
    ]
    assert (
        rep.unscoped == 1
    )  # R2: the index cannot say, so nothing is queued for anyone
    assert (
        conn.execute(
            "select plan_outcome from ops.pipeline_event where versions->>'rule'='R2'"
        ).fetchone()[0]
        == "unscoped"
    )


def test_a_plan_with_no_usage_index_leaves_an_all_company_rule_event_for_the_full_plan(
    conn,
):
    """The tickers and reprove plans call plan_events(conn, None, cohort=...). They must not consume a '*' rule event
    (2026-12-04..25: 9 of 9 proof-rule bumps were marked 'unscoped' by such plans and reached no company).
    Mutation: drop `and (cik <> '*' or %s)` and the event is planned as unscoped here."""
    ev(conn, "*", "rule_version", rule="R1")
    ev(conn, "10", "new_filing", accession="a1")
    rep = planner.plan_events(conn, None, cohort={"10"})
    assert rep.unscoped == 0 and rep.events == 1
    assert conn.execute(
        "select planned_at is null, plan_outcome from ops.pipeline_event where cik = '*'"
    ).fetchone() == (True, None)
    # the full plan, which has the usage index, then scopes it
    rep = planner.plan_events(conn, Usage({"R1": ["10"]}))
    assert rep.unscoped == 0
    assert conn.execute(
        "select planned_at is not null from ops.pipeline_event where cik = '*'"
    ).fetchone()[0]


def test_rule_event_for_a_company_not_ingested_is_blocked_on_ingest(conn):
    ev(
        conn, "99", "rule_version", rule="a"
    )  # 99 has no fsn.filing row: stage 3 cannot run yet
    ev(conn, "1", "rule_version", rule="a")
    rep = planner.plan_events(conn)
    assert rep.blocked_on_ingest == 1 and rep.queued == 1
    assert items(conn) == [
        ("99", 3, "blocked_on_ingest", ["rule_version"], False),
        ("1", 3, "pending", ["rule_version"], False),
    ]
    conn.execute("insert into fsn.filing values (9999, '99', 'z-1')")
    assert (
        planner.unblock_ingested(conn) == 1
        and items(conn, "cik='99'")[0][2] == "pending"
    )


def test_cohort_leaves_other_events_unplanned(conn):
    ev(conn, "1", "rank_change", rank_set="1-2")
    ev(conn, "2", "rank_change", rank_set="1-2")
    planner.plan_events(conn, cohort={"1"})
    assert [r[0] for r in items(conn)] == ["1"]
    assert (
        conn.execute(
            "select count(*) from ops.pipeline_event where planned_at is null"
        ).fetchone()[0]
        == 1
    )
    planner.plan_events(conn, cohort={"2"})
    assert [r[0] for r in items(conn)] == ["1", "2"]


def test_already_done_is_not_planned_again(conn):
    ev(conn, "1", "rule_version", rule="a")
    planner.plan_events(conn)
    conn.execute("update ops.work_item set status='done', finished_at=now()")
    store.emit_event(
        conn, cik="1", cause="rule_version", versions={"rule": "a", "n": 2}, source="t"
    )
    assert planner.plan_events(conn).queued == 1  # different versions: new work
    conn.execute(
        "update ops.work_item set status='done', finished_at=now() where status='pending'"
    )


def test_sweep_plans_lagging_companies_once(conn):
    cur = {"1": {"d": "v2"}, "2": {"d": "v2"}, "3": {"d": "v2"}}
    for cik in ("2",):  # 2 is served at the current versions
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',repeat('c',64),'done',now())",
            (cik,),
        )
        wid = conn.execute("select max(id) from ops.work_item").fetchone()[0]
        conn.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) values (%s,%s,%s,%s)",
            (cik, json.dumps(cur[cik]), store.versions_hash(cur[cik]), wid),
        )
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
        "values ('3',3,'{}','{}',repeat('d',64),'dead',now())"
    )
    wid3 = conn.execute("select max(id) from ops.work_item").fetchone()[0]
    conn.execute(
        "insert into ops.work_dead_letter (work_item_id, cik, error_class, error, attempts) values (%s,'3','x','e',3)",
        (wid3,),
    )
    rep = planner.sweep(conn, cur)
    assert rep.queued == 1
    assert [r[0] for r in items(conn, "status='pending'")] == [
        "1"
    ]  # 2 is current, 3 waits for its dead letter owner
    assert planner.sweep(conn, cur).queued == 0  # idempotent
    conn.execute("update ops.work_dead_letter set resolved_at = now()")
    assert (
        planner.sweep(conn, cur).queued == 1
    )  # resolving the dead letter re-opens the company to the sweep


# ---- worker ------------------------------------------------------------------------------------------------------
class Fake:
    """Runner double: records the stage order; `plan` maps (stage, call number) -> exception to raise."""

    def __init__(self, plan=None):
        self.calls, self.plan, self.n = [], plan or {}, {}

    def run(self, stage, item):
        self.n[stage] = self.n.get(stage, 0) + 1
        self.calls.append((item.cik, stage))
        exc = self.plan.get((item.cik, stage, self.n[stage]))
        if exc:
            raise exc
        return worker.StageResult("done", {"s": stage})


def queue(conn, cik, from_stage=3, dry=False):
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, dry_run) "
        "values (%s,%s,'{rule_version}','{}',%s,%s)",
        (cik, from_stage, store.versions_hash({"c": cik}), dry),
    )


def loop(conn, runner, **kw):
    return worker.work_loop(
        conn,
        runner,
        backoff_base=0,
        idle_wait_s=0,
        wall_clock_s=30,
        log=lambda s: None,
        served_versions=lambda cik: {"served": cik},
        **kw,
    )


def test_stages_run_in_order_and_certify_is_last(conn):
    queue(conn, "1", from_stage=1)
    queue(conn, "2", from_stage=3)
    r = Fake()
    assert (
        loop(conn, r, shards=1, ingest_only=False)["done"] == 1
    )  # item 1 still waits for stage 1: a shard leaves it
    assert [c for c in r.calls if c[0] == "2"] == [
        ("2", 3),
        ("2", 4),
        ("2", 6),
        ("2", 5),
    ]
    t = loop(conn, r, ingest_only=True)
    assert t["released"] == 1 and ("1", 1) in r.calls and ("1", 2) not in r.calls
    loop(conn, r)
    assert [c[1] for c in r.calls if c[0] == "1"] == [1, 2, 3, 4, 6, 5]
    assert (
        conn.execute("select count(*) from ops.company_served_version").fetchone()[0]
        == 2
    )


def test_resume_runs_only_unfinished_stages(conn):
    queue(conn, "1")
    r1 = Fake({("1", 6, 1): worker.Transient("pooler dropped")})
    loop(conn, r1, max_items=1)
    assert [c[1] for c in r1.calls] == [3, 4, 6]
    assert conn.execute("select status, attempts from ops.work_item").fetchone() == (
        "retry_wait",
        1,
    )
    r2 = Fake()
    assert loop(conn, r2)["done"] == 1
    assert [c[1] for c in r2.calls] == [
        6,
        5,
    ]  # 3 and 4 were checkpointed and are not run again


def test_transient_retried_three_times_then_dead_lettered_with_queue_row(conn):
    queue(conn, "1")
    queue(conn, "2")
    fails = {
        ("1", 3, n): worker.Transient("503 Service Unavailable") for n in (1, 2, 3)
    }
    r = Fake(fails)
    t = loop(conn, r)
    assert conn.execute(
        "select status, attempts, error_class from ops.work_item where cik='1'"
    ).fetchone() == ("dead", 3, "transient")
    assert [c for c in r.calls if c[0] == "1"] == [
        ("1", 3)
    ] * 3  # tried exactly 3 times
    assert (
        conn.execute("select status from ops.work_item where cik='2'").fetchone()[0]
        == "done"
    )  # never blocked
    assert t["dead"] == 1 and t["done"] == 1
    dl = conn.execute(
        "select cik, stage, owner, resolved_at from ops.work_dead_letter"
    ).fetchall()
    assert dl == [("1", 3, "data_engineer", None)]
    q = conn.execute(
        "select kind, owner_lane, root_cause_family from ops.exception_queue"
    ).fetchall()
    assert q == [("DEAD_LETTER", "data_engineer", "orchestrator:transient")]


def test_permanent_error_dead_letters_at_once_and_rerun_resolves(conn):
    queue(conn, "1")
    loop(conn, Fake({("1", 3, 1): worker.Permanent("exit 31", "exit_31")}))
    assert conn.execute("select status, attempts from ops.work_item").fetchone() == (
        "dead",
        1,
    )
    queue(
        conn, "1"
    )  # a rerun is planned while the dead letter is open: the claim skips it
    assert loop(conn, Fake())["done"] == 0
    conn.execute(
        "update ops.work_dead_letter set resolved_at = now(), resolution = 'fixed rule'"
    )
    assert loop(conn, Fake())["done"] == 1
    assert (
        conn.execute(
            "select count(*) from ops.work_dead_letter where resolved_at is null"
        ).fetchone()[0]
        == 0
    )


def test_infrastructure_dead_letter_does_not_block_a_newer_item(conn):
    """JPM 2026-12-19/20: a 2026-12-08 transient dead letter kept every later item (the canary event's) pending forever,
    so the canary gate saw no flow result. A transient or lease_expired dead letter yields to an item planned after it;
    a data (permanent) dead letter, and an item planned before the dead letter, still wait for the owner."""
    cases = (
        ("1", "transient", 0),
        ("2", "lease_expired", 0),
        ("3", "exit_31", 0),
        ("10", "transient", 2),
    )
    for cik, cls, item_age_days in cases:
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at, created_at) "
            "values (%s,3,'{}','{}',repeat('b',64),'dead',now()-interval '1 day',now()-interval '3 days')",
            (cik,),
        )
        wid = conn.execute("select max(id) from ops.work_item").fetchone()[0]
        conn.execute(
            "insert into ops.work_dead_letter (work_item_id, cik, error_class, error, attempts, created_at) "
            "values (%s,%s,%s,'e',3,now()-interval '1 day')",
            (wid, cik, cls),
        )
        conn.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, created_at) "
            "values (%s,3,'{}','{}',repeat('a',64),'pending',now()-make_interval(days => %s))",
            (cik, item_age_days),
        )  # age 0: a new event after the dead letter; age 2: planned before it
    got = []
    while (it := worker.claim(conn, who="w")) is not None:
        got.append(it.cik)
        conn.execute("update ops.work_item set status='done' where id=%s", (it.id,))
    assert sorted(got) == [
        "1",
        "2",
    ]  # exit_31 (a data failure) and the older item still wait for the owner


def test_clean_rerun_auto_resolves_the_dead_letter(conn):
    queue(conn, "1")
    loop(conn, Fake({("1", 4, 1): worker.Permanent("x", "exit_31")}))
    conn.execute("update ops.work_dead_letter set resolved_at = null")
    # a run that finishes clean resolves it
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, locked_by, lease_expires_at) "
        "values ('1',3,'{}','{}',repeat('e',64),'running','w',now()+interval '1 hour') returning id"
    )
    wid = conn.execute("select max(id) from ops.work_item").fetchone()[0]
    worker.finish(conn, worker.Item(wid, "1", 3, [], {}, False, 0, "w"), {"v": 1})
    assert conn.execute(
        "select resolution, resolved_at is not null from ops.work_dead_letter"
    ).fetchone() == ("rerun_passed", True)


def test_expired_lease_is_reaped_and_counts_an_attempt(conn):
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, locked_by, lease_expires_at, attempts) "
        "values ('1',3,'{}','{}',repeat('a',64),'running','w',now()-interval '1 minute',2)"
    )
    assert worker.reap_expired(conn) == 1
    assert conn.execute("select status, attempts from ops.work_item").fetchone() == (
        "dead",
        3,
    )
    assert (
        conn.execute("select error_class from ops.work_dead_letter").fetchone()[0]
        == "lease_expired"
    )


def test_shards_are_company_disjoint_and_dry_run_is_not_served(conn):
    for c in ("10", "11", "12", "13"):
        queue(conn, c)
    a = Fake()
    loop(
        conn, a, shard=0, shards=2, max_items=2
    )  # its own modulus first: 10 and 12, never 11/13 while it has its own
    assert [c for c, _ in a.calls if _ == 3] == ["10", "12"]
    b = Fake()
    loop(conn, b, shard=1, shards=2)
    assert {c for c, _ in b.calls} == {"11", "13"}
    queue(conn, "20", dry=True)
    d = Fake()
    assert loop(conn, d, dry_run=True)["done"] == 1
    assert (
        conn.execute(
            "select count(*) from ops.company_served_version where cik='20'"
        ).fetchone()[0]
        == 0
    )


def test_worker_bug_is_dead_lettered_not_raised(conn):
    queue(conn, "1")
    loop(conn, Fake({("1", 3, 1): KeyError("boom")}))
    assert (
        conn.execute("select error_class from ops.work_item").fetchone()[0]
        == "worker_bug"
    )


def test_autocommit_is_required(isolated_database_url, conn):
    with psycopg.connect(isolated_database_url) as c:
        with pytest.raises(RuntimeError):
            worker.claim(c, who="w")


def test_backpressure_waits_while_connections_exceed_the_threshold(conn):
    slept = []
    assert worker.backpressure(conn, limit=10_000, sleep=slept.append) == 0
    n = worker.backpressure(
        conn, limit=0, sleep=slept.append, max_waits=3
    )  # always above: bounded, never forever
    assert n == 3 and len(slept) == 3


# ---- stage runner --------------------------------------------------------------------------------------------------
def test_classify_transient_vs_permanent():
    assert isinstance(
        stages.classify(
            31, "psycopg.OperationalError: server closed the connection unexpectedly", 4
        ),
        worker.Transient,
    )
    assert isinstance(
        stages.classify(1, "HTTP 503 Service Unavailable from sec.gov", 1),
        worker.Transient,
    )
    p = stages.classify(11, "KeyError: 'cik'", 3)
    assert isinstance(p, worker.Permanent) and p.error_class == "exit_11"
    assert stages.classify(90, "zstd missing", 3).error_class == "zstd_missing"


def _gate_repo(tmp_path, decision="PASS"):
    """A fake repo root: summary file, flow result line, and a run_cmd double that writes the gate's files."""
    (tmp_path / "data-team/strategy").mkdir(parents=True)
    (tmp_path / "doc/data-moat/team/top1000").mkdir(parents=True)
    (tmp_path / "doc/data-moat/team/top1000/universe_5000.csv").write_text(
        "rank,ticker,company_id\n1,AAA,7\n"
    )
    (tmp_path / "data-team/tags/line_map/resolver").mkdir(parents=True)
    (tmp_path / "data-team/tags/line_map/resolver/AAA.csv").write_text("ticker\nAAA\n")
    (tmp_path / ".runs/top100_flow").mkdir(parents=True)
    (tmp_path / ".runs/top100_flow/flow_results.tsv").write_text(
        "10:00Z\t7\tAAA shown 5/5 100 open=0 GATE_READY\n"
    )
    (tmp_path / "pipeline/src/scrooner_pipeline/proof").mkdir(parents=True)
    (tmp_path / "pipeline/src/scrooner_pipeline/proof/prove.py").write_text(
        'DETECTOR_VERSION = "dv1"\n'
    )
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        if "top100_gate.py" in " ".join(cmd):
            pub = Path(cmd[cmd.index("--out-dir") + 1])
            (pub / "gate.json").write_text(
                json.dumps({"decision": decision, "reason": "r"})
            )
            if decision == "PASS":
                (pub / "AAA-coverage-2026-11-29.csv").write_text("a,b\n1,2\n")
                (pub / "AAA-request-2026-11-29.md").write_text("# req\n")
            return (0 if decision == "PASS" else 1), ""
        return 0, ""

    return cmds, run_cmd


def _runner(conn, tmp_path, run_cmd):
    m = cohort.Member(1, "AAA", 7, "1")
    return stages.FlowRunner(
        conn, {"1": m}, tmp_path / "out", root=tmp_path, run=run_cmd
    )


def _stage4_row(conn, wid, detail):
    conn.execute(
        "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, detail) values (%s,4,'prove','done',0,%s::jsonb)",
        (wid, json.dumps(detail)),
    )


def test_certify_stage_files_one_request_and_never_a_verdict(conn, tmp_path):
    cmds, run_cmd = _gate_repo(tmp_path)
    queue(conn, "1")
    wid = conn.execute("select id from ops.work_item").fetchone()[0]
    item = worker.Item(wid, "1", 3, [], {}, False, 0)
    _stage4_row(conn, wid, {"held": None, "gate_ready": True})
    r = _runner(conn, tmp_path, run_cmd)
    res = r.stage5(item)
    assert res.detail["filed"] is True and res.detail["request_path"].endswith(
        "AAA-request-2026-11-29.md"
    )
    assert (
        r.stage5(item).detail["filed"] is False
    )  # same ticker + coverage sha + judge: filed once
    assert conn.execute(
        "select ticker, judge_version from ops.certify_request"
    ).fetchall() == [("AAA", "dv1+gate@1")]
    # read-only: the only commands are the open-shown extract and the gate; nothing records a verdict or a certificate
    assert all(
        ("certify_display" not in " ".join(c) and "record_verdict" not in " ".join(c))
        for c in cmds
    )
    tables = {
        t
        for (t,) in conn.execute(
            "select table_name from information_schema.tables where table_schema='ops'"
        )
    }
    assert not any(
        "certificate" in t or "verdict" in t or "registry" in t for t in tables
    )


def test_certify_stage_files_nothing_when_the_flow_line_is_not_gate_ready(
    conn, tmp_path
):
    """The file gate passes but the verifier self-check left the company NOT_GATE_READY (LLY 2026-12-05: the self-check
    errored on a statement timeout): no request, and the summary note says why."""
    _, run_cmd = _gate_repo(tmp_path)
    cv = tmp_path / ".runs/top100_flow/run_c7/coverage"
    cv.mkdir(parents=True)
    (cv / "top100-coverage-summary.csv").write_text(
        "company_id,gate_ready,note\n"
        '7,no,"verifier self-check: 0 opened, error QueryCanceled: canceling statement due to statement timeout"\n'
    )
    queue(conn, "1")
    wid = conn.execute("select id from ops.work_item").fetchone()[0]
    _stage4_row(conn, wid, {"held": None, "gate_ready": False})
    res = _runner(conn, tmp_path, run_cmd).stage5(
        worker.Item(wid, "1", 3, [], {}, False, 0)
    )
    assert res.detail["filed"] is False and res.detail["decision"] == "NOT_GATE_READY"
    assert "QueryCanceled" in res.detail["reason"]
    assert conn.execute("select count(*) from ops.certify_request").fetchone()[0] == 0
    # the same company once the self-check clears: filed
    conn.execute(
        """update ops.work_item_stage set detail = '{"held": null, "gate_ready": true}'"""
    )
    res = _runner(conn, tmp_path, run_cmd).stage5(
        worker.Item(wid, "1", 3, [], {}, False, 0)
    )
    assert res.detail["filed"] is True


def test_certify_stage_files_nothing_on_gate_fail_or_held_or_dry_run(conn, tmp_path):
    cmds, run_cmd = _gate_repo(tmp_path, "FAIL")
    queue(conn, "1")
    wid = conn.execute("select id from ops.work_item").fetchone()[0]
    r = _runner(conn, tmp_path, run_cmd)
    _stage4_row(conn, wid, {"held": None, "gate_ready": True})
    assert r.stage5(worker.Item(wid, "1", 3, [], {}, False, 0)).detail["filed"] is False
    assert r.stage5(worker.Item(wid, "1", 3, [], {}, True, 0)).status == "skipped"
    conn.execute(
        'update ops.work_item_stage set detail = \'{"held": "HELD_CERTIFIED"}\''
    )
    cmds.clear()
    assert r.stage5(worker.Item(wid, "1", 3, [], {}, False, 0)).status == "skipped"
    # a held company still writes its open-shown evidence (the canary gate reads it), but runs no gate
    joined = [" ".join(c) for c in cmds]
    assert any("top100_open_shown.py" in c and c.endswith("publish_c7") for c in joined)
    assert not any("top100_gate.py" in c for c in joined)
    assert conn.execute("select count(*) from ops.certify_request").fetchone()[0] == 0


def test_flow_stage_refuses_a_company_outside_the_summary_file(conn, tmp_path):
    cmds, run_cmd = _gate_repo(tmp_path)
    r = stages.FlowRunner(
        conn,
        {"9": cohort.Member(150, "ZZZ", 999, "9")},
        tmp_path / "out",
        root=tmp_path,
        run=run_cmd,
    )
    with pytest.raises(worker.Permanent) as e:
        r.stage3(worker.Item(1, "9", 3, [], {}, False, 0))
    assert e.value.error_class == "cohort_unsupported" and not cmds


def test_flow_stage_dead_letters_a_member_without_a_ticker(conn, tmp_path):
    """A rank-source row with no ticker asked for resolver/.csv and sat in blocked_on_resolver forever (17 items,
    2026-12-06). Mutation: drop the ticker check -> Blocked('blocked_on_resolver') instead of the cohort_no_ticker dead letter."""
    cmds, run_cmd = _gate_repo(tmp_path)
    (tmp_path / "doc/data-moat/team/top1000/universe_5000.csv").write_text(
        "rank,ticker,company_id\n1,AAA,7\n2,,8\n"
    )
    r = stages.FlowRunner(
        conn,
        {"8": cohort.Member(2, "", 8, "8")},
        tmp_path / "out",
        root=tmp_path,
        run=run_cmd,
    )
    with pytest.raises(worker.Permanent) as e:
        r.stage3(worker.Item(1, "8", 3, [], {}, False, 0))
    assert e.value.error_class == "cohort_no_ticker" and not cmds


def test_flow_stage_maps_exit_codes_to_stage_and_class(conn, tmp_path):
    _, _ = _gate_repo(tmp_path)

    def bad(cmd, *, log, env=None, cwd=None, timeout=0):
        return 31, "proof failed: server closed the connection unexpectedly"

    r = _runner(conn, tmp_path, bad)
    with pytest.raises(worker.Transient) as e:
        r.stage3(worker.Item(1, "1", 3, [], {}, False, 0))
    assert e.value.stage == 4


def test_ingest_sets_one_request_per_second(conn, tmp_path):
    seen = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        seen.append((cmd, env))
        _nightly_report(cmd)
        return 0, ""

    r = _runner(conn, tmp_path, run_cmd)
    r.stage1(worker.Item(1, "1", 1, [], {}, False, 0))
    assert seen and all(e["SCROONER_EDGAR_MAX_RPS"] == "1" for _, e in seen)


def test_ingest_load_failure_is_classified_not_swallowed(conn, tmp_path):
    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        if "nightly" in cmd:
            d = Path(cmd[cmd.index("--out") + 1])
            d.mkdir(parents=True, exist_ok=True)
            (d / "ciks.txt").write_text("1")
            return 0, ""
        return 1, "HTTP 503 Service Unavailable"

    with pytest.raises(worker.Transient) as e:
        _runner(conn, tmp_path, run_cmd).stage1(
            worker.Item(1, "1", 1, [], {}, False, 0)
        )
    assert e.value.stage == 1


def _nightly_report(cmd, ciks="", **report):
    """What `scrooner-fsn nightly` leaves behind: its report and the CIKs it built."""
    if "nightly" not in cmd:
        return
    out = Path(cmd[cmd.index("--out") + 1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "ciks.txt").write_text(ciks)
    Path(cmd[cmd.index("--report") + 1]).write_text(json.dumps(report))


def _ingest(conn, tmp_path, *accessions, ciks="", **report):
    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        _nightly_report(cmd, ciks, **report)
        return 0, ""

    versions = {"new_filing": [{"accessions": list(accessions), "from_stage": 1}]}
    return _runner(conn, tmp_path, run_cmd).stage1(
        worker.Item(1, "1", 1, ["new_filing"], versions, False, 0)
    )


def _ingest_queue(conn):
    return conn.execute(
        "select detail from ops.exception_queue where root_cause_family = 'ingest:not_in_fsn_store' order by detail"
    ).fetchall()


def test_ingest_is_done_only_when_the_accessions_are_in_fsn_filing(conn, tmp_path):
    result = _ingest(conn, tmp_path, "ingested-1")
    assert (result.status, result.detail["checked"]) == ("done", 1)


@pytest.mark.parametrize(
    "report,ciks",
    [
        ({"filings": [{"accession": "a-1"}], "deferred": [{"accession": "a-1"}]}, ""),
        (
            {
                "filings": [{"accession": "a-1"}],
                "failed": [{"accession": "a-1", "error": "ReadTimeout('x')"}],
            },
            "",
        ),
        ({"filings": [{"accession": "a-1"}]}, "1"),  # built, the load left it out
    ],
)
def test_ingest_miss_a_retry_can_fix_is_transient(conn, tmp_path, report, ciks):
    with pytest.raises(worker.Transient) as e:
        _ingest(conn, tmp_path, "a-1", ciks=ciks, **report)
    assert e.value.stage == 1 and "a-1" in str(e.value)


def test_ingest_miss_no_retry_can_fix_is_queued_with_its_reason_never_done(
    conn, tmp_path
):
    report = {
        "filings": [{"accession": "a-1"}],
        "failed": [{"accession": "a-1", "error": "ConversionError('no instance')"}],
    }
    result = _ingest(conn, tmp_path, "a-1", "a-2", "ingested-1", **report)
    assert result.status == "skipped" and set(result.detail["missing"]) == {
        "a-1",
        "a-2",
    }
    (one,), (two,) = _ingest_queue(conn)
    assert one.startswith("a-1: build failed: ConversionError") and two.startswith(
        "a-2: not selected"
    )
    _ingest(conn, tmp_path, "a-1", "a-2", **report)
    assert (
        len(_ingest_queue(conn)) == 2
    )  # one row per filing, however often it is retried


# ---- cohort, versions, producers ----------------------------------------------------------------------------------
def test_parse_ranks():
    assert cohort.parse_ranks("1-100") == (1, 100) and cohort.parse_ranks(
        "101-500"
    ) == (101, 500)
    for bad in ("0-5", "5-1", "1-6000", "x", ""):
        with pytest.raises(ValueError):
            cohort.parse_ranks(bad)


def test_resolver_rows_sha_ignores_resolver_version_only(tmp_path):
    d = tmp_path / "data-team/tags/line_map/resolver"
    d.mkdir(parents=True)
    f = d / "AAA.csv"
    f.write_text("ticker,data_point,value,resolver_version\nAAA,x,1,.92\n")
    a = versions.resolver_rows_sha("AAA", tmp_path)
    f.write_text("ticker,data_point,value,resolver_version\nAAA,x,1,.93\n")
    assert versions.resolver_rows_sha("AAA", tmp_path) == a
    f.write_text("ticker,data_point,value,resolver_version\nAAA,x,2,.93\n")
    assert versions.resolver_rows_sha("AAA", tmp_path) != a
    assert versions.resolver_rows_sha("NOPE", tmp_path) == "none"


@pytest.fixture
def lake(conn):
    conn.execute("create schema if not exists core; create schema if not exists fsn;")
    conn.execute(
        "create table core.company (id bigint primary key, cik text, primary_ticker text)"
    )
    conn.execute(
        "create table core.filing (id bigint primary key, company_id bigint, accession_number text, form text, period_of_report date)"
    )
    conn.execute("insert into core.company values (1,'111','AAA'),(2,'222','BBB')")
    conn.execute(
        "insert into core.filing values (1,1,'a-1','10-K','2024-12-31'),(2,1,'a-2','10-Q','2025-03-31'),"
        "(3,2,'b-1','10-K','2024-12-31'),(4,2,'b-0','10-K','2010-12-31'),(5,1,'a-3','8-K','2025-04-01')"
    )
    conn.execute("insert into fsn.filing values (1,'111','a-1'),(2,'222','b-1')")
    return conn


def test_new_filing_producer_only_missing_periodic_filings(lake):
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    assert (
        producers.new_filings(lake, ms) == 1
    )  # AAA's 10-Q only: 8-K is not periodic, BBB's 2010 10-K is before 2014
    assert producers.new_filings(lake, ms) == 0  # idempotent
    v = lake.execute("select cik, versions from ops.pipeline_event").fetchall()
    assert v == [("111", {"accessions": ["a-2"], "from_stage": 1, "ingest": 2})]


def test_rank_change_producer_skips_served_companies_and_versions_current(lake):
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    lake.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) values ('111',3,'{}','{}',repeat('a',64),'done',now())"
    )
    lake.execute(
        "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) select '111','{}',repeat('a',64),id from ops.work_item"
    )
    assert producers.rank_changes(lake, ms, "1-2") == 1
    assert lake.execute("select cik from ops.pipeline_event").fetchone()[0] == "222"
    fs = versions.filings_sha(lake, ["111", "222", "333"])
    assert fs["333"] == "none" and fs["111"] != fs["222"]


def test_display_contract_lag_reproves_only_companies_with_unbadged_shown_rows(lake):
    # 2026-12-21: 56 served companies kept pre-0140 SHOWN rows without a badge; the sweep never saw them (inputs unchanged)
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    assert producers.display_contract_lag(lake, ms) == 0  # no badge column yet
    lake.execute(
        "create schema analytics; create table analytics.cell_display_state (company_id bigint, data_point text, "
        "display text, badge text)"
    )
    lake.execute(
        "insert into analytics.cell_display_state values (1,'revenue','SHOWN_VALUE',null),(1,'assets','SHOWN_VALUE',"
        "'as_printed'),(2,'revenue','SHOWN_VALUE','as_printed'),(2,'capex','OPEN',null),(3,'revenue','SHOWN_VALUE',null)"
    )
    assert (
        producers.display_contract_lag(lake, ms) == 1
    )  # AAA only; 3 is outside the cohort
    assert (
        producers.display_contract_lag(lake, ms) == 0
    )  # idempotent per (company, contract)
    rows = lake.execute(
        "select cik, cause, versions from ops.pipeline_event"
    ).fetchall()
    want = {
        "display_contract": producers.DISPLAY_CONTRACT,
        "from_stage": 4,
        "proof_only": True,
    }
    assert rows == [("111", "rule_version", want)]
    planner.plan_events(lake, None, cohort={"111", "222"})
    assert [(r[0], r[1], r[2]) for r in items(lake)] == [("111", 4, "pending")]
    versions_of_item = lake.execute("select versions from ops.work_item").fetchone()[0]
    assert worker.is_proof_only(versions_of_item)


def test_display_contract_lag_covers_every_chunk(lake):
    lake.execute(
        "create schema analytics; create table analytics.cell_display_state (company_id bigint, data_point text, "
        "display text, badge text)"
    )
    lake.execute(
        "insert into analytics.cell_display_state values (1,'revenue','SHOWN_VALUE',null), (1,'sbc','SHOWN_VALUE',null), "
        "(2,'revenue','SHOWN_VALUE','x'), (3,'revenue','SHOWN_VALUE',null)"
    )
    ms = [
        cohort.Member(i, t, i, str(i) * 3)
        for i, t in ((1, "AAA"), (2, "BBB"), (3, "CCC"))
    ]
    assert (
        producers.display_contract_lag(lake, ms, chunk=1) == 2
    )  # AAA and CCC, once each


def test_rule_changes_emits_only_changed_companies(lake, tmp_path):
    root = Path(__file__).parents[3]
    # a throwaway git repo with the real script: AAA's resolver rows change in the second commit, BBB's do not
    r = tmp_path / "r"
    (r / "scripts/ci").mkdir(parents=True)
    (r / "pipeline").symlink_to(
        Path(__file__).parents[2]
    )  # the script imports common.handoff from here
    (r / "scripts/ci/top100_changed.py").write_text(
        (root / "scripts/ci/top100_changed.py").read_text()
    )
    (r / "data-team/strategy").mkdir(parents=True)
    (r / "data-team/strategy/top100-coverage-summary.csv").write_text(
        "rank,ticker,company_id\n1,AAA,1\n2,BBB,2\n"
    )
    rd = r / "data-team/tags/line_map/resolver"
    rd.mkdir(parents=True)
    hdr = "cik,ticker,data_point,period_end,grain,value,resolver_version\n"
    (rd / "AAA.csv").write_text(hdr + "111,AAA,x,2024-12-31,FY,1,.92\n")
    (rd / "BBB.csv").write_text(hdr + "222,BBB,x,2024-12-31,FY,1,.92\n")
    g = lambda *a: subprocess.run(
        ["git", *a], cwd=r, check=True, capture_output=True, text=True
    ).stdout.strip()  # noqa: E731
    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    g("add", "-A")
    g("commit", "-qm", "a")
    base = g("rev-parse", "HEAD")
    (rd / "AAA.csv").write_text(hdr + "111,AAA,x,2024-12-31,FY,2,.93\n")  # value change
    (rd / "BBB.csv").write_text(
        hdr + "222,BBB,x,2024-12-31,FY,1,.93\n"
    )  # version bump only
    g("add", "-A")
    g("commit", "-qm", "b")
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    out = producers.rule_changes(lake, ms, base, g("rev-parse", "HEAD"), r)
    assert out["company_events"] == 1
    assert lake.execute("select cik from ops.pipeline_event").fetchall() == [("111",)]


def test_rule_changes_takes_more_companies_than_the_flow_matrix_cap(lake, tmp_path):
    """2026-12-25: 277 changed companies exceeded top100_changed.py's default cap of 256, the producer raised and every full
    plan died before the sweep, so no dead letter was re-queued."""
    root = Path(__file__).parents[3]
    r = tmp_path / "r"
    (r / "scripts/ci").mkdir(parents=True)
    (r / "pipeline").symlink_to(
        root / "pipeline"
    )  # the script imports common.handoff from here
    (r / "scripts/ci/top100_changed.py").write_text(
        (root / "scripts/ci/top100_changed.py").read_text()
    )
    (r / "data-team/strategy").mkdir(parents=True)
    ms = [cohort.Member(i, f"T{i}", i, str(i)) for i in range(1, 301)]
    (r / "data-team/strategy/top100-coverage-summary.csv").write_text(
        "rank,ticker,company_id\n" + "".join(f"{i},T{i},{i}\n" for i in range(1, 301))
    )
    rd = r / "data-team/tags/line_map"
    rd.mkdir(parents=True)
    g = lambda *a: subprocess.run(
        ["git", *a], cwd=r, check=True, capture_output=True, text=True
    ).stdout.strip()  # noqa: E731
    g("init", "-q")
    g("config", "user.email", "t@t")
    g("config", "user.name", "t")
    g("add", "-A")
    g("commit", "-qm", "a")
    base = g("rev-parse", "HEAD")
    hdr = "cik,ticker,data_point,period_end,grain,value\n"
    for i in range(1, 301):
        (rd / f"T{i}.csv").write_text(hdr + f"{i},T{i},x,2024-12-31,FY,1\n")
    g("add", "-A")
    g("commit", "-qm", "b")
    out = producers.rule_changes(lake, ms, base, g("rev-parse", "HEAD"), r)
    assert out["company_events"] == 300


# ---- publish script ----------------------------------------------------------------------------------------------
def _load_publish():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "orchestrator_publish",
        Path(__file__).parents[3] / "scripts/ci/orchestrator_publish.py",
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_publish_commits_only_named_files_and_retries_the_push(tmp_path, monkeypatch):
    pub_mod = _load_publish()
    g = lambda cwd, *a: subprocess.run(
        ["git", *a], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()  # noqa: E731
    bare = tmp_path / "origin.git"
    g(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    repo = tmp_path / "repo"
    g(tmp_path, "clone", "-q", str(bare), str(repo))
    g(repo, "config", "user.email", "t@t")
    g(repo, "config", "user.name", "t")
    (repo / "scripts/ci").mkdir(parents=True)
    root = Path(__file__).parents[3]
    (repo / "scripts/ci/top100_coverage_merge.py").write_text(
        (root / "scripts/ci/top100_coverage_merge.py").read_text()
    )
    (repo / "keep.txt").write_text("unrelated")
    g(repo, "add", "-A")
    g(repo, "commit", "-qm", "base")
    g(repo, "push", "-q", "origin", "HEAD:main")
    parts = tmp_path / "parts/orch-shard-0/.runs/top100_flow/publish_c7"
    parts.mkdir(parents=True)
    (parts / "gate.json").write_text(json.dumps({"decision": "PASS"}))
    (parts / "AAA-coverage-2026-11-29.csv").write_text("a\n1\n")
    (parts / "AAA-request-2026-11-29.md").write_text("# req\n")
    (parts / "open-shown.json").write_text(json.dumps({"ticker": "AAA", "open": 1}))
    (parts / "open-shown.csv").write_text("cell\nx\n")
    (repo / "stray.txt").write_text("must not be committed")
    # a competing push lands between our fetch and push: the first attempt is rejected, the retry resets and re-applies
    other = tmp_path / "other"
    g(tmp_path, "clone", "-q", str(bare), str(other))
    g(other, "config", "user.email", "t@t")
    g(other, "config", "user.name", "t")
    calls = {"n": 0}
    real_git = pub_mod.git

    def racing_git(repo_, *a, check=True):
        if (
            a[:1] == ("add",)
        ):  # an unrelated untracked file is present at every attempt (a reset removes the committed copy)
            (repo / "stray.txt").write_text("must not be committed")
        if a[:1] == ("push",) and calls["n"] == 0:
            calls["n"] += 1
            (other / "race.txt").write_text("x")
            g(other, "add", "-A")
            g(other, "commit", "-qm", "race")
            g(other, "push", "-q", "origin", "HEAD:main")
        return real_git(repo_, *a, check=check)

    pub_mod.git = racing_git
    monkeypatch.setenv(
        "GITHUB_OUTPUT", str(tmp_path / "step_output")
    )  # the dispatch of the judge reads it
    out = pub_mod.publish(
        repo, tmp_path / "parts", "run-url", retries=3, sleep=lambda s: None
    )
    assert out == "pushed" and calls["n"] == 1
    assert (tmp_path / "step_output").read_text() == "requests=1\n"
    files = g(other, "pull", "-q", "origin", "main") or g(
        other, "ls-tree", "-r", "--name-only", "HEAD"
    ).split("\n")
    assert "data-team/strategy/certification/AAA-coverage-2026-11-29.csv" in files
    assert "data-team/strategy/approvals/requests/AAA-request-2026-11-29.md" in files
    assert "data-team/strategy/open-shown/AAA.csv" in files and "stray.txt" not in files


# ---- blocked_on_ingest and template seeding (scrooner-36, M6-PREP-NO-FSN-PROOF-2026-11-29) ----------------------------
def test_company_without_fsn_is_blocked_not_run_or_dead_lettered_and_unblocks(lake):
    ev(lake, "333", "rank_change", rank_set="1-9")  # no fsn.filing row for 333
    ev(lake, "111", "rank_change", rank_set="1-9")  # 111 has one
    rep = planner.plan_events(lake)
    assert rep.blocked_on_ingest == 1 and rep.queued == 1
    assert items(lake, "cik='333'") == [
        ("333", 3, "blocked_on_ingest", ["rank_change"], False)
    ]
    r = Fake()
    t = loop(lake, r)  # the worker claims only the runnable one
    assert {c for c, _ in r.calls} == {"111"} and t["done"] == 1
    assert lake.execute("select count(*) from ops.work_dead_letter").fetchone()[0] == 0
    # a new_filing event (stage 1: ingest can fix it) moves the blocked item to pending at stage 1
    ev(lake, "333", "new_filing", accessions=["z-1"], from_stage=1)
    planner.plan_events(lake)
    assert items(lake, "cik='333'")[0][1:3] == (1, "pending")
    # and when filings simply appear, a blocked item is unblocked by the planner
    lake.execute(
        "update ops.work_item set status='blocked_on_ingest', from_stage=3 where cik='333'"
    )
    lake.execute("insert into fsn.filing values (99,'333','z-1')")
    planner.plan_events(lake)
    assert items(lake, "cik='333'")[0][2] == "pending"


@pytest.fixture
def tmpl(lake, tmp_path):
    lake.execute("alter table core.company add column sic_code text")
    lake.execute("update core.company set sic_code = '3571' where id = 1")
    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table analytics.company_data_point_template (company_id bigint, data_point text, in_template boolean, "
        "reason text, effective_from date, template text, source text, template_version text, "
        "seeded_at timestamptz default now())"
    )
    cat = tmp_path / "data-team/47-fsn-store/company_tag_map"
    cat.mkdir(parents=True)
    (cat / "concepts_catalog.csv").write_text("name\nrevenue\ntotal_assets\n")
    return lake, tmp_path


def test_seed_templates_seeds_only_missing_companies_and_is_idempotent(tmpl):
    lake, root = tmpl
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    lake.execute(
        "insert into analytics.company_data_point_template (company_id, data_point, in_template, effective_from, template, source, template_version) "
        "values (2,'revenue',true,'2026-11-13','x','y','z')"
    )
    dry = producers.seed_templates(lake, ms, root, write=False)
    assert dry["missing"] == 1 and dry["seeded"] == 0
    assert (
        lake.execute(
            "select count(*) from analytics.company_data_point_template where company_id = 1"
        ).fetchone()[0]
        == 0
    )
    out = producers.seed_templates(lake, ms, root)
    assert out["seeded"] == 1 and out["events"] == 1 and not out["failed"]
    assert lake.execute(
        "select count(*), min(source) from analytics.company_data_point_template where company_id = 1"
    ).fetchone() == (2, "sector_default")
    assert (
        lake.execute(
            "select count(*) from analytics.company_data_point_template where company_id = 2"
        ).fetchone()[0]
        == 1
    )  # untouched
    again = producers.seed_templates(lake, ms, root)
    assert again["missing"] == 0 and again["events"] == 0


def test_missing_resolver_file_blocks_the_item_without_an_attempt_or_dead_letter_then_unblocks(
    conn, tmp_path
):
    _gate_repo(tmp_path)
    (tmp_path / "data-team/tags/line_map/resolver/AAA.csv").unlink()
    r = _runner(conn, tmp_path, lambda *a, **k: (0, ""))
    queue(conn, "1")
    t = loop(conn, r)
    assert t["blocked_on_resolver"] == 1
    assert conn.execute("select status, attempts from ops.work_item").fetchone() == (
        "blocked_on_resolver",
        0,
    )
    assert conn.execute("select count(*) from ops.work_dead_letter").fetchone()[0] == 0
    assert (
        loop(conn, r)["blocked_on_resolver"] == 0
    )  # a blocked item is not claimed again
    assert producers.resolver_waiting(conn) == {"1"}  # the drain puts it first
    assert (
        planner.unblock_resolved(conn, {"2"}) == 0
        and planner.unblock_resolved(conn, {"1"}) == 1
    )
    assert items(conn)[0][2] == "pending"


def test_resolver_missing_lists_fsn_companies_without_a_file_in_rank_order(
    lake, tmp_path
):
    ms = [
        cohort.Member(5, "BBB", 2, "222"),
        cohort.Member(2, "AAA", 1, "111"),
        cohort.Member(9, "CCC", 3, "333"),
    ]
    d = tmp_path / "data-team/tags/line_map/resolver"
    d.mkdir(parents=True)
    (d / "BBB.csv").write_text("x\n")
    lake.execute("insert into core.company values (3,'333','CCC')")
    # FSN but no ticker: never a batch slot (stage 3 dead-letters it)
    ms.append(cohort.Member(1, "", 4, "111"))
    got = producers.resolver_missing(lake, ms, tmp_path)
    assert [m.ticker for m in got] == [
        "AAA"
    ]  # BBB has its file; CCC has no FSN yet (blocked_on_ingest, not a resolver job)
    assert producers.resolver_ready(ms, tmp_path) == {"222"}


def test_resolver_dispatch_hands_the_refresh_one_batch_and_the_rest_as_its_queue():
    """The backlog drain (2026-12-06: 1,655 blocked_on_resolver items at one 60-company batch per orchestrator run).
    Mutations: drop the queue (return "") -> the refresh never chains and the backlog waits one orchestrator run per
    batch again; start the queue at 0 -> the batch's companies are dispatched twice; drop the cap -> the dispatch input
    grows without bound."""
    miss = [cohort.Member(i, f"T{i}", i, str(i)) for i in range(1, 8)]
    assert producers.resolver_dispatch(miss, 2, cap=3) == ("T1,T2", "T3,T4,T5")
    assert producers.resolver_dispatch(miss, 10) == ("T1,T2,T3,T4,T5,T6,T7", "")
    assert producers.resolver_dispatch([], 5) == ("", "")
    # items already waiting in blocked_on_resolver go first, rank order kept (mutation: ignore `waiting` -> T1,T2 first)
    assert producers.resolver_dispatch(miss, 2, waiting=frozenset({"6", "4"})) == (
        "T4,T6",
        "T1,T2,T3,T5,T7",
    )


# ---- proof rule bumps: re-prove only the affected companies --------------------------------------------------------
def test_resolver_dispatch_puts_refused_companies_behind_the_rest():
    """2026-12-25: the refused batch was the first batch again on the next plan run."""
    miss = [cohort.Member(i, f"T{i}", i, str(i)) for i in range(1, 5)]
    refused = {"T1": {"attempts": 1}, "T2": {"attempts": 3}}
    assert producers.resolver_dispatch(miss, 2, refused=refused) == ("T3,T4", "T1")


def test_proof_rule_bump_replans_only_companies_with_stale_rows(lake):
    from scrooner_pipeline.proof import rules

    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table analytics.cell_proof (id bigserial primary key, company_id bigint, checks jsonb)"
    )
    cur = {rid: r.version for rid, r in rules.RULES.items()}
    rid = "resolver_beats_combined"
    stale = {
        "rules": {rid: cur[rid] - 1, "authority_tag_sum": cur["authority_tag_sum"]}
    }  # company 1: used rid at the old version
    fresh = {"rules": {rid: cur[rid]}}  # company 2: at the current version
    gone = {"rules": {"no_such_rule": 1}}  # company 3: a rule that no longer exists
    legacy = {}  # company 4: legacy row, no record
    for cid, chk in ((1, stale), (2, fresh), (3, gone), (4, legacy)):
        lake.execute(
            "insert into analytics.cell_proof (company_id, checks) values (%s, %s::jsonb)",
            (cid, json.dumps(chk)),
        )
    lake.execute("insert into core.company values (3,'333','CCC'),(4,'444','DDD')")
    new, versions, selectorless = producers.proof_rule_versions(lake)
    assert new == len(rules.RULES) and versions[rid] == cur[rid]
    assert (
        producers.proof_rule_versions(lake)[0] == 0
    )  # idempotent: an unchanged rule adds no event
    usage = planner.ProofRuleUsage(lake, versions)
    assert usage.companies(f"proof:{rid}") == [
        "111"
    ]  # only company 1 recorded this rule at an older version
    assert usage.companies("proof:authority_tag_sum") == []  # answered, nobody stale
    assert usage.stale()["no_such_rule"] == ["333"]
    rep = planner.plan_events(lake, usage)
    assert rep.queued == 1 and items(lake) == [
        ("111", 4, "pending", ["rule_version"], False)
    ]
    assert rep.unscoped == 0


# ---- re-prove job (ranks 101-1000): stage 4 only, no served values, <= 4 shards, resilient connection ----------------
def _reprove(lake, monkeypatch, n_members=6, shards=9, dry=False):
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ms = [
        cohort.Member(100 + i, f"T{i}", 50 + i, str(1000 + i)) for i in range(n_members)
    ]
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    for i, m in enumerate(
        ms
    ):  # companies with filings (a company without any is blocked_on_ingest, tested above)
        lake.execute(
            "insert into fsn.filing values (%s, %s, %s)", (900 + i, m.cik, f"acc-{i}")
        )
    a = argparse.Namespace(
        ranks="101-1000",
        label="r13+debt_composition@1",
        shards=shards,
        dry_run=dry,
        tickers="",
        only_stale=False,
    )
    return ms, a, cli


def test_reprove_plans_proof_only_items_with_at_most_four_shards(
    lake, monkeypatch, capsys
):
    ms, a, cli = _reprove(lake, monkeypatch, n_members=14, shards=20)
    assert cli.cmd_reprove(a, lake) == 0
    out = json.loads(capsys.readouterr().out)
    assert (
        out["queued"] == 14 and out["shards"] == 12
    )  # asked for 20 shards: capped at 12
    assert {r[1] for r in items(lake)} == {4}
    assert {r[1] for r in items(lake)} == {4}  # enters at stage 4
    cli.cmd_reprove(a, lake)
    assert json.loads(capsys.readouterr().out)["events_new"] == 0  # idempotent


CHECKS = "scrooner_pipeline.fsn_store.checks"


def _refreshed(cmd) -> str:
    """The summary line the filing-check refresh prints (stage 4 refuses to prove without it)."""
    if CHECKS not in cmd:
        return ""
    return f"filing-check refresh {cmd[cmd.index('--company-ids') + 1]}: {{}}\n"


def test_proof_only_items_run_stage_4_only_and_write_no_served_values(
    lake, monkeypatch, tmp_path, capsys
):
    ms, a, cli = _reprove(lake, monkeypatch, n_members=2)
    cli.cmd_reprove(a, lake)
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        return 0, _refreshed(cmd) + 'cell-proof: {"cells": 3}\n'

    members = {m.cik: m for m in ms}
    r = stages.FlowRunner(lake, members, tmp_path / "out", root=tmp_path, run=run_cmd)
    # a normal worker never claims them
    assert loop(lake, r, shards=1)["done"] == 0
    lake.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) values ('1000',3,'{}','{}',repeat('f',64),'dead',now())"
    )
    t = loop(lake, r, shards=1, proof_only=True)
    assert t["done"] == 2
    proofs = [c for c in cmds if "scrooner-proof" in c]
    assert len(proofs) == 2 and all("--write" in c and "run" in c for c in proofs)
    # a re-prove ends with the company's coverage + display-state refresh and its open-shown file, in that order,
    # so the open counts follow the new verdicts (2026-11-30: they did not)
    cov = [c for c in cmds if "pipeline/scripts/top100_coverage.py" in c]
    osh = [c for c in cmds if "scripts/ci/top100_open_shown.py" in c]
    assert len(cov) == 2 and all("--write-display-state" in c for c in cov)
    assert len(osh) == 2
    # and starts with the company's filing-check refresh: the proof never reads stale fsn.filing_check rows
    assert [
        (
            "r"
            if CHECKS in c
            else "p"
            if "scrooner-proof" in c
            else "c"
            if c in cov
            else "o"
        )
        for c in cmds
    ] == list("rpcorpco")
    for refresh, proof in zip(cmds[0::4], cmds[1::4]):
        assert "--apply" in refresh and "--statement-timeout" in refresh
        cid = int(refresh[refresh.index("--company-ids") + 1])
        assert members[proof[proof.index("--ciks") + 1]].company_id == cid
    assert not any(
        "top100_flow.sh" in " ".join(c) or "scrooner-fsn" in " ".join(c) for c in cmds
    )
    assert (
        lake.execute("select count(*) from ops.company_served_version").fetchone()[0]
        == 0
    )
    st = lake.execute(
        "select stage, status, count(*) from ops.work_item_stage group by 1,2 order by 1"
    ).fetchall()
    assert st == [(4, "done", 2), (5, "skipped", 2), (6, "skipped", 2)]
    assert lake.execute("select count(*) from ops.certify_request").fetchone()[0] == 0


@pytest.mark.parametrize(
    "outcome",
    [
        (
            1,
            "psycopg.errors.QueryCanceled: canceling statement due to statement timeout",
        ),
        (1, "KeyError: 'DATABASE_URL'"),
        (124, "command timed out (ReadTimeout)"),
        (0, "nothing was refreshed\n"),
    ],
)
def test_proof_only_never_proves_when_the_filing_check_refresh_fails(
    lake, monkeypatch, tmp_path, outcome
):
    ms, a, cli = _reprove(lake, monkeypatch, n_members=1)
    cli.cmd_reprove(a, lake)
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        return outcome if CHECKS in cmd else (0, "cell-proof: {}\n")

    r = stages.FlowRunner(
        lake, {m.cik: m for m in ms}, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    assert loop(lake, r, proof_only=True)["done"] == 0
    assert cmds and all(CHECKS in c for c in cmds)  # no proof, no display refresh


def test_proof_only_fails_when_the_display_refresh_fails(lake, monkeypatch, tmp_path):
    """A re-prove that wrote verdicts but could not refresh cell_display_state is not done: the counts would not move."""
    ms, a, cli = _reprove(lake, monkeypatch, n_members=1)
    cli.cmd_reprove(a, lake)

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        if "pipeline/scripts/top100_coverage.py" in cmd:
            return 1, "ValueError: bad input"
        return 0, _refreshed(cmd) + "cell-proof: {}\n"

    r = stages.FlowRunner(
        lake, {m.cik: m for m in ms}, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    assert loop(lake, r, proof_only=True)["done"] == 0


def test_proof_failure_with_ssl_drop_is_transient_and_retried(
    lake, monkeypatch, tmp_path
):
    ms, a, cli = _reprove(lake, monkeypatch, n_members=1)
    cli.cmd_reprove(a, lake)
    n = {"c": 0}

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        n["c"] += 1
        return (
            (1, "psycopg.OperationalError: SSL SYSCALL error: EOF detected")
            if n["c"] == 1
            else (0, _refreshed(cmd) + "cell-proof: {}\n")
        )

    r = stages.FlowRunner(
        lake, {m.cik: m for m in ms}, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    assert (
        loop(lake, r, proof_only=True)["done"] == 1 and n["c"] == 5
    )  # refresh x2 (one dropped), proof, coverage, open-shown


def test_reconnecting_connection_survives_a_dropped_backend(
    lake, isolated_database_url
):
    from scrooner_pipeline.orchestrator.conn import ReconnectingConnection

    rc = ReconnectingConnection(
        lambda: psycopg.connect(isolated_database_url, autocommit=True)
    )
    pid = rc.execute("select pg_backend_pid()").fetchone()[0]
    lake.execute("select pg_terminate_backend(%s)", (pid,))
    assert rc.execute("select 1").fetchone()[0] == 1 and rc.reconnects == 1
    assert rc.autocommit is True
    rc.close()


def test_proof_counts_take_the_newest_row_per_cell(lake):
    from scrooner_pipeline.orchestrator import __main__ as cli

    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table analytics.cell_proof (id bigserial primary key, company_id bigint, data_point_name text, period_grain text, "
        "period_start date, period_end date, basis text, verdict text, reason_code text, proved_at timestamptz default now())"
    )
    ins = "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, basis, verdict, reason_code, proved_at) values (1,'debt','FY','2024-01-01','2024-12-31','x',%s,%s,%s)"
    lake.execute(ins, ("DISAGREE", "restated_copies_disagree", "2026-10-31"))  # old
    lake.execute(
        ins, ("PROVEN", None, "2026-11-29")
    )  # newest: this is the cell's verdict
    lake.execute(
        "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, basis, verdict, reason_code) values (1,'cash','I',null,'2024-12-31','x','UNCHECKED','no_fsn')"
    )
    got = {(v, r): n for v, r, n in lake.execute(cli.COUNTS_SQL, ([1],)).fetchall()}
    assert got == {("PROVEN", ""): 1, ("UNCHECKED", "no_fsn"): 1}


def test_proof_only_run_leaves_an_open_dead_letter_open(lake):
    queue(lake, "1")
    wid = lake.execute("select id from ops.work_item").fetchone()[0]
    lake.execute(
        "insert into ops.work_dead_letter (work_item_id, cik, error_class, error, attempts) values (%s,'1','x','e',3)",
        (wid,),
    )
    lake.execute(
        "update ops.work_item set status='running', locked_by='w', lease_expires_at=now()+interval '1 hour'"
    )
    item = worker.Item(
        wid,
        "1",
        4,
        ["rule_version"],
        {"rule_version": [{"proof_only": True}]},
        False,
        0,
        "w",
    )
    assert worker.run_item(lake, item, Fake(), lambda c: {"v": 1}) == "done"
    assert (
        lake.execute("select resolved_at from ops.work_dead_letter").fetchone()[0]
        is None
    )  # a re-prove is not a rerun of the flow
    assert (
        lake.execute("select count(*) from ops.company_served_version").fetchone()[0]
        == 0
    )


def test_plan_tickers_replans_only_the_named_companies_once_per_label(
    lake, monkeypatch, capsys
):
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    a = argparse.Namespace(
        ranks="1-100", tickers="aaa,ZZZ", label="bsp-fix", shards=8, dry_run=False
    )
    assert cli.cmd_plan(a, lake) == 0
    out = json.loads(capsys.readouterr().out)
    assert (
        out["not_in_ranks"] == ["ZZZ"]
        and out["planned"]["queued"] == 1
        and out["matrix"] == {"shard": [0]}
    )
    assert items(lake) == [
        ("111", 3, "pending", ["rule_version"], False)
    ]  # BBB untouched
    cli.cmd_plan(a, lake)
    assert json.loads(capsys.readouterr().out)["events_new"] == 0


def test_worker_claims_only_ciks_of_its_cohort(conn):
    queue(conn, "1")
    queue(conn, "2")
    r = Fake()
    assert loop(conn, r, ciks=["2"])["done"] == 1 and {c for c, _ in r.calls} == {"2"}


def test_only_stale_flag_reaches_the_proof_command(lake, monkeypatch, tmp_path, capsys):
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ms, _, _ = _reprove(lake, monkeypatch, n_members=2)
    a = argparse.Namespace(
        ranks="1-100",
        label="stale",
        shards=4,
        dry_run=False,
        tickers="t0",
        only_stale=True,
        full=True,
    )
    cli.cmd_reprove(a, lake)
    out = json.loads(capsys.readouterr().out)
    assert out["cohort"] == 1  # tickers filter: only T0
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        return 0, _refreshed(cmd) + "cell-proof: {}\n"

    r = stages.FlowRunner(
        lake, {m.cik: m for m in ms}, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    assert loop(lake, r, proof_only=True)["done"] == 1
    proof = next(c for c in cmds if "scrooner-proof" in c)
    assert "--only-stale" in proof and "--full" in proof


def _cell_proof_table(lake):
    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table if not exists analytics.cell_proof (id bigserial primary key, company_id bigint, checks jsonb, verdict text)"
    )


def test_a_new_rule_reaches_cells_judged_before_it_existed(lake, monkeypatch, tmp_path):
    """The ORCL/CRM defect (2026-11-29): identity_costs_and_expenses v1 and perimeter_family_total v1 landed, but their cells
    carry no record of the rule (it never ran on them), so a stale-by-record check selects nothing and `proof --write` rewrote
    0 cells. A NEW rule must plan a full proof-only re-prove for every company holding an open verdict (the rule has no
    stored-cell selector), and only those. This fails if the new rule leaves its cells un-reproved."""
    from scrooner_pipeline.proof import rules

    monkeypatch.setitem(
        rules.RULES,
        "brand_new_rule",
        rules.Rule(
            "brand_new_rule", 1, legacy_version=0, check_keys=("brand_new_rule",)
        ),
    )
    _cell_proof_table(lake)
    lake.execute("insert into core.company values (3,'333','CCC'),(4,'444','DDD')")
    lake.execute("insert into fsn.filing values (91,'333','c-1')")
    rec = json.dumps({"rules": {"component_sum_authority": 3}})
    for cid, verdict in (
        (1, "DISAGREE"),
        (2, "PROVEN"),
        (3, "UNCHECKED"),
        (4, "PROVEN"),
    ):
        lake.execute(
            "insert into analytics.cell_proof (company_id, checks, verdict) values (%s, %s::jsonb, %s)",
            (cid, rec, verdict),
        )
    new, cur, selectorless = producers.proof_rule_versions(lake)
    assert "brand_new_rule" in selectorless
    usage = planner.ProofRuleUsage(lake, cur, selectorless=selectorless)
    assert usage.companies("proof:brand_new_rule") == [
        "111",
        "333",
    ]  # the two with an open verdict; PROVEN-only companies stay out
    planner.plan_events(lake, usage)
    got = {r[0]: r[1:] for r in items(lake, "causes = '{rule_version}'")}
    assert set(got) == {"111", "333"} and all(v[0] == 4 for v in got.values())
    # the item is a full proof-only re-prove: the runner passes --full and runs no flow
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        return 0, _refreshed(cmd) + "cell-proof: {}\n"

    members = {
        "111": cohort.Member(1, "AAA", 1, "111"),
        "333": cohort.Member(3, "CCC", 3, "333"),
    }
    r = stages.FlowRunner(lake, members, tmp_path / "out", root=tmp_path, run=run_cmd)
    assert loop(lake, r, proof_only=True)["done"] == 2
    proofs = [c for c in cmds if "scrooner-proof" in c]
    assert all("--full" in c and "--write" in c for c in proofs) and len(proofs) == 2


def test_rule_event_never_merges_into_a_flow_item_and_waits_for_it(lake):
    _cell_proof_table(lake)
    queue(lake, "111")  # a normal flow item is queued for the company
    lake.execute(
        "insert into analytics.cell_proof (company_id, checks, verdict) values (1, '{}'::jsonb, 'DISAGREE')"
    )
    new, cur, selectorless = producers.proof_rule_versions(lake)
    usage = planner.ProofRuleUsage(lake, cur, selectorless=selectorless)
    planner.plan_events(lake, usage)
    assert [r[0] for r in items(lake)] == ["111"] and items(lake)[0][3] == [
        "rule_version"
    ]  # still ONE item, the flow
    assert (
        lake.execute(
            "select count(*) from ops.pipeline_event where planned_at is null and cik = '*'"
        ).fetchone()[0]
        > 0
    )  # deferred
    lake.execute("update ops.work_item set status = 'done', finished_at = now()")
    rep = planner.plan_events(lake, usage)
    assert rep.queued >= 1 and any(r[1] == 4 for r in items(lake, "status = 'pending'"))


# ---- canary gate (ported from top100-auto-trigger) and the single dispatcher -------------------------------------------
ROOT_REPO = Path(__file__).parents[3]


def _jobs_text(path: Path) -> dict[str, str]:
    body = path.read_text().split("\njobs:\n", 1)[1]
    out, name = {}, None
    for line in body.splitlines():
        if (
            line.startswith("  ")
            and not line.startswith("   ")
            and line.rstrip().endswith(":")
            and not line.strip().startswith("#")
        ):
            name = line.strip()[:-1]
            out[name] = ""
        elif name:
            out[name] += line + "\n"
    return out


def _needs(job: str) -> set[str]:
    """The job's `needs:` as a set, `[a, b]` or a single name (no YAML parser in the locked dependencies)."""
    line = next(ln for ln in job.splitlines() if ln.startswith("    needs:"))
    return {x.strip() for x in line.split(":", 1)[1].strip().strip("[]").split(",")}


def test_canary_gate_fails_closed_in_the_orchestrator_workflow():
    jobs = _jobs_text(ROOT_REPO / ".github/workflows/pipeline-orchestrator.yml")
    work, gate = jobs["work"], jobs["canary-gate"]
    # the rest of the companies depend on the gate AND, when the canary ran, require its success. The condition uses
    # always() (a skipped gate on a non-canary run must not skip the work), so it is evaluated for every outcome here.
    assert {"wait-for-fsn-write", "plan", "canary-gate"} <= _needs(work)
    (cond,) = re.findall(r"^    if: (.+)$", work, re.M)
    expr = cond.replace("&&", " and ").replace("||", " or ").replace("always()", "True")
    names = {
        "needs.plan.outputs.pending": "pending",
        "needs.plan.result": "plan",
        "needs.plan.outputs.canary": "canary",
        "needs.canary-gate.result": "gate",
    }
    for ref, name in names.items():
        expr = expr.replace(ref, name)
    results = ("success", "failure", "cancelled", "skipped")
    for pending, plan, canary, result in itertools.product(
        ("0", "3"), results, ("true", "false"), results
    ):
        env = {"pending": pending, "plan": plan, "canary": canary, "gate": result}
        runs = eval(expr, {"__builtins__": {}}, env)
        want = (
            pending != "0"
            and plan == "success"
            and (canary != "true" or result == "success")
        )
        assert runs == want, env
    # the gate itself fails when canary work did not succeed or the compare exits non-zero (a regression, an error, missing evidence)
    assert 'needs.canary-work.result }}" = success' in gate and "exit 1" in gate
    assert "top100_canary.py compare" in gate and '[ "$rc" -eq 0 ] && {' in gate
    # canary shards run only the canaries, the rest excludes them
    assert "--canary only" in jobs["canary-work"] and "'exclude'" in work


def test_the_orchestrator_is_the_only_automatic_dispatcher_of_the_flow():
    auto = (ROOT_REPO / ".github/workflows/top100-auto-trigger.yml").read_text()
    code = "\n".join(ln for ln in auto.splitlines() if not ln.lstrip().startswith("#"))
    assert (
        "workflow run top100-flow" not in code
        and "workflow run pipeline-orchestrator.yml" in code
    )
    assert "canary:" not in _jobs_text(
        ROOT_REPO / ".github/workflows/top100-auto-trigger.yml"
    ) and "rest" not in _jobs_text(
        ROOT_REPO / ".github/workflows/top100-auto-trigger.yml"
    )
    for wf in (ROOT_REPO / ".github/workflows").glob("*.yml"):
        if wf.name == "top100-flow.yml":
            continue
        text = "\n".join(
            ln for ln in wf.read_text().splitlines() if not ln.lstrip().startswith("#")
        )
        assert "workflow run top100-flow" not in text, wf.name
    flow = (
        (ROOT_REPO / ".github/workflows/top100-flow.yml")
        .read_text()
        .split("\njobs:\n", 1)[0]
    )
    assert "schedule:" not in flow  # the fallback stays hand-dispatched only


def test_compare_fails_closed_without_canary_evidence(tmp_path):
    """No artifacts for the canaries is never a pass (top100_canary.py exit 1): the gate job turns that into a failed gate."""
    import sys

    script = ROOT_REPO / "scripts/ci/top100_canary.py"
    before = {"canaries": []}
    r = subprocess.run(
        [
            sys.executable,
            "-I",
            str(script),
            "ids",
            "--canaries",
            str(ROOT_REPO / "data-team/tags/line_map/canary/companies.csv"),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT_REPO,
    )
    assert r.returncode == 0 and len(r.stdout.strip().split(",")) == 10
    snap = tmp_path / "before.json"
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(script),
            "snapshot",
            "--canaries",
            str(ROOT_REPO / "data-team/tags/line_map/canary/companies.csv"),
            "--repo",
            str(ROOT_REPO),
            "--base",
            "HEAD",
            "--head",
            "HEAD",
            "--out",
            str(snap),
        ],
        check=True,
        cwd=ROOT_REPO,
        capture_output=True,
    )
    (tmp_path / "art").mkdir()
    c = subprocess.run(
        [
            sys.executable,
            "-I",
            str(script),
            "compare",
            "--before",
            str(snap),
            "--artifacts",
            str(tmp_path / "art"),
            "--sha",
            "x",
            "--date",
            "2026-11-29",
            "--out-md",
            str(tmp_path / "f.md"),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT_REPO,
    )
    assert c.returncode == 3, (
        c.stdout + c.stderr
    )  # no evidence at all: infrastructure, fail-closed (not 0)


def test_canary_events_cover_every_canary_company_and_claims_split_them(
    lake, monkeypatch
):
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ids = cohort.canary_company_ids()
    assert len(ids) == 10
    ms = [
        cohort.Member(i + 1, f"T{i}", cid, str(5000 + i)) for i, cid in enumerate(ids)
    ] + [cohort.Member(50, "ZZZ", 99999, "9999")]
    out = producers.canary_events(lake, ms, "sha1")
    assert (
        out["canaries"] == 10
        and out["events_new"] == 10
        and producers.canary_events(lake, ms, "sha1")["events_new"] == 0
    )
    only = cli._claim_ciks(argparse.Namespace(canary="only"), ms)
    rest = cli._claim_ciks(argparse.Namespace(canary="exclude"), ms)
    assert (
        len(only) == 10
        and rest == ["9999"]
        and len(cli._claim_ciks(argparse.Namespace(canary="any"), ms)) == 11
    )


def test_rank_source_is_the_5000_universe_and_the_flow_passes_it_to_the_coverage_export():
    assert (
        cohort.SUMMARY.endswith("universe_5000.csv")
        and (ROOT_REPO / cohort.SUMMARY).is_file()
    )
    flow = (ROOT_REPO / "scripts/top100_flow.sh").read_text()
    exports = [ln for ln in flow.splitlines() if "pipeline/scripts/top100_coverage.py" in ln]
    assert len(exports) == 4 and all("${RANK_SRC[@]}" in ln for ln in exports)  # preflight and the three exports
    m = cohort.summary_members(ROOT_REPO)
    assert len(m) >= 4900 and m[0][0] == 1 and max(r[0] for r in m) >= 5000


def test_every_plan_run_syncs_the_exception_queue(lake, monkeypatch, capsys):
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    calls = []
    monkeypatch.setattr(
        cli, "sync_exception_queue", lambda conn: calls.append(1) or {"closed": {}}
    )
    ms = [cohort.Member(1, "AAA", 1, "111")]
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    a = argparse.Namespace(
        ranks="1-100", tickers="AAA", label="q", shards=1, dry_run=False
    )
    cli.cmd_plan(a, lake)
    assert calls == [1]
    cli.cmd_plan(
        argparse.Namespace(
            ranks="1-100", tickers="AAA", label="q2", shards=1, dry_run=True
        ),
        lake,
    )
    assert calls == [1]  # a dry run writes nothing


def test_a_swallowed_coverage_export_failure_names_its_cause(conn, tmp_path):
    _gate_repo(tmp_path)
    run = tmp_path / ".runs/top100_flow/run_c7"
    run.mkdir(parents=True)
    (run / "coverage.txt").write_text(
        "psycopg.OperationalError: SSL SYSCALL error: EOF detected"
    )
    r = _runner(conn, tmp_path, lambda *a, **k: (0, ""))
    with pytest.raises(worker.Transient) as e:
        r.stage4(worker.Item(1, "1", 3, [], {}, False, 0))
    assert "EOF detected" in str(e.value) and e.value.stage == 4
    (run / "coverage").mkdir()
    (run / "coverage/top100-coverage-summary.csv").write_text("a\n")
    assert r.stage4(worker.Item(1, "1", 3, [], {}, False, 0)).status == "done"


def test_flow_passes_the_rank_source_as_two_zsh_arguments():
    """Regression 2026-11-29: `${VAR:+--rank-source $VAR}` is ONE word in zsh, so the coverage export died with
    'unknown option --rank-source /path' and five companies dead-lettered."""
    import shutil
    import subprocess as sp

    zsh = shutil.which("zsh")
    if not zsh:
        pytest.skip("zsh not installed")
    flow = (ROOT_REPO / "scripts/top100_flow.sh").read_text()
    line = next(ln for ln in flow.splitlines() if ln.startswith("RANK_SRC=()"))
    out = sp.run(
        [
            zsh,
            "-c",
            f'TOP100_RANK_SOURCE="/a b/u.csv"; {line}; printf "%s|" "${{RANK_SRC[@]}}"',
        ],
        capture_output=True,
        text=True,
    )
    assert out.stdout == "--rank-source|/a b/u.csv|", out.stdout + out.stderr
    unset = sp.run(
        [zsh, "-c", f"unset TOP100_RANK_SOURCE; {line}; echo ${{#RANK_SRC[@]}}"],
        capture_output=True,
        text=True,
    )
    assert unset.stdout.strip() == "0"


def test_rank_source_rows_with_an_exclusion_are_not_planned_unless_marked_keep():
    assert cohort.excluded("excluded:wrong mcap: ADS ratio (true $0.016B)") is True
    assert cohort.excluded("wrong mcap: filer diluted shares 1000x") is True
    assert cohort.excluded("excluded:keep: mcap UNDERSTATED (true ~$1.92T)") is False
    assert cohort.excluded("") is False and cohort.excluded(None) is False
    tickers = {t for _, t, _ in cohort.summary_members(ROOT_REPO)}
    assert (
        not ({"AKTX", "TBLA", "RPAY"} & tickers) and "SPCX" in tickers
    )  # SPCX is kept


def test_a_shard_stops_before_writing_when_main_has_newer_proof_rules(conn):
    queue(conn, "1")
    queue(conn, "2")
    r = Fake()
    t = loop(conn, r, stop_check=lambda: True)
    assert (
        t.get("stopped_stale_code") == 1 and r.calls == []
    )  # nothing ran, nothing was written
    assert (
        conn.execute(
            "select count(*) from ops.work_item where status = 'pending'"
        ).fetchone()[0]
        == 2
    )  # still queued
    calls = []

    def after_first():
        calls.append(1)
        return len(calls) > 1  # fresh for the first company, stale before the second

    r2 = Fake()
    t2 = loop(conn, r2, stop_check=after_first)
    assert (
        t2["done"] == 1
        and t2.get("stopped_stale_code") == 1
        and len({c for c, _ in r2.calls}) == 1
    )


def test_freshness_compares_proof_rule_files_with_origin_main(tmp_path):
    from scrooner_pipeline.orchestrator import freshness

    g = lambda cwd, *a: subprocess.run(
        ["git", *a], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()  # noqa: E731
    origin = tmp_path / "origin.git"
    g(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "w"
    g(tmp_path, "clone", "-q", str(origin), str(work))
    g(work, "config", "user.email", "t@t")
    g(work, "config", "user.name", "t")
    for rel in freshness.FILES:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text("v1\n")
    g(work, "add", "-A")
    g(work, "commit", "-qm", "a")
    g(work, "push", "-q", "origin", "HEAD:main")
    assert freshness.main_proof_code_changed(work) is False
    other = tmp_path / "o"
    g(tmp_path, "clone", "-q", str(origin), str(other))
    g(other, "config", "user.email", "t@t")
    g(other, "config", "user.name", "t")
    (other / freshness.FILES[0]).write_text("v2\n")  # a rule version bump on main
    g(other, "commit", "-qam", "bump")
    g(other, "push", "-q", "origin", "HEAD:main")
    assert freshness.main_proof_code_changed(work) is True
    unrelated = tmp_path / "o2"
    g(tmp_path, "clone", "-q", str(origin), str(unrelated))
    assert freshness.main_proof_code_changed(unrelated) is False  # same code as main
    assert (
        freshness.main_proof_code_changed(tmp_path / "nowhere") is False
    )  # cannot decide: proceeds (f1's write guard remains)


def test_canary_shards_never_run_the_proof_rule_phase(lake, monkeypatch, capsys):
    """The 2026-11-29 clean run: canary shards spent 40 minutes on proof-rule re-proves of the whole cohort, so the canary gate
    (which every other company waits for) never opened. Only `--canary only` skips the phase."""
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ms = [cohort.Member(1, "AAA", 1, "111")]
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    monkeypatch.setattr(
        cli,
        "freshness",
        type("F", (), {"should_stop": staticmethod(lambda: False)}),
    )
    loops = []
    monkeypatch.setattr(
        cli.worker,
        "work_loop",
        lambda conn, runner, **kw: loops.append(kw.get("proof_only", False)) or {},
    )
    base = dict(
        ranks="1-100",
        shard=0,
        shards=1,
        dry_run=False,
        wall_clock=5,
        proof_only=False,
        out=".runs/orchestrator",
    )
    cli.cmd_work(argparse.Namespace(canary="only", **base), lake)
    assert loops == [False]  # the main loop only
    loops.clear()
    cli.cmd_work(argparse.Namespace(canary="exclude", **base), lake)
    assert loops == [False, True]  # the proof phase runs after the gate, in the rest


def test_an_idle_shard_steals_work_but_never_a_running_company(conn):
    for c in ("11", "13", "15"):  # all odd: shard 1 of 2 owns them
        queue(conn, c)
    r = Fake()
    t = loop(
        conn, r, shard=0, shards=2
    )  # shard 0 owns none of them: it steals instead of exiting
    assert t["done"] == 3 and {c for c, _ in r.calls} == {"11", "13", "15"}
    queue(conn, "17")
    conn.execute(
        "update ops.work_item set status='running', locked_by='w', lease_expires_at=now()+interval '1 hour' where cik='17'"
    )
    queue(conn, "17")  # a second item for a company that is running elsewhere
    assert (
        loop(conn, Fake(), shard=0, shards=2)["done"] == 0
    )  # not claimed while the company is running


def test_the_lease_outlasts_the_slowest_flow():
    assert (
        worker.LEASE_SECONDS >= 2 * 3600
    )  # JPM's flow runs ~50 minutes; a 30-minute lease re-queued a running item


def test_an_ingest_worker_does_not_wait_for_another_phases_retry(conn):
    """2026-11-29: the ingest job idled for hours because a stage-3 item sat in retry_wait; it must exit at once when no stage-1 item
    is waiting. The same holds for an item with an open dead letter (nobody can claim it)."""
    import time as _t

    queue(conn, "1")  # a stage-3 item
    conn.execute(
        "update ops.work_item set status='retry_wait', next_attempt_at=now()+interval '3 seconds'"
    )
    t0 = _t.monotonic()
    out = worker.work_loop(
        conn,
        Fake(),
        ingest_only=True,
        wall_clock_s=8,
        idle_wait_s=1,
        log=lambda s: None,
    )
    assert (
        _t.monotonic() - t0 < 2.5 and out["done"] == 0
    )  # the buggy loop waited out the wall clock
    wid = conn.execute("select id from ops.work_item").fetchone()[0]
    conn.execute(
        "insert into ops.work_dead_letter (work_item_id, cik, error_class, error, attempts) values (%s,'1','x','e',3)",
        (wid,),
    )
    t0 = _t.monotonic()
    worker.work_loop(conn, Fake(), wall_clock_s=8, idle_wait_s=1, log=lambda s: None)
    assert _t.monotonic() - t0 < 2.5


def test_templates_are_seeded_only_for_companies_with_fsn_filings(tmpl):
    lake, root = tmpl
    lake.execute(
        "insert into core.company values (3,'333','CCC')"
    )  # no fsn.filing row: waiting for ingest
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(3, "CCC", 3, "333")]
    out = producers.seed_templates(lake, ms, root)
    assert out["missing"] == 1 and out["seeded"] == 1
    assert (
        lake.execute(
            "select count(*) from analytics.company_data_point_template where company_id = 3"
        ).fetchone()[0]
        == 0
    )


def test_a_5000_company_sweep_plans_fsn_companies_and_blocks_the_rest(lake):
    """The scheduled sweep covers ranks 1-5,000 from the universe: companies with an FSN load are planned, the others wait as
    blocked_on_ingest, and a second sweep plans nothing new."""
    import time as _t

    n = 600
    ms = [
        cohort.Member(1000 + i, f"S{i}", 10_000 + i, str(70_000 + i)) for i in range(n)
    ]
    lake.execute(
        "insert into fsn.filing select 5000 + g, (70000 + g)::text, 'a-' || g from generate_series(0, %s) g where g %% 4 = 0",
        (n - 1,),
    )
    t0 = _t.monotonic()
    assert producers.rank_changes(lake, ms, "1001-1600") == n
    rep = planner.plan_events(lake, cohort={m.cik for m in ms})
    assert rep.queued == n // 4 and rep.blocked_on_ingest == n - n // 4
    cur = {m.cik: {"detector": "d1", "filings": "f"} for m in ms}
    again = planner.sweep(lake, cur)
    assert again.queued == 0  # every company already has a queued or blocked item
    assert _t.monotonic() - t0 < 60
    st = dict(
        lake.execute("select status, count(*) from ops.work_item group by 1").fetchall()
    )
    assert st == {"pending": n // 4, "blocked_on_ingest": n - n // 4}
    # the inputs of a blocked company arrive (an FSN load): the planner releases it
    lake.execute("insert into fsn.filing values (9999, '70001', 'late')")
    planner.plan_events(lake)
    assert (
        lake.execute("select status from ops.work_item where cik = '70001'").fetchone()[
            0
        ]
        == "pending"
    )


def test_stages_3_and_5_work_for_a_company_of_any_rank(conn, tmp_path):
    """Stage 3 exports coverage through the 5,000-company rank source and stage 5 files a request for rank 2,500, not only 1-100."""
    cmds, run_cmd = _gate_repo(tmp_path)
    (tmp_path / "doc/data-moat/team/top1000/universe_5000.csv").write_text(
        "rank,ticker,company_id\n2500,ZZZ,77\n"
    )
    (tmp_path / "data-team/tags/line_map/resolver/ZZZ.csv").write_text("ticker\nZZZ\n")
    run = tmp_path / ".runs/top100_flow"
    (run / "flow_results.tsv").write_text(
        "10:00Z\t77\tZZZ shown 5/5 100 open=0 GATE_READY\n"
    )
    (run / "run_c77/coverage").mkdir(parents=True)
    (run / "run_c77/coverage/top100-coverage-summary.csv").write_text("a\n")
    seen = []

    def run2(cmd, *, log, env=None, cwd=None, timeout=0):
        seen.append((cmd, env))
        if "top100_gate.py" in " ".join(cmd):
            pub = Path(cmd[cmd.index("--out-dir") + 1])
            (pub / "gate.json").write_text(json.dumps({"decision": "PASS"}))
            (pub / "ZZZ-coverage-2026-11-30.csv").write_text("a\n1\n")
            (pub / "ZZZ-request-2026-11-30.md").write_text("# r\n")
            return 0, ""
        return 0, ""

    m = cohort.Member(2500, "ZZZ", 77, "9")
    r = stages.FlowRunner(conn, {"9": m}, tmp_path / "out", root=tmp_path, run=run2)
    queue(conn, "9")
    wid = conn.execute("select id from ops.work_item").fetchone()[0]
    item = worker.Item(wid, "9", 3, [], {}, False, 0)
    r.stage3(item)
    flow_env = next(e for c, e in seen if "top100_flow.sh" in " ".join(c))
    assert flow_env["TOP100_RANK_SOURCE"].endswith("universe_5000.csv")
    _stage4_row(conn, wid, {"held": None, "gate_ready": True})
    assert r.stage5(item).detail["filed"] is True
    assert conn.execute("select ticker from ops.certify_request").fetchall() == [
        ("ZZZ",)
    ]


def test_new_filing_events_are_incremental_only_a_company_with_no_fsn_load_waits_for_the_bulk_loader(
    lake,
):
    lake.execute("insert into core.company values (3,'333','CCC')")
    lake.execute(
        "insert into core.filing values (9,3,'c-1','10-K','2024-12-31')"
    )  # CCC has core filings but no FSN row at all
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(3, "CCC", 3, "333")]
    assert producers.new_filings(lake, ms) == 1  # AAA's missing 10-Q only
    assert lake.execute("select cik from ops.pipeline_event").fetchall() == [("111",)]


def test_planning_is_chunked_and_committed_per_chunk(lake, monkeypatch):
    """A 5,000-event plan was one transaction of ~30,000 round trips (the 2026-11-30 sweep plan ran past 10 minutes); it now commits
    per chunk and asks the database about FSN once. Deferred events stay unplanned and never loop."""
    monkeypatch.setattr(planner, "CHUNK", 5)
    for i in range(23):
        ev(lake, str(300 + i), "rank_change", rank_set="1-99")
    queue(
        lake, "399"
    )  # a flow item: a proof_only event for it is deferred, not looped on
    store.emit_event(
        lake,
        cik="399",
        cause="rule_version",
        versions={"rule": "proof:x", "proof_only": True, "from_stage": 4},
        source="t",
    )
    rep = planner.plan_events(lake)
    assert rep.events == 23 and rep.blocked_on_ingest + rep.queued == 23  # 399's re-prove is not read at all
    assert (
        lake.execute(
            "select count(*) from ops.pipeline_event where planned_at is null"
        ).fetchone()[0]
        == 1
    )  # the deferred one
    assert planner._FSN_CIKS is None  # cache cleared after the run


def test_the_sweep_yields_to_a_running_nightly(tmp_path, monkeypatch):
    import os as _os
    import stat

    from scrooner_pipeline.orchestrator import freshness

    def stub(out, rc=0):
        d = tmp_path / f"bin{out}{rc}"
        d.mkdir(exist_ok=True)
        gh = d / "gh"
        gh.write_text(f"#!/bin/sh\necho {out}\nexit {rc}\n")
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        return f"{d}:{_os.environ['PATH']}"

    monkeypatch.setenv("PATH", stub(1))
    assert (
        freshness.nightly_active() is True
    )  # one run in progress: stop before the next company
    monkeypatch.setenv("PATH", stub(0))
    assert freshness.nightly_active() is False
    monkeypatch.setenv("PATH", stub(1, 1))
    assert (
        freshness.nightly_active() is False
    )  # gh cannot answer: proceed (the start-of-run guard already waited)
    monkeypatch.setattr(freshness, "main_proof_code_changed", lambda *a, **k: False)
    monkeypatch.setattr(freshness, "nightly_active", lambda *a, **k: True)
    assert freshness.should_stop() is True


def test_a_shard_starts_only_when_total_connections_stay_within_the_budget(conn):
    slept = []
    assert (
        worker.admit(conn, shard_conns=4, limit=10_000, sleep=slept.append) is True
        and slept == []
    )
    assert worker.PEAK["connections"] >= 1  # the peak is recorded for the run report
    # a budget with no room: waits (bounded), then is not admitted and the shard exits leaving its items queued
    assert (
        worker.admit(conn, shard_conns=4, limit=0, sleep=slept.append, max_waits=3)
        is False
        and len(slept) == 3
    )
    # exactly at the limit is admitted: count + shard_conns <= limit
    n = worker._client_backends(conn)
    assert worker.admit(conn, shard_conns=4, limit=n + 4, sleep=slept.append) is True
    assert (
        worker.admit(conn, shard_conns=4, limit=n + 3, sleep=slept.append, max_waits=0)
        is False
    )


def test_pooler_max_client_errors_are_transient():
    e = stages.classify(
        1, "psycopg.OperationalError: FATAL: max client connections reached", 4
    )
    assert isinstance(e, worker.Transient)


# ---- a second dispatch for a company that already has a queued item merges, never crashes (2026-11-30) ------------------
def _two_items(conn, cik="1", sibling_status="pending"):
    """An EXPIRED running item and, for the same company, a queued sibling (what a re-dispatch leaves behind)."""
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, locked_by, lease_expires_at) "
        "values (%s, 4, '{rule_version}', %s::jsonb, repeat('a',64), 'running', 'w', now() - interval '1 minute')",
        (
            cik,
            json.dumps(
                {
                    "rule_version": [
                        {"reprove": "old", "proof_only": True, "from_stage": 4}
                    ]
                }
            ),
        ),
    )
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status) "
        "values (%s, 4, '{rule_version}', %s::jsonb, repeat('b',64), %s)",
        (
            cik,
            json.dumps(
                {
                    "rule_version": [
                        {"reprove": "new", "proof_only": True, "from_stage": 4}
                    ]
                }
            ),
            sibling_status,
        ),
    )
    return conn.execute(
        "select id from ops.work_item where status = 'running'"
    ).fetchone()[0]


def test_reaping_an_expired_item_whose_company_has_a_queued_item_folds_instead_of_crashing(
    conn,
):
    old = _two_items(conn)
    assert (
        worker.reap_expired(conn) == 1
    )  # was psycopg.errors.UniqueViolation on every shard
    st = dict(conn.execute("select id, status from ops.work_item").fetchall())
    assert st[old] == "dead" and sorted(st.values()) == ["dead", "pending"]
    labels = conn.execute(
        "select versions from ops.work_item where status = 'pending'"
    ).fetchone()[0]["rule_version"]
    assert {v["reprove"] for v in labels} == {
        "old",
        "new",
    }  # both labels survive in the one queued row
    assert (
        conn.execute(
            "select error_class from ops.work_item where id = %s", (old,)
        ).fetchone()[0]
        == "superseded"
    )
    assert (
        conn.execute("select count(*) from ops.work_dead_letter").fetchone()[0] == 0
    )  # not a failure


def test_a_transient_failure_release_and_block_fold_into_the_queued_item(conn):
    for mode in ("fail", "release", "blocked"):
        conn.execute("delete from ops.work_item")
        old = _two_items(conn, sibling_status="retry_wait")
        conn.execute(
            "update ops.work_item set lease_expires_at = now() + interval '1 hour' where id = %s",
            (old,),
        )
        it = worker.Item(old, "1", 4, ["rule_version"], {}, False, 0, "w")
        if mode == "fail":
            assert (
                worker.fail(conn, it, worker.Transient("503"), 4, backoff_base=0)
                == "superseded"
            )
        elif mode == "release":

            class R:
                def run(self, stage, item):
                    return worker.StageResult("done", {})

            assert worker.run_item(conn, it, R(), only_through=4) == "superseded"
        else:

            class B:
                def run(self, stage, item):
                    raise worker.Blocked("no resolver", "blocked_on_resolver")

            assert worker.run_item(conn, it, B()) == "superseded"
        assert (
            conn.execute(
                "select count(*) from ops.work_item where status in ('pending','retry_wait','blocked_on_resolver')"
            ).fetchone()[0]
            == 1
        ), mode


def test_a_concurrent_planner_that_wins_the_insert_race_makes_the_loser_merge(conn):
    """Two re-proves dispatched at once: both select 'no queued item', one inserts first; the other must merge, not crash."""
    import threading

    ev(conn, "5", "rule_version", reprove="a", proof_only=True, from_stage=4)
    ev(conn, "5", "rule_version", reprove="b", proof_only=True, from_stage=4)
    ids = [
        r[0]
        for r in conn.execute(
            "select id from ops.pipeline_event order by id"
        ).fetchall()
    ]
    real = conn.execute
    inserted = []

    class Racing:
        """Wraps the connection: right after the loser's select it lets the 'other planner' insert the sibling."""

        def __init__(self, c):
            self.c = c

        def transaction(self):
            return self.c.transaction()

        def execute(self, sql, *a, **k):
            r = self.c.execute(sql, *a, **k)
            if "from ops.work_item" in sql and "for update" in sql and not inserted:
                inserted.append(1)
                other = (
                    psycopg.connect(
                        self.c.info.dsn.replace("password=", "password="),
                        autocommit=True,
                    )
                    if False
                    else None
                )
                self.c.execute(
                    "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) values ('5',4,'{rule_version}', %s::jsonb, repeat('c',64))",
                    (
                        json.dumps(
                            {
                                "rule_version": [
                                    {
                                        "reprove": "winner",
                                        "proof_only": True,
                                        "from_stage": 4,
                                    }
                                ]
                            }
                        ),
                    ),
                )
            return r

    links: list[tuple[int, int]] = []
    out = planner._plan_one(
        Racing(conn),
        ids[0],
        "5",
        "rule_version",
        {"reprove": "a", "proof_only": True, "from_stage": 4},
        False,
        links,
    )
    assert out == "merged" and [e for _, e in links] == [ids[0]]
    assert (
        conn.execute(
            "select count(*) from ops.work_item where cik = '5' and status = 'pending'"
        ).fetchone()[0]
        == 1
    )
    labels = {
        v["reprove"]
        for v in conn.execute(
            "select versions from ops.work_item where cik = '5'"
        ).fetchone()[0]["rule_version"]
    }
    assert labels == {"winner", "a"}


def test_any_full_flow_event_promotes_a_queued_reprove(
    lake,
):
    """2026-11-30..12-05: six canaries held a pending proof_only item, the canary event was deferred, the canary run had no
    evidence for them and the gate blocked every run. Any full-flow event now promotes the item (a full flow includes stage 4)."""
    queue(lake, "1", from_stage=4)
    lake.execute(
        "update ops.work_item set versions = %s::jsonb where cik = '1'",
        (
            '{"rule_version": [{"reprove": "x@1", "proof_only": true, "from_stage": 4}]}',
        ),
    )
    store.emit_event(
        lake,
        cik="1",
        cause="rule_version",
        versions={"rule": "resolver:AAA", "from_stage": 3},
        source="t",
    )  # an ordinary full-flow event
    rep = planner.plan_events(lake)
    assert rep.events == 1 and rep.merged == 1
    assert lake.execute(
        "select from_stage, versions::text like '%%proof_only%%' from ops.work_item where cik = '1'"
    ).fetchall() == [(3, False)]
    store.emit_event(
        lake,
        cik="1",
        cause="rule_version",
        versions={"canary": "sha1", "from_stage": 3},
        source="canary",
    )
    planner.plan_events(lake)
    row = lake.execute(
        "select from_stage, status, versions from ops.work_item where cik = '1'"
    ).fetchone()
    assert row[0] == 3 and row[1] == "pending"
    assert not worker.has_flag(row[2], "proof_only")
    assert "sha1" in json.dumps(row[2])
    assert "x@1" in json.dumps(row[2])  # the re-prove request stays as history


def test_canary_infrastructure_failure_opens_one_idempotent_exception_row(conn):
    from scrooner_pipeline.orchestrator import canary_infra

    if True:
        c = conn
        for _ in range(2):  # idempotent per run head
            canary_infra.open_row(
                c, sha="f340da624a0c5e9a", report="r.md", run_url="u", detail="d"
            )
        rows = c.execute(
            "select kind, owner_lane, root_cause_family, closed_at from ops.exception_queue where idempotency_key like 'DEAD_LETTER|canary_infra|%'"
        ).fetchall()
    assert rows == [
        ("DEAD_LETTER", "data_engineer", "INFRA:canary_flow_no_result", None)
    ]


def test_db_rule_usage_reads_the_live_company_tag_map_rule_id_column(conn):
    """The 2026-12-04 plan crashed (`column m.rule_ids does not exist`) and the job still passed with pending=''."""
    conn.execute(
        "create schema if not exists analytics; create schema if not exists core;"
        "create table core.company (id bigint primary key, cik text);"
        "create table analytics.cell_proof (company_id bigint, checks jsonb);"
        "create table analytics.company_tag_map (company_id bigint, rule_id text);"
        "insert into core.company values (1,'111'),(2,'222');"
        "insert into analytics.company_tag_map values (2,'company_tag_map.structural@1');"
    )
    u = planner.DbRuleUsage(conn)
    assert u.companies("company_tag_map.structural@1") == ["222"]
    assert u.companies("resolver:NOPE") is None


def test_a_failing_exception_queue_sync_does_not_stop_the_plan(monkeypatch, capsys):
    """2026-12-05: a 15 s statement timeout in the sync's restate scan crashed `plan`, so no canary and no sweep ran."""
    from scrooner_pipeline.certification import exception_queue as eq
    from scrooner_pipeline.orchestrator import __main__ as om

    class C:
        def rollback(self):
            pass

    def boom(conn):
        raise RuntimeError("canceling statement due to statement timeout")

    monkeypatch.setattr(eq, "sync", boom)
    out = om.sync_exception_queue(C())
    assert "statement timeout" in out["error"]
    assert "WARNING exception_queue sync failed" in capsys.readouterr().err


# ---- tagmap-plan per-company errors (2026-12-06) ----------------------------------------------------------------
# company_tag_map_plan.run rolls back one company on an exception, prints "  <cid>: ERROR ..." and exits 0. The flow only
# echoed that line, so stage 3 recorded "done" while canonical_fact was never written (all 112 display-state companies,
# 2026-11-30..12-06). Now the flow exits 22 for such a company and stage 3 fails it with the error text.
UNIQUE_TAIL = (
    "TAGMAP_ERROR: tagmap-plan wrote nothing for 7\n"
    'TAGMAP_ERROR 7: ERROR UniqueViolation: duplicate key value violates unique constraint "canonical_fact_company_id_'
    'canonical_concept_id_period_id_key"\n'
)


_ZENV = {
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
    "LC_ALL": "C",
}


def _flow_block(start: str, end: str) -> str:
    flow = (ROOT_REPO / "scripts/top100_flow.sh").read_text()
    i = flow.index(start)
    return flow[i : flow.index(end, i) + len(end)]


def _zsh_plan(tmp_path, ids: str, plan_out: str):
    import shutil
    import subprocess as sp

    zsh = shutil.which("zsh")
    if not zsh:
        pytest.skip("zsh not installed")
    fake = tmp_path / "py"
    (tmp_path / "plan_out.txt").write_text(plan_out)
    fake.write_text(f'#!/bin/sh\ncat "{tmp_path}/plan_out.txt"\n')
    fake.chmod(0o755)
    block = _flow_block("plan_errors() {", "exit 22; }; }")
    script = (
        f"set -u; IDS={ids}; O={tmp_path}/o; R=r; PG=; PY={fake}; mkdir -p $O\n{block}\n"
        'plan a; echo "continued errors=${(kj:,:)PLAN_ERR}"\n'
    )
    return sp.run(
        [zsh, "-f", "-c", script],
        capture_output=True,
        text=True,
        env=_ZENV,
        check=False,
    )


def test_flow_plan_stops_with_exit_22_when_every_company_errored(tmp_path):
    """Mutation: restore the old `grep ": ERROR" ... || true` in plan() -> exit 0 and 'continued' (the silent done)."""
    out = _zsh_plan(
        tmp_path,
        "7",
        "tagmap-plan [apply]\n  7: ERROR UniqueViolation: duplicate key value violates unique constraint\n",
    )
    assert out.returncode == 22, out.stdout + out.stderr
    assert "continued" not in out.stdout
    assert (
        out.stdout.strip()
        .splitlines()[-1]
        .startswith("TAGMAP_ERROR 7: ERROR UniqueViolation")
    )


def test_flow_plan_lets_the_other_companies_finish_and_records_the_failed_one(
    tmp_path,
):
    out = _zsh_plan(
        tmp_path,
        "7,8",
        "tagmap-plan [apply]\n  7: ERROR QueryCanceled: canceling statement due to statement timeout\n"
        "  8: expected 10 valued 10 blank 0\n",
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "continued errors=7" in out.stdout
    clean = _zsh_plan(
        tmp_path, "7,8", "tagmap-plan [apply]\n  7: expected 1 valued 1 blank 0\n"
    )
    assert clean.returncode == 0 and "continued errors=\n" in clean.stdout + "\n"


def test_flow_exits_22_at_the_end_when_a_company_errored(tmp_path):
    """The partial-error case must not end in DONE: the last check fails the run with the error lines last."""
    import shutil
    import subprocess as sp

    zsh = shutil.which("zsh")
    if not zsh:
        pytest.skip("zsh not installed")
    flow = (ROOT_REPO / "scripts/top100_flow.sh").read_text()
    end = next(
        ln for ln in flow.splitlines() if ln.startswith("[ ${#PLAN_ERR} -eq 0 ]")
    )
    (tmp_path / "plan_errors.txt").write_text(
        "tagmap-plan a 7: ERROR X\ntagmap-plan b 7: ERROR UniqueViolation: dup\n"
    )

    def run(pre: str) -> sp.CompletedProcess:
        return sp.run(
            [
                zsh,
                "-f",
                "-c",
                f"set -u; O={tmp_path}; typeset -A PLAN_ERR; {pre}\n{end}\necho DONE",
            ],
            capture_output=True,
            text=True,
            env=_ZENV,
            check=False,
        )

    bad = run("PLAN_ERR[7]=TAGMAP_ERROR")
    assert bad.returncode == 22 and "DONE" not in bad.stdout
    assert (
        bad.stdout.strip().splitlines()[-1]
        == "TAGMAP_ERROR 7: ERROR UniqueViolation: dup"
    )
    ok = run("")
    assert ok.returncode == 0 and "DONE" in ok.stdout


class _Stage3Only:
    """Real FlowRunner.stage3, every other stage a no-op 'done'."""

    def __init__(self, flow):
        self.flow = flow

    def run(self, stage, item):
        if stage == 3:
            return self.flow.stage3(item)
        return worker.StageResult("done", {"s": stage})


def test_a_tagmap_plan_error_dead_letters_that_company_only_with_a_queue_row(
    conn, tmp_path
):
    """Mutation: drop 22 from FLOW_ERROR_CLASS -> root cause family orchestrator:exit_22; drop the flow exit -> 'done'."""
    _gate_repo(tmp_path)
    (tmp_path / "doc/data-moat/team/top1000/universe_5000.csv").write_text(
        "rank,ticker,company_id\n1,AAA,7\n2,BBB,8\n"
    )
    (tmp_path / "data-team/tags/line_map/resolver/BBB.csv").write_text("ticker\nBBB\n")

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        return (22, UNIQUE_TAIL) if cmd[2] == "7" else (0, "DONE")

    members = {
        "1": cohort.Member(1, "AAA", 7, "1"),
        "2": cohort.Member(2, "BBB", 8, "2"),
    }
    flow = stages.FlowRunner(
        conn, members, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    queue(conn, "1")
    queue(conn, "2")
    t = loop(conn, _Stage3Only(flow))
    assert t["dead"] == 1 and t["done"] == 1, conn.execute(
        "select cik, status, last_error from ops.work_item"
    ).fetchall()
    st, cls, err = conn.execute(
        "select status, error_class, last_error from ops.work_item where cik='1'"
    ).fetchone()
    assert (st, cls) == ("dead", "tagmap_plan_error") and "UniqueViolation" in err
    assert conn.execute(
        "select kind, owner_lane, root_cause_family from ops.exception_queue"
    ).fetchall() == [("DEAD_LETTER", "data_engineer", "orchestrator:tagmap_plan_error")]
    assert conn.execute(
        "select status from ops.work_item where cik='2'"
    ).fetchone() == ("done",)


def test_a_timed_out_tagmap_plan_is_retried_not_done(conn, tmp_path):
    _gate_repo(tmp_path)
    tail = "TAGMAP_ERROR 7: ERROR QueryCanceled: canceling statement due to statement timeout\n"
    r = _runner(conn, tmp_path, lambda cmd, **k: (22, tail))
    with pytest.raises(worker.Transient) as e:
        r.stage3(worker.Item(1, "1", 3, [], {}, False, 0))
    assert e.value.stage == 3 and "QueryCanceled" in str(e.value)


# ---- planner survives a producer timeout (run 47646221452, 2026-12-06) ------------------------------------------
def test_new_filings_reads_in_chunks_and_restores_the_callers_timeout(lake):
    """Mutation: drop the restore in _read_capped -> the connection stays at the producer's 300s cap."""
    lake.execute("set statement_timeout = '7s'")
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "BBB", 2, "222")]
    assert (
        producers.new_filings(lake, ms, chunk=1) == 1
    )  # AAA's 10-Q, found in its own chunk
    assert lake.execute("show statement_timeout").fetchone()[0] == "7s"
    with pytest.raises(psycopg.errors.QueryCanceled):
        producers._read_capped(lake, "select pg_sleep(1)", None, 10)
    assert lake.execute("show statement_timeout").fetchone()[0] == "7s"


def test_a_timed_out_producer_never_keeps_resolved_items_blocked(
    lake, monkeypatch, capsys
):
    """Mutation: let new_filings raise unguarded, or unblock after it -> the plan dies and the item stays blocked."""
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    ms = [cohort.Member(1, "AAA", 1, "111")]
    queue(lake, "111")
    lake.execute("update ops.work_item set status = 'blocked_on_resolver'")
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    monkeypatch.setattr(cli, "sync_exception_queue", lambda conn: {})

    def timed_out(conn, members):
        raise psycopg.errors.QueryCanceled(
            "canceling statement due to statement timeout"
        )

    monkeypatch.setattr(producers, "new_filings", timed_out)
    monkeypatch.setattr(
        producers, "classify_expectations", lambda *a, **k: {"held": set()}
    )
    monkeypatch.setattr(producers, "resolver_ready", lambda members: {"111"})
    monkeypatch.setattr(producers, "seed_templates", lambda *a, **k: {})
    monkeypatch.setattr(producers, "proof_rule_versions", lambda conn: (0, {}, set()))
    monkeypatch.setattr(producers, "rank_changes", lambda *a, **k: 0)
    monkeypatch.setattr(producers, "resolver_missing", lambda *a, **k: [])
    monkeypatch.setattr(producers, "resolver_waiting", lambda *a, **k: set())
    monkeypatch.setattr(producers, "resolver_dispatch", lambda *a, **k: ("", ""))
    monkeypatch.setattr(planner, "ProofRuleUsage", lambda *a, **k: None)
    monkeypatch.setattr(planner, "DbRuleUsage", lambda *a, **k: None)
    monkeypatch.setattr(planner, "plan_events", lambda *a, **k: planner.PlanReport())
    monkeypatch.setattr(
        planner,
        "sweep",
        lambda *a, **k: planner.PlanReport(),
    )
    monkeypatch.setattr(versions, "current", lambda *a, **k: {})
    a = argparse.Namespace(
        ranks="1-5000",
        tickers="",
        label="manual",
        shards=1,
        dry_run=False,
        base="",
        head="",
        resolver_batch=150,
        canary_label="",
    )
    assert cli.cmd_plan(a, lake) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["unblocked_resolver"] == 1
    assert "QueryCanceled" in out["new_filing_events"]["error"]
    assert lake.execute("select status from ops.work_item").fetchone() == ("pending",)

    # the classification itself failing: no ingest event is emitted for filings nothing has classified
    monkeypatch.setattr(producers, "classify_expectations", timed_out_expectations)
    monkeypatch.setattr(producers, "new_filings", lambda *a: pytest.fail("asked"))
    monkeypatch.setattr(producers, "first_loads", lambda *a: pytest.fail("asked"))
    assert cli.cmd_plan(a, lake) == 0
    out = json.loads(capsys.readouterr().out)
    assert "QueryCanceled" in out["expectations"]["error"]


def timed_out_expectations(*a, **k):
    raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")


# ---- only-10-Q companies, excluded companies, first loads (work-queue triage 2026-12-21) ------------------------------
def test_a_company_with_only_quarterly_fsn_filings_waits_for_ingest_not_the_resolver(
    lake, tmp_path
):
    """121 companies with only 10-Qs sat in blocked_on_resolver; the extract reads annual filings only, so every refresh
    batch (they went first) failed "no filings extracted". Mutations: count any fsn row as ingested (planner / store) ->
    333 is queued pending and listed as a resolver job; drop reblock_without_annual -> the old item stays blocked_on_resolver;
    stage 3 without the annual check -> blocked_on_resolver again."""
    lake.execute("insert into core.company values (3,'333','CCC')")
    lake.execute("insert into fsn.filing values (91,'333','c-q1','10-Q','2026-06-30')")
    lake.execute(
        "insert into fsn.filing values (92,'333','c-old','10-K','2013-12-31')"
    )  # before the extract's window
    ev(lake, "333", "rank_change", rank_set="1-9")
    rep = planner.plan_events(lake)
    assert rep.blocked_on_ingest == 1
    st, err = lake.execute(
        "select status, last_error from ops.work_item where cik='333'"
    ).fetchone()
    assert st == "blocked_on_ingest" and err == store.NO_ANNUAL
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(3, "CCC", 3, "333")]
    assert [m.ticker for m in producers.resolver_missing(lake, ms, tmp_path)] == ["AAA"]
    # an item left in blocked_on_resolver by the old rule moves to blocked_on_ingest, with the reason
    lake.execute(
        "update ops.work_item set status='blocked_on_resolver', last_error='CCC has no resolver/CCC.csv yet' where cik='333'"
    )
    queue(lake, "111")
    lake.execute(
        "update ops.work_item set status='blocked_on_resolver' where cik='111'"
    )
    assert planner.reblock_without_annual(lake) == 1
    assert items(lake, "cik='333'")[0][2] == "blocked_on_ingest"
    assert items(lake, "cik='111'")[0][2] == "blocked_on_resolver"  # 111 has a 10-K
    assert planner.unblock_ingested(lake) == 0
    lake.execute("insert into fsn.filing values (93,'333','c-k1','10-K','2025-12-31')")
    assert planner.unblock_ingested(lake) == 1
    assert lake.execute(
        "select status, last_error from ops.work_item where cik='333'"
    ).fetchone() == ("pending", None)


def test_successor_registrant_counts_the_annual_filings_of_its_predecessor(lake):
    """XOM 2026-12-26: the holding-company successor files only a 10-Q; its 10-Ks are under the old CIK
    (core.company_history_source). The item was blocked_on_ingest and the canary never ran it. Mutations: match
    fsn.filing.cik only -> still blocked; ignore the predecessor window -> 666 counts; ignore 'exclude' -> 777 counts."""
    lake.execute((DB / "migrations/0121_company_history_source.sql").read_text())
    for cid, cik in ((4, "0000000444"), (6, "0000000666"), (7, "0000000777")):
        lake.execute("insert into core.company values (%s,%s,%s)", (cid, cik, f"T{cid}"))
    lake.execute(
        "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, valid_to,"
        " reason) values (4,'0000000044','predecessor','old','2014-01-01','2026-03-31','r'),"
        " (6,'0000000066','predecessor','old','2014-01-01','2016-12-31','r'),"
        " (7,'0000000777','exclude','shell','2014-01-01','2026-03-31','r')"
    )
    lake.execute(
        "insert into fsn.filing values (94,'0000000044','p-k','10-K','2025-12-31'),"
        " (95,'0000000444','s-q','10-Q','2026-09-30'), (96,'0000000066','late-k','10-K','2025-12-31'),"
        " (97,'0000000777','x-k','10-K','2025-12-31')"
    )
    asked = ["0000000444", "0000000666", "0000000777"]
    assert store.annual_ciks(lake, asked) == {"0000000444"}
    assert "0000000444" in store.annual_ciks(lake)
    ev(lake, "0000000444", "rank_change", rank_set="1-9")
    ev(lake, "0000000666", "rank_change", rank_set="1-9")
    assert planner.plan_events(lake).blocked_on_ingest == 1
    lake.execute(
        "update ops.work_item set status='blocked_on_ingest', last_error=%s where cik='0000000444'",
        (store.NO_ANNUAL,),
    )
    assert planner.unblock_ingested(lake) == 1
    assert planner.reblock_without_annual(lake) == 0
    assert [(r[0], r[2]) for r in items(lake)] == [
        ("0000000444", "pending"),
        ("0000000666", "blocked_on_ingest"),
    ]


def test_stage3_blocks_on_ingest_when_the_company_has_no_annual_filing(conn, tmp_path):
    _gate_repo(tmp_path)
    (tmp_path / "data-team/tags/line_map/resolver/AAA.csv").unlink()
    conn.execute("update fsn.filing set form = '10-Q' where cik = '1'")
    r = _runner(conn, tmp_path, lambda *a, **k: (0, ""))
    queue(conn, "1")
    t = loop(conn, r)
    assert t["blocked_on_ingest"] == 1
    st, err = conn.execute("select status, last_error from ops.work_item").fetchone()
    assert st == "blocked_on_ingest" and store.NO_ANNUAL in err
    assert conn.execute("select count(*) from ops.work_dead_letter").fetchone()[0] == 0


def test_retire_excluded_closes_queued_items_and_dead_letters_of_unplanned_companies(
    conn, tmp_path, monkeypatch
):
    """Excluded rank-source rows and rows with no ticker are never planned, so their items waited forever (7
    blocked_on_ingest, 52 dead letters). Mutations: keep no-ticker rows in summary_members -> NT is planned; drop the
    planned-row guard in retired -> DUP's live item is killed; drop the dead-letter update -> 10's letter stays open."""
    src = tmp_path / "u.csv"
    src.write_text(
        "rank,company_id,cik,ticker,excluded\n"
        "1,1,0000000001,AAA,\n"
        "2,2,0000000002,FPI,excluded:foreign private issuer (40-F/IFRS)\n"
        "3,3,0000000003,,\n"
        "4,4,0000000004,KEEP,excluded:keep: mcap understated\n"
        "5,5,0000000005,DUP,excluded:old share class\n"
        "6,6,0000000005,DUP2,\n"
    )
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(src))
    assert [m[1] for m in cohort.summary_members()] == ["AAA", "KEEP", "DUP2"]
    got = cohort.retired()
    assert set(got) == {"0000000002", "0000000003"}
    assert (
        got["0000000002"].startswith("excluded:foreign")
        and "no ticker" in got["0000000003"]
    )
    for cik in ("0000000001", "0000000002", "0000000003", "0000000005"):
        queue(conn, cik)
    conn.execute(
        "update ops.work_item set status='blocked_on_ingest' where cik='0000000002'"
    )
    conn.execute(
        "update ops.work_item set status='dead', error_class='cohort_no_ticker' where cik='0000000003'"
    )
    wid = conn.execute(
        "select id from ops.work_item where cik='0000000003'"
    ).fetchone()[0]
    conn.execute(
        "insert into ops.work_dead_letter (work_item_id, cik, stage, error_class, error, attempts) "
        "values (%s,'0000000003',3,'cohort_no_ticker','x',1)",
        (wid,),
    )
    assert planner.retire_excluded(conn, got) == 2  # 2's item + 3's dead letter
    rows = dict(
        conn.execute(
            "select cik, status || '/' || coalesce(error_class,'') from ops.work_item"
        ).fetchall()
    )
    assert rows == {
        "0000000001": "pending/",
        "0000000002": "dead/cohort_excluded",
        "0000000003": "dead/cohort_no_ticker",
        "0000000005": "pending/",
    }
    assert conn.execute(
        "select resolution like 'cohort_excluded: no ticker%' from ops.work_dead_letter"
    ).fetchone()[0]
    assert planner.retire_excluded(conn, got) == 0  # idempotent


def test_first_loads_emit_capped_stage1_events_for_companies_never_loaded(lake):
    """A company with periodic filings but no fsn row waited in blocked_on_ingest with no owner (new_filings skips it).
    Mutations: drop the cap -> 3 events; drop the waiting-first order -> rank 1 (444) is taken instead of 555; drop the
    `tried` filter -> the second run re-offers 555 and never reaches 444."""
    lake.execute("insert into core.company values (4,'444','DDD'),(5,'555','EEE')")
    lake.execute(
        "insert into core.filing values (10,4,'d-1','10-K','2024-12-31'),(11,5,'e-1','10-Q','2025-03-31'),"
        "(12,5,'e-0','10-K','2012-12-31')"
    )
    ms = [
        cohort.Member(1, "DDD", 4, "444"),
        cohort.Member(2, "EEE", 5, "555"),
        cohort.Member(3, "AAA", 1, "111"),  # already loaded: never a first load
    ]
    queue(lake, "555")
    lake.execute("update ops.work_item set status='blocked_on_ingest' where cik='555'")
    assert producers.first_loads(lake, ms, cap=1) == 1
    v = lake.execute("select cik, versions from ops.pipeline_event").fetchall()
    assert v == [
        (
            "555",
            {"accessions": ["e-1"], "from_stage": 1, "first_load": True, "ingest": 2},
        )
    ]
    planner.plan_events(lake)
    # the worker ingests it at stage 1
    assert items(lake, "cik='555'")[0][1:3] == (1, "pending")
    # its load gave no fsn row (still waiting): an asked-for first load never holds a cap slot again
    lake.execute("update ops.work_item set status='blocked_on_ingest' where cik='555'")
    assert producers.first_loads(lake, ms, cap=1) == 1
    assert lake.execute(
        "select array_agg(cik order by id) from ops.pipeline_event"
    ).fetchone()[0] == ["555", "444"]
    assert producers.first_loads(lake, ms, cap=5) == 0


# ---- served data built under an older template or resolver file (2026-12-22) -----------------------------------------
def _resolver_file(root, ticker, rows):
    d = root / "data-team/tags/line_map/resolver"
    d.mkdir(parents=True, exist_ok=True)
    head = "cik,ticker,data_point,period_end,grain,decision,nodes,value,accession,column,calc_check,flags,quote,locator,quote_period,resolver_version\n"
    body = "".join(
        f"1,{ticker},{dp},{end},A,{dec},n,{val},acc,own,,,,,,resolver-x\n"
        for dp, end, dec, val in rows
    )
    (d / f"{ticker}.csv").write_text(head + body)


def test_stale_resolve_replans_served_companies_missing_a_template_point_their_resolver_serves(
    lake, tmp_path
):
    """canonical_fact of top-1,000 companies lacked data points their current resolver file serves (last stage 3 under an
    older template, or a silent tagmap-plan failure: PCAR 'done' with no canonical_fact row); no producer looked.
    Mutations: drop the concept-name candidates (AAA's revenue_sanity_resolved / total_assets_resolved count as missing) ->
    AAA is planned; drop the data window -> BBB's 2014-only goodwill is missing too; drop the busy filter -> DDD (open dead
    letter) gets an event; drop the cap -> both BBB and CCC in the first call; drop resolver_rows from the event key -> no
    re-plan after BBB's resolver file changes; reverse the rank order -> CCC first."""
    lake.execute(
        "insert into core.company values (3,'333','CCC'),(4,'444','DDD'),(5,'555','EEE')"
    )
    lake.execute("insert into fsn.filing values (3,'333','c-1')")
    lake.execute(
        "create schema if not exists analytics; "
        "create table analytics.company_data_point_template (company_id bigint, data_point text, in_template boolean, template_version text); "
        "create table analytics.canonical_concept (id bigint primary key, name text); "
        "create table analytics.canonical_fact (id bigserial primary key, company_id bigint, canonical_concept_id bigint, period_id bigint)"
    )
    lake.execute(
        "insert into analytics.canonical_concept values (1,'revenue_sanity_resolved'),(2,'total_assets_resolved'),(3,'goodwill')"
    )
    for cid in (1, 2, 3, 4, 5):
        lake.execute(
            "insert into analytics.company_data_point_template select %s, dp, dp <> 'eps', 'catalog-x' "
            "from unnest(array['revenue','total_assets','goodwill','eps']) dp",
            (cid,),
        )
    # AAA holds both points it serves; BBB lacks total_assets; CCC/DDD hold nothing (the PCAR case); EEE is never served
    lake.execute(
        "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id) values (1,1,1),(1,2,1),(2,1,1)"
    )
    served = [
        ("revenue", "2020-12-31", "mapped", "10"),
        ("total_assets", "2020-12-31", "component_sum", "5"),
        ("goodwill", "2020-12-31", "not_presented", ""),
        ("eps", "2020-12-31", "mapped", "1"),  # not in the template: never a gap
    ]
    _resolver_file(tmp_path, "AAA", served)
    _resolver_file(
        tmp_path, "BBB", served + [("goodwill", "2014-12-31", "mapped", "3")]
    )
    for t in ("CCC", "DDD", "EEE"):
        _resolver_file(tmp_path, t, served[:1])
    for cik in ("111", "222", "333", "444"):
        lake.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',md5(%s) || md5(%s),'done',now())",
            (cik, cik, cik),
        )
        lake.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) "
            "select cik, '{}', versions_hash, id from ops.work_item where cik = %s",
            (cik,),
        )
    wid = lake.execute("select id from ops.work_item where cik = '444'").fetchone()[0]
    lake.execute(
        "insert into ops.work_dead_letter (work_item_id, cik, error_class, error, attempts) values (%s,'444','x','e',3)",
        (wid,),
    )
    ms = [
        cohort.Member(5, "EEE", 5, "555"),
        cohort.Member(3, "CCC", 3, "333"),
        cohort.Member(1, "AAA", 1, "111"),
        cohort.Member(2, "BBB", 2, "222"),
        cohort.Member(4, "DDD", 4, "444"),
    ]

    def events():
        return lake.execute(
            "select cik, versions from ops.pipeline_event where source = 'stale_resolve' order by id"
        ).fetchall()

    out = producers.stale_resolves(lake, ms, tmp_path, cap=1)
    assert out == {
        "stale": 2,
        "events": 1,
        "missing_points": 2,
        "by_rank": {"1-100": 2},
        "checked": 3,
        "candidates": 3,
    }
    sha = versions.resolver_rows_sha("BBB", tmp_path)
    assert (
        events()
        == [
            (
                "222",
                {
                    "stale_resolve": {
                        "template": "catalog-x",
                        "resolver_rows": sha,
                        "missing": ["total_assets"],
                    },
                    "from_stage": 3,
                },
            )
        ]
    )  # rank order: BBB (rank 2) before CCC (rank 3); the cap holds CCC for the next run
    assert producers.stale_resolves(lake, ms, tmp_path, cap=1)["events"] == 1
    assert [c for c, v in events()] == ["222", "333"]
    assert events()[1][1]["stale_resolve"]["missing"] == ["revenue"]
    assert (
        producers.stale_resolves(lake, ms, tmp_path, cap=1)["events"] == 0
    )  # same inputs: never again
    planner.plan_events(lake, None, cohort={"111", "222", "333", "444", "555"})
    assert sorted((r[0], r[1], r[2]) for r in items(lake, "status <> 'done'")) == [
        ("222", 3, "pending"),
        ("333", 3, "pending"),
    ]
    # a new resolver file for BBB re-opens it once its queued item has run
    lake.execute("update ops.work_item set status = 'done' where status = 'pending'")
    _resolver_file(
        tmp_path, "BBB", served + [("revenue", "2021-12-31", "mapped", "11")]
    )
    assert producers.stale_resolves(lake, ms, tmp_path, cap=5)["events"] == 1
    assert events()[-1][0] == "222"


def test_stale_resolve_replans_a_company_whose_stored_value_is_older_than_its_resolver_row(
    lake, tmp_path
):
    """2026-12-25: LRCX weighted_basic_shares kept the as-printed count while the resolver re-based it x10, and GM
    depreciation_amortization / CTAS cost_of_revenue kept a value after the resolver turned the row `combined` (no value).
    The missing-point check saw nothing (the point IS stored). Mutations: drop the changed-value branch -> AAA has no event;
    drop the combined branch -> BBB has no event; compare without the period-end tolerance -> CCC (stored under 2019-06-29, resolver 2019-06-30) is not seen; drop the `changed` list from the event key -> a second change of AAA's
    resolver file is never re-planned."""
    lake.execute("insert into core.company values (3,'333','CCC')")
    lake.execute(
        "create schema if not exists analytics; "
        "create table analytics.company_data_point_template (company_id bigint, data_point text, in_template boolean, template_version text); "
        "create table analytics.canonical_concept (id bigint primary key, name text); "
        "create table analytics.canonical_fact (id bigserial primary key, company_id bigint, canonical_concept_id bigint, period_id bigint, value numeric, family text); "
        "create table if not exists core.period (id bigint primary key, fiscal_period text, fiscal_year int, end_date date)"
    )
    lake.execute(
        "insert into analytics.canonical_concept values (1,'weighted_basic_shares'),(2,'cost_of_revenue')"
    )
    lake.execute(
        "insert into core.period values (1,'FY',2019,'2019-06-30'),(2,'FY',2019,'2019-06-29')"
    )
    for cid in (1, 2, 3):
        lake.execute(
            "insert into analytics.company_data_point_template select %s, dp, true, 'catalog-x' "
            "from unnest(array['weighted_basic_shares','cost_of_revenue']) dp",
            (cid,),
        )
    lake.execute(
        "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value) values "
        "(1,1,1,152478000),(1,2,1,5),(2,1,1,7),(2,2,1,681150000),(3,1,2,10),(3,2,2,5)"
    )
    _resolver_file(
        tmp_path,
        "AAA",
        [
            (
                "weighted_basic_shares",
                "2019-06-30",
                "derived_not_printed",
                "1524780000",
            ),
            ("cost_of_revenue", "2019-06-30", "mapped", "5"),
        ],
    )
    _resolver_file(
        tmp_path,
        "BBB",
        [
            ("weighted_basic_shares", "2019-06-30", "mapped", "7"),
            ("cost_of_revenue", "2019-06-30", "combined", ""),
        ],
    )
    _resolver_file(
        tmp_path,
        "CCC",
        [
            ("weighted_basic_shares", "2019-06-30", "mapped", "11"),
            ("cost_of_revenue", "2019-06-30", "mapped", "5"),
        ],
    )  # stored under the 52/53-week end 2019-06-29
    ms = []
    for rk, (cid, tk) in enumerate([(1, "AAA"), (2, "BBB"), (3, "CCC")], 1):
        cik = str(cid) * 3
        lake.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',md5(%s) || md5(%s),'done',now())",
            (cik, cik, cik),
        )
        lake.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) "
            "select cik, '{}', versions_hash, id from ops.work_item where cik = %s",
            (cik,),
        )
        ms.append(cohort.Member(rk, tk, cid, cik))
    out = producers.stale_resolves(lake, ms, tmp_path, cap=5)
    assert out["events"] == 3 and out["changed_cells"] == 3
    ev = lake.execute(
        "select cik, versions->'stale_resolve'->'changed' from ops.pipeline_event where source='stale_resolve' order by id"
    ).fetchall()
    assert ev == [
        ("111", ["weighted_basic_shares@2019-06-30"]),
        ("222", ["cost_of_revenue@2019-06-30"]),
        ("333", ["weighted_basic_shares@2019-06-30"]),
    ]
    assert (
        producers.stale_resolves(lake, ms, tmp_path, cap=5)["events"] == 0
    )  # same inputs: never again


def test_stale_resolve_replans_a_cell_whose_stated_source_kind_the_resolver_dropped(
    lake, tmp_path
):
    """BMY accounts_receivable 2015-2025: the resolver turned text_stated rows into note facts with the SAME number, so
    neither the missing-point nor the value check saw it and the stored family kept asking the proof for a quote that no
    longer exists. Mutations: drop kind_drift from stale_resolves (no event); compare the value only (no event); read
    grain FY only (an instant row, no event); flag a stated family whose row still has that kind (BBB is planned)."""
    lake.execute(
        "create schema if not exists analytics; "
        "create table analytics.company_data_point_template (company_id bigint, data_point text, in_template boolean, template_version text); "
        "create table analytics.canonical_concept (id bigint primary key, name text); "
        "create table analytics.canonical_fact (id bigserial primary key, company_id bigint, canonical_concept_id bigint, period_id bigint, value numeric, family text); "
        "create table if not exists core.period (id bigint primary key, fiscal_period text, fiscal_year int, end_date date); "
        "insert into analytics.canonical_concept values (1,'accounts_receivable'); "
        "insert into core.period values (1,'FY',2015,'2015-12-31')"
    )
    ms = []
    head = "cik,ticker,data_point,period_end,grain,decision,value,flags\n"
    d = tmp_path / "data-team/tags/line_map/resolver"
    d.mkdir(parents=True)
    for cid, tk, flags in (
        (1, "AAA", "note_split;filing_read"),
        (2, "BBB", "text_stated"),
    ):
        cik = str(cid) * 3
        (d / f"{tk}.csv").write_text(
            head
            + f"{cid},{tk},accounts_receivable,2015-12-31,I,mapped,2948000000,{flags}\n"
        )
        lake.execute(
            "insert into analytics.company_data_point_template values (%s,'accounts_receivable',true,'catalog-x')",
            (cid,),
        )
        lake.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, family) "
            "values (%s,1,1,2948000000,'company_tag_map:text_stated')",
            (cid,),
        )
        lake.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',md5(%s) || md5(%s),'done',now())",
            (cik, cik, cik),
        )
        lake.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) "
            "select cik, '{}', versions_hash, id from ops.work_item where cik = %s",
            (cik,),
        )
        ms.append(cohort.Member(cid, tk, cid, cik))
    assert producers.stale_resolves(lake, ms, tmp_path, cap=5)["events"] == 1
    assert lake.execute(
        "select cik, versions->'stale_resolve'->'changed' from ops.pipeline_event where source='stale_resolve'"
    ).fetchall() == [("111", ["accounts_receivable@2015-12-31"])]


def test_stated_kinds_match_the_loaders():
    from scrooner_pipeline.mapper import certified_guard, structural_loader
    from scrooner_pipeline.proof import shown

    assert set(producers.STATED_KINDS) == set(structural_loader.STATED_FLAGS)
    assert set(certified_guard.STATED_FAMILIES) == {
        shown.STATED_ZERO_FAMILY,
        shown.TEXT_STATED_FAMILY,
    }


def test_stale_resolve_is_a_no_op_without_the_analytics_tables(lake, tmp_path):
    ms = [cohort.Member(1, "AAA", 1, "111")]
    assert producers.stale_resolves(lake, ms, tmp_path)["events"] == 0


def _three_stale_companies(lake, tmp_path):
    lake.execute(
        "create schema if not exists analytics; "
        "create table analytics.company_data_point_template (company_id bigint, data_point text, in_template boolean, template_version text); "
        "create table analytics.canonical_concept (id bigint primary key, name text); "
        "create table analytics.canonical_fact (id bigserial primary key, company_id bigint, canonical_concept_id bigint, period_id bigint)"
    )
    ms = []
    for cid, tk in enumerate(("AAA", "BBB", "CCC"), 1):
        cik = str(cid) * 3
        lake.execute(
            "insert into analytics.company_data_point_template values (%s,'revenue',true,'catalog-x')",
            (cid,),
        )
        lake.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',md5(%s) || md5(%s),'done',now())",
            (cik, cik, cik),
        )
        lake.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) "
            "select cik, '{}', versions_hash, id from ops.work_item where cik = %s",
            (cik,),
        )
        _resolver_file(tmp_path, tk, [("revenue", "2020-12-31", "mapped", "10")])
        ms.append(cohort.Member(cid, tk, cid, cik))
    return ms


def _stale_ciks(lake):
    return [
        r[0]
        for r in lake.execute(
            "select cik from ops.pipeline_event where source = 'stale_resolve' order by id"
        )
    ]


def _checked(lake):
    return {
        r[0]
        for r in lake.execute(
            "select cik from ops.pipeline_event where source = 'stale_resolve.checked'"
        )
    }


def test_stale_resolve_reaches_every_company_within_n_over_chunk_runs(lake, tmp_path):
    """Release review 2026-12-26: an hourly start offset (hour * 397 mod N) reached 25 of 397 companies in 48 runs. Each run
    here finishes one chunk only (budget_s=0). Mutations: order by rank alone, or do not stamp -> the same chunk repeats."""
    ms = _three_stale_companies(lake, tmp_path)
    runs = [
        producers.stale_resolves(lake, ms, tmp_path, chunk=2, budget_s=0)
        for _ in range(2)  # ceil(3 / 2)
    ]
    assert [r["checked"] for r in runs] == [2, 2]
    assert _checked(lake) == {"111", "222", "333"}
    assert _stale_ciks(lake) == ["111", "222", "333"]
    # then the oldest-checked first: CCC (stamped with AAA in run 2) is newer than BBB, which run 1 stamped
    before = dict(
        lake.execute(
            "select cik, occurred_at from ops.pipeline_event where source = 'stale_resolve.checked'"
        ).fetchall()
    )
    producers.stale_resolves(lake, ms, tmp_path, chunk=1, budget_s=0)
    after = dict(
        lake.execute(
            "select cik, occurred_at from ops.pipeline_event where source = 'stale_resolve.checked'"
        ).fetchall()
    )
    assert [c for c in after if after[c] != before[c]] == ["222"]
    assert len(after) == 3  # one row per company, updated in place
    planner.plan_events(lake, None, cohort={"111", "222", "333"})
    assert {r[0] for r in items(lake, "status <> 'done'")} == {"111", "222", "333"}


def test_stale_resolve_does_not_stamp_a_company_the_cap_left_out(lake, tmp_path):
    ms = _three_stale_companies(lake, tmp_path)
    assert producers.stale_resolves(lake, ms, tmp_path, cap=1)["events"] == 1
    assert _checked(lake) == {"111"}
    assert producers.stale_resolves(lake, ms, tmp_path, cap=5)["events"] == 2


def test_stale_resolve_keeps_emitted_events_when_a_chunk_is_cancelled(
    lake, tmp_path, monkeypatch, capsys
):
    """Run 51801945964: the events were emitted only after every read, so one cancelled chunk dropped all of them.
    A company is retried once; the second cancel is an error in the plan JSON and a GitHub annotation, and it goes to the
    back of the queue so the next run reaches the others."""
    ms = _three_stale_companies(lake, tmp_path)
    real, calls = producers._stale_inputs, []

    def flaky(conn, ids, drift, timeout_ms):
        calls.append(ids[0])
        if ids == [2]:
            raise psycopg.errors.QueryCanceled("statement timeout")
        return real(conn, ids, drift, timeout_ms)

    monkeypatch.setattr(producers, "_stale_inputs", flaky)
    out = producers.stale_resolves(lake, ms, tmp_path, chunk=1)
    assert calls == [1, 2, 2]
    assert out["events"] == 1 and out["checked"] == 1
    assert out["error"].startswith("QueryCanceled")
    assert _stale_ciks(lake) == ["111"]
    assert "::error title=stale_resolve incomplete::" in capsys.readouterr().err
    producers.stale_resolves(lake, ms, tmp_path, chunk=1, budget_s=0)
    assert _stale_ciks(lake) == ["111", "333"]  # not stuck behind BBB


def test_a_cancelled_producer_is_retried_once_then_annotated(capsys):
    from scrooner_pipeline.orchestrator.__main__ import guarded_producer

    class _Conn:
        def rollback(self):
            pass

    calls = []

    def once():
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.errors.QueryCanceled("statement timeout")
        return 3

    assert guarded_producer("new_filings", once, _Conn()) == 3

    def always():
        raise psycopg.errors.QueryCanceled("statement timeout")

    assert "error" in guarded_producer("new_filings", always, _Conn())
    assert "::error title=producer new_filings failed::" in capsys.readouterr().err


def test_stage_subprocess_timeout_is_capped_by_the_run_wall_clock(monkeypatch):
    """2026-12-25: a stage subprocess had a 6 h timeout, so one item ran past the 300 min wall clock and the job cap."""
    import time

    from scrooner_pipeline.orchestrator import stages

    monkeypatch.setattr(stages, "WALL_DEADLINE", time.monotonic() + 600)
    assert stages._cap_timeout(6 * 3600) <= 600
    monkeypatch.setattr(stages, "WALL_DEADLINE", None)
    assert stages._cap_timeout(6 * 3600) == 6 * 3600


def test_stale_resolve_concept_names_match_the_writer_and_never_import_settings():
    """The plan job has no app settings env: importing mapper.company_tag_map_plan (common.config Settings) failed the whole
    plan step (run 51745958010). Mutation: import _candidates inside producers -> the subprocess check fails; change the
    alias list -> the parity check fails."""
    import sys

    from scrooner_pipeline.mapper.company_tag_map_plan import _candidates

    for dp in ("revenue", "revenue_sanity", "total_assets", "goodwill", "diluted_eps"):
        assert producers.concept_candidates(dp) == _candidates(dp)
    code = (
        "import sys; from scrooner_pipeline.orchestrator import producers; "
        "sys.exit(1 if 'scrooner_pipeline.common.config' in sys.modules else 0)"
    )
    src = Path(producers.__file__).parents[2]
    r = subprocess.run(
        [sys.executable, "-c", code],
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(src)},
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr[-500:]


def test_stage_timeout_kills_the_grandchild_too(tmp_path):
    """A timed-out stage must not leave a grandchild (uv -> scrooner-proof) alive holding a DB session."""
    import os
    import sys
    import time

    from scrooner_pipeline.orchestrator import stages

    pidfile = tmp_path / "gc.pid"
    code_gc = f"import os,time;open({str(pidfile)!r},'w').write(str(os.getpid()));time.sleep(120)"
    code = f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{code_gc!r}]);time.sleep(120)"
    rc, _ = stages.sh([sys.executable, "-c", code], log=tmp_path / "l.log", timeout=2)
    assert rc == 124
    pid = int(pidfile.read_text())
    time.sleep(0.5)
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    if alive:
        os.kill(pid, 9)
    assert not alive


def test_a_producer_failing_with_any_exception_does_not_stop_the_plan(capsys):
    """2026-12-21..25: stale_resolves raised a pydantic ValidationError (not a psycopg.Error) and every full plan died.
    Mutation: guard only psycopg.Error and the ValueError below escapes."""
    from scrooner_pipeline.orchestrator.__main__ import guarded_producer

    class _Conn:
        rolled_back = 0

        def rollback(self):
            self.rolled_back += 1

    def boom():
        raise ValueError("settings: database_url Field required")

    conn = _Conn()
    out = guarded_producer("stale_resolve", boom, conn)
    assert out == {"error": "ValueError: settings: database_url Field required"}
    assert conn.rolled_back == 1
    assert "WARNING producer stale_resolve failed" in capsys.readouterr().err
    assert guarded_producer("ok", lambda: 7, conn) == 7


def _queue_reprove(conn, cik):
    store.emit_event(
        conn,
        cik=cik,
        cause="rule_version",
        versions={"rule": "proof:x", "proof_only": True, "from_stage": 4},
        source="t",
    )
    planner.plan_events(conn)


def test_full_flow_event_upgrades_a_queued_reprove_item(lake):
    _queue_reprove(lake, "111")
    wid = lake.execute("select id from ops.work_item").fetchone()[0]
    lake.execute(
        "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, detail) "
        "values (%s, 4, 'prove', 'done', 0, '{}')",
        (wid,),
    )
    lake.execute("update ops.work_item set status = 'retry_wait'")
    ev(lake, "111", "rule_version", stale_resolve={"template": "t1"}, from_stage=5)
    rep = planner.plan_events(lake)
    assert rep.merged == 1
    row = lake.execute(
        "select id, from_stage, versions, status from ops.work_item"
    ).fetchall()
    assert len(row) == 1 and row[0][0] == wid and row[0][1] == 3
    assert not worker.has_flag(row[0][2], "proof_only")
    assert len(row[0][2]["rule_version"]) == 2  # both events, one pass
    # the flow must run its own stage 4, not skip it for the earlier re-prove checkpoint
    assert not lake.execute("select 1 from ops.work_item_stage").fetchall()


def test_full_flow_event_leaves_a_running_reprove_alone(lake):
    _queue_reprove(lake, "111")
    lake.execute(
        "update ops.work_item set status = 'running', locked_by = 'w', lease_expires_at = now() + interval '1 hour'"
    )
    before = lake.execute("select from_stage, versions from ops.work_item").fetchone()
    ev(lake, "111", "rule_version", stale_resolve={"template": "t1"})
    planner.plan_events(lake)
    assert (
        lake.execute(
            "select from_stage, versions from ops.work_item where status = 'running'"
        ).fetchone()
        == before
    )
    assert lake.execute(
        "select from_stage from ops.work_item where status = 'pending'"
    ).fetchall() == [(3,)]


def _transient_dead(conn, cik="1", error="db_transient"):
    """A company whose item died on infrastructure, old enough for the sweep to take it again."""
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) values (%s, 3, '{rule_version}', "
        '\'{"rule_version": [{"manual": "x"}]}\', md5(%s) || md5(%s))',
        (cik, cik, cik),
    )
    for _ in range(store.MAX_ATTEMPTS):
        item = worker.claim(conn, who="w")
        assert item is not None
        worker.fail(conn, item, worker.Transient("pooler", error), 3, backoff_base=0)
    conn.execute(
        "update ops.work_dead_letter set created_at = now() - interval '7 hour' where resolved_at is null"
    )
    return item.id


def test_sweep_requeues_an_infrastructure_dead_letter_a_bounded_number_of_times(conn):
    """2026-12-25 audit row 16: a company dead-lettered on a pooler drop or timeout was never planned again."""
    wanted = {"1": {"v": 1}}
    first = _transient_dead(conn)
    for n in range(1, store.MAX_REQUEUES + 1):
        rep = planner.sweep(conn, wanted)
        assert rep.requeued == 1, n
        item = worker.claim(conn, who="w")
        assert item is not None and item.id != first and item.from_stage == 3
        assert item.versions == {"rule_version": [{"manual": "x"}]}
        for _ in range(store.MAX_ATTEMPTS):
            worker.fail(conn, item, worker.Transient("pooler"), 3, backoff_base=0)
            item = worker.claim(conn, who="w") or item
        conn.execute(
            "update ops.work_dead_letter set created_at = now() - interval '7 hour' where resolved_at is null"
        )
    assert planner.sweep(conn, wanted).requeued == 0  # the budget is spent
    assert (
        conn.execute(
            "select count(*) from ops.work_dead_letter where resolved_at is null"
        ).fetchone()[0]
        == 1
    )  # and it stays visible to its owner


def test_sweep_leaves_fresh_and_data_dead_letters_alone(conn):
    _transient_dead(conn)
    conn.execute("update ops.work_dead_letter set created_at = now()")
    assert planner.sweep(conn, {"1": {"v": 1}}).requeued == 0
    conn.execute(
        "update ops.work_dead_letter set created_at = now() - interval '7 hour', error_class = 'worker_bug'"
    )
    assert planner.sweep(conn, {"1": {"v": 1}}).requeued == 0


def test_a_dead_letter_the_sweep_requeues_closes_its_exception_queue_row(conn):
    """2026-12-25: the queue row stayed open after the item was re-queued, so it listed work nobody had to do."""
    _transient_dead(conn)
    open_rows = "select count(*) from ops.exception_queue where kind = 'DEAD_LETTER' and closed_at is null"
    assert conn.execute(open_rows).fetchone()[0] == 1
    assert planner.requeue_transient_dead(conn, {"1"}) == 1
    assert conn.execute(open_rows).fetchone()[0] == 0


def test_sweep_closes_queue_rows_of_dead_letters_resolved_elsewhere(conn):
    _transient_dead(conn)
    conn.execute(
        "update ops.work_dead_letter set resolved_at = now(), resolution = 'rerun_passed'"
    )
    planner.sweep(conn, {}, dry_run=True)
    open_rows = "select count(*) from ops.exception_queue where closed_at is null"
    assert conn.execute(open_rows).fetchone()[0] == 1  # a dry run writes nothing
    planner.sweep(conn, {})
    assert conn.execute(open_rows).fetchone()[0] == 0


def test_sweep_promotes_a_reprove_queued_while_it_was_planning(conn, monkeypatch):
    """A re-prove queued between the sweep reading the blocked companies and planning one of them (it once raised
    AttributeError). The sweep's full-flow event now upgrades that queued item: one pass serves both."""
    real = planner.emit_event

    def racing_emit(c, **kw):
        c.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) "
            """values ('1', 4, '{rule_version}', '{"rule_version": [{"proof_only": true}]}', repeat('e', 64))"""
        )
        return real(c, **kw)

    monkeypatch.setattr(planner, "emit_event", racing_emit)
    rep = planner.sweep(conn, {"1": {"v": 1}})
    assert rep.merged == 1 and rep.deferred == 0 and rep.queued == 0 and rep.events == 1
    assert conn.execute(
        "select plan_outcome from ops.pipeline_event where source = 'sweep' and planned_at is not null"
    ).fetchall() == [("merged",)]
    ((stage, vs),) = conn.execute(
        "select from_stage, versions from ops.work_item"
    ).fetchall()
    assert stage == 3 and not has_flag(vs, "proof_only")


def test_db_transient_dead_letter_does_not_hold_a_newer_item(conn):
    _transient_dead(conn)
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) "
        "values ('1', 3, '{new_filing}', '{}', md5('n') || md5('n'))"
    )
    assert worker.claim(conn, who="w") is not None


@pytest.mark.parametrize("queued_proof_only", [False, True])
def test_sweep_folds_a_dead_letter_into_an_item_queued_before_it(
    conn, queued_proof_only
):
    """An event that arrives while an item runs queues a second item. When the first then dies on infrastructure, the
    second is older than the dead letter: never claimed (DEAD_LETTER_OPEN) and, having a queued item, never re-queued."""
    _transient_dead(conn)
    vs = {"new_filing": [{"proof_only": True} if queued_proof_only else {"a": 1}]}
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, created_at) "
        "values ('1', %s, '{new_filing}', %s::jsonb, md5('o') || md5('o'), now() - interval '8 hour')",
        (4 if queued_proof_only else 3, json.dumps(vs)),
    )
    assert worker.claim(conn, who="w") is None  # stuck
    assert planner.requeue_transient_dead(conn, {"1"}) == 1
    item = worker.claim(conn, who="w")
    assert item is not None and item.from_stage == 3
    assert item.causes == ["new_filing", "rule_version"]
    assert not has_flag(item.versions, "proof_only")
    assert item.versions["rule_version"] == [{"manual": "x"}]
    assert conn.execute("select count(*) from ops.work_item").fetchone()[0] == 2


def _apply_0155(conn):
    name = "0155_work_item_refused_superseded_status.sql"
    path = next(
        p for p in (DB / "pending" / name, DB / "migrations" / name) if p.is_file()
    )
    conn.execute(path.read_text())


def _queued(conn, cik, status="pending", error_class=None):
    return conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, error_class) "
        "values (%s, 3, '{rule_version}', '{}', md5(%s) || md5(%s), %s, %s) returning id",
        (cik, cik + status, cik, status, error_class),
    ).fetchone()[0]


def _status(conn, wid):
    return conn.execute(
        "select status from ops.work_item where id = %s", (wid,)
    ).fetchone()[0]


@pytest.mark.parametrize("applied", [False, True])
def test_refusals_and_folded_items_get_their_own_status_once_0155_is_applied(
    conn, applied
):
    """2026-12-25: 70 of 263 'dead' rows were refusals and folded items. Before the migration the code still writes dead."""
    if applied:
        _apply_0155(conn)
    refused, folded = ("refused", "superseded") if applied else ("dead", "dead")
    # a permanent refusal in a worker
    wid = _queued(conn, "1")
    item = worker.claim(conn, who="w")
    out = worker.fail(conn, item, worker.Permanent("no ticker", "cohort_no_ticker"), 3)
    assert out == refused and _status(conn, wid) == refused
    assert (
        conn.execute("select count(*) from ops.work_dead_letter").fetchone()[0] == 1
    )  # the dead letter is kept as before
    # an excluded company retired by the planner
    wid = _queued(conn, "2")
    planner.retire_excluded(conn, {"2": "excluded: trust"})
    assert _status(conn, wid) == refused
    # an item folded into the queued one
    running = _queued(conn, "3")
    item = worker.claim(conn, who="w")
    assert item.id == running
    _queued(conn, "3", "blocked_on_ingest")
    assert (
        worker.fail(conn, item, worker.Transient("pooler"), 3, backoff_base=0)
        == "superseded"
    )
    assert _status(conn, running) == folded
    # an ordinary permanent error stays dead
    wid = _queued(conn, "10")
    item = worker.claim(conn, who="w", ciks=["10"])
    assert worker.fail(conn, item, worker.Permanent("bug", "worker_bug"), 3) == "dead"


def test_0155_moves_the_existing_rows(conn):
    ids = [
        _queued(conn, cik, "dead", cls)
        for cik, cls in (
            ("1", "cohort_excluded"),
            ("2", "cohort_no_ticker"),
            ("3", "superseded"),
            ("10", "transient"),
        )
    ]
    _apply_0155(conn)
    assert [_status(conn, i) for i in ids] == [
        "refused",
        "refused",
        "superseded",
        "dead",
    ]


@pytest.mark.parametrize("write", ["checkpoint", "finish", "fail"])
def test_a_worker_that_lost_its_lease_writes_nothing(conn, write):
    """A reaped item re-claimed by another worker: the first worker's late checkpoint, finish or failure is refused."""
    conn.execute(
        "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash) "
        "values ('1', 3, '{rule_version}', '{}', md5('a') || md5('a'))"
    )
    old = worker.claim(conn, who="first")
    conn.execute(
        "update ops.work_item set lease_expires_at = now() - interval '1 second'"
    )
    new = worker.claim(conn, who="second")
    assert new is not None and new.id == old.id
    state = "select status, locked_by, attempts, lease_expires_at from ops.work_item"
    before = conn.execute(state).fetchone()
    if write == "fail":
        assert worker.fail(conn, old, worker.Permanent("late"), 3) == "lease_lost"
    else:
        with pytest.raises(worker.LeaseLost):
            if write == "checkpoint":
                worker._checkpoint(conn, old, 3, worker.StageResult())
            else:
                worker.finish(conn, old, {"v": 1})
    assert conn.execute(state).fetchone() == before
    for table in ("work_item_stage", "work_dead_letter", "company_served_version"):
        assert conn.execute(f"select count(*) from ops.{table}").fetchone()[0] == 0


@pytest.mark.parametrize("failures", [2, 99])
def test_connect_retries_a_connection_error_a_bounded_number_of_times(
    monkeypatch, failures
):
    """The plan job's connect() had no retry: one refused connection killed the whole run."""
    from scrooner_pipeline.orchestrator import __main__ as cli

    calls, waits = [], []

    class C:
        def execute(self, sql):
            calls.append(sql)

    def fake(url, **kw):
        if len(waits) < failures:
            raise psycopg.OperationalError("max clients reached")
        return C()

    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")
    monkeypatch.delenv("SCROONER_DATABASE_URL", raising=False)
    monkeypatch.setattr(cli, "open_connection", fake)
    monkeypatch.setattr(cli.time, "sleep", waits.append)
    if failures == 2:
        assert isinstance(cli.connect(7), C)
        assert waits == [5, 10] and calls == ["set statement_timeout = 7"]
    else:
        with pytest.raises(psycopg.OperationalError):
            cli.connect()
        assert waits == [5, 10, 20, 40]


def test_awaiting_first_annual_leaves_the_denominator_until_the_first_xbrl_annual_loads(
    lake,
):
    """A planned company with only 10-Qs in fsn.filing is not in the certification denominator, stays planned, and comes
    back with no rank-source edit once an annual loads. AAA's ONLY annual sits under a predecessor cik (same company_id).
    Mutations: match on cik -> AAA is awaiting; count any form -> 555 is in from the start; have launch_members return
    every member -> the same; nobody re-enters -> the last assert fails."""
    ms = [cohort.Member(1, "AAA", 1, "111"), cohort.Member(2, "EEE", 5, "555")]
    lake.execute("alter table fsn.filing add column company_id bigint")
    # the fixture's own annual rows are filed under the members' ciks and would hide a cik match
    lake.execute("delete from fsn.filing")
    lake.execute("insert into core.company values (5,'555','EEE')")
    lake.execute(
        "insert into fsn.filing (id, company_id, cik, accession, form, period) values"
        " (900,1,'999','a-k','10-K','2025-12-31'),(901,5,'555','e-q','10-Q','2026-09-30')"
    )
    assert [m.ticker for m in cohort.awaiting_first_annual(lake, ms)] == ["EEE"]
    assert [m.ticker for m in cohort.launch_members(lake, ms)] == ["AAA"]
    lake.execute(
        "insert into fsn.filing (id, company_id, cik, accession, form, period) values (902,5,'555','e-k','10-K','2026-12-31')"
    )
    assert cohort.awaiting_first_annual(lake, ms) == []
    assert [m.ticker for m in cohort.launch_members(lake, ms)] == ["AAA", "EEE"]


CERTIFICATE_TABLE = (
    "create table analytics.display_cell_certificate (id bigint generated always as identity, company_id bigint, "
    "data_point text default 'revenue', fiscal_year int default 2024, grain text default 'FY', "
    "sample_hash text, certified_at timestamptz, invalidated_at timestamptz)"
)


def test_certification_count_is_certified_over_the_launch_denominator(
    lake, tmp_path, monkeypatch, capsys
):
    """Among launch members whose latest verdict is PASS: AAA certified (its replaced certificate is invalidated, the
    newer one whole), FFF partial, GGG and JJJ withdrawn (every cell invalidated), HHH (no certificate rows), III (another
    sample hash) and KKK (old certificate withdrawn, the new PASS not loaded) without a loaded certificate. LLL (PASS row with no sha) too. Mutations:
    count every PASS -> EEE counts; take any PASS rather than the latest -> BBB counts; look at every certificate ->
    AAA drops; drop the sha match -> III and KKK move; treat all invalidated as partial -> GGG, JJJ move."""
    passing = ["AAA", "FFF", "GGG", "HHH", "III", "JJJ", "KKK", "LLL"]
    ids = dict(zip(passing, [1, 7, 8, 9, 10, 11, 12, 13]))
    sha = {t: t[0].lower() * 64 for t in passing}
    sha["LLL"] = ""  # a PASS row without a coverage sha, and no certificate
    src = tmp_path / "u.csv"
    src.write_text(
        "rank,company_id,cik,ticker,excluded\n"
        "1,1,111,AAA,\n2,2,222,BBB,\n3,5,555,EEE,\n4,6,666,GONE,excluded:dormant: x\n"
        + "".join(f"{n},{ids[t]},{ids[t]},{t},\n" for n, t in enumerate(passing[1:], 5))
    )
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(src))
    reg = tmp_path / certify_status.REGISTRY
    reg.parent.mkdir(parents=True)
    reg.write_text(
        "ticker,date,verdict,coverage_sha256\n"
        "BBB,2026-12-01,PASS,b\nBBB,2026-12-02,FAIL,c\nEEE,2026-12-01,PASS,d\nGONE,2026-12-01,PASS,e\n"
        + "".join(f"{t},2026-12-01,PASS,{sha[t]}\n" for t in passing)
    )
    lake.execute("insert into core.company values (5,'555','EEE')")
    lake.execute("create schema analytics")
    lake.execute(CERTIFICATE_TABLE)
    lake.execute("alter table fsn.filing add column company_id bigint")
    lake.execute("delete from fsn.filing")
    lake.execute(
        "insert into fsn.filing (id, company_id, cik, accession) values (900,1,'111','a'),(901,2,'222','b')"
    )
    for n, t in enumerate(passing[1:]):
        lake.execute(
            "insert into core.company values (%s,%s,%s)", (ids[t], str(ids[t]), t)
        )
        lake.execute(
            "insert into fsn.filing (id, company_id, cik, accession) values (%s,%s,%s,%s)",
            (910 + n, ids[t], str(ids[t]), t),
        )
    # (ticker, sample hash, certified_at, invalidated)
    for t, sample, at, invalid in [
        ("AAA", "old", "2026-12-01", True),
        ("AAA", sha["AAA"], "2026-12-20", False),
        ("FFF", sha["FFF"], "2026-12-21", False),
        ("FFF", sha["FFF"], "2026-12-21", True),
        ("GGG", sha["GGG"], "2026-12-21", True),
        ("GGG", sha["GGG"], "2026-12-21", True),
        ("III", "z" * 64, "2026-12-21", False),
        ("JJJ", sha["JJJ"], "2026-12-21", True),
        ("KKK", "old", "2026-12-01", True),
    ]:
        lake.execute(
            "insert into analytics.display_cell_certificate (company_id, sample_hash, certified_at, invalidated_at)"
            " values (%s,%s,%s,case when %s then now() end)",
            (ids[t], sample, at, invalid),
        )
    got = cohort.certification_count(lake, tmp_path)
    assert got == {
        "certified": 1,
        "partial": 1,
        "withdrawn": 2,
        "unloaded": 4,
        "launch": 9,
        "awaiting_first_annual": 1,
        "excluded": 1,
    }
    # a shown cell the weekly re-check found uncovered makes the whole certificate partial, for its own sha only
    regressions = reg.parent / "regressions"
    regressions.mkdir()
    for sample, expected in (("0" * 64, (1, 1)), (sha["AAA"], (0, 2))):
        (regressions / "AAA-2026-12-28.md").write_text(
            f"- certified coverage sha256: `{sample}`\n- uncovered cell: `revenue|2026-12-31|FY`\n"
        )
        again = cohort.certification_count(lake, tmp_path)
        assert (again["certified"], again["partial"]) == expected
    # four different numbers, so a line printing another line's count fails
    shown = {**got, "certified": 1, "partial": 2, "withdrawn": 3, "unloaded": 5}
    monkeypatch.setattr(cohort, "certification_count", lambda conn: shown)
    monkeypatch.setattr(certify_status, "sync", lambda *a: {})
    assert orchestrator_cli.cmd_report(None, lake) == 0
    assert (
        "certified companies: 1 / 9 (launch denominator; awaiting first annual 1, excluded 1)\n"
        "partially certified companies: 2 (some cell certificates withdrawn or shown cells uncovered, "
        "not counted as certified)\n"
        "withdrawn companies: 3 (every cell certificate withdrawn; awaiting re-certification)\n"
        "PASS without a loaded certificate: 5\n" in capsys.readouterr().out
    )


def test_orchestrator_report_runs_with_only_database_url(
    conn, isolated_database_url, tmp_path
):
    """The report job sets DATABASE_URL and nothing else: no import on its path may build Settings. A subprocess with an
    empty environment and no .env in its cwd (conftest's placeholder settings hid this). Mutation: import
    mapper.top100_coverage on the report path -> pydantic ValidationError, exit 1."""
    conn.execute(
        (DB / "migrations/0138_certify_request_status.sql").read_text()
    )  # certify_status.sync writes it
    conn.execute("create schema core")
    conn.execute("create table core.company (id bigint primary key, cik text)")
    conn.execute("alter table fsn.filing add column company_id bigint")
    conn.execute("create schema analytics")
    conn.execute(CERTIFICATE_TABLE)
    src = Path(__file__).parents[2] / "src"
    r = subprocess.run(
        [sys.executable, "-m", "scrooner_pipeline.orchestrator", "report"],
        cwd=tmp_path,
        env={"DATABASE_URL": isolated_database_url, "PYTHONPATH": str(src)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr[-3000:]
    assert "certified companies: 0 / 0 (launch denominator" in r.stdout
    assert "partially certified companies: 0 (" in r.stdout
    assert "withdrawn companies: 0 (" in r.stdout
    assert "PASS without a loaded certificate: 0" in r.stdout


def test_excluded_by_reason_groups_the_rank_source_and_skips_keep(
    tmp_path, monkeypatch
):
    src = tmp_path / "u.csv"
    src.write_text(
        "rank,company_id,cik,ticker,excluded\n"
        "1,1,1,AAA,\n"
        "2,2,2,,excluded:dormant: no annual\n"
        "3,3,3,B,excluded:wrong mcap: ADS ratio\n"
        "4,4,4,C,excluded:wrong mcap: other\n"
        "5,5,5,D,excluded:keep: mcap understated\n"
    )
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(src))
    assert cohort.excluded_by_reason() == {"dormant": 1, "wrong mcap": 2}


def test_failed_first_load_is_retried_a_bounded_number_of_times_then_dead_lettered(
    lake,
):
    """A first load that leaves no fsn row is asked FIRST_LOAD_ATTEMPTS times, each time re-running stage 1, then the item
    is dead-lettered; a new filing reopens it. Mutations: never retry (tried once) -> attempt 2 is 0; no bound -> a 4th
    event instead of a dead letter; drop the spacing -> the immediate second call emits; drop the in-flight check -> a
    second ask while pending; keep the stage-1 checkpoint -> stage 1 never re-runs; never reopen -> the new filing is 0."""
    lake.execute("insert into core.company values (5,'555','EEE')")
    lake.execute("insert into core.filing values (11,5,'e-1','10-Q','2025-03-31')")
    ms = [cohort.Member(1, "EEE", 5, "555")]

    def load_fails():  # stage 1 ran (checkpoint written), nothing landed, stage 3 blocked
        lake.execute(
            "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, detail) "
            "select id, 1, 'ingest', 'skipped', 1, '{}'::jsonb from ops.work_item where status = 'pending'"
        )
        lake.execute(
            "update ops.work_item set status='blocked_on_ingest' where status = 'pending'"
        )

    def checkpoints():
        return lake.execute("select count(*) from ops.work_item_stage").fetchone()[0]

    assert producers.first_loads(lake, ms) == 1
    assert producers.first_loads(lake, ms, retry_after_hours=0) == 0  # not planned yet
    planner.plan_events(lake)
    assert producers.first_loads(lake, ms, retry_after_hours=0) == 0  # in flight
    load_fails()
    assert producers.first_loads(lake, ms) == 0  # too soon
    for attempt in (2, 3):
        assert producers.first_loads(lake, ms, retry_after_hours=0) == 1
        planner.plan_events(lake)
        assert items(lake)[0][1:3] == (1, "pending") and checkpoints() == 0
        load_fails()
    assert producers.first_loads(lake, ms, retry_after_hours=0) == 0
    assert lake.execute("select count(*) from ops.pipeline_event").fetchone()[0] == 3
    assert lake.execute("select status, error_class from ops.work_item").fetchall() == [
        ("dead", producers.FIRST_LOAD_FAILED)
    ]
    letter = "select stage, attempts, resolved_at is null from ops.work_dead_letter"
    assert lake.execute(letter).fetchall() == [(1, 3, True)]
    assert (
        lake.execute(
            "select count(*) from ops.exception_queue where root_cause_family = 'orchestrator:first_load_failed'"
        ).fetchone()[0]
        == 1
    )
    assert producers.first_loads(lake, ms, retry_after_hours=0) == 0  # stays dead
    lake.execute("insert into core.filing values (12,5,'e-2','10-K','2025-12-31')")
    assert producers.first_loads(lake, ms) == 1
    assert lake.execute(letter).fetchall() == [(1, 3, False)]
    planner.plan_events(lake)
    assert items(lake, "status='pending'")[0][1] == 1


def _plan_on(monkeypatch, url, fake_plan):
    from scrooner_pipeline.orchestrator import __main__ as cli

    opened = []

    def connect():
        opened.append(psycopg.connect(url, autocommit=True))
        return opened[-1]

    monkeypatch.setattr(cli, "connect", connect)
    monkeypatch.setattr(cli, "cmd_plan", fake_plan)
    return cli, opened


@pytest.mark.parametrize("where", ["planner", "producer", "queue_sync"])
def test_a_plan_whose_backend_is_terminated_runs_once_more_on_a_new_connection(
    where, lake, isolated_database_url, monkeypatch, capsys
):
    """Run 51834589105: Postgres restarted under the planner (AdminShutdown) and the plan job failed. Mutations: no retry in
    run_plan -> the planner case raises; let guarded_producer or sync_exception_queue swallow it -> one connection only."""
    from scrooner_pipeline.certification import exception_queue as eq

    calls = []

    def die(conn):
        calls.append(1)
        if len(calls) == 1:
            lake.execute("select pg_terminate_backend(%s)", (conn.info.backend_pid,))
        conn.execute("select 1")
        return {}

    def fake_plan(a, conn):
        if where == "producer":
            cli.guarded_producer("p", lambda: die(conn), conn)
        elif where == "queue_sync":
            monkeypatch.setattr(eq, "sync", die)
            cli.sync_exception_queue(conn)
        else:
            die(conn)
        return 0

    cli, opened = _plan_on(monkeypatch, isolated_database_url, fake_plan)
    assert cli.main(["plan"]) == 0
    assert len(opened) == 2 and len(calls) == 2
    assert "::warning title=plan connection lost::" in capsys.readouterr().err


def test_a_plan_that_loses_two_connections_fails(
    lake, isolated_database_url, monkeypatch
):
    def fake_plan(a, conn):
        lake.execute("select pg_terminate_backend(%s)", (conn.info.backend_pid,))
        conn.execute("select 1")

    cli, opened = _plan_on(monkeypatch, isolated_database_url, fake_plan)
    with pytest.raises(psycopg.OperationalError):
        cli.main(["plan"])
    assert len(opened) == 2


def test_a_failed_statement_on_a_live_connection_is_not_retried(
    lake, isolated_database_url, monkeypatch
):
    def fake_plan(a, conn):
        conn.execute("set statement_timeout = 10")
        conn.execute("select pg_sleep(1)")

    cli, opened = _plan_on(monkeypatch, isolated_database_url, fake_plan)
    with pytest.raises(psycopg.errors.QueryCanceled):
        cli.main(["plan"])
    assert len(opened) == 1


def _plan_job_env() -> str:
    text = (
        Path(__file__).parents[3] / ".github/workflows/pipeline-orchestrator.yml"
    ).read_text()
    job = text.split("\n  plan:\n", 1)[1].split("\n  resolver:\n", 1)[0]
    return job.split("\n    env:\n", 1)[1].split("\n    steps:\n", 1)[0]


def test_a_settings_error_in_a_producer_fails_the_plan(monkeypatch):
    """Run 51834589105: the plan job lacked three settings, classify_expectations warned and the plan went on without it."""
    from pydantic import BaseModel, ValidationError

    from scrooner_pipeline.orchestrator.__main__ import guarded_producer

    class Settings(BaseModel):
        sec_user_agent: str

    class _Conn:
        def rollback(self):
            pass

    with pytest.raises(ValidationError):
        guarded_producer("classify_expectations", lambda: Settings(), _Conn())


def test_the_plan_job_env_declares_every_required_setting(monkeypatch):
    for name in (
        "DATABASE_URL",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SEC_USER_AGENT",
    ):
        monkeypatch.setenv(name, os.environ.get(name) or "postgresql://x@localhost/x")
    from scrooner_pipeline.common.config import Settings

    env = _plan_job_env()
    missing = [
        name.upper()
        for name, f in Settings.model_fields.items()
        if f.is_required() and f"\n      {name.upper()}: " not in f"\n{env}"
    ]
    assert missing == []


def test_stale_rule_companies_read_in_chunks_equal_the_one_statement_scan(
    lake, monkeypatch
):
    """Run 51836371897: the single scan of cell_proof hit its 300 s timeout. The chunked reads must give the same sets.
    Mutations: stop after the first chunk; replace a company set per chunk instead of adding to it; `@>` for `<@`."""
    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table analytics.cell_proof (id bigserial primary key, company_id bigint, checks jsonb, verdict text)"
    )
    lake.execute(
        "insert into core.company (id, cik) select n, 'c' || n from generate_series(101, 112) n"
    )
    current = {"a": 2, "b": 3}
    records = [
        {"a": 2, "b": 3},  # current
        {"a": 2},  # current, a subset
        {"a": 1, "b": 3},  # a stale
        {"b": 4},  # b newer than the code
        {"gone": 1},  # a rule no longer registered
        {"a": 1, "b": 1},
        {"a": 2, "b": 3, "old": 1},  # holds every current rule AND a removed one
        {},
        ["a"],  # not an object
        None,
    ]
    for n, rec in enumerate(records):
        for company in (101 + n, 112 - n):
            lake.execute(
                "insert into analytics.cell_proof (company_id, checks, verdict) values (%s, %s::jsonb, %s)",
                (
                    company,
                    None if rec is None else json.dumps({"rules": rec}),
                    "DISAGREE" if n % 3 == 0 else "PROVEN",
                ),
            )
    whole: dict[str, set[str]] = {}
    for cik, rid in lake.execute(
        """select distinct c.cik, r.key from analytics.cell_proof p join core.company c on c.id = p.company_id,
                  jsonb_each_text(p.checks -> 'rules') r
           where jsonb_typeof(p.checks -> 'rules') = 'object'
             and r.value::int is distinct from (%s::jsonb ->> r.key)::int""",
        (json.dumps(current),),
    ).fetchall():
        whole.setdefault(rid, set()).add(cik)
    opened = sorted(
        r[0]
        for r in lake.execute(
            "select distinct c.cik from analytics.cell_proof p join core.company c on c.id = p.company_id "
            "where p.verdict in ('DISAGREE', 'UNCHECKED')"
        ).fetchall()
    )
    monkeypatch.setattr(planner, "PROOF_CHUNK", 2)
    usage = planner.ProofRuleUsage(lake, current)
    assert set(whole) == {"a", "b", "gone", "old"}
    assert usage.stale() == {k: sorted(v) for k, v in whole.items()}
    assert usage.open_verdict_companies() == opened and len(opened) > 2


def _rule_usage_tables(lake):
    """cell_proof for companies 101-106, company_tag_map naming 'perimeter' on 107 (and a file name, never recorded live)."""
    lake.execute("create schema if not exists analytics")
    lake.execute(
        "create table analytics.cell_proof (id bigserial primary key, company_id bigint, checks jsonb);"
        "create table analytics.company_tag_map (company_id bigint, rule_id text);"
    )
    lake.execute(
        "insert into core.company (id, cik) select n, '900' || n from generate_series(101, 107) n"
    )
    for n in range(101, 107):
        lake.execute(
            "insert into analytics.cell_proof (company_id, checks) values (%s, %s::jsonb)",
            (n, json.dumps({"rules": {"perimeter": 1} if n % 2 else {"other": 1}})),
        )
    lake.execute("insert into analytics.company_tag_map values (107, 'perimeter')")


class _Spy:
    """The connection, recording every statement."""

    def __init__(self, conn, seen):
        self.conn, self.seen = conn, seen

    def execute(self, sql, params=None):
        self.seen.append(sql)
        return self.conn.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.conn, name)


def test_db_rule_usage_reads_cell_proof_in_chunks_and_nothing_for_a_rules_file(
    lake, monkeypatch
):
    """A '*' rules-file event scanned cell_proof, then company_tag_map (no rule_id index), once per file and both ran
    into the statement_timeout. Mutations: drop the RULE_FILE return; stop after the first chunk; drop the
    company_tag_map read."""
    _rule_usage_tables(lake)
    old = """select distinct c.cik from analytics.cell_proof p join core.company c on c.id = p.company_id
             where p.checks->'rules' ? %s
             union
             select distinct c.cik from analytics.company_tag_map m join core.company c on c.id = m.company_id
             where m.rule_id = %s"""
    monkeypatch.setattr(planner, "PROOF_CHUNK", 2)
    seen: list[str] = []
    usage = planner.DbRuleUsage(_Spy(lake, seen))
    for rule in ("perimeter", "other", "nobody@1"):
        same = sorted(r[0] for r in lake.execute(old, (rule, rule)).fetchall()) or None
        assert usage.companies(rule) == same
    assert usage.companies("perimeter") == ["900101", "900103", "900105", "900107"]
    seen.clear()
    assert usage.companies("roles.csv") is None
    assert usage.companies("extract_families.txt") is None
    assert not seen


def test_a_plan_reads_company_tag_map_at_most_once(lake):
    """Mutations: drop the cache; query per rule. A plan of rules-file events only reads it not at all."""
    _rule_usage_tables(lake)
    seen: list[str] = []
    usage = planner.DbRuleUsage(_Spy(lake, seen))
    for n, rule in enumerate(("roles.csv", "filing_read_cells.csv")):
        store.emit_event(
            lake,
            cik="*",
            cause="rule_version",
            versions={"rule": rule, "range": str(n)},
            source="git",
        )
    assert planner.plan_events(lake, usage).unscoped == 2
    assert not [q for q in seen if "company_tag_map" in q]
    for rule in ("perimeter", "other", "nobody@1"):
        store.emit_event(
            lake,
            cik="*",
            cause="rule_version",
            versions={"rule": rule},
            source="git",
        )
    report = planner.plan_events(lake, usage)
    assert (report.events, report.unscoped) == (3, 1)
    assert len([q for q in seen if "company_tag_map" in q]) == 1


def test_a_failing_plan_events_still_sweeps_and_then_fails_the_plan(
    lake, monkeypatch, capsys
):
    """Mutation: leave plan_events unguarded -> the sweep never runs and no item is queued."""
    import argparse

    from scrooner_pipeline.orchestrator import __main__ as cli

    monkeypatch.setattr(
        cohort,
        "resolve",
        lambda conn, ranks, root=None: [cohort.Member(1, "AAA", 1, "111")],
    )
    monkeypatch.setattr(cli, "sync_exception_queue", lambda conn: {})
    monkeypatch.setattr(
        producers, "classify_expectations", lambda *a, **k: {"held": set()}
    )
    for name, value in (
        ("resolver_ready", set()),
        ("seed_templates", {}),
        ("proof_rule_versions", (0, {}, set())),
        ("new_filings", 0),
        ("first_loads", 0),
        ("rank_changes", 0),
        ("display_contract_lag", {}),
        ("stale_resolves", {}),
        ("resolver_missing", []),
        ("resolver_behind", []),
        ("resolver_waiting", frozenset()),
        ("resolver_dispatch", ("", "")),
    ):
        monkeypatch.setattr(producers, name, lambda *a, _v=value, **k: _v)
    monkeypatch.setattr(versions, "current", lambda conn, ms: {"111": {"r": 1}})

    def timed_out(conn, *a, **k):
        conn.execute("set statement_timeout = 10")
        try:
            conn.execute("select pg_sleep(1)")
        finally:
            conn.execute("set statement_timeout = 0")

    monkeypatch.setattr(planner, "plan_events", timed_out)
    a = argparse.Namespace(
        ranks="1-100",
        tickers="",
        dry_run=False,
        shards=8,
        base=None,
        head=None,
        resolver_batch=25,
    )
    with pytest.raises(psycopg.errors.QueryCanceled):
        cli.cmd_plan(a, lake)
    out = capsys.readouterr()
    assert json.loads(out.out)["sweep"]["queued"] == 1
    assert [r[0] for r in items(lake)] == ["111"]
    assert "::error title=plan_events failed::" in out.err


def _killed_flow(tmp_path, export_code):
    """Stage 3 whose flow was killed on the timeout: the facts_dirty marker it could not clear is left behind."""
    cmds, gate = _gate_repo(tmp_path)
    run = tmp_path / ".runs/top100_flow/run_c7"
    marker = run / "facts_dirty"

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        if "scripts/top100_flow.sh" in cmd:
            run.mkdir(parents=True, exist_ok=True)
            marker.touch()
            return 124, "command timed out (ReadTimeout)"
        if "pipeline/scripts/top100_coverage.py" in cmd:
            return export_code, ""
        return 0, ""

    return cmds, marker, run_cmd


@pytest.mark.parametrize(("export_code", "queued"), [(0, 0), (1, 1)])
def test_a_killed_flow_rebuilds_the_display_state_or_queues_the_company(
    conn, tmp_path, export_code, queued
):
    conn.execute("create schema core; create table core.company (id bigint, cik text)")
    conn.execute("insert into core.company values (7, '0000000001')")
    cmds, marker, run_cmd = _killed_flow(tmp_path, export_code)
    with pytest.raises(worker.Transient):
        _runner(conn, tmp_path, run_cmd).stage3(worker.Item(1, "1", 3, [], {}, False, 0))
    export = [c for c in cmds if "pipeline/scripts/top100_coverage.py" in c]
    assert export and "--write-display-state" in export[0]
    assert marker.exists() is bool(queued)
    events = conn.execute(
        "select cik, cause, versions->>'proof_only', versions->>'from_stage' from ops.pipeline_event "
        "where source = 'display_rebuild'"
    ).fetchall()
    assert events == [("0000000001", "rule_version", "true", "4")] * queued


def _stale_proof_lake(lake, tmp_path):
    """Companies 1-7, all served: 1 old detector, 2 value drift, 3 judged before the checks refresh, 4 cited check passes
    now, 5 still failing (not stale), 6 stale but queued, 7 current. Returns the cohort members."""
    det = "cell_proof_vNEW"
    prove = tmp_path / versions.PROVE
    prove.parent.mkdir(parents=True)
    prove.write_text(f'DETECTOR_VERSION = "{det}"\n')
    lake.execute(
        "drop schema if exists analytics cascade; create schema analytics; "
        "create table analytics.canonical_concept (id bigint primary key, name text); "
        "create table analytics.canonical_fact (company_id bigint, canonical_concept_id bigint, period_id bigint, value numeric); "
        "create table analytics.cell_proof (id bigserial primary key, company_id bigint, data_point_name text, period_grain text, period_start date, "
        "period_end date, basis text default 'latest', rule_id text default 'proof.cell_proof@1', shown_value numeric, "
        "verdict text, reason_code text, checks jsonb default '{}', detector_version text, proved_at timestamptz); "
        "create table core.period (id bigint primary key, company_id bigint, period_type text, start_date date, end_date date); "
        "alter table fsn.filing add column if not exists company_id bigint; "
        "create table fsn.filing_check (filing_id bigint, check_id text, ddate date, ok boolean)"
    )
    lake.execute("insert into analytics.canonical_concept values (1,'diluted_eps_resolved')")
    lake.execute("insert into fsn.filing (id, cik, accession) values (50,'444','acc-d'),(51,'555','acc-e')")
    lake.execute(
        "insert into fsn.filing_check values (50,'calc:x','2019-12-31',true),(51,'calc:x','2019-12-31',false)"
    )
    ms = []
    for cid, tk in enumerate(("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"), 1):
        cik = str(cid) * 3
        ms.append(cohort.Member(cid, tk, cid, cik))
        lake.execute(
            "insert into core.period values (%s,%s,'duration','2019-01-01','2019-12-31')", (cid, cid)
        )
        lake.execute("insert into analytics.canonical_fact values (%s,1,%s,-15.44)", (cid, cid))
        lake.execute(
            "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, finished_at) "
            "values (%s,3,'{}','{}',md5(%s) || md5(%s),'done',now())", (cik, cik, cik),
        )
        lake.execute(
            "insert into ops.company_served_version (cik, versions, versions_hash, work_item_id) "
            "select cik, '{}', versions_hash, id from ops.work_item where cik = %s", (cik,),
        )
    fresh, old = "2026-12-24", "2026-12-04"

    def proof(cid, value="-15.44", dv=det, verdict="PROVEN", reason=None, at=fresh, acc="none"):
        lake.execute(
            "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, "
            "shown_value, verdict, reason_code, checks, detector_version, proved_at) "
            "values (%s,'diluted_eps_resolved','FY','2019-01-01','2019-12-31',%s,%s,%s,%s::jsonb,%s,%s)",
            (cid, value, verdict, reason, json.dumps({"identity": {"accession": acc, "check_id": "calc:x"}}), dv, at),
        )

    fails = {"verdict": "DISAGREE", "reason": "filer_arithmetic_fails"}
    proof(1, dv="cell_proof_vOLD")
    proof(2, value="-3.088")
    proof(3, at=old, acc="acc-e", **fails)  # judged before the flow refreshed the checks
    proof(4, acc="acc-d", **fails)  # the cited check passes now
    proof(5, acc="acc-e", **fails)  # still failing, fresh: not stale
    proof(6, value="-1")  # stale, but queued already
    proof(7)  # current: not stale
    queue(lake, "666")

    return ms


def test_stale_proof_flags_an_old_detector_row_only_while_its_value_is_served(
    lake, tmp_path
):
    """A stage 3 re-run cannot rewrite the row of an unserved cell (runner.purge_unserved keeps it), so it is not stale by
    detector age. Mutation: drop `and v.served_values is not null` -> company 1 is still flagged after its value is gone."""
    _stale_proof_lake(lake, tmp_path)

    def flagged():
        cells = producers.stale_proof_cells(lake, [1, 7], "cell_proof_vNEW")
        return {cid: [c[5] for c in rows] for cid, rows in cells.items()}

    assert flagged() == {1: [True]}  # served, old detector
    lake.execute("delete from analytics.canonical_fact where company_id = 1")
    assert flagged() == {}


def _stale_planned(conn):
    return [
        r[0]
        for r in conn.execute(
            "select cik from ops.pipeline_event where source = 'stale_proof' order by id"
        )
    ]


def test_stale_proof_full_seed_replans_companies_whose_proof_row_is_stale_though_the_value_is_right(
    lake, tmp_path
):
    """2026-12-25: DASH FY2019 diluted EPS kept a proof of -3.088 while -15.44 was served; stale_resolve compares values and
    never re-planned it. Mutations: drop the detector condition -> AAA is not planned; drop value_drift -> BBB is not; drop
    the refresh cut -> CCC is not; drop the cited-check probe -> DDD is not; flag every filer_arithmetic_fails row ->
    EEE is planned; drop the busy filter -> FFF is planned; drop cells_sha -> BBB's second drift is never re-planned;
    drop the watermark write -> the seed leaves none."""
    ms = _stale_proof_lake(lake, tmp_path)
    out = producers.stale_proofs_full(lake, ms, tmp_path, scope="1-7")
    assert out == {
        "stale": 4, "events": 4, "cells": 4, "old_detector": 1, "value_drift": 1, "old_check": 2,
        "scanned": 6, "unscanned": 0,
    }  # fmt: skip
    assert _stale_planned(lake) == ["111", "222", "333", "444"]
    assert producers.read_watermark(lake, "1-7")["detector"] == "cell_proof_vNEW"
    assert producers.stale_proofs_full(lake, ms, tmp_path, scope="1-7")["events"] == 0
    assert lake.execute(
        "select distinct (versions->>'from_stage')::int from ops.pipeline_event where source = 'stale_proof'"
    ).fetchall() == [(3,)]
    lake.execute("update analytics.cell_proof set shown_value = -4 where company_id = 2")
    assert producers.stale_proofs_full(lake, ms, tmp_path, scope="1-7")["events"] == 1
    # the state row is never planned as an event
    planner.plan_events(lake, None, cohort={m.cik for m in ms})
    assert lake.execute(
        "select count(*) from ops.pipeline_event where source = %s", (producers.STATE_SOURCE,)
    ).fetchone()[0] == 1


def test_stale_proof_step_reads_only_companies_written_since_its_watermark(
    lake, tmp_path, monkeypatch
):
    """The plan step must not read every proof (999 s for 1,000 companies). Mutations: ignore the watermark -> the third run
    scans again; drop the rule_run source -> BBB is never read; drop the first-run lookback -> CCC (finished 48 h ago) is
    read; move the watermark to `now` when the cap stops the run -> the second run plans nothing; write it on a dry run ->
    a watermark exists after write=False; drop the budget or cap stop -> more companies are scanned; one watermark for all
    rank sets -> the other scope scans nothing."""
    ms = _stale_proof_lake(lake, tmp_path)
    lake.execute(
        "create table analytics.rule_run (ciks text[], mode text, finished_at timestamptz)"
    )

    def finished(cik, hours):
        lake.execute(
            "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, finished_at) "
            "select id, 4, 'prove', 'done', 1, now() - make_interval(hours => %s) from ops.work_item "
            "where cik = %s and status = 'done' "
            "on conflict (work_item_id, stage) do update set finished_at = excluded.finished_at",
            (hours, cik),
        )

    finished("111", 10)
    lake.execute("insert into analytics.rule_run values ('{222}','apply', now() - interval '8 hours')")
    lake.execute("insert into analytics.rule_run values ('{444}','dry_run', now() - interval '1 hour')")
    finished("333", 48)
    finished("555", 4)

    def step(scope="1-7", **kw):
        out = producers.stale_proofs(lake, ms, tmp_path, scope=scope, **kw)
        return out["scanned"], out["unscanned"], out["events"]

    with monkeypatch.context() as m:  # no statement runs once the budget or the cap is spent
        m.setattr(producers, "stale_proof_cells", lambda *a, **k: pytest.fail("read proofs"))
        assert step(budget_s=0, write=False) == (0, 3, 0)
        assert step(write=False, cap=0) == (0, 3, 0)
    with monkeypatch.context() as m:  # a dry run that reads and finishes companies saves no watermark
        m.setattr(producers, "stale_proof_cells", lambda *a, **k: {})
        assert step(write=False, chunk=1) == (3, 0, 0)
    assert producers.read_watermark(lake, "1-7") is None
    assert step(cap=1, chunk=2) == (1, 2, 1)  # oldest change first
    assert _stale_planned(lake) == ["111"]
    assert step(chunk=1) == (3, 0, 1)  # AAA again (overlap, no new event), BBB, EEE (clean)
    assert _stale_planned(lake) == ["111", "222"]
    assert step() == (0, 0, 0)
    # a dry-run work item's finished stage is no change: no company is read for it
    lake.execute(
        "with w as (insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status, dry_run) "
        "values ('444',3,'{}','{}',md5('dry') || md5('dry'),'done',true) returning id) "
        "insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt, finished_at) "
        "select id, 4, 'prove', 'done', 1, now() from w"
    )
    assert step() == (0, 0, 0)
    finished("444", 0)
    assert step() == (1, 0, 1)
    assert _stale_planned(lake) == ["111", "222", "444"]
    assert step(scope="1-100") == (4, 0, 0)  # its own watermark: first run of that rank set
    assert lake.execute(
        "select count(*) from ops.pipeline_event where source = %s", (producers.STATE_SOURCE,)
    ).fetchone()[0] == 2


def test_plan_stale_proofs_full_runs_the_seed_alone(monkeypatch, capsys):
    """Mutation: drop the flag's branch -> the normal plan runs (and fails on the missing connection)."""
    from scrooner_pipeline.orchestrator import __main__ as cli

    seen = {}
    monkeypatch.setattr(cli.cohort, "resolve", lambda conn, ranks: ["m"])
    monkeypatch.setattr(
        cli.producers,
        "stale_proofs_full",
        lambda conn, members, **kw: seen.update(kw, members=members) or {"events": 0},
    )
    monkeypatch.setattr(cli, "sync_exception_queue", lambda conn: None)
    ns = argparse.Namespace(ranks="1-1000", dry_run=True, tickers="", stale_proofs_full=True)
    assert cli.cmd_plan(ns, None) == 0
    assert seen == {"scope": "1-1000", "write": False, "members": ["m"]}
    assert "stale_proofs_full" in capsys.readouterr().out


def test_stale_proof_is_a_no_op_without_the_analytics_tables(lake, tmp_path):
    lake.execute("drop schema if exists analytics cascade")
    ms = [cohort.Member(1, "AAA", 1, "111")]
    assert producers.stale_proofs(lake, ms, tmp_path)["events"] == 0


# ---- a '*' proof bump in the full (cohort) plan: fanned out per company, never one scan of everyone per run ------------
def _bump(lake, rid="resolver_beats_combined"):
    """Companies 111 (stale rows), 222 (stale rows, full flow queued), 333 (current rows); one '*' bump of `rid`."""
    from scrooner_pipeline.proof import rules

    _cell_proof_table(lake)
    lake.execute("insert into core.company values (3,'333','CCC')")
    cur = {r: x.version for r, x in rules.RULES.items()}
    for cid, v in ((1, cur[rid] - 1), (2, cur[rid] - 1), (3, cur[rid])):
        lake.execute(
            "insert into analytics.cell_proof (company_id, checks, verdict) values (%s, %s::jsonb, 'PROVEN')",
            (cid, json.dumps({"rules": {rid: v}})),
        )
    queue(lake, "222")
    store.emit_event(
        lake,
        cik="*",
        cause="rule_version",
        versions={
            "rule": f"proof:{rid}",
            "version": cur[rid],
            "from_stage": 4,
            "proof_only": True,
        },
        source="proof_rules",
    )
    return planner.ProofRuleUsage(lake, cur)


def _events(lake):
    return dict(
        (r[0], r[1])
        for r in lake.execute(
            "select cik, plan_outcome from ops.pipeline_event"
        ).fetchall()
    )


def test_a_proof_bump_does_not_stay_unplanned_behind_a_queued_full_flow(
    lake, capsys, monkeypatch
):
    """Run 51961182695 (2026-12-26): 6 '*' bumps were deferred on every plan run because some company had a full flow
    queued, so each run read all of analytics.cell_proof again (about 67 of 86 minutes). The '*' event is now planned once,
    and a company with a queued full flow is not read until that item is done. Mutations: defer the '*' event again, or
    scan the company with the queued flow -> fails."""
    usage = _bump(lake)
    scanned: list[list[int]] = []
    by_company = planner._by_company
    monkeypatch.setattr(
        planner,
        "_by_company",
        lambda conn, sql, ids, *p: (
            scanned.append(ids) or by_company(conn, sql, ids, *p)
        ),
    )
    cohort_ = {"111", "222", "333"}
    planner.plan_events(lake, usage, cohort=cohort_)
    assert _events(lake) == {
        "*": "queued",
        "111": "queued",
        "222": None,  # waits, unread, behind its flow
        "333": "no_companies",  # current: nothing to re-prove
    }
    assert {i for ids in scanned for i in ids} == {1, 3}
    assert [(r[0], r[1]) for r in items(lake)] == [("222", 3), ("111", 4)]
    assert "plan phase=plan_chunk seconds=" in capsys.readouterr().err
    # only a queued FULL flow holds an event back: 111's queued re-prove takes a later bump at once
    store.emit_event(
        lake,
        cik="111",
        cause="rule_version",
        versions={"rule": "proof:other", "proof_only": True, "from_stage": 4},
        source="reprove",
    )
    assert planner.plan_events(lake, usage, cohort=cohort_).merged == 1
    scanned.clear()
    assert planner.plan_events(lake, usage, cohort=cohort_).events == 0
    assert scanned == []
    # the flow finished and left 222's rows current: its event retires with no re-prove
    lake.execute(
        "update ops.work_item set status = 'done', finished_at = now() where cik = '222'"
    )
    lake.execute(
        "update analytics.cell_proof set checks = (select checks from analytics.cell_proof where company_id = 3) "
        "where company_id = 2"
    )
    planner.plan_events(
        lake, planner.ProofRuleUsage(lake, usage.current), cohort=cohort_
    )
    assert _events(lake)["222"] == "no_companies"
    assert [r[0] for r in items(lake, "status = 'pending'")] == ["111"]


def test_a_fanned_out_bump_is_capped_held_and_left_to_the_full_plan(lake, monkeypatch):
    usage = _bump(lake)
    cohort_ = {"111", "222", "333"}
    monkeypatch.setattr(planner, "FAN_OUT_CAP", 1)
    planner.plan_events(lake, usage, cohort=cohort_)
    assert _events(lake) == {"*": "queued", "111": "queued", "222": None, "333": None}
    # a plan without the rule index (tickers, reprove) must not queue a fanned event unchecked
    assert planner.plan_events(lake, None, cohort=cohort_).events == 0
    monkeypatch.setenv(planner.ENV_HOLD, "resolver_beats_combined")
    rep = planner.plan_events(lake, usage, cohort=cohort_)
    assert rep.held == 1 and _events(lake)["333"] is None
    monkeypatch.delenv(planner.ENV_HOLD)
    planner.plan_events(lake, usage, cohort=cohort_)
    assert _events(lake)["333"] == "no_companies"


@pytest.mark.parametrize(
    "stale,admitted,waiting,want",
    [
        (True, True, True, 3),  # run 51961182695: main's proof code moved
        (False, True, False, 0),  # another shard (or the first attempt) took it all
        (True, True, False, 0),  # late shard on newer code, nothing left to prove
        (False, False, True, 3),  # not admitted and nobody works the canaries
    ],
)
def test_a_canary_shard_that_claims_nothing_while_canaries_wait_fails(
    lake, monkeypatch, capsys, stale, admitted, waiting, want
):
    from scrooner_pipeline.orchestrator import __main__ as cli

    ms = [cohort.Member(1, "AAA", 1, "111")]
    monkeypatch.setattr(cohort, "resolve", lambda conn, ranks, root=None: ms)
    monkeypatch.setattr(cohort, "canary_company_ids", lambda root=None: [1])
    monkeypatch.setattr(
        cli, "freshness", type("F", (), {"should_stop": staticmethod(lambda: stale)})
    )
    monkeypatch.setattr(cli.worker, "admit", lambda conn: admitted)
    monkeypatch.setattr(cli, "_runner", lambda a, conn, members: Fake())
    if waiting:
        queue(lake, "111")
    a = argparse.Namespace(
        canary="only",
        ranks="1-100",
        shard=2,
        shards=5,
        dry_run=False,
        wall_clock=5,
        proof_only=False,
        out=".runs/orchestrator",
    )
    if not stale and admitted and not waiting:
        monkeypatch.setattr(cli.worker, "work_loop", lambda *x, **kw: {})
    assert cli.cmd_work(a, lake) == want
    assert ("no items claimed" in capsys.readouterr().out) is (want == 3)


@pytest.mark.parametrize(
    "tally,statuses,fails",
    [
        ({"done": 1, "stopped_stale_code": 1}, ["pending"], True),
        ({"done": 2}, ["pending"], False),  # normal shard; the gate judges evidence
        ({"not_admitted": 1}, ["pending", "running"], False),
    ],
)
def test_canary_stranded(conn, tally, statuses, fails):
    for i, s in enumerate(statuses):
        queue(conn, str(i + 1))
        if s == "running":
            conn.execute(
                "update ops.work_item set status = 'running', locked_by = 'x', lease_expires_at = now() + interval '1h' "
                "where cik = %s",
                (str(i + 1),),
            )
    why = worker.canary_stranded(conn, tally, ciks=["1", "2"])
    assert (why is not None) is fails


def test_canary_gate_still_reports_when_a_canary_shard_failed():
    gate = _jobs_text(ROOT_REPO / ".github/workflows/pipeline-orchestrator.yml")[
        "canary-gate"
    ]
    assert (
        "WORK_OK=0; }" in gate and '[ "$WORK_OK" = 1 ] || exit 1; echo "canary PASS' in gate
    )
    failed = gate.index("canary work did not succeed")
    assert "exit 1" not in gate[failed : gate.index("top100_canary.py compare")]
