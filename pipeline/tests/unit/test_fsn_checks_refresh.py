"""fsn_store.checks.refresh_company: stored fsn.filing_check rows from an older checker are replaced when the current
checker's verdicts (or calc children) differ, and a filing whose verdicts match is never written (idempotent)."""

from datetime import date
from decimal import Decimal

from scrooner_pipeline.fsn_store import checks


class _Cur:
    def __init__(self, conn):
        self.conn, self.rows = conn, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if sql.startswith("delete"):
            self.conn.deleted.append(params[0])
        elif sql.startswith("select id from fsn.filing"):
            self.rows = [(1,), (2,)]
        elif "from fsn.filing_check" in sql:
            self.rows = self.conn.stored

    def executemany(self, sql, rows):
        self.conn.inserted.extend(rows)

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, stored):
        self.stored, self.deleted, self.inserted = stored, [], []

    def cursor(self):
        return _Cur(self)


D = date(2023, 12, 31)


def _fresh(fid):
    # the current checker: filing 1's cf column now passes through the filer's calc tree; filing 2 unchanged
    row = (
        fid,
        "CF",
        D,
        4,
        "cf_parts_eq_change",
        True,
        Decimal(1),
        Decimal(1),
        Decimal(0),
        {"form": "calc_tree"},
    )
    return [row], {}


def test_refresh_replaces_only_changed_filings(monkeypatch):
    monkeypatch.setattr(checks, "filing_check_rows", lambda conn, fid: _fresh(fid))
    stored = [
        (
            1,
            "CF",
            D,
            4,
            "cf_parts_eq_change",
            False,
            {"change_tag": "X", "fx_included": False},
        ),
        (2, "CF", D, 4, "cf_parts_eq_change", True, {"form": "calc_tree"}),
    ]
    dry = checks.refresh_company(_Conn(stored), 7)
    assert dry["filings_changed"] == 1 and dry["fail_to_ok:cf_parts_eq_change"] == 1
    conn = _Conn(stored)
    got = checks.refresh_company(conn, 7, apply=True)
    assert got == dry
    assert conn.deleted == [1] and [r[0] for r in conn.inserted] == [1]


def test_dry_run_writes_nothing(monkeypatch):
    monkeypatch.setattr(checks, "filing_check_rows", lambda conn, fid: _fresh(fid))
    conn = _Conn([(1, "CF", D, 4, "cf_parts_eq_change", False, {})])
    checks.refresh_company(conn, 7)
    assert conn.deleted == [] and conn.inserted == []
