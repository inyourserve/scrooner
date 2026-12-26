"""Which core.filing periodic filings fsn.filing is expected to hold (PIPELINE.md stage 1).

SEC's own submissions payload carries `isXBRL` per filing. A filing with isXBRL=0 has no XBRL files at all, so no FSN set
and no EDGAR build can ever produce it: expecting it kept 5,754 of 5,845 "missing" filings open (2026-12-26). `classify`
records each as a CLOSED ops.exception_queue row with its evidence (the raw.sec_submissions file and its sha256), and every
expectation (orchestrator producers, the nightly's candidates, stage 1's done check, the freshness count) leaves those out.
A filing whose flag is 1 stays expected. Companies the cohort never plans (rank-source exclusions) are classified too: no
event will ever ask for their filings, so one with XBRL is recorded as closed `ingest:company_not_planned` with the
exclusion's reason (it is expected again the day the exclusion is lifted: producers only leave out no_xbrl rows). A filing
that no stored payload lists stays expected under an open `ingest:not_in_submissions` row, closed once it lands. Costs no
SEC request: it reads the payloads already stored.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import structlog

logger = structlog.get_logger()

# Carried by every new_filing event the producers emit. Events are unique on (cik, cause, versions), so a filing whose
# event was consumed without landing is never asked for again under the same value: bump it when stage 1 can do something it
# could not before, and every company with a still-expected filing gets one new attempt. 2 (2026-12-26): items recorded
# done before stage 1 verified fsn.filing (d16e061da).
INGEST_CONTRACT = 2

KEY_PREFIX = "INGEST|no_xbrl|"
FAMILY = "ingest:no_xbrl"
HIDE_CLASS = "no_xbrl_at_source"
NOT_PLANNED_PREFIX = "INGEST|not_planned|"
NOT_LISTED_PREFIX = "INGEST|not_listed|"
NOT_LISTED_FAMILY = "ingest:not_in_submissions"

_CLOSE_LANDED = """update ops.exception_queue q set closed_at = now(), closed_by = 'fsn_store.expectation',
         close_hide_class = 'landed', close_evidence = 'the accession is in fsn.filing'
       where q.root_cause_family = %s and q.closed_at is null
         and exists (select 1 from fsn.filing x where x.accession = substr(q.cell_key, 8))"""

_INSERT = """insert into ops.exception_queue
     (idempotency_key, kind, cik, cell_key, root_cause_family, owner_lane, detail, source_sha, source_path,
      closed_at, closed_by, close_hide_class, close_evidence)
   values (%(key)s, 'DEAD_LETTER', %(cik)s, %(cell)s, %(family)s, 'data_engineer', %(detail)s, %(sha)s, %(path)s,
      case when %(hide)s::text is null then null else now() end,
      case when %(hide)s::text is null then null else 'fsn_store.expectation' end, %(hide)s, %(evidence)s)
   on conflict (idempotency_key) do nothing"""


def _row(cik, accession, prefix, family, detail, sha, path, hide=None, evidence=None):
    return {
        "key": prefix + accession,
        "cik": cik,
        "cell": f"filing:{accession}",
        "family": family,
        "detail": f"{accession}: {detail}",
        "sha": sha or None,
        "path": path or None,
        "hide": hide,
        "evidence": evidence,
    }


CHUNK = 100  # companies per committed batch: a stopped run keeps what it recorded
WORKERS = 8
BUDGET_SECONDS = 1200.0
TIMEOUT = "300s"


def not_classified(accession_column: str) -> str:
    """SQL predicate: the accession is not recorded as having nothing to ingest (needs ops.exception_queue)."""
    return (
        "not exists (select 1 from ops.exception_queue q"
        f" where q.idempotency_key = '{KEY_PREFIX}' || {accession_column})"
    )


def not_excluded(company_column: str, period_column: str) -> str:
    """SQL predicate: outside the company's 'exclude' history windows (needs core.company_history_source)."""
    return (
        "not exists (select 1 from core.company_history_source h"
        f" where h.company_id = {company_column} and h.relation = 'exclude'"
        f" and {period_column} between h.valid_from and h.valid_to)"
    )


def has_table(conn: Any, name: str) -> bool:
    return conn.execute("select to_regclass(%s)", (name,)).fetchone()[0] is not None


