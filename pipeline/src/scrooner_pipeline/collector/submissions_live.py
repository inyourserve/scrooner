"""Refetch one company's submissions from data.sec.gov when SEC's daily index lists a periodic report that the
stored payload lacks. The bulk submissions.zip (collector/submissions.py) can lag the live API: CIKs 0001113809 and
0000788329 stayed unnormalized because of it (2026-12-27).

Still the dumb Collector: the bytes are stored as published, hashed, one row per file, as a new version under a new
fetched_at; nothing is merged, repaired or mapped. A version is always complete (base file and every continuation
page it names), because the Normalizer reads the newest fetched_at only. A live payload that lacks the accession too
adds nothing and is not stored. Requests go through the shared SEC gate at 0.5 a second, at most
SEC_LIVE_REFETCH_MAX_REQUESTS (default 100) a run; a company whose pages do not fit is left for another run.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import date, datetime

import psycopg
import structlog

from scrooner_pipeline.collector.retry import finish_run, start_or_resume_run
from scrooner_pipeline.collector.storage import (
    SupabaseStorageClient,
    strip_bucket_prefix,
)
from scrooner_pipeline.common.nightly_switches import (
    STATUS_NULL_INGEST,
    reprocess_forms,
    switch_on,
)
from scrooner_pipeline.common.periodic_forms import periodic_gap_since
from scrooner_pipeline.common.sec_client import SECClient
from scrooner_pipeline.company_master.status import SELECTABLE_STATUSES

logger = structlog.get_logger()

LIVE_BASE = "https://data.sec.gov/submissions/"
REQUESTS_PER_SECOND = 0.5
DEFAULT_MAX_REQUESTS = 100
# companies looked at per run (each costs one storage read, no SEC request unless its payload lacks the filing)
MAX_CANDIDATES = 1000

# Only companies the nightly processes: a refetch for any other would store a version nobody reads, every night.
# Daily hash order, so one that can never be satisfied does not hold the front.
CANDIDATES_SQL = """
select d.cik, array_agg(d.accession_number)
from raw.sec_filing_documents d
join core.company c on c.cik = d.cik
where d.filing_date >= %(since)s
  and d.form = any(%(forms)s)
  and (c.status = any(%(selectable)s) or (c.status is null and %(null_status)s))
  and not exists (select 1 from core.filing f where f.accession_number = d.accession_number)
  and (%(ciks)s::text[] is null or d.cik = any(%(ciks)s::text[]))
