"""Planner: turn unplanned events into deduplicated work items (PIPELINE.md section 3).

A work item is (cik, from_stage, versions). Rules:
  * a company with a done, non-dry-run item at the same versions_hash is not planned again (outcome already_done);
  * a company with a queued (pending or retry_wait) item of the same dry_run kind gets the new event merged into it
    (versions unioned, from_stage = the earliest), so duplicate and overlapping events collapse into one item;
  * otherwise a new pending item is created.
A rule_version / template_change event with cik '*' targets only the companies the rule touches, found through a
`RuleUsage` index. If no index answers, the event is marked `unscoped` and NOTHING is queued: it never fans out to
every company (PIPELINE.md: "not everyone"). `cohort` (optional) drops companies outside the cohort being served.

The daily catch-up sweep emits one rule_version event per company whose ops.company_served_version differs from the
current versions and plans them; running it twice with the same current versions collapses to the same events.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from .worker import _merge_versions as _merge_items, has_flag
from .store import (
    NO_ANNUAL,
    DEFAULT_FROM_STAGE,
    INFRA_ERROR_CLASSES,
    MAX_REQUEUES,
    REQUEUE_AFTER_S,
    annual_ciks,
    closed_status,
    STAGE_ORDER,
    emit_event,
    stage_index,
    versions_hash,
)


# REPROVE_HOLD (repo variable, 2026-12-26): proof rules whose bump must not start a re-prove yet (e.g. a census gates it).
# Comma list of `rule` or `rule@version`. A held rule's event is not emitted (producers.proof_rule_versions) and one already
# on file stays unplanned, so removing the entry releases it on the next plan run. It holds rule EVENTS only: any other
# proof run of a company (a stage 3+ flow, a manual re-prove) still judges with the current code.
ENV_HOLD = "REPROVE_HOLD"


def reprove_hold() -> set[str]:
    return {
        e.removeprefix("proof:")
        for e in re.split(r"[,\s]+", os.environ.get(ENV_HOLD, ""))
        if e
    }


def is_held(rule_id: str, version: Any, hold: set[str]) -> bool:
    return rule_id in hold or f"{rule_id}@{version}" in hold


def hold_report(current: dict[str, int]) -> dict[str, list[str]]:
    """What REPROVE_HOLD held back of the registered rules; `unmatched` entries (a typo, an old version) hold nothing."""
    hold = reprove_hold()
    held = {r: v for r, v in current.items() if is_held(r, v, hold)}
    used = set(held) | {f"{r}@{v}" for r, v in held.items()}
    return {
        "skipped_rules": sorted(f"{r}@{v}" for r, v in held.items()),
        "unmatched": sorted(hold - used),
    }


def log_phase(name: str, started: float, rows: Any, **extra: Any) -> None:
    """One timing line per planner phase, on stderr (the plan job reads the last stdout line as JSON)."""
    more = "".join(f" {k}={v}" for k, v in extra.items())
    print(
        f"plan phase={name} seconds={time.monotonic() - started:.1f} rows={rows}{more}",
        file=sys.stderr,
        flush=True,
    )


class RuleUsage(Protocol):
    def companies(self, rule_id: str) -> list[str] | None:
        """CIKs whose served cells a rule touched, or None when the index cannot say (never an empty guess)."""


# analytics.cell_proof (7 GB, 6M rows on 2026-12-26) is read a few companies at a time, through its company_id index: one
# statement over the whole table ran into its 300 s statement_timeout and failed the plan (run 51836371897).
PROOF_CHUNK = 25
# the company ids cell_proof holds, one index probe each (a `select distinct` would read the whole table)
PROOF_COMPANIES_SQL = """with recursive t(id) as (
    select min(company_id) from analytics.cell_proof
    union all
    select (select min(company_id) from analytics.cell_proof where company_id > t.id) from t where t.id is not null)
