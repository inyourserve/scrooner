import os
import re
import sys
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import psycopg
import structlog

from scrooner_pipeline.common.config import settings
from scrooner_pipeline.db.client import open_connection

logger = structlog.get_logger()

# Postgres truncates application_name to NAMEDATALEN - 1
APPLICATION_NAME_LIMIT = 63
_COMMAND_RE = re.compile(r"[a-z][a-z0-9_-]*")
# This process's own id in writer_name(). Not the pid: two matrix jobs of one GitHub run are separate runners and can
# hold the same pid, and would then count each other's skip rows.
RUN_TOKEN = uuid.uuid4().hex[:12]


def writer_name() -> str:
    """This process's name in pg_stat_activity and in the skip tables (analytics.owned_write_skipped,
    slot_protected_write_skipped): `<program>[:<subcommand>]@<GitHub run id>.<RUN_TOKEN>`, or SCROONER_WRITER_NAME in place of
    the program part (inline workflow scripts, where argv names nothing)."""
    base = os.environ.get("SCROONER_WRITER_NAME", "").strip()
    if not base:
        argv = sys.argv or [""]
        stem = os.path.splitext(os.path.basename(argv[0]))[0]
        base = "python-inline" if stem in ("", "-", "-c") else stem
        if len(argv) > 1 and _COMMAND_RE.fullmatch(argv[1]):
            base = f"{base}:{argv[1]}"
    run = os.environ.get("GITHUB_RUN_ID", "")
    suffix = f"@{run}.{RUN_TOKEN}" if run else f"@{RUN_TOKEN}"
    return base[: APPLICATION_NAME_LIMIT - len(suffix)] + suffix


def name_session(conn: psycopg.Connection) -> psycopg.Connection:
    """Set application_name in-session. The pooler replaces the startup parameter with its own ('Supavisor'), so a
    connect() keyword or PGAPPNAME never reaches the server. Committed at once, like apply_session_timeout."""
    conn.execute("select set_config('application_name', %s, false)", (writer_name(),))
    if not conn.autocommit:
        conn.commit()
    return conn


def connect(url: str | None = None, **kwargs: Any) -> psycopg.Connection:
    """open_connection (keepalives, client deadline) with the session named. Every connection that may write analytics.canonical_fact comes from
    here or from get_connection()."""
    return name_session(open_connection(url or settings.database_url, **kwargs))


def apply_session_timeout(conn: psycopg.Connection) -> psycopg.Connection:
    """Issue the caller's PGOPTIONS statement_timeout in-session. The pooler drops PGOPTIONS startup parameters, so a
    program the orchestrator started with `-c statement_timeout=900000` really ran under the pooler's 2 minutes. Committed
    at once (a later rollback must not undo it). No statement_timeout in PGOPTIONS: nothing is sent."""
    found = re.findall(r"statement_timeout=(\w+)", os.environ.get("PGOPTIONS", ""))
    if found:
        conn.execute("select set_config('statement_timeout', %s, false)", (found[-1],))
        if not conn.autocommit:
            conn.commit()
    return conn


@contextmanager
def get_connection() -> Iterator[psycopg.Connection]:
    with open_connection(settings.database_url) as conn:
        yield apply_session_timeout(name_session(conn))


def run_tolerating_exit_commit_failure(
    stage: str, fn: Callable[[psycopg.Connection], Any], *, default: Any = None
) -> Any:
    """Runs `fn(conn)` inside a fresh `get_connection()`, tolerating the
    connection having gone dead by the time the `with` block's own
    implicit commit/close runs -- AFTER `fn` already completed and
    returned successfully.

    This matters for any CLI command whose `fn` is a long-running batch
    that loops over many companies, each committing through its OWN
    separate connection (see e.g. ownership/insider.py's
    `_run_company_with_timeout`) -- the outer connection this function
    opens sits idle for the entire run, and a Supabase pooler can drop an
    idle connection over a multi-hour job. Without this, psycopg's
    implicit commit-on-exit raises `OperationalError` well after the real
    work already finished cleanly, making a fully-successful run report
    as a crash. Found live 2026-09-16 in ownership/beneficial_ownership.py
    and mapper/concept_fallback.py's CLI wrappers, fixed there by hand
    first; centralized here so a third (or later) long-running command
    gets the same guarantee from one call instead of a third copy of the
    same six lines.

    Returns whatever `fn` returned, or `default` if the connection died
    before `fn` ever got a chance to run.
    """
    result = default
    try:
        with get_connection() as conn:
            result = fn(conn)
    except psycopg.OperationalError:
        logger.warning(f"{stage}.exit_commit_failed", result=result)
    return result


def run_write_with_reconnect(
    conn: psycopg.Connection,
    write: Callable[[psycopg.Connection], Any],
    *,
    stage: str,
    attempts: int = 3,
) -> Any:
    """Runs `write(conn)`, retrying on a FRESH connection if the pooler drops
    the original mid-write.

    For the "compute for minutes, then write everything in one transaction"
    shape: the connection sits idle (or reading) through the computation, and
    by the time the bulk `executemany` runs the pooler has killed it
    ("SSL SYSCALL error: Connection timed out"). Found live 2026-10-09 in
    three nightly jobs at once -- the screener snapshot build, the time-series
    check and the plausibility check -- each of which failed the whole job.

    `write` MUST be safe to repeat: one transaction that clears what it is
    about to insert (all three are delete-then-insert), so a half-finished
    attempt can neither double-write nor leave a partial result behind.
    The caller's connection is used for the first attempt and never closed
    here; connections this function opens are always closed.
    """
    attempt_conn = conn
    for attempt in range(1, attempts + 1):
        try:
            return write(attempt_conn)
        except psycopg.OperationalError as exc:
            logger.warning(
                f"{stage}.write_retry",
                attempt=attempt,
                of=attempts,
                error=str(exc)[:200],
            )
            if attempt == attempts:
                raise
        finally:
            if attempt_conn is not conn:
                try:
                    attempt_conn.close()
                except Exception:
                    pass
        attempt_conn = apply_session_timeout(connect())
    raise AssertionError("unreachable")  # pragma: no cover
