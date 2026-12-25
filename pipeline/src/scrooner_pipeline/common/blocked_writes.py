"""Make a dropped analytics.canonical_fact write loud.

The owner guard (0119/0123) and the protected-cell guard (0113) RETURN NULL from a before-row trigger: the writer sees
no error, the old value stays, and only a row in a skip table says so. Every canonical_fact writer runs inside `guard()`
(or is decorated with `fail_on_blocked_writes`): after its commits it counts the skip rows logged under its own
application_name (db/connection.writer_name) since it started, and exits BLOCKED_EXIT if there are any. It sets no
writer flag and changes nothing that is written.

A rolled-back transaction rolls its skip rows back too, so plan and dry-run modes never trip this.

`python -m scrooner_pipeline.common.blocked_writes --hours 24` is the daily read-only alert over every writer
(.github/workflows/blocked-writes-alert.yml).
"""

from __future__ import annotations

import argparse
import functools
import sys
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import psycopg
import structlog
import typer

from scrooner_pipeline.db import connection

logger = structlog.get_logger()

SKIP_TABLES = (
    "analytics.owned_write_skipped",  # owner guard
    "analytics.slot_protected_write_skipped",  # protected-cell guard
)
BLOCKED_EXIT = 3

_GROUPS_SQL = """
select s.application_name, coalesce(cc.name, s.canonical_concept_id::text), s.operation, count(*),
       count(distinct s.company_id), (array_agg(distinct c.cik))[1:5], min(s.skipped_at), max(s.skipped_at)
from {table} s
left join analytics.canonical_concept cc on cc.id = s.canonical_concept_id
left join core.company c on c.id = s.company_id
where {where}
group by 1, 2, 3
order by 4 desc, 1, 2, 3
"""


def _existing(conn: psycopg.Connection) -> list[str]:
    """The skip tables this database has (a scratch or pre-0113 database has none)."""
    return [
        t
        for t in SKIP_TABLES
        if conn.execute("select to_regclass(%s)", (t,)).fetchone()[0] is not None
    ]


def mark(conn: psycopg.Connection) -> dict[str, int]:
    """The highest skip-row id of each table now: everything this process logs afterwards is above it."""
    return {
        t: conn.execute(f"select coalesce(max(id), 0) from {t}").fetchone()[0]
        for t in _existing(conn)
    }


def _groups(
    conn: psycopg.Connection, table: str, where: str, params: tuple
) -> list[dict[str, Any]]:
    keys = (
        "application_name",
        "concept",
        "operation",
        "rows",
        "companies",
        "sample_ciks",
        "first",
        "last",
    )
    rows = conn.execute(_GROUPS_SQL.format(table=table, where=where), params).fetchall()
    return [{"table": table, **dict(zip(keys, row))} for row in rows]


def own_rows(
    conn: psycopg.Connection, since: dict[str, int], name: str
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for table, last_id in since.items():
        found += _groups(
            conn, table, "s.id > %s and s.application_name = %s", (last_id, name)
        )
    return found


def recent_rows(conn: psycopg.Connection, hours: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for table in _existing(conn):
        found += _groups(
            conn, table, "s.skipped_at >= now() - make_interval(hours => %s)", (hours,)
        )
    return found


def describe(row: dict[str, Any]) -> str:
    return (
        f"{row['table']}: writer={row['application_name']} concept={row['concept']} {row['operation']} "
        f"rows={row['rows']} companies={row['companies']} ciks={','.join(str(c) for c in row['sample_ciks'] if c)} "
        f"first={row['first']:%Y-%m-%dT%H:%M:%S%z} last={row['last']:%Y-%m-%dT%H:%M:%S%z}"
    )


def _finished_cleanly(exc: BaseException) -> bool:
    """A command that ends by raising exit code 0 (typer.Exit, sys.exit(0)) succeeded."""
    if isinstance(exc, typer.Exit):
        return exc.exit_code == 0
    return isinstance(exc, SystemExit) and exc.code in (None, 0)


def _report(since: dict[str, int]) -> int:
    with connection.get_connection() as conn:
        found = own_rows(conn, since, connection.writer_name())
    for row in found:
        print(
            f"::error::blocked canonical_fact write: {describe(row)}", file=sys.stderr
        )
    return sum(row["rows"] for row in found)


@contextmanager
def guard() -> Iterator[None]:
    """Around a canonical_fact writer. SystemExit(BLOCKED_EXIT) when the writer finished but the database dropped some
    of its writes; a writer that failed on its own keeps its own error and the dropped rows are only printed."""
    with connection.get_connection() as conn:
        since = mark(conn)
    try:
        yield
    except BaseException as exc:
        if _finished_cleanly(exc):
            if _report(since):
                raise SystemExit(BLOCKED_EXIT) from exc
        else:
            try:
                _report(since)
            except Exception:
                logger.warning("blocked_writes.check_failed", exc_info=True)
        raise
    # not caught: a writer whose check cannot run is not known to have written, so it fails
    if _report(since):
        raise SystemExit(BLOCKED_EXIT)


def fail_on_blocked_writes(fn: Callable[..., Any]) -> Callable[..., Any]:
    """`guard()` as a decorator for a CLI command or a script's main (place it under `@app.command`)."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with guard():
            return fn(*args, **kwargs)

    wrapper.__blocked_writes_guard__ = True  # type: ignore[attr-defined]
    return wrapper


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Fail on any canonical_fact write dropped in the last N hours (read-only)."
    )
    ap.add_argument("--hours", type=int, default=24)
    args = ap.parse_args(argv)
    with connection.get_connection() as conn:
        conn.read_only = True
        conn.execute("set statement_timeout = '120s'")
        tables = _existing(conn)
        if len(tables) != len(
            SKIP_TABLES
        ):  # an alert that cannot see a table must not report "no drops"
            print(f"::error::skip table missing: found {tables}", file=sys.stderr)
            return 1
        found = recent_rows(conn, args.hours)
    if not found:
        print(
            f"blocked_writes: no skipped canonical_fact write in the last {args.hours}h"
        )
        return 0
    for row in found:
        print(f"::error::blocked canonical_fact write: {describe(row)}")
    print(
        f"blocked_writes: {sum(r['rows'] for r in found)} skipped writes in the last {args.hours}h",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