select id from t where id is not null"""
# cell_proof's checks->'rules' holds proof rule ids and company_tag_map.rule_id `<name>@<n>` ids, never a file of
# line_map/rules/, so a rules-file event has nothing to find (the full plan would scan per changed file)
RULE_FILE = re.compile(r"\.(csv|txt|json|ya?ml|md)$")
USAGE_PROOF_SQL = """select distinct c.cik from analytics.cell_proof p join core.company c on c.id = p.company_id
   where p.company_id = any(%s) and p.checks -> 'rules' ? %s"""


def _proof_company_ids(conn: psycopg.Connection) -> list[int]:
    return [r[0] for r in conn.execute(PROOF_COMPANIES_SQL).fetchall()]


def _by_company(conn: psycopg.Connection, sql: str, ids: list[int], *params) -> list:
    """`sql` over `ids`, PROOF_CHUNK of them (its first parameter) per statement."""
    rows: list = []
    for i in range(0, len(ids), PROOF_CHUNK):
        rows += conn.execute(sql, (ids[i : i + PROOF_CHUNK], *params)).fetchall()
    return rows


# One sequential read of company_tag_map (2.3M rows, 1.4 GB heap, no rule_id index) for every rule at once. The join is
# outside the grouping: joined row by row, the planner walks the company_id index and the read does not finish. 102-170 s on
# live (2026-12-26, two runs), so the 120 s the per-rule lookup had is too little.
TAG_MAP_USAGE_SQL = """select m.rule_id, c.cik
   from (select rule_id, company_id from analytics.company_tag_map where rule_id is not null group by 1, 2) m
   join core.company c on c.id = m.company_id"""


class DbRuleUsage:
    """Usage from what the DB records today (there is no maintained, indexed rule -> company index yet).

    analytics.cell_proof.checks->'rules' holds {rule_id: version} per proof row (proof/rules.py), and
    analytics.company_tag_map.rule_id (the live column; there is no rule_ids) names the mapping rule per row
    (`<name>@<n>`). Neither is indexed for this lookup, so company_tag_map is read ONCE per run for all rules and cached.
    A file of line_map/rules/ is recorded in neither, so it is answered without any query. Shared resolver rules leave no
    company key anywhere else, so a rule seen in neither place returns None, not [].
    """

    def __init__(self, conn: psycopg.Connection, timeout: str = "300s"):
        self.conn, self.timeout = conn, timeout
        self._tag_map: dict[str, set[str]] | None = None

    def _tag_map_usage(self) -> dict[str, set[str]]:
        if self._tag_map is None:
            out: dict[str, set[str]] = {}
            for rule_id, cik in self.conn.execute(TAG_MAP_USAGE_SQL).fetchall():
                out.setdefault(rule_id, set()).add(cik)
            self._tag_map = out
        return self._tag_map

    def companies(self, rule_id: str) -> list[str] | None:
        if RULE_FILE.search(rule_id):
            return None
        self.conn.execute(f"set statement_timeout = '{self.timeout}'")
        rows = _by_company(
            self.conn, USAGE_PROOF_SQL, _proof_company_ids(self.conn), rule_id
        )
        found = {r[0] for r in rows} | self._tag_map_usage().get(rule_id, set())
        return sorted(found) or None


# `<@` first: a row whose whole record is current (almost every row) costs one containment test, not one row per rule
STALE_SQL = """select distinct c.cik, r.key
   from analytics.cell_proof p join core.company c on c.id = p.company_id,
        jsonb_each_text(p.checks -> 'rules') r
   where p.company_id = any(%s)
     and jsonb_typeof(p.checks -> 'rules') = 'object'
     and not (p.checks -> 'rules' <@ %s::jsonb)
     and r.value::int is distinct from (%s::jsonb ->> r.key)::int"""
OPEN_VERDICT_SQL = """select c.cik from core.company c
   where c.id = any(%s) and exists (select 1 from analytics.cell_proof p
                                    where p.company_id = c.id and p.verdict in ('DISAGREE', 'UNCHECKED'))"""


class ProofRuleUsage:
    """Companies whose stored proof rows used a proof rule at a version that is no longer current (proof/rules.py): the
    cells `proof_stale` reports until a scoped re-prove runs. One read-only pass over analytics.cell_proof for ALL rules
    (cached; PROOF_CHUNK companies per statement, each under `timeout`), so a bump of one rule re-proves only the companies whose rows recorded it at an older version. A rule id
    is `proof:<rule>`; anything else is delegated to `fallback` (DbRuleUsage). Rows without a rules record (legacy) are
    stamped by the scoped run itself and are not selected here; a cell that would only now start to use a rule is not
    knowable from stored rows (the daily sweep and the floor bump cover those)."""

    def __init__(
        self,
        conn: psycopg.Connection,
        current: dict[str, int],
        fallback: RuleUsage | None = None,
        timeout: str = "300s",
        selectorless: Collection[str] = (),
    ):
        self.conn, self.current, self.fallback, self.timeout = (
            conn,
            current,
            fallback,
            timeout,
        )
        # rules proof/rules.py cannot select stored cells for (no `applies` predicate: a check-key-only rule is recorded on a
        # row only after it has run on it). A NEW such rule never reaches rows judged before it existed, so its affected
        # companies are every company with an open verdict (DISAGREE / UNCHECKED), re-proved in full. Narrowing this needs a
        # selector on the rule (scrooner-f1's proof/rules.py); until then this superset is the safe answer.
        self.selectorless = set(selectorless)
        self._stale: dict[str, list[str]] | None = None
        self._open: list[str] | None = None
        self._ids: list[int] | None = None
        # the scoped scan (among): companies already read this run, and what they held
        self._seen: set[str] = set()
        self._seen_stale: dict[str, set[str]] = {}
        self._seen_open: set[str] = set()

    def scan(self, ciks: Collection[str]) -> None:
        """Read the proof rows of these companies only, each company once per run (all rules at once). The full pass over
        analytics.cell_proof (10 GB on 2026-12-26) is 190 statements of 10 to 150 s each."""
        new = sorted(set(ciks) - self._seen)
        if not new:
            return
        started = time.monotonic()
        self.conn.execute(f"set statement_timeout = '{self.timeout}'")
        ids = [
            r[0]
            for r in self.conn.execute(
                "select id from core.company where cik = any(%s) order by id", (new,)
            ).fetchall()
        ]
        cur = json.dumps(self.current)
        stale = _by_company(self.conn, STALE_SQL, ids, cur, cur)
        for cik, rid in stale:
            self._seen_stale.setdefault(rid, set()).add(cik)
        if self.selectorless:
            self._seen_open |= {
                r[0] for r in _by_company(self.conn, OPEN_VERDICT_SQL, ids)
            }
        self._seen |= set(new)
        log_phase("proof_scan", started, len(stale), companies=len(new))

    def among(self, rule_id: str, ciks: Collection[str]) -> list[str]:
        """Which of `ciks` a proof rule's bump affects: companies() restricted to them."""
        self.scan(ciks)
        rid = rule_id.removeprefix("proof:")
        hit = set(self._seen_stale.get(rid, ()))
        if rid in self.selectorless:
            hit |= self._seen_open
        return sorted(hit & set(ciks))

    def _over_companies(self, sql: str, *params) -> list:
        """`sql` over every company with proof rows, a chunk per statement."""
        self.conn.execute(f"set statement_timeout = '{self.timeout}'")
        if self._ids is None:
            self._ids = _proof_company_ids(self.conn)
        return _by_company(self.conn, sql, self._ids, *params)

    def open_verdict_companies(self) -> list[str]:
        if self._open is None:
            self._open = sorted({r[0] for r in self._over_companies(OPEN_VERDICT_SQL)})
        return self._open

    def stale(self) -> dict[str, list[str]]:
        if self._stale is None:
            cur = json.dumps(self.current)
            out: dict[str, set[str]] = {}
            for cik, rid in self._over_companies(STALE_SQL, cur, cur):
                out.setdefault(rid, set()).add(cik)
            self._stale = {k: sorted(v) for k, v in out.items()}
        return self._stale

    def companies(self, rule_id: str) -> list[str] | None:
        if rule_id.startswith("proof:"):
            rid = rule_id.removeprefix("proof:")
            out = set(self.stale().get(rid, []))  # [] = answered: nobody is stale
            if rid in self.selectorless:
                out |= set(self.open_verdict_companies())
            return sorted(out)
        return self.fallback.companies(rule_id) if self.fallback else None