def recorded(conn: Any, accessions: list[str]) -> set[str]:
    """The accessions already recorded as having nothing to ingest."""
    if not accessions or not has_table(conn, "ops.exception_queue"):
        return set()
    keys = [KEY_PREFIX + a for a in accessions]
    rows = conn.execute(
        "select idempotency_key from ops.exception_queue where idempotency_key = any(%s)",
        (keys,),
    ).fetchall()
    return {r[0][len(KEY_PREFIX) :] for r in rows}


_EXPLAIN_BLOCKED = f"""
with annual as (
    select w.id, f.accession_number accession, f.form, f.filing_date,
           exists (select 1 from ops.exception_queue q
                   where q.idempotency_key = '{KEY_PREFIX}' || f.accession_number) no_xbrl
    from ops.work_item w
    join core.company c on c.cik = w.cik
    join core.filing f on f.company_id = c.id
         and f.form = any(%(forms)s) and f.period_of_report >= %(since)s::date
    where w.status = 'blocked_on_ingest' and not w.dry_run
), only_without_xbrl as (
    select id, string_agg(form || ' ' || accession || ' filed ' || filing_date, ', ' order by filing_date) filings
    from annual group by id having bool_and(no_xbrl)
)
update ops.work_item w set updated_at = now(), last_error =
    'every annual report filed so far has no XBRL (SEC isXBRL=0), so fsn.filing cannot hold one: ' || o.filings
    || '; evidence: ops.exception_queue {KEY_PREFIX}<accession>; waits for the first annual filed with XBRL'
from only_without_xbrl o
where w.id = o.id and w.last_error is distinct from
    'every annual report filed so far has no XBRL (SEC isXBRL=0), so fsn.filing cannot hold one: ' || o.filings
    || '; evidence: ops.exception_queue {KEY_PREFIX}<accession>; waits for the first annual filed with XBRL'
"""


def explain_blocked(conn: Any, *, forms: tuple[str, ...], since: str) -> int:
    """A company waiting in blocked_on_ingest whose every annual report was filed without XBRL (a new registrant's first
    10-K, 11 companies on 2026-12-26) says so on the item, naming the filings, instead of "no annual filing yet"."""
    if not has_table(conn, "ops.work_item") or not has_table(conn, "core.filing"):
        return 0
    return conn.execute(
        _EXPLAIN_BLOCKED, {"forms": list(forms), "since": since}
    ).rowcount


def xbrl_flags(payload: dict) -> dict[str, Any]:
    """accession -> SEC's isXBRL, for a base submissions file or a continuation page."""
    block = payload["filings"]["recent"] if "filings" in payload else payload
    return dict(zip(block.get("accessionNumber", []), block.get("isXBRL", [])))


def storage_loader() -> Callable[[str], dict]:
    from scrooner_pipeline.collector.storage import SupabaseStorageClient
    from scrooner_pipeline.normalizer.identity import _load_json

    client = SupabaseStorageClient()
    return lambda path: _load_json(client, path)


