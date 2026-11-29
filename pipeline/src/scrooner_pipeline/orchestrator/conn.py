"""A connection that survives the pooler dropping it (SSL drop on an idle or long read, overnight 2026-11-29).

A worker holds one autocommit connection while a stage subprocess runs for minutes; the pooler may close it meanwhile.
Every call pings first and reopens a dead connection (a new connection with the same statement_timeout), so a drop costs
one reconnect, never a failed checkpoint. Only the methods the orchestrator uses are proxied."""

from __future__ import annotations

from collections.abc import Callable

import psycopg


class ReconnectingConnection:
    def __init__(self, factory: Callable[[], psycopg.Connection]):
        self.factory = factory
        self._c = factory()
        self.reconnects = 0

    @property
    def autocommit(self) -> bool:
        return self._c.autocommit

    def _live(self) -> psycopg.Connection:
        if not self._c.closed and not self._c.broken:
            try:
                self._c.execute("select 1")
                return self._c
            except psycopg.OperationalError:
                pass
        try:
            self._c.close()
        except Exception:  # noqa: BLE001
            pass
        self._c = self.factory()
        self.reconnects += 1
        return self._c

    def execute(self, *a, **k):
        return self._live().execute(*a, **k)

    def transaction(self, *a, **k):
        return self._live().transaction(*a, **k)

    def cursor(self, *a, **k):
        return self._live().cursor(*a, **k)

    def commit(self):
        return self._c.commit()

    def rollback(self):
        return self._c.rollback()

    def close(self):
        self._c.close()
