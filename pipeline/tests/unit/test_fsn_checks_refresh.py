"""fsn_store.checks.refresh_company: stored fsn.filing_check rows from an older checker are replaced when the current
checker's verdicts (or calc children) differ, and a filing whose verdicts match is never written (idempotent)."""

from datetime import date
from decimal import Decimal

from scrooner_pipeline.fsn_store import checks


FILINGS = [(1, "a-1", "2024q1", "sha1"), (2, "a-2", "2024q1", "sha2")]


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
            self.rows = sorted(
                {(r[0], r[-1].get("stamp")) for r in self.conn.stored}, key=str
            )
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
    return checks.check_stamp(*FILINGS[fid - 1][1:])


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


def test_each_staleness_reason_rechecks_only_that_filing(monkeypatch):
    other = [_current()[1]]
    unstamped = [(1, "CF", D, 4, "cf_parts_eq_change", True, {}), *other]
    reloaded = [(1, "a-1", "2024q2", "new-sha"), FILINGS[1]]
    for stored, filings in (
        (other, FILINGS),  # no check row
        (unstamped, FILINGS),  # written before stamps
        (_current(), reloaded),  # the FSN extract is newer than the check
    ):
        conn, checked, got = _refresh(monkeypatch, stored, filings)
        assert checked == [1] and conn.deleted == [1] and got["filings_stale"] == 1
        assert {r[-1].split('"stamp": "')[1][:16] for r in conn.inserted} == {
            checks.check_stamp(*filings[0][1:])
        }


def test_a_new_checker_version_makes_every_filing_stale(monkeypatch):
    stored = _current()
    monkeypatch.setattr(checks, "checker_version", lambda: "newer")
    conn, checked, got = _refresh(monkeypatch, stored)
    assert checked == [1, 2] and got["filings_stale"] == 2


def test_a_new_correction_row_makes_its_filing_stale(monkeypatch):
    stored = _current()

    class _Fix:
        def as_detail(self):
            return {"tag": "X"}

    monkeypatch.setattr(
        checks.fxe, "for_accession", lambda acc: [_Fix()] if acc == "a-2" else []
    )
    _, checked, _ = _refresh(monkeypatch, stored)
    assert checked == [2]


def test_each_part_of_the_extract_is_in_the_stamp(monkeypatch):
    base = checks.check_stamp("a-1", "2024q1", "sha1")
    assert checks.check_stamp("a-1", "2024q2", "sha1") != base
    assert checks.check_stamp("a-1", "2024q1", "other") != base

    class _Fact:
        def as_detail(self):
            return {"tag": "Y"}

    monkeypatch.setattr(checks.fdf, "for_accession", lambda acc: [_Fact()])
    assert checks.check_stamp("a-1", "2024q1", "sha1") != base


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
    assert [r[-1].split('"stamp": "')[1][:16] for r in conn.inserted] == [_stamp(1)]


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