def classify(
    conn: Any,
    ciks: list[str],
    *,
    forms: tuple[str, ...],
    since: str,
    load: Callable[[str], dict] | None = None,
    write: bool = True,
    not_planned: dict[str, str] | None = None,
    budget_seconds: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Record why the companies' missing filings will not land, where they will not. `not_planned`: cik -> exclusion
    reason for companies the cohort never plans (classified in addition to `ciks`). Only filings no current-contract event
    has asked for and no earlier row already explains are looked at, so a payload is read once per filing, not once per
    plan run. Returns the counts and `held`: the companies not classified this run (time budget or unreadable payload),
    which the producers must not emit events for yet."""
    not_planned = not_planned or {}
    out: dict[str, Any] = {
        "no_xbrl": 0,
        "expected": 0,
        "not_planned": 0,
        "not_listed": 0,
        "held": set(),
    }
    if not has_table(conn, "raw.sec_submissions"):
        return out
    prev = conn.execute("select current_setting('statement_timeout')").fetchone()[0]
    conn.execute("select set_config('statement_timeout', %s, false)", (TIMEOUT,))
    try:
        asked = {
            r[0]
            for r in conn.execute(
                """select jsonb_array_elements_text(versions->'accessions') from ops.pipeline_event
                   where cause = 'new_filing' and versions->>'ingest' = %s and versions ? 'accessions'""",
                (str(INGEST_CONTRACT),),
            ).fetchall()
        }
        rows = conn.execute(
            f"""select c.cik, coalesce(s.cik, c.cik), f.accession_number
                from core.filing f join core.company c on c.id = f.company_id
                left join raw.sec_submissions s on s.id = f.raw_submission_id
                where c.cik = any(%s) and f.form = any(%s) and f.period_of_report >= %s
                  and not exists (select 1 from fsn.filing x where x.accession = f.accession_number)
                  and {not_classified("f.accession_number")}
                  and not exists (select 1 from ops.exception_queue q where q.idempotency_key =
                      case when c.cik = any(%s) then %s else %s end || f.accession_number)""",
            (
                sorted(set(ciks) | set(not_planned)),
                list(forms),
                since,
                sorted(not_planned),
                NOT_PLANNED_PREFIX,
                NOT_LISTED_PREFIX,
            ),
        ).fetchall()
        if write:
            conn.execute(_CLOSE_LANDED, (NOT_LISTED_FAMILY,))
        pending: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for cik, filer, accession in rows:
            if accession not in asked:
                pending[cik].append((filer, accession))
        if not pending:
            return out
        files: dict[str, list[tuple[str, str]]] = defaultdict(list)
        # the newest stored copy of every file (the recent file and each older page), whichever fetch stored it
        for filer, path, sha in conn.execute(
            """select distinct on (cik, regexp_replace(storage_path, '^.*/', '')) cik, storage_path, sha256
               from raw.sec_submissions where cik = any(%s)
               order by cik, regexp_replace(storage_path, '^.*/', ''), fetched_at desc""",
            (sorted({f for v in pending.values() for f, _ in v}),),
        ).fetchall():
            files[filer].append((path, sha))
    finally:
        conn.execute("select set_config('statement_timeout', %s, false)", (prev,))

    load = load or storage_loader()

    def read(cik: str) -> tuple[str, list[tuple] | None]:
        try:
            flags: dict[str, tuple[Any, str, str]] = {}
            for filer in {f for f, _ in pending[cik]}:
                for path, sha in files.get(filer, []):
                    for a, flag in xbrl_flags(load(path)).items():
                        flags[a] = (flag, path, sha)
            return cik, [(a, *flags.get(a, (None, "", ""))) for _, a in pending[cik]]
        except Exception as exc:  # noqa: BLE001  one unreadable payload must not stop the rest
            logger.warning("fsn_expectation.unreadable", cik=cik, error=repr(exc)[:200])
            return cik, None

    started = clock()
    todo = sorted(pending)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for i in range(0, len(todo), CHUNK):
            if clock() - started > budget_seconds:
                out["held"].update(todo[i:])
                break
            new_rows: list[dict] = []
            for cik, found in pool.map(read, todo[i : i + CHUNK]):
                if found is None:
                    out["held"].add(cik)
                    continue
                for accession, flag, path, sha in found:
                    if flag == 0:
                        out["no_xbrl"] += 1
                        new_rows.append(
                            _row(
                                cik,
                                accession,
                                KEY_PREFIX,
                                FAMILY,
                                "SEC lists the filing with isXBRL=0, there is no XBRL to ingest",
                                sha,
                                path,
                                HIDE_CLASS,
                                f"raw.sec_submissions {path} sha256 {sha}: isXBRL=0 for {accession}",
                            )
                        )
                    elif cik in not_planned:
                        out["not_planned"] += 1
                        new_rows.append(
                            _row(
                                cik,
                                accession,
                                NOT_PLANNED_PREFIX,
                                "ingest:company_not_planned",
                                f"the cohort never plans this company: {not_planned[cik]}",
                                sha,
                                path,
                                "company_not_planned",
                                f"universe_5000.csv: {not_planned[cik]}",
                            )
                        )
                    elif flag is None:
                        out["not_listed"] += 1
                        out["expected"] += 1
                        new_rows.append(
                            _row(
                                cik,
                                accession,
                                NOT_LISTED_PREFIX,
                                NOT_LISTED_FAMILY,
                                "no stored submissions payload lists this core.filing accession",
                                "",
                                "",
                            )
                        )
                    else:
                        out["expected"] += 1
            if write and new_rows:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(_INSERT, new_rows)
    logger.info(
        "fsn_expectation.classified",
        no_xbrl=out["no_xbrl"],
        expected=out["expected"],
        not_planned=out["not_planned"],
        not_listed=out["not_listed"],
        held=len(out["held"]),
    )
    return out