@dataclass
class PlanReport:
    events: int = 0
    queued: int = 0
    merged: int = 0
    already_done: int = 0
    unscoped: int = 0
    no_companies: int = 0
    blocked_on_ingest: int = 0
    requeued: int = 0
    deferred: int = 0
    held: int = 0
    outcomes: dict[int, str] = field(default_factory=dict)


_FSN_CIKS: set[str] | None = (
    None  # set by plan_events for its run: ONE query instead of two per company (5,000-company sweeps)
)
CHUNK = 400  # events per transaction: progress is committed and visible, a failure loses one chunk, not the whole plan


def _has_fsn(conn: psycopg.Connection, cik: str) -> bool:
    """True when fsn.filing holds an ANNUAL filing the resolver can read (store.ANNUAL_FORMS); True when the table is absent,
    as in a bare test database. A company with only 10-Qs is not ingested for stage 3: its resolver file can never exist."""
    if _FSN_CIKS is not None:
        return cik in _FSN_CIKS
    return cik in annual_ciks(conn, [cik])


def unblock_ingested(conn: psycopg.Connection) -> int:
    """blocked_on_ingest items whose company now has an annual filing go back to pending."""
    if conn.execute("select to_regclass('fsn.filing')").fetchone()[0] is None:
        return 0
    return conn.execute(
        "update ops.work_item set status = 'pending', last_error = null, updated_at = now() "
        "where status = 'blocked_on_ingest' and cik = any(%s)",
        (sorted(annual_ciks(conn)),),
    ).rowcount