group by d.cik
order by md5(d.cik || %(day)s)
limit %(limit)s
"""

STORED_BASE_SQL = """
select distinct on (cik) cik, storage_path
from raw.sec_submissions
where cik = any(%s) and storage_path like '%%/CIK' || cik || '.json'
order by cik, fetched_at desc
"""

INSERT_SQL = """
insert into raw.sec_submissions (cik, fetched_at, source_url, sha256, storage_path, http_status, run_id)
values (%s, %s, %s, %s, %s, %s, %s)
on conflict (storage_path) do nothing
"""


def _accessions(payload: bytes) -> set[str]:
    return set(json.loads(payload)["filings"]["recent"]["accessionNumber"])


def _fetch_complete(
    get: Callable[[str], bytes], cik: str, wanted: set[str], room: int
) -> tuple[list[tuple[str, str, bytes]], str]:
    """([(filename, url, bytes)], outcome). Empty list unless the live data adds a wanted filing."""
    name = f"CIK{cik}.json"
    base = get(LIVE_BASE + name)
    if not wanted & _accessions(base):
        return [], "live_also_lacks"
    pages = [f["name"] for f in json.loads(base)["filings"].get("files", [])]
    if len(pages) > room - 1:
        return [], "deferred_over_cap"
    files = [(name, LIVE_BASE + name, base)]
    files += [(page, LIVE_BASE + page, get(LIVE_BASE + page)) for page in pages]
    return files, "refetched"


def refetch_missing_submissions(
    conn: psycopg.Connection,
    only_ciks: set[str] | None = None,
    max_requests: int | None = None,
    today: date | None = None,
) -> dict:
    today = today or date.today()
    if max_requests is None:
        max_requests = int(
            os.environ.get("SEC_LIVE_REFETCH_MAX_REQUESTS", DEFAULT_MAX_REQUESTS)
        )
    stats = dict.fromkeys(
        (
            "candidates",
            "already_held",
            "refetched",
            "live_also_lacks",
            "deferred_over_cap",
            "not_tried",
            "requests",
            "errors",
        ),
        0,
    )
    candidates = conn.execute(
        CANDIDATES_SQL,
        {
            "since": periodic_gap_since(today),
            "forms": reprocess_forms(),
            "null_status": switch_on(STATUS_NULL_INGEST),
            "ciks": sorted(only_ciks) if only_ciks else None,
            "day": today.isoformat(),
            "selectable": list(SELECTABLE_STATUSES),
            "limit": MAX_CANDIDATES,
        },
    ).fetchall()
    stats["candidates"] = len(candidates)
    if not candidates:
        conn.commit()
        return stats
    stored = dict(
        conn.execute(STORED_BASE_SQL, ([c[0] for c in candidates],)).fetchall()
    )
    conn.commit()
    ctx = None
    with (
        SupabaseStorageClient() as storage,
        SECClient(max_per_second=REQUESTS_PER_SECOND) as sec,
    ):

        def get(url: str) -> bytes:
            # counted before the call: a failed request spends the cap too
            stats["requests"] += 1
            return sec.get(url).content

        for cik, accessions in candidates:
            wanted = set(accessions)
            try:
                if cik in stored:
                    wanted -= _accessions(
                        storage.download(strip_bucket_prefix(stored[cik]))
                    )
                    if not wanted:
                        stats["already_held"] += 1
                        continue
                if stats["requests"] >= max_requests:
                    stats["not_tried"] += 1
                    continue
                if ctx is None:
                    ctx = start_or_resume_run(
                        conn,
                        job="submissions_live",
                        force_fresh=True,
                        run_type="incremental",
                    )
                files, outcome = _fetch_complete(
                    get, cik, wanted, max_requests - stats["requests"]
                )
                stats[outcome] += 1
                if files:
                    _store(conn, storage, cik, ctx.fetched_at, ctx.run_id, files)
            except Exception as exc:  # noqa: BLE001 -- one company never stops the rest; recorded as a dead letter
                conn.rollback()
                stats["errors"] += 1
                logger.error(
                    "submissions_live.failed",
                    cik=cik,
                    error_type=type(exc).__name__,
                    error=str(exc)[:500],
                )
                conn.execute(
                    "insert into raw.collector_errors (run_id, cik, source, error_type, message) values (%s, %s, %s, %s, %s)",
                    (
                        ctx.run_id if ctx else None,
                        cik,
                        "submissions_live",
                        type(exc).__name__,
                        str(exc)[:2000],
                    ),
                )
                conn.commit()
    if ctx is not None:
        finish_run(conn, ctx.run_id, "succeeded", stats)
    logger.info("submissions_live.done", **stats)
    return stats


def _store(
    conn: psycopg.Connection,
    storage: SupabaseStorageClient,
    cik: str,
    fetched_at: datetime,
    run_id: int,
    files: list[tuple[str, str, bytes]],
) -> None:
    """All of one company's files, then their rows in one commit: a half-stored version is never visible."""
    rows = []
    for name, url, payload in files:
        path = storage.upload(
            f"sec/submissions/{cik}/{fetched_at.isoformat()}/{name}", payload
        )
        rows.append(
            (
                cik,
                fetched_at,
                url,
                hashlib.sha256(payload).hexdigest(),
                path,
                200,
                run_id,
            )
        )
    with conn.cursor() as cur:
        cur.executemany(INSERT_SQL, rows)
    conn.commit()
