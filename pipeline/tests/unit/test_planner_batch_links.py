"""The planner writes its (work item, event) links in batched statements, not one round trip per link. No database."""

import contextlib

from scrooner_pipeline.orchestrator import planner


class Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class Conn:
    """Answers _plan_one for a company that already has a queued item (id = its cik), so every event merges."""

    def __init__(self):
        self.links: list[list[tuple[int, int]]] = []  # one entry per link statement
        self.sql: list[str] = []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if "insert into ops.work_item_event" in sql:
            assert "on conflict do nothing" in sql
            a, b = params
            self.links.append(list(zip(a, b)) if isinstance(a, list) else [(a, b)])
        if "from ops.work_item\n" in sql:
            return Result((int(params[0]), 3, ["rule_version"], {}, "pending"))
        return Result((1,))


def test_a_chunk_writes_its_links_in_pages_after_the_planning(monkeypatch):
    monkeypatch.delenv("REPROVE_HOLD", raising=False)
    monkeypatch.setattr(planner, "_has_fsn", lambda conn, cik: True)
    ciks = [str(i) for i in range(1, 1202)]

    class Usage:
        def companies(self, rule_id):
            return ciks

    conn, report = Conn(), planner.PlanReport()
    planner._plan_chunk(
        conn,
        [(7, "*", "rule_version", {"rule": "r", "from_stage": 3}, "t")],
        Usage(),
        None,
        False,
        report,
        set(),
    )
    assert report.merged == 1
    assert [len(page) for page in conn.links] == [1000, 201]
    assert sorted(sum(conn.links, [])) == sorted((int(c), 7) for c in ciks)
    # after the last company is planned, still inside the chunk's transaction
    assert all("work_item_event" in s for s in conn.sql[-2:])


def test_no_link_statement_when_nothing_was_planned():
    conn = Conn()
    planner._write_links(conn, [])
    assert conn.sql == []