def reblock_without_annual(conn: psycopg.Connection) -> int:
    """blocked_on_resolver items whose company has no annual fsn filing move to blocked_on_ingest with the reason: no
    resolver-data-refresh batch can write their file (the extract reads annual filings only), so waiting there only
    poisons every batch. A blocked_on_ingest item without a reason gets it too. Returns the rows changed."""
    if conn.execute("select to_regclass('fsn.filing')").fetchone()[0] is None:
        return 0
    return conn.execute(
        "update ops.work_item w set status = 'blocked_on_ingest', last_error = %s, updated_at = now() "
        "where (w.status = 'blocked_on_resolver' or (w.status = 'blocked_on_ingest' and w.last_error is null)) "
        "and not (w.cik = any(%s))",
        (NO_ANNUAL, sorted(annual_ciks(conn))),
    ).rowcount


def retire_excluded(conn: psycopg.Connection, reasons: dict[str, str]) -> int:
    """Queued items (pending, retry_wait, blocked_*) of companies the rank source excludes or cannot name (no ticker:
    cohort.retired) are closed as `cohort_excluded` (status refused; dead before migration 0155), and their open dead letters are resolved with the same reason.
    No plan, sweep or worker ever takes them (cohort.resolve drops them), so they would wait forever (2026-12-21: 7
    blocked_on_ingest foreign filers and an acquired company; 52 dead letters for companies with no ticker)."""
    if not reasons:
        return 0
    ciks = sorted(reasons)
    why = [f"cohort_excluded: {reasons[c]}"[:4000] for c in ciks]
    with conn.transaction():
        n = conn.execute(
            """update ops.work_item w set status = %s, error_class = 'cohort_excluded', last_error = r.why,
                      locked_by = null, lease_expires_at = null, finished_at = now(), updated_at = now()
               from unnest(%s::text[], %s::text[]) as r(cik, why)
               where w.cik = r.cik and w.status in ('pending', 'retry_wait', 'blocked_on_ingest', 'blocked_on_resolver')""",
            (closed_status(conn, "refused"), ciks, why),
        ).rowcount
        n += conn.execute(
            """update ops.work_dead_letter d set resolved_at = now(), resolution = r.why
               from unnest(%s::text[], %s::text[]) as r(cik, why)
               where d.cik = r.cik and d.resolved_at is null""",
            (ciks, why),
        ).rowcount
    return n


def unblock_resolved(conn: psycopg.Connection, ready_ciks) -> int:
    """blocked_on_resolver items whose resolver file now exists go back to pending (the caller names those ciks)."""
    return conn.execute(
        "update ops.work_item set status = 'pending', updated_at = now() where status = 'blocked_on_resolver' and cik = any(%s)",
        (sorted(ready_ciks),),
    ).rowcount


def _event_from_stage(cause: str, versions: dict[str, Any]) -> int:
    stage = int(versions.get("from_stage", DEFAULT_FROM_STAGE[cause]))
    if stage not in STAGE_ORDER:
        raise ValueError(f"bad from_stage {stage!r}")
    return stage


def _strip_flag(v: Any, flag: str) -> Any:
    """A copy of an item's versions with every {flag: true} key removed (an item promoted from a re-prove to a full flow)."""
    if isinstance(v, dict):
        return {
            k: _strip_flag(x, flag)
            for k, x in v.items()
            if not (k == flag and x is True)
        }
    if isinstance(v, list):
        return [_strip_flag(x, flag) for x in v]
    return v


def _merge_versions(
    base: dict[str, Any], cause: str, ev_versions: dict[str, Any]
) -> dict[str, Any]:
    out = {k: list(v) for k, v in base.items()}
    lst = out.setdefault(cause, [])
    if ev_versions not in lst:
        lst.append(ev_versions)
    lst.sort(key=lambda d: json.dumps(d, sort_keys=True))
    return out


