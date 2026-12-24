"""review.warehouse against a fake psycopg connection (never the live DB).

Checks the SQL shape of every query method: READ ONLY transaction with a positive local statement_timeout <= 30 s,
parameterized (user input only in params, placeholder count == param count), bounded by a LIMIT, and clamped limits.
"""
import inspect
import re
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from django.test import override_settings

from review import warehouse as wh_module
from django.core.cache.backends.locmem import LocMemCache

from review import filing_view
from review.warehouse import MAX_TIMEOUT_MS, PROOF_COLUMNS, Warehouse, WarehouseUnavailable, cell_key, population_sha, sec_links

INJECTION = "x'; drop table core.company; --"


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn._pipeline is not None:
            self.conn._pipeline.append(sql)
        columns, rows = self.conn.responder(sql, params)
        self.description = [(c,) for c in columns]
        self._rows = rows

    def fetchall(self):
        return list(self._rows)


CONTROL = ("begin", "set local", "commit", "rollback")


class FakeConnection:
    """Mimics the psycopg 3 API Warehouse uses: .cursor() and the .pipeline() context manager."""

    def __init__(self, responder=None):
        self.executed = []
        self.pipelines = []  # one list of executed SQL per pipeline block (one network round trip each)
        self._pipeline = None
        self.responder = responder or (lambda sql, params: ([], []))

    @contextmanager
    def pipeline(self):
        assert self._pipeline is None, "nested pipeline"
        self._pipeline = []
        try:
            yield
        finally:
            self.pipelines.append(self._pipeline)
            self._pipeline = None

    def cursor(self):
        return FakeCursor(self)

    @property
    def transactions(self):
        return sum(1 for sql, _ in self.executed if sql.lstrip().lower().startswith("begin"))

    @property
    def queries(self):
        return [(sql, params) for sql, params in self.executed if not sql.lstrip().lower().startswith(CONTROL)]


def _placeholders(sql):
    stripped = sql.replace("%%", "")
    assert re.search(r"%[^s]", stripped) is None, "only %s placeholders allowed"
    return stripped.count("%s")


D = date(2024, 9, 28)
CALLS = {
    "served_companies": lambda w: w.served_companies(),
    "certified_companies": lambda w: w.certified_companies(),
    "company": lambda w: w.company(1),
    "data_point_catalog": lambda w: w.data_point_catalog(),
    "search_companies": lambda w: w.search_companies(INJECTION),
    "company_filings": lambda w: w.company_filings(1),
    "filing_statement_lines": lambda w: w.filing_statement_lines(1),
    "filing_values": lambda w: w.filing_values(1, [1, 2]),
    "filing_calc_parents": lambda w: w.filing_calc_parents(1),
    "sec_filing_facts": lambda w: w.sec_filing_facts(1, INJECTION),
    "company_tag_map": lambda w: w.company_tag_map(1),
    "company_cells": lambda w: w.company_cells(1, INJECTION),
    "company_proofs": lambda w: w.company_proofs(1),
    "cell": lambda w: w.cell(1, INJECTION, "FY", D),
    "cell_certificate": lambda w: w.cell_certificate(1, INJECTION, "FY", D),
    "statement_neighbours": lambda w: w.statement_neighbours("0000320193-24-000123", "IS", 3, INJECTION, D, "FY"),
    "served_population": lambda w: w.served_population(company_ids=[1, 2], statements=[INJECTION], grains=["FY"]),
    "company_page": lambda w: w.company_page(1, INJECTION),
    "company_overview": lambda w: w.company_overview(1),
    "filing_parts": lambda w: w.filing_parts(1, 2),
    "cell_page": lambda w: w.cell_page(1, INJECTION, "FY", D),
    "cell_table": lambda w: w.cell_table(1, INJECTION, "FY", D),
}
BATCH_SIZES = {"company_page": 10, "company_overview": 4, "filing_parts": 5, "cell_page": 4, "company_cells": 2}


def test_every_public_query_method_is_covered_here():
    public = {name for name, _ in inspect.getmembers(Warehouse, inspect.isfunction) if not name.startswith("_")}
    assert public - {"session", "rows"} == set(CALLS)


