"""fsn_store.checks.refresh_company: stored fsn.filing_check rows from an older checker are replaced when the current
checker's verdicts (or calc children) differ, and a filing whose verdicts match is never written (idempotent)."""

import json
from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.fsn_store import checks


FILINGS = [(1, "a-1"), (2, "a-2")]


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
        elif sql.startswith("select id, accession") and "where id = %s" in sql:
            self.rows = [f for f in self.conn.filings if f[0] == params[0]]
        elif sql.startswith("select id, accession"):
            self.rows = self.conn.filings
        elif sql.startswith("select c.filing_id, c.detail"):
            self.rows = [(r[0], r[-1].get("stamp")) for r in self.conn.stored]
        elif sql.startswith("select distinct detail"):
            self.rows = [
                (r[-1].get("stamp"),) for r in self.conn.stored if r[0] == params[0]
            ]
        elif "from fsn.line" in sql:
            self.rows = [(f,) for f in params[0] if f in self.conn.printed]
        elif "from fsn.filing_check" in sql:
            self.rows = [r for r in self.conn.stored if r[0] in params[0]]
        else:
            raise AssertionError(f"unexpected statement: {sql}")

    def executemany(self, sql, rows):
        self.conn.inserted.extend(rows)

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, stored, filings=FILINGS):
        self.stored, self.deleted, self.inserted = stored, [], []
        self.filings = filings
        self.printed = {f[0] for f in filings}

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


def _stamp(fid):
    return checks.check_stamp(FILINGS[fid - 1][1])


def test_refresh_replaces_stale_filings_and_reports_changed_verdicts(monkeypatch):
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
        (2, "CF", D, 4, "cf_parts_eq_change", True, {"stamp": _stamp(2)}),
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


def _current():
    return [
        (fid, "CF", D, 4, "cf_parts_eq_change", True, {"stamp": _stamp(fid)})
        for fid in (1, 2)
    ]


def _refresh(monkeypatch, stored, filings=FILINGS):
    checked = []
    monkeypatch.setattr(
        checks,
        "filing_check_rows",
        lambda conn, fid: checked.append(fid) or _fresh(fid),
    )
    conn = _Conn(stored, filings)
    got = checks.refresh_company(conn, 7, apply=True)
    return conn, checked, got


def test_a_company_with_fresh_checks_is_not_checked_or_written(monkeypatch):
    conn, checked, got = _refresh(monkeypatch, _current())
    assert checked == [] and conn.deleted == [] and conn.inserted == []
    assert got == {"filings": 2, "filings_stale": 0}


def _held(fid, **stamp):
    return (fid, "CF", D, 4, "cf_parts_eq_change", True, {"stamp": _stamp(fid) | stamp})


def _register(monkeypatch, accession="a-1"):
    class _Fix:
        def as_detail(self):
            return {"tag": "X"}

    monkeypatch.setattr(
        checks.fxe, "for_accession", lambda acc: [_Fix()] if acc == accession else []
    )


def _written(conn):
    return [json.loads(r[-1])["stamp"] for r in conn.inserted]


@pytest.mark.parametrize(
    "first",
    [
        None,  # no check row
        {},  # written before stamps
        {"stamp": "0123456789abcdef"},  # the hash stamp of 2026-12-26
        {"stamp": {"v": 0}},  # an older checker
        {"stamp": {"v": 1, "dirty": True}},  # values added since (dim_note)
    ],
)
def test_each_older_state_rechecks_only_that_filing(monkeypatch, first):
    stored = [_held(2)]
    if first is not None:
        detail = dict(first)
        if isinstance(detail.get("stamp"), dict):
            detail["stamp"] = _stamp(1) | detail["stamp"]
        stored.append((1, "CF", D, 4, "cf_parts_eq_change", True, detail))
    conn, checked, got = _refresh(monkeypatch, stored)
    assert checked == [1] and conn.deleted == [1] and got["filings_stale"] == 1
    assert _written(conn) == [_stamp(1)]


def test_a_checker_bump_makes_every_filing_stale(monkeypatch):
    stored = _current()
    monkeypatch.setattr(checks.checks_version, "CHECKER_VERSION", 2)
    _, checked, got = _refresh(monkeypatch, stored)
    assert checked == [1, 2] and got["filings_stale"] == 2


def test_a_register_bump_rechecks_only_the_filings_whose_rows_changed(monkeypatch):
    stored = _current()
    monkeypatch.setattr(checks.checks_version, "REGISTER_VERSION", 2)
    _, checked, _ = _refresh(monkeypatch, stored)
    assert checked == []
    _register(monkeypatch, "a-2")
    _, checked, _ = _refresh(monkeypatch, stored)
    assert checked == [2]