def plan_events(
    conn: psycopg.Connection,
    usage: RuleUsage | None = None,
    *,
    cohort: Collection[str] | None = None,
    dry_run: bool = False,
    limit: int = 5000,
) -> PlanReport:
    """Plan every unplanned event in one transaction. Safe to run concurrently (rows are locked skip-locked)."""
    global _FSN_CIKS
    report = PlanReport()
    started = time.monotonic()
    log_phase("unblock_ingested", started, unblock_ingested(conn))
    started = time.monotonic()
    if conn.execute("select to_regclass('fsn.filing')").fetchone()[0] is not None:
        _FSN_CIKS = annual_ciks(conn)
    log_phase("annual_ciks", started, len(_FSN_CIKS or ()))
    checked: set[str] = set()  # fanned-out proof companies this run (FAN_OUT_CAP)
    try:
        remaining = limit
        while remaining > 0:
            started = time.monotonic()
            with conn.transaction():
                # an event of a company outside the cohort stays unplanned: another rank set's run will take it.
                # An all-company ('*') rule event is planned only by a run that can scope it (usage given, the full plan):
                # the tickers and reprove plans pass no usage and used to consume it as 'unscoped' with no work item, so
                # all 9 proof-rule bumps from 2026-12-04 to 2026-12-25 re-proved nothing.
                # a re-prove of a company with a queued full flow cannot be planned (_plan_one defers it): it is not
                # read at all until that item is done, so a long queue costs nothing and starves no later event
                events = conn.execute(
                    f"""select id, cik, cause, versions, source from ops.pipeline_event e
                       where planned_at is null and (%s::text[] is null or cik = '*' or cik = any(%s::text[]))
                         and (cik <> '*' or %s) and (source <> '{FAN_OUT}' or %s)
                         and id > %s
                         and not (cik <> '*' and versions @> '{{"proof_only": true}}' and exists (
                               select 1 from ops.work_item w where w.cik = e.cik and w.dry_run = %s and {QUEUED_FULL}))
                       order by id limit %s for update skip locked""",
                    (
                        sorted(cohort) if cohort is not None else None,
                        sorted(cohort) if cohort is not None else None,
                        usage is not None,
                        usage is not None,
                        _last_id.get(id(conn), 0),
                        dry_run,
                        min(CHUNK, remaining),
                    ),
                ).fetchall()
                if not events:
                    break
                left = _plan_chunk(
                    conn, events, usage, cohort, dry_run, report, checked
                )
                _last_id[id(conn)] = events[-1][0]
            log_phase("plan_chunk", started, len(events), left_unplanned=left)
            remaining -= len(events) - left  # an event left for later is no work done
    finally:
        _FSN_CIKS = None
        _last_id.pop(id(conn), None)
    return report


_last_id: dict[
    int, int
] = {}  # per connection: highest event id seen this run (deferred events stay unplanned, so paginate by id)


LINK_PAGE = 1000
LINK_SQL = """insert into ops.work_item_event (work_item_id, event_id)
   select * from unnest(%s::bigint[], %s::bigint[]) on conflict do nothing"""


def _write_links(conn: psycopg.Connection, links: list[tuple[int, int]]) -> None:
    """(work_item_id, event_id) pairs, LINK_PAGE per statement: one statement per pair was a pooler round trip each."""
    for i in range(0, len(links), LINK_PAGE):
        wids, ev_ids = zip(*links[i : i + LINK_PAGE])
        conn.execute(LINK_SQL, (list(wids), list(ev_ids)))


# A proof-rule bump ('*') becomes one event per cohort company (FAN_OUT), with no scan. Each is then checked against that
# company's stored proof rows only, once, and retired: not stale means no work. Before (runs 51961182695 and earlier) the
# '*' event scanned every company on every plan run and stayed unplanned while any one of them had a full flow queued.
FAN_OUT = "proof_fan_out"
FAN_OUT_CAP = 1000  # companies checked per plan run (25 per statement); the rest wait for the next run
QUEUED_FULL = """w.status in ('pending', 'retry_wait', 'blocked_on_ingest', 'blocked_on_resolver')
   and not jsonb_path_exists(w.versions, '$.** ? (@.proof_only == true)')"""
FAN_OUT_SQL = f"""insert into ops.pipeline_event (cik, cause, versions, versions_hash, source)
   select c, %s, %s::jsonb, %s, '{FAN_OUT}' from unnest(%s::text[]) as c
   on conflict (cik, cause, versions_hash) do nothing"""


def _plan_chunk(conn, events, usage, cohort, dry_run, report, checked) -> int:
    """Plan these events; returns how many were left unplanned."""
    hold = reprove_hold()
    links: list[tuple[int, int]] = []  # written once, before the chunk commits
    left = 0
    among = getattr(usage, "among", None)
    fanned: list[str] = []
    for _, cik, _, _, source in events:
        if source == FAN_OUT and cik not in checked and len(checked) < FAN_OUT_CAP:
            checked.add(cik)
            fanned.append(cik)
    if fanned and among is not None:
        usage.scan(fanned)  # one scan for the chunk, not one per event
    for ev_id, cik, cause, versions, source in events:
        rule = str(versions.get("rule", ""))
        proof = rule.startswith("proof:")
        if (
            (cik == "*" or source == FAN_OUT)
            and proof
            and is_held(rule.removeprefix("proof:"), versions.get("version"), hold)
        ):
            report.held += 1  # stays unplanned until the hold is lifted
            left += 1
            continue
        if source == FAN_OUT and among is not None and cik not in checked:
            left += 1  # over FAN_OUT_CAP
            continue
        report.events += 1
        unscoped = False
        fan_out = cik == "*" and proof and among is not None and cohort is not None
        if fan_out:
            conn.execute(
                FAN_OUT_SQL,
                (
                    cause,
                    json.dumps(versions, sort_keys=True),
                    versions_hash(versions),
                    sorted(cohort),
                ),
            )
            ciks = []
        elif cik == "*":
            rule_id = versions.get("rule") or versions.get("template")
            ciks = (
                usage.companies(str(rule_id))
                if (usage is not None and rule_id)
                else None
            )
            if ciks is None:
                unscoped, ciks = True, []
        elif source == FAN_OUT and among is not None:
            ciks = among(rule, [cik])
        else:
            ciks = [cik]
        if cohort is not None:
            ciks = [c for c in ciks if c in cohort]
        results = [
            _plan_one(conn, ev_id, c, cause, versions, dry_run, links)
            for c in sorted(set(ciks))
        ]
        if "deferred" in results:
            left += 1
            continue  # leave the event unplanned (planned_at stays null): the next plan run retries it
        if unscoped:
            outcome = "unscoped"
        elif fan_out:
            outcome = "queued"
        elif not results:
            outcome = "no_companies"
        elif "queued" in results or "blocked_on_ingest" in results:
            outcome = "queued" if "queued" in results else "blocked_on_ingest"
        else:
            outcome = "merged" if "merged" in results else "already_done"
        conn.execute(
            "update ops.pipeline_event set planned_at = now(), plan_outcome = %s where id = %s",
            (outcome, ev_id),
        )
        report.outcomes[ev_id] = outcome
        setattr(report, outcome, getattr(report, outcome) + 1)
    _write_links(conn, links)
    return left