@pytest.mark.parametrize("name", sorted(CALLS))
def test_query_is_read_only_timed_parameterized_and_limited(name):
    conn = FakeConnection()
    CALLS[name](Warehouse(connection=conn))
    assert conn.executed, "method ran no SQL"
    (begin, begin_params), (timeout, timeout_params) = conn.executed[:2]
    assert begin.lower() == "begin read only" and begin_params is None
    match = re.fullmatch(r"set local statement_timeout = (\d+)", timeout)
    assert match and 0 < int(match.group(1)) <= MAX_TIMEOUT_MS and timeout_params is None
    assert conn.executed[-1] == ("commit", None)
    # One READ ONLY transaction per method call, even when it runs several queries, sent as one pipeline (one round
    # trip): begin, timeout, the queries, commit.
    assert conn.transactions == 1
    assert len(conn.queries) == BATCH_SIZES.get(name, 1)
    assert conn.pipelines == [[sql for sql, _ in conn.executed]]
    for sql, params in conn.queries:
        params = list(params or ())
        assert re.search(r"\blimit\s+(\d+|%s)\s*$", sql.strip(), re.I), f"no trailing LIMIT in {name}"
        assert _placeholders(sql) == len(params), f"placeholder/param mismatch in {name}"
        assert INJECTION not in sql and "drop table" not in sql.lower()


def test_user_input_reaches_the_query_only_as_params():
    conn = FakeConnection()
    Warehouse(connection=conn).search_companies(INJECTION)
    _, params = conn.queries[0]
    assert INJECTION in params


@pytest.mark.parametrize("call,cap", [
    (lambda w: w.served_companies(limit=10 ** 9), 10_000),
    (lambda w: w.search_companies("AAPL", limit=10 ** 9), 50),
    (lambda w: w.company_filings(1, limit=10 ** 9), 200),
    (lambda w: w.served_population(limit=10 ** 9), 200_000),
    (lambda w: w.served_companies(limit=-5), 1),
])
def test_caller_limits_are_clamped(call, cap):
    conn = FakeConnection()
    call(Warehouse(connection=conn))
    sql, params = conn.queries[0]
    assert sql.strip().lower().endswith("limit %s")
    assert params[-1] == cap


def test_statement_neighbours_window_is_clamped():
    conn = FakeConnection()
    Warehouse(connection=conn).statement_neighbours("acc", "IS", 10, None, D, "FY", window=10 ** 6)
    _, params = conn.queries[0]
    assert params[5] == params[6] == 15


def test_empty_inputs_run_no_query():
    conn = FakeConnection()
    w = Warehouse(connection=conn)
    assert w.search_companies("   ") == []
    assert w.filing_values(1, []) == []
    assert w.statement_neighbours(None, "IS", 1, "T", D, "FY") == {"report": None, "lines": []}
    assert conn.executed == []


def test_non_integer_ids_are_rejected_before_sql():
    conn = FakeConnection()
    with pytest.raises(ValueError):
        Warehouse(connection=conn).company("1 or 1=1")
    assert conn.executed == []


# ---- timeout ----------------------------------------------------------------------------------------------------
def test_timeout_is_capped_at_30_seconds():
    assert Warehouse(connection=FakeConnection(), timeout_ms=10 ** 9).timeout_ms == MAX_TIMEOUT_MS
    with override_settings(REVIEW_WAREHOUSE_TIMEOUT_MS=10 ** 9):
        assert Warehouse(connection=FakeConnection()).timeout_ms == MAX_TIMEOUT_MS


@pytest.mark.parametrize("configured,explicit", [(0, None), (25_000, -1)])
def test_timeout_is_always_positive(configured, explicit):
    """statement_timeout = 0 means NO timeout in Postgres; a negative one is an error. Both must be refused/clamped."""
    with override_settings(REVIEW_WAREHOUSE_TIMEOUT_MS=configured):
        conn = FakeConnection()
        w = Warehouse(connection=conn, timeout_ms=explicit)
        w.company(1)
    match = re.search(r"statement_timeout = (-?\d+)", conn.executed[1][0])
    assert 0 < int(match.group(1)) <= MAX_TIMEOUT_MS


def test_nested_session_reuses_one_transaction():
    conn = FakeConnection()
    w = Warehouse(connection=conn)
    with w.session():
        w.company(1)
        w.company_filings(1)
        w.cell_certificate(1, "revenue", "FY", D)
    assert conn.transactions == 1
    assert sum(1 for sql, _ in conn.executed if "statement_timeout" in sql) == 1
    assert len(conn.queries) == 3
    assert conn.executed[-1] == ("commit", None)
    # begin + timeout ride with the first query; each later query is its own trip; the commit is the last one
    assert [len(p) for p in conn.pipelines] == [3]


def test_session_without_a_query_sends_nothing():
    conn = FakeConnection()
    with Warehouse(connection=conn).session():
        pass
    assert conn.executed == []