@pytest.mark.parametrize(
    "newer",
    [
        {"v": 2},  # a newer checker
        {"r": 2, "fix": "other"},  # a newer register
        {"v": 2, "dirty": True},
        {"v": 0, "r": 2},  # newer in either number
    ],
)
@pytest.mark.parametrize("full", [False, True])
def test_an_older_checker_never_overwrites_a_newer_row(monkeypatch, newer, full):
    stored = [_held(1, **newer), _held(2)]
    checked = []
    monkeypatch.setattr(
        checks,
        "filing_check_rows",
        lambda conn, fid: checked.append(fid) or _fresh(fid),
    )
    conn = _Conn(stored)
    got = checks.refresh_company(conn, 7, apply=True, full=full)
    assert 1 not in checked and 1 not in conn.deleted and got["filings_newer"] == 1
    # the FSN load path writes through the same guard
    checks.check_filing(conn, 1)
    assert 1 not in conn.deleted and 1 not in [r[0] for r in conn.inserted]


def test_a_register_row_cannot_be_rolled_back_by_an_older_register(monkeypatch):
    _register(monkeypatch)
    newer = [_held(1, r=2, fix="with-one-more-row"), _held(2)]
    conn, checked, _ = _refresh(monkeypatch, newer)
    assert checked == [] and conn.deleted == []


def test_the_same_register_version_with_other_rows_is_not_older(monkeypatch):
    # an edit without a REGISTER_VERSION bump gives no order between the two, so neither run replaces the other's row
    stored = [_held(1, fix="other"), _held(2)]
    _, checked, got = _refresh(monkeypatch, stored)
    assert checked == [] and got == {"filings": 2, "filings_stale": 0}


def test_full_rechecks_fresh_filings(monkeypatch):
    checked = []
    monkeypatch.setattr(
        checks,
        "filing_check_rows",
        lambda conn, fid: checked.append(fid) or _fresh(fid),
    )
    got = checks.refresh_company(_Conn(_current()), 7, full=True)
    assert checked == [1, 2] and got["filings_stale"] == 2


def test_the_fsn_load_stamps_its_rows(monkeypatch):
    monkeypatch.setattr(checks, "filing_check_rows", lambda conn, fid: _fresh(fid))
    conn = _Conn([])
    checks.check_filing(conn, 1)
    assert _written(conn) == [_stamp(1)]


def test_a_filing_with_no_statement_line_and_no_row_is_not_rechecked(monkeypatch):
    checked = []
    monkeypatch.setattr(
        checks,
        "filing_check_rows",
        lambda conn, fid: checked.append(fid) or _fresh(fid),
    )
    conn = _Conn([_current()[1]])
    conn.printed = set()  # filing 1 is a Part III amendment
    got = checks.refresh_company(conn, 7, apply=True)
    assert checked == [] and got == {"filings": 2, "filings_stale": 0}
    checks.refresh_company(conn, 7, apply=True, full=True)
    assert checked == [1, 2]


def test_old_rows_of_a_filing_with_no_statement_line_are_still_replaced(monkeypatch):
    monkeypatch.setattr(checks, "filing_check_rows", lambda conn, fid: ([], {}))
    conn = _Conn([(1, "CF", D, 4, "cf_parts_eq_change", True, {})])
    conn.printed = set()  # filing 2 has neither rows nor lines
    got = checks.refresh_company(conn, 7, apply=True)
    assert got["filings_stale"] == 1 and conn.deleted == [1]


def test_the_cli_refreshes_every_company_and_lists_only_the_successful_ones(
    monkeypatch, tmp_path
):
    class _Db(_Conn):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            return self

        def commit(self):
            pass

    def refresh(conn, cid, **kw):
        if cid == 2:
            raise RuntimeError("statement timeout")
        return {"filings": 0}

    monkeypatch.setenv("DATABASE_URL", "x")
    monkeypatch.setattr(checks.psycopg, "connect", lambda dsn: _Db([]))
    monkeypatch.setattr(checks, "refresh_company", refresh)
    out = tmp_path / "ok.txt"
    assert checks.main(["--company-ids", "1,2,3", "--apply", "--ok-out", str(out)]) == 1
    assert out.read_text().split() == ["1", "3"]
    assert checks.main(["--company-ids", "1,3"]) == 0