def _plan_one(
    conn,
    ev_id: int,
    cik: str,
    cause: str,
    ev_versions: dict,
    dry_run: bool,
    links: list[tuple[int, int]],
) -> str:
    """Plan one company for one event; the (work item, event) link is appended to `links` for the caller to write."""
    from_stage = _event_from_stage(cause, ev_versions)
    cand = _merge_versions({}, cause, ev_versions)
    queued = conn.execute(
        """select id, from_stage, causes, versions, status from ops.work_item
           where cik = %s and dry_run = %s and status in ('pending', 'retry_wait', 'blocked_on_ingest', 'blocked_on_resolver') for update""",
        (cik, dry_run),
    ).fetchone()
    # a stage 3+ item for a company with no fsn.filing row cannot run: it waits (blocked_on_ingest), it is not dead-lettered
    blocked = stage_index(from_stage) > 0 and not _has_fsn(conn, cik)
    if queued is None:
        if (
            not dry_run
            and conn.execute(
                "select 1 from ops.work_item where cik = %s and status = 'done' and not dry_run and versions_hash = %s",
                (cik, versions_hash(cand)),
            ).fetchone()
        ):
            return "already_done"
        try:
            with conn.transaction():  # savepoint: a concurrent planner may insert the same company's queued item between our select and insert
                wid = conn.execute(
                    """insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, dry_run, status, last_error)
                       values (%s, %s, %s, %s::jsonb, %s, %s, %s, %s) returning id""",
                    (
                        cik,
                        from_stage,
                        [cause],
                        json.dumps(cand, sort_keys=True),
                        versions_hash(cand),
                        dry_run,
                        "blocked_on_ingest" if blocked else "pending",
                        NO_ANNUAL if blocked else None,
                    ),
                ).fetchone()[0]
        except psycopg.errors.UniqueViolation:
            return _plan_one(
                conn, ev_id, cik, cause, ev_versions, dry_run, links
            )  # the queued item exists now: merge into it
        outcome = "blocked_on_ingest" if blocked else "queued"
    else:
        wid, old_stage, causes, old_versions, old_status = queued
        promote = False
        if has_flag(old_versions, "proof_only") != has_flag(ev_versions, "proof_only"):
            # a queued full flow never takes a re-prove: it stays unplanned for the next run, after the item is done.
            if not has_flag(old_versions, "proof_only"):
                return "deferred"
            # A full-flow event meeting a queued, unclaimed re-prove: a full flow from stage 3 includes stage 4, so one
            # pass satisfies both. Deferring it cost each company a second pass (341 of 423 events, 2026-12-25), and the
            # re-prove does not refresh fsn.filing_check; a canary event deadlocked behind it (2026-11-30 .. 12-05).
            # Promote the item (drop the proof_only flag, keep the re-prove entries as history). The row is locked by the
            # select above and a claim skips locked rows, so a worker gets either the re-prove or the promoted item.
            promote = True
            old_versions = _strip_flag(old_versions, "proof_only")
        merged = _merge_versions(old_versions, cause, ev_versions)
        new_stage = min(old_stage, from_stage, key=stage_index)
        if cause == "new_filing" and merged != old_versions:
            # a checkpointed stage is never run again, so a queued item that already ran stage 1 would skip the new (or
            # re-asked) filing and block again: a new filing restarts the item
            conn.execute(
                "delete from ops.work_item_stage where work_item_id = %s", (wid,)
            )
        if promote:
            # never start a flow at stage 4 or later: stage 4 reads the result line stage 3 writes. Checkpoints of an
            # earlier re-prove attempt must not make the flow skip its own stage 4.
            new_stage = min(new_stage, 3, key=stage_index)
            conn.execute(
                "delete from ops.work_item_stage where work_item_id = %s and stage >= 3",
                (wid,),
            )
        if merged != queued[3] or new_stage != old_stage:
            conn.execute(
                """update ops.work_item set versions = %s::jsonb, versions_hash = %s, from_stage = %s,
                          causes = %s, updated_at = now() where id = %s""",
                (
                    json.dumps(merged, sort_keys=True),
                    versions_hash(merged),
                    new_stage,
                    sorted(set(causes) | {cause}),
                    wid,
                ),
            )
        if old_status == "blocked_on_ingest" and (
            stage_index(new_stage) == 0 or _has_fsn(conn, cik)
        ):
            conn.execute(
                "update ops.work_item set status = 'pending', last_error = null where id = %s",
                (wid,),
            )
        outcome = "merged"
    links.append((wid, ev_id))
    return outcome