def test_sqlite_warehouse_alias_is_refused():
    with pytest.raises(WarehouseUnavailable):
        Warehouse().company(1)


# ---- proof merge ------------------------------------------------------------------------------------------------
PROOF_SQL_COLUMNS = ["data_point_name", "period_grain", "period_end"] + [c for c in PROOF_COLUMNS if c not in ("proof_id", "proof_data_point")] + ["proof_id", "proof_data_point"]


def _proof(name, grain, period_end, proof_id, value):
    row = {c: None for c in PROOF_SQL_COLUMNS}
    row.update(data_point_name=name, period_grain=grain, period_end=period_end, proof_id=proof_id, proof_data_point=name,
               shown_value=Decimal(value), pipeline_verdict="AGREE")
    return [row[c] for c in PROOF_SQL_COLUMNS]


def test_company_proofs_exact_name_beats_resolved_then_newest():
    # Rows arrive newest first (the SQL orders by proved_at desc).
    proofs = [
        _proof("revenue_resolved", "FY", D, 30, "3"),  # newest, but the _resolved twin
        _proof("revenue", "FY", D, 20, "2"),  # newest exact -> wins
        _proof("revenue", "FY", D, 10, "1"),  # older exact
        _proof("assets_resolved", "I", D, 40, "9"),  # only a _resolved proof -> used
    ]
    conn = FakeConnection(lambda sql, params: (PROOF_SQL_COLUMNS, proofs))
    best = Warehouse(connection=conn).company_proofs(1)
    assert set(best) == {("revenue", "FY", D), ("assets", "I", D)}
    assert best[("revenue", "FY", D)]["proof_id"] == 20
    assert best[("revenue", "FY", D)]["shown_value"] == Decimal("2")
    assert best[("assets", "I", D)]["proof_id"] == 40


def test_company_cells_merges_proofs_and_blanks_cells_without_one():
    cell_columns = ["company_id", "data_point", "period_end", "grain", "display", "hide_class", "evidence_accession", "r_page",
                    "badge", "statement", "display_order", "display_label"]
    cells = [[1, "revenue", D, "FY", "SHOWN_VALUE", None, "a", None, None, "income_statement", 1, "Revenue"],
             [1, "cogs", D, "FY", "SHOWN_VALUE", None, "a", None, None, "income_statement", 2, "Cost"]]

    def responder(sql, params):
        if "from analytics.cell_proof" in sql:
            return PROOF_SQL_COLUMNS, [_proof("revenue", "FY", D, 7, "100")]
        if "from analytics.cell_display_state" in sql:
            return cell_columns, cells
        return [], []

    conn = FakeConnection(responder)
    out = Warehouse(connection=conn).company_cells(1)
    assert out[0]["proof_id"] == 7 and out[0]["shown_value"] == Decimal("100")
    assert all(out[1][c] is None for c in PROOF_COLUMNS)
    assert conn.transactions == 1
    assert len(conn.pipelines) == 1  # both reads in one round trip


# ---- batches and caching --------------------------------------------------------------------------------------
def test_search_results_are_cached_only_with_a_cache():
    cache = LocMemCache("review-test-search", {})
    conn = FakeConnection(lambda sql, params: (["company_id", "ticker"], [[3, "AAPL"]]))
    w = Warehouse(connection=conn, cache=cache)
    assert w.search_companies("AAPL") == [{"company_id": 3, "ticker": "AAPL"}]
    assert w.search_companies(" AAPL ") == [{"company_id": 3, "ticker": "AAPL"}]  # same normalized query: no SQL
    assert len(conn.queries) == 1
    w.search_companies("AAPL", limit=5)  # another limit is another result
    assert len(conn.queries) == 2
    uncached = FakeConnection(lambda sql, params: (["company_id"], [[3]]))
    plain = Warehouse(connection=uncached)  # an explicit connection without a cache never caches
    plain.search_companies("AAPL")
    plain.search_companies("AAPL")
    assert len(uncached.queries) == 2


def _page_responder(picked_id):
    def responder(sql, params):
        if "select id as filing_id, accession from picked" in sql:
            return ["filing_id", "accession"], [[picked_id, f"acc-{picked_id}"]]
        if "from fsn.filing f" in sql and "f.fsn_set" in sql:
            return (["filing_id", "accession", "form", "period"],
                    [[11, "acc-11", "10-Q", D], [10, "acc-10", "10-K", D]])
        if "from core.company c" in sql:
            return ["company_id", "ticker", "cik"], [[1, "AAPL", "0000320193"]]
        return [], []
    return responder


