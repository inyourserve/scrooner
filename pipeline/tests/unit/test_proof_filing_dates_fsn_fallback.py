"""proof.runner._filing_dates: a filing core.filing lacks (a successor's predecessor-CIK filing) takes its date from
fsn.filing, so its cells get a structure instead of "no FSN structure for the shown accession" (APO, BG, CI, PSKY)."""

from datetime import date

from scrooner_pipeline.proof.runner import _filing_dates


class _Cur:
    def __init__(self, tables):
        self.tables, self.rows = tables, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        src = self.tables["fsn"] if "fsn.filing" in sql else self.tables["core"]
        self.rows = [(a, d) for a, d in src.items() if a in params[0]]

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, core, fsn):
        self.tables = {"core": core, "fsn": fsn}

    def cursor(self):
        return _Cur(self.tables)


def test_predecessor_filing_dated_from_fsn_store():
    conn = _Conn(
        core={"own-1": date(2024, 2, 20)},
        fsn={"pred-1": date(2018, 2, 12), "own-1": date(2099, 1, 1)},
    )
    got = _filing_dates(conn, ["own-1", "pred-1", "absent"])
    assert got == {"own-1": date(2024, 2, 20), "pred-1": date(2018, 2, 12)}


def test_core_date_wins_over_fsn():
    conn = _Conn(core={"a": date(2020, 1, 1)}, fsn={"a": date(1999, 1, 1)})
    assert _filing_dates(conn, ["a"]) == {"a": date(2020, 1, 1)}