def close_resolved_dead_letters(
    conn: psycopg.Connection, ids: list[int] | None = None
) -> int:
    """Close the exceptions-queue DEAD_LETTER row (worker._queue_row, key DEAD_LETTER|cik|work item) of every resolved dead
    letter, or of the dead letters `ids`: a re-queue, a passing rerun, a retirement or a manual resolve all count."""
    return conn.execute(
        """update ops.exception_queue q set closed_at = now(), closed_by = 'orchestrator.sweep',
                  close_rule_id = 'dead_letter_resolved', close_test_path = 'pipeline/tests/unit/test_orchestrator.py'
           from ops.work_dead_letter d
           where q.idempotency_key = 'DEAD_LETTER|' || d.cik || '|' || d.work_item_id::text
             and q.closed_at is null and d.resolved_at is not null
             and (%(ids)s::bigint[] is null or d.id = any(%(ids)s::bigint[]))""",
        {"ids": ids},
    ).rowcount


def requeue_transient_dead(
    conn: psycopg.Connection, ciks: Collection[str], *, dry_run: bool = False
) -> int:
    """An infrastructure dead letter (INFRA_ERROR_CLASSES: nothing wrong with the company) gets a new work item, at most
    MAX_REQUEUES times since the company's last clean run; after that it stays open for its owner. A company that also has a
    data or bug dead letter, or a running item, or a queued item planned AFTER the dead letter (the claim takes it), is left
    alone. A queued item planned BEFORE the dead letter (an event arrived while the dying item ran) is never claimed
    (worker.DEAD_LETTER_OPEN), so the dead items fold into it; otherwise into one new item (a full flow includes any
    re-prove's stage 4). Returns the companies re-queued."""
    rows = conn.execute(
        """select d.id, d.cik, w.from_stage, w.causes, w.versions from ops.work_dead_letter d
           join ops.work_item w on w.id = d.work_item_id
           where d.resolved_at is null and d.error_class = any(%(infra)s) and w.dry_run = %(dry)s and d.cik = any(%(ciks)s)
             and d.created_at <= now() - make_interval(secs => %(age)s)
             and not exists (select 1 from ops.work_dead_letter o where o.cik = d.cik and o.resolved_at is null
                             and not (o.error_class = any(%(infra)s)))
             and not exists (select 1 from ops.work_item q where q.cik = d.cik and q.dry_run = %(dry)s
                             and (q.status = 'running' or (q.created_at > d.created_at
                                  and q.status in ('pending','retry_wait','blocked_on_ingest','blocked_on_resolver'))))
             and (select count(distinct r.resolved_at) from ops.work_dead_letter r
                  where r.cik = d.cik and r.resolution = 'requeued_transient' and r.resolved_at > coalesce(
                      (select max(f.finished_at) from ops.work_item f
                       where f.cik = d.cik and f.status = 'done' and not f.dry_run), '-infinity')) < %(max)s
           order by d.cik, d.id""",
        {
            "infra": list(INFRA_ERROR_CLASSES),
            "dry": dry_run,
            "ciks": sorted(ciks),
            "age": REQUEUE_AFTER_S,
            "max": MAX_REQUEUES,
        },
    ).fetchall()
    dead: dict[str, list[tuple]] = {}
    for row in rows:
        dead.setdefault(row[1], []).append(row)
    for cik, items in dead.items():
        use = [r for r in items if not has_flag(r[4], "proof_only")] or items
        versions: dict[str, Any] = {}
        for r in use:
            versions = _merge_items(versions, r[4])
        stage = min((r[2] for r in use), key=stage_index)
        causes = {c for r in use for c in r[3]}
        with conn.transaction():
            queued = conn.execute(
                """select id, from_stage, causes, versions from ops.work_item where cik = %s and dry_run = %s
                   and status in ('pending','retry_wait','blocked_on_ingest','blocked_on_resolver') for update""",
                (cik, dry_run),
            ).fetchone()
            if queued is not None:
                wid, old_stage, old_causes, old = queued
                stage = min(stage, old_stage, key=stage_index)
                if has_flag(old, "proof_only") != has_flag(versions, "proof_only"):
                    # one side is a full flow: the merged item must be one too (see _plan_one)
                    old = _strip_flag(old, "proof_only")
                    versions = _strip_flag(versions, "proof_only")
                    stage = min(stage, 3, key=stage_index)
                    conn.execute(
                        "delete from ops.work_item_stage where work_item_id = %s and stage >= 3",
                        (wid,),
                    )
                versions = _merge_items(old, versions)
                conn.execute(
                    """update ops.work_item set versions = %s::jsonb, versions_hash = %s, from_stage = %s, causes = %s,
                              updated_at = now() where id = %s""",
                    (
                        json.dumps(versions, sort_keys=True),
                        versions_hash(versions),
                        stage,
                        sorted(causes | set(old_causes)),
                        wid,
                    ),
                )
            else:
                conn.execute(
                    """insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, dry_run)
                       values (%s, %s, %s, %s::jsonb, %s, %s)""",
                    (
                        cik,
                        stage,
                        sorted(causes),
                        json.dumps(versions, sort_keys=True),
                        versions_hash(versions),
                        dry_run,
                    ),
                )
            conn.execute(
                "update ops.work_dead_letter set resolved_at = now(), resolution = 'requeued_transient' where id = any(%s)",
                ([r[0] for r in items],),
            )
            close_resolved_dead_letters(conn, [r[0] for r in items])
    return len(dead)