def test_company_page_is_one_round_trip_and_feeds_the_filing_view():
    conn = FakeConnection(_page_responder(10))
    data = filing_view.load_filing_view(Warehouse(connection=conn), 1, overlay=lambda acc: ({}, {"picked": acc}))
    assert data["filing"]["accession"] == "acc-10"  # latest annual
    assert len(conn.pipelines) == 1 and conn.transactions == 1


def test_filing_view_falls_back_when_the_sql_pick_disagrees():
    conn = FakeConnection(_page_responder(11))  # SQL twin picked the 10-Q; pick_filing says the 10-K
    data = filing_view.load_filing_view(Warehouse(connection=conn), 1)
    assert data["filing"]["filing_id"] == 10
    assert len(conn.pipelines) == 2  # filing_parts re-read the Python-picked filing
    assert conn.pipelines[1] and any("where f.id = %s" in sql for sql in conn.pipelines[1])
    reread = [params for sql, params in conn.executed if "where f.id = %s" in sql]
    assert reread and all(params[0] == 10 for params in reread)


def test_cell_page_returns_none_without_a_display_state():
    conn = FakeConnection()
    assert Warehouse(connection=conn).cell_page(1, "revenue", "FY", D) is None
    assert len(conn.pipelines) == 1


# ---- helpers ----------------------------------------------------------------------------------------------------
def test_cell_key_accepts_iso_strings():
    assert cell_key({"company_id": "5", "data_point": "revenue", "grain": "FY", "period_end": "2024-09-28"}) == (5, "revenue", "FY", D)


def test_population_sha_is_order_independent_and_value_sensitive():
    rows = [{"company_id": 1, "data_point": "revenue", "grain": "FY", "period_end": D, "shown_value": Decimal("391035000000")},
            {"company_id": 1, "data_point": "cogs", "grain": "FY", "period_end": D, "shown_value": Decimal("210352000000")}]
    sha = population_sha(rows)
    assert sha == population_sha(list(reversed(rows)))
    assert len(sha) == 64
    changed = [dict(rows[0], shown_value=Decimal("391035000001")), rows[1]]
    assert population_sha(changed) != sha
    blank = [dict(rows[0], shown_value=None), rows[1]]
    zero = [dict(rows[0], shown_value=Decimal(0)), rows[1]]
    assert population_sha(blank) != population_sha(zero)
    assert population_sha(rows[:1]) != sha


def test_sec_links():
    links = sec_links("0000320193", "0000320193-24-000123", "R4.htm")
    base = "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123"
    assert links["index"] == f"{base}/0000320193-24-000123-index.htm"
    assert links["r_page"] == f"{base}/R4.htm"
    assert "cik=320193" in links["viewer"]
    assert sec_links(None, "a") == {} and sec_links("1", "") == {}
    assert "r_page" not in sec_links("1", "0000000001-24-000001")


def test_module_never_fetches_sec():
    source = inspect.getsource(wh_module)
    assert "requests" not in source and "urlopen" not in source and "httpx" not in source


# ---- served counts for a known set of companies, and slow-database notices ------------------------------------------
def test_served_companies_for_given_ids_filters_by_company_id():
    conn = FakeConnection()
    Warehouse(connection=conn).served_companies(company_ids={3, 7})
    (sql, params), = conn.queries
    assert "d.company_id = any(%s)" in sql and sorted(params[0]) == [3, 7] and params[1] == 2000
    assert sql.count("%s") == len(params)


def test_served_companies_for_no_ids_runs_no_query():
    conn = FakeConnection()
    assert Warehouse(connection=conn).served_companies(company_ids=[]) == []
    assert conn.executed == []


@pytest.mark.parametrize("error, message", [
    ("canceling statement due to statement timeout", "took too long"),
    ("connection failed: timeout", "not reachable"),
])
def test_database_operational_errors_become_warehouse_unavailable(error, message):
    psycopg = pytest.importorskip("psycopg")

    def responder(sql, params):
        if "core.company" in sql:
            raise psycopg.OperationalError(error)
        return [], []

    with pytest.raises(WarehouseUnavailable, match=message):
        Warehouse(connection=FakeConnection(responder)).company(3)


def test_programming_errors_stay_loud():
    def responder(sql, params):
        if "core.company" in sql:
            raise ValueError("bug")
        return [], []

    with pytest.raises(ValueError):
        Warehouse(connection=FakeConnection(responder)).company(3)
