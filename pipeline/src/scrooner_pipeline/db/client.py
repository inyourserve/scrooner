"""Transport limits of every pipeline connection, in one place (no settings import: the orchestrator's plan job uses it too).

TCP keepalives notice a dead socket. They do not notice a server that is gone behind a pooler that still answers: after the
2026-12-25 22:56Z restart two jobs waited on such a connection until their job timeout (over 20 and 60 minutes). So a
connection also has a client-side deadline per operation (one statement, fetch or COPY chunk): past it the wait raises
ClientDeadlineExceeded and the connection is closed. It is an OperationalError, so reconnect paths treat it as a drop."""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg

# libpq TCP keepalive + user timeout, added to every pipeline connection (2026-10-02). Without them a connection the
# Supabase pooler drops silently leaves the client blocked in recv() forever: a calculate-fcf-growth run sat 29 hours with no
# query in pg_stat_activity, and earlier runs hung 4+ hours the same way. With these, a dead socket raises OperationalError
# within ~2 minutes, which the batch loops' safe_rollback() then turns into a reconnect. Explicit values already in
# DATABASE_URL win.
CONNECTION_KEEPALIVE_PARAMS = {
    "keepalives": "1",
    "keepalives_idle": "60",
    "keepalives_interval": "15",
    "keepalives_count": "4",
    "tcp_user_timeout": "120000",
}
# above the longest statement_timeout a job sets (30 min: normalizer/derived.py, mapper/coverage_matrix.py), so the server
# cancels a slow statement first and only a connection with no server behind it reaches this
CLIENT_DEADLINE_S = 2100
DEADLINE_ENV = "SCROONER_DB_CLIENT_DEADLINE_S"


def with_keepalives(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql"):
        return url
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in CONNECTION_KEEPALIVE_PARAMS.items():
        query.setdefault(key, value)
    return urlunsplit(parts._replace(query=urlencode(query)))


class ClientDeadlineExceeded(psycopg.OperationalError):
    """No answer from the server within the client deadline; the connection is closed."""


def _bounded(gen, seconds: float):
    """psycopg's I/O generator, unchanged while the socket has something; a silent wait past `seconds` raises."""
    end = time.monotonic() + seconds
    try:
        want = next(gen)
        while True:
            ready = yield want
            if not ready and time.monotonic() >= end:
                raise ClientDeadlineExceeded(
                    f"no answer from the database within {seconds:g}s; connection closed"
                )
            want = gen.send(ready)
    except StopIteration as done:
        return done.value


class DeadlineConnection(psycopg.Connection):
    client_deadline_s: float = CLIENT_DEADLINE_S

    def wait(self, gen, *args: Any, **kwargs: Any):
        try:
            return super().wait(_bounded(gen, self.client_deadline_s), *args, **kwargs)
        except ClientDeadlineExceeded:
            self.close()  # the statement is still "in flight": nothing else can run on this connection
            raise


def open_connection(
    url: str, *, deadline_s: float | None = None, **kwargs: Any
) -> DeadlineConnection:
    """psycopg.connect with keepalives and the client deadline (argument, else SCROONER_DB_CLIENT_DEADLINE_S, else
    CLIENT_DEADLINE_S)."""
    conn = DeadlineConnection.connect(with_keepalives(url), **kwargs)
    conn.client_deadline_s = deadline_s or float(
        os.environ.get(DEADLINE_ENV) or CLIENT_DEADLINE_S
    )
    return conn
