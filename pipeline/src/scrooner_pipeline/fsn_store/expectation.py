"""Which core.filing periodic filings fsn.filing is expected to hold (PIPELINE.md stage 1).

SEC's own submissions payload carries `isXBRL` per filing. A filing with isXBRL=0 has no XBRL files at all, so no FSN set
and no EDGAR build can ever produce it: expecting it kept 5,754 of 5,845 "missing" filings open (2026-12-26). `classify`
records each as a CLOSED ops.exception_queue row with its evidence (the raw.sec_submissions file and its sha256), and every
expectation (orchestrator producers, the nightly's candidates, stage 1's done check, the freshness count) leaves those out.
A filing whose flag is 1 or unknown stays expected. Costs no SEC request: it reads the payloads already stored.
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
    budget_seconds: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Record the companies' missing filings that have no XBRL. Only filings no current-contract event has asked for are
    looked at, so a payload is read once per filing, not once per plan run. Returns the counts and `held`: the companies
    not classified this run (time budget or unreadable payload), which the producers must not emit events for yet."""
    out: dict[str, Any] = {"no_xbrl": 0, "expected": 0, "held": set()}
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
                  and {not_classified("f.accession_number")}""",
            (sorted(ciks), list(forms), since),
        ).fetchall()
        pending: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for cik, filer, accession in rows:
            if accession not in asked:
                pending[cik].append((filer, accession))
        if not pending:
            return out
        files: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for filer, path, sha in conn.execute(
            """select s.cik, s.storage_path, s.sha256 from raw.sec_submissions s
               join (select cik, max(fetched_at) fetched_at from raw.sec_submissions
                     where cik = any(%s) group by cik) m using (cik, fetched_at)""",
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
            new_rows: list[tuple] = []
            for cik, found in pool.map(read, todo[i : i + CHUNK]):
                if found is None:
                    out["held"].add(cik)
                    continue
                for accession, flag, path, sha in found:
                    if flag != 0:
                        out["expected"] += 1
                        continue
                    new_rows.append(
                        (
                            KEY_PREFIX + accession,
                            cik,
                            f"filing:{accession}",
                            FAMILY,
                            f"{accession}: SEC lists the filing with isXBRL=0, there is no XBRL to ingest",
                            sha,
                            path,
                            f"raw.sec_submissions {path} sha256 {sha}: isXBRL=0 for {accession}",
                        )
                    )
            out["no_xbrl"] += len(new_rows)
            if write and new_rows:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(
                            """insert into ops.exception_queue
                                 (idempotency_key, kind, cik, cell_key, root_cause_family, owner_lane, detail,
                                  source_sha, source_path, closed_at, closed_by, close_hide_class, close_evidence)
                               values (%s, 'DEAD_LETTER', %s, %s, %s, 'data_engineer', %s, %s, %s,
                                       now(), 'fsn_store.expectation', '"""
                            + HIDE_CLASS
                            + """', %s)
                               on conflict (idempotency_key) do nothing""",
                            new_rows,
                        )
    logger.info(
        "fsn_expectation.classified",
        no_xbrl=out["no_xbrl"],
        expected=out["expected"],
        held=len(out["held"]),
    )
    return out