def sweep(
    conn: psycopg.Connection,
    current_versions: dict[str, dict[str, Any]],
    *,
    dry_run: bool = False,
) -> PlanReport:
    """Daily catch-up: plan every company whose served versions differ from its current versions.

    `current_versions` is cik -> versions (orchestrator/versions.py), covering exactly the cohort being served. A company
    with a queued or running item is left alone (that item will serve it); a company with an unresolved dead letter is
    left to its owner (an auto re-plan would just dead-letter it again); resolving the dead letter re-opens it to the
    sweep. Infrastructure dead letters are first re-queued here, a bounded number of times (requeue_transient_dead). Each planned company gets a `rule_version` event {"catch_up": versions} (idempotent per versions), so the
    audit trail and the dedupe are the same as for any other event. Running it twice plans nothing the second time.
    """
    report = PlanReport()
    started = time.monotonic()
    report.requeued = requeue_transient_dead(conn, current_versions, dry_run=dry_run)
    log_phase("sweep.requeue_transient_dead", started, report.requeued)
    started = time.monotonic()
    # rows left open by any other resolver of a dead letter (and before 2026-12-25)
    if not dry_run:
        log_phase(
            "sweep.close_dead_letters", started, close_resolved_dead_letters(conn)
        )
    started = time.monotonic()
    served = dict(
        conn.execute(
            "select cik, versions_hash from ops.company_served_version"
        ).fetchall()
    )
    blocked = {
        r[0]
        for r in conn.execute(
            """select cik from ops.work_dead_letter where resolved_at is null
               union select cik from ops.work_item where status in ('pending','retry_wait','running','blocked_on_ingest','blocked_on_resolver') and dry_run = %s""",
            (dry_run,),
        ).fetchall()
    }
    log_phase("sweep.read_served_blocked", started, len(served) + len(blocked))
    started = time.monotonic()
    links: list[tuple[int, int]] = []
    with conn.transaction():
        for cik in sorted(current_versions):
            vs = current_versions[cik]
            if served.get(cik) == versions_hash(vs) or cik in blocked:
                continue
            ev = {"catch_up": vs, "from_stage": 3}
            emit_event(conn, cik=cik, cause="rule_version", versions=ev, source="sweep")
            ev_id = conn.execute(
                "select id from ops.pipeline_event where cik = %s and cause = 'rule_version' and versions_hash = %s",
                (cik, versions_hash(ev)),
            ).fetchone()[0]
            outcome = _plan_one(conn, ev_id, cik, "rule_version", ev, dry_run, links)
            report.events += 1
            if outcome == "deferred":
                # a re-prove for this company was queued after `blocked` was read: the event stays unplanned (planned_at
                # null), so a later plan run takes it once that item is done
                report.deferred += 1
                continue
            conn.execute(
                "update ops.pipeline_event set planned_at = coalesce(planned_at, now()), "
                "plan_outcome = coalesce(plan_outcome, %s) where id = %s",
                (outcome, ev_id),
            )
            setattr(report, outcome, getattr(report, outcome) + 1)
        _write_links(conn, links)
    log_phase("sweep.plan_lagging", started, report.events)
    return report
