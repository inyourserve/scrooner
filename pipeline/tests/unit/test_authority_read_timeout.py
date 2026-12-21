"""The resolver's authority read (decision 12: mapper/cell_rules via structural_direct.apply_authoritative_copy) must not run under
the certificate source's 15s per-read cap, and the source must not leave the caller's connection at that cap.

2026-12-06 exception queue: no top-110 company had a canonical_fact write since 2026-11-30. tagmap-plan reads every served cell's
restate keys in ONE batch per company (PSX: 594 keys, ~25s on the shared pooler even after 965459843 made RESTATE_PRINTS_SQL
per-period); at 15s it raised QueryCanceled and the whole company's transaction rolled back (the flow logged ': ERROR', exit 0).
SqlFactSource also left the session at 15s, so a resolver connection's later statements and companies ran under it."""

from __future__ import annotations

from scrooner_pipeline.certification import display_cert as dc


class _Cur:
    def __init__(self, log: list, prev: str):
        self.log, self.prev, self.last = log, prev, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.log.append((sql, params))
        self.last = sql

    def fetchone(self):
        assert "current_setting('statement_timeout')" in self.last
        return (self.prev,)

    def fetchall(self):
        return [("row",)]


class _Conn:
    def __init__(self, prev: str):
        self.log: list = []
        self.prev = prev

    def cursor(self):
        return _Cur(self.log, self.prev)


def test_source_read_restores_the_callers_statement_timeout():
    conn = _Conn("900s")
    rows = dc.SqlFactSource(conn, timeout_ms=15000)._q("select 1", {})
    assert rows == [("row",)]
    sqls = [s for s, _ in conn.log]
    assert "set statement_timeout = 15000" in sqls
    assert sqls.index("set statement_timeout = 15000") < sqls.index("select 1")
    last_sql, last_params = conn.log[-1]
    assert "set_config('statement_timeout'" in last_sql and last_params == ("900s",)


def test_resolver_authority_read_is_not_capped_at_the_certificate_source_default(
    monkeypatch,
):
    """structural_direct.apply_authoritative_copy reads every served cell of a company in one batch: it runs under
    cell_rules.AUTHORITY_READ_TIMEOUT_MS, not SqlFactSource's 15s default that cancelled large companies' resolves."""
    from scrooner_pipeline.mapper import cell_rules as cr
    from scrooner_pipeline.mapper import structural_direct as sd

    seen = {}

    def fake(cells, source):
        seen["timeout"] = source.timeout_ms
        seen["cells"] = list(cells)
        return {}

    monkeypatch.setattr(cr, "authoritative_copies", fake)
    key = (
        "revenue",
        "2024",
        "2024-12-31",
        4,
        "0000000000-25-000001",
        [("Revenues", "", 1)],
        1,
    )
    sd.apply_authoritative_copy(
        object(), [{"_restate": key}, {"_restate": None}], {}, {}
    )
    assert seen["cells"] == [key]
    assert seen["timeout"] == cr.AUTHORITY_READ_TIMEOUT_MS
    assert seen["timeout"] > dc.SqlFactSource(object()).timeout_ms
