from decimal import Decimal

import pytest

from scrooner_pipeline.mapper import expanded_metrics

from test_price_metrics import PriceConnection, quarterly
from scrooner_pipeline.common import usd_guard


@pytest.fixture(autouse=True)
def _usd_reporter(monkeypatch):
    """The fake connection is a USD reporter; the non-USD guard is tested in test_usd_guard.py."""
    monkeypatch.setattr(usd_guard, "enforce", lambda conn, company_id: 0)


OUTPUT_NAMES = (
    "net_debt_ebitda", "institutional_ownership_pct", "share_dilution_trend",
    "cash_conversion_cycle", "ev_ebitda", "ev_sales", "peg_ratio",
    "buyback_yield", "total_shareholder_yield",
    # Added 2026-09-05 (financials display spec gap-fill).
    "ebitda_margin", "debt_to_ebitda", "fcf_per_share", "share_repurchases_pct_fcf", "dividends_pct_fcf",
    # Added 2026-09-08 (Data Sanity Layer finding): a TTM `ebitda` row --
    # "ebitda" moved here from DEPENDENCY_NAMES below. NOT a contradiction
    # of the delete-scope safety this test file exists to enforce: the
    # module still only ever reads ebitda's Q1-Q4/FY rows (still written
    # exclusively by calculate.py, untouched), and only ever WRITES/DELETES
    # a period_label='TTM' row for it -- a label calculate.py never uses
    # for this metric. See expanded_metrics.py's own OUTPUT_METRIC_NAMES
    # comment for the full reasoning.
    "ebitda",
)
DEPENDENCY_NAMES = (
    "market_cap", "trailing_pe", "eps_growth_yoy", "dividend_yield",
    "debtor_days", "inventory_days", "payables_days",
    "fcf",
)
METRIC_IDS = {name: idx for idx, name in enumerate(OUTPUT_NAMES + DEPENDENCY_NAMES, 1)}
CONCEPT_IDS = {
    # total_debt_resolved, not total_debt, since 2026-09-02 (doc 40) --
    # expanded_metrics.py now reads the fallback-merged concept.
    "total_debt_resolved": 101, "cash_and_equivalents": 102, "revenue": 103,
    "share_buybacks": 104, "shares_outstanding": 105, "dividends_paid": 106,
}


@pytest.fixture(autouse=True)
def _no_discontinued_operations(monkeypatch):
    """The perimeter facts are a database read; these companies have no discontinued operations."""
    monkeypatch.setattr(expanded_metrics.perimeter, "load", lambda *_: expanded_metrics.perimeter.Facts())


@pytest.mark.unit
def test_all_expanded_composite_metrics_compute_with_expected_semantics(monkeypatch):
    instant = {
        101: (Decimal("40"), [1], None),
        102: (Decimal("10"), [2], None),
        105: (Decimal("100"), [3], None),
    }
    dependency_values = {
        METRIC_IDS["market_cap"]: Decimal("1000"),
        METRIC_IDS["trailing_pe"]: Decimal("20"),
        METRIC_IDS["eps_growth_yoy"]: Decimal("0.10"),
        METRIC_IDS["dividend_yield"]: Decimal("0.03"),
        METRIC_IDS["debtor_days"]: Decimal("45"),
        METRIC_IDS["inventory_days"]: Decimal("60"),
        METRIC_IDS["payables_days"]: Decimal("30"),
    }
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda _conn, _company, concept: instant.get(concept))
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda _conn, _company, _metric: Decimal("20"))
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda _conn, _company, _metric: Decimal("50"))
    # This fixture's toy-scale numbers (revenue_ttm=200) are well below
    # the real materiality floor added 2026-09-27 -- lower it to 0 here
    # so this test keeps exercising ebitda_margin's normal ratio path,
    # not the new immaterial-base null (that path has its own dedicated
    # test, test_ebitda_margin_nulls_on_immaterial_revenue_base below).
    monkeypatch.setattr(expanded_metrics, "REVENUE_TTM_MATERIALITY_FLOOR", Decimal("0"))
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda _conn, _company, metric: dependency_values.get(metric))
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda _conn, _company: Decimal("60"))
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (Decimal("100"), Decimal("80")))
    monkeypatch.setattr(
        expanded_metrics,
        "_load_quarterly_facts",
        lambda _conn, _company, concept: {103: quarterly("50", 10), 104: quarterly("5", 20), 106: quarterly("2", 30)}[concept],
    )
    conn = PriceConnection()

    stats = expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)
    rows = {name: next(r for r in conn.rows if r["metric_definition_id"] == METRIC_IDS[name]) for name in OUTPUT_NAMES}

    assert stats == {"computed": 15, "null": 0}
    assert rows["ebitda"]["value"] == Decimal("20")  # the persisted TTM sum itself, mocked via _ebitda_ttm
    assert rows["net_debt_ebitda"]["value"] == Decimal("1.5")
    assert rows["institutional_ownership_pct"]["value"] == Decimal("0.6")
    assert rows["share_dilution_trend"]["value"] == Decimal("0.25")
    assert rows["cash_conversion_cycle"]["value"] == Decimal("75")
    assert rows["ev_ebitda"]["value"] == Decimal("51.5")
    assert rows["ev_sales"]["value"] == Decimal("5.15")
    assert rows["peg_ratio"]["value"] == Decimal("2")
    assert rows["buyback_yield"]["value"] == Decimal("0.02")
    # Changed 2026-09-05: total_shareholder_yield now sums dividends_ttm/
    # buybacks_ttm directly against market_cap (0.008 + 0.02) rather than
    # reading the separately-computed dividend_yield metric (was 0.03 in
    # this fixture) -- see expanded_metrics.py's own comment for why.
    assert rows["total_shareholder_yield"]["value"] == Decimal("-0.222")
    # Added 2026-09-05 (financials display spec gap-fill). revenue_ttm=200
    # (4x50), buybacks_ttm=20 (4x5), dividends_ttm=8 (4x2), ebitda_ttm=20
    # (mocked), fcf_ttm=50 (mocked), total_debt=40, shares_now=100.
    assert rows["ebitda_margin"]["value"] == Decimal("0.1")  # 20/200
    assert rows["debt_to_ebitda"]["value"] == Decimal("2")  # 40/20
    assert rows["fcf_per_share"]["value"] == Decimal("0.5")  # 50/100
    assert rows["share_repurchases_pct_fcf"]["value"] == Decimal("0.4")  # 20/50
    assert rows["dividends_pct_fcf"]["value"] == Decimal("0.16")  # 8/50


@pytest.mark.unit
def test_upsert_scope_excludes_dependency_metric_ids(monkeypatch):
    """The real 2026-09-03 bug: metric_ids passed in includes both this
    module's real outputs AND the dependency metrics it only reads
    (market_cap, trailing_pe, dividend_yield, fcf, debtor_days,
    inventory_days, payables_days) -- the write must never touch the
    dependency IDs, since this module has no code path that recomputes
    them, and doing so silently and permanently wipes another module's
    already-correct data on every rerun. `ebitda` moved to OUTPUT_NAMES
    2026-09-08 -- it's now genuinely both (a dependency for its Q1-Q4/FY
    rows, an output for its TTM row), but this metric_definition_id-level
    assertion can't distinguish periods; the real safety is the period_
    label='TTM' scoping in the actual SQL (now via a WHERE-free upsert
    that only ever inserts rows this function itself built -- see the
    upsert-vs-delete-then-insert test below for why it's an upsert at
    all), not tested by this fake connection's recorded params.

    Rewritten 2026-09-10 for the delete-then-insert -> upsert change (a
    real UniqueViolation race found live: two concurrent invocations for
    the same company on the same calendar day, since these rows are all
    anchored on period_start=period_end=date.today()) -- the dependency-
    isolation property itself is unchanged, just verified against the
    upserted rows instead of a DELETE's params."""
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_load_shares_outstanding_fallback", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (None, None))
    monkeypatch.setattr(expanded_metrics, "_load_quarterly_facts", lambda *_args: {})
    conn = PriceConnection()

    expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)

    delete_calls = [(sql, params) for sql, params in conn.executed if sql.strip().lower().startswith("delete")]
    assert delete_calls == []  # no separate delete step anymore -- upsert is atomic per row

    written_ids = {row["metric_definition_id"] for row in conn.rows}
    dependency_ids = {METRIC_IDS[name] for name in DEPENDENCY_NAMES}
    output_ids = {METRIC_IDS[name] for name in OUTPUT_NAMES}
    assert written_ids == output_ids
    assert written_ids.isdisjoint(dependency_ids)


@pytest.mark.unit
def test_write_uses_upsert_not_delete_then_insert(monkeypatch):
    """Real race found live 2026-09-09/10: this module's rows are anchored
    on period_start=period_end=date.today(), so two concurrent invocations
    for the same company on the same day target the identical primary key
    -- delete-then-insert has a window where one process's INSERT can land
    between another's DELETE and its own INSERT, raising a real
    UniqueViolation (confirmed live: 6 companies hit exactly this in one
    ~16-minute window). An atomic upsert (INSERT ... ON CONFLICT DO
    UPDATE) closes that window entirely."""
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_load_shares_outstanding_fallback", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (None, None))
    monkeypatch.setattr(expanded_metrics, "_load_quarterly_facts", lambda *_args: {})
    conn = PriceConnection()

    expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)

    insert_sqls = [sql for sql, _rows in conn.executemany_calls]
    assert len(insert_sqls) == 1
    assert "on conflict" in insert_sqls[0].lower()
    assert "do update" in insert_sqls[0].lower()


@pytest.mark.unit
def test_total_shareholder_yield_null_not_crash_when_market_cap_is_zero(monkeypatch):
    """Real crash found live 2026-09-05 (CIK 0001800227, full-population
    rerun): market_cap can be exactly Decimal("0") (not None -- a genuine
    degenerate case, e.g. zero captured shares_outstanding), and the
    direct dividends_ttm/market_cap, buybacks_ttm/market_cap division
    added for the AND-gate fix crashed with decimal.DivisionByZero
    instead of nulling like buyback_yield's own market_cap==0 guard
    right above it already does."""
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_load_shares_outstanding_fallback", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda _conn, _company, metric: Decimal("0") if metric == METRIC_IDS["market_cap"] else None)
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (Decimal("100"), Decimal("80")))
    monkeypatch.setattr(expanded_metrics, "_load_quarterly_facts", lambda _conn, _company, concept: {103: {}, 104: {}, 106: {}}[concept])
    conn = PriceConnection()

    stats = expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)
    rows = {r["metric_definition_id"]: r for r in conn.rows}

    assert rows[METRIC_IDS["total_shareholder_yield"]]["value"] is None
    assert rows[METRIC_IDS["total_shareholder_yield"]]["is_null_reason"] == "zero_denominator"


@pytest.mark.unit
def test_ebitda_margin_nulls_on_immaterial_revenue_base(monkeypatch):
    """Root-cause fix, 2026-09-27: a real but tiny TTM revenue base (e.g.
    Inhibikase Therapeutics' genuine $1) must null ebitda_margin, not
    produce a mathematically correct but economically meaningless
    multi-million-percent figure. Confirmed live before fixing -- this
    exact shape (a real $1 quarterly revenue fact against real multi-
    million-dollar operating losses) is what plausibility_check.py's
    operating_margin/ebitda_margin clusters traced back to."""
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_load_shares_outstanding_fallback", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda *_args: Decimal("-20000000"))
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (None, None))
    monkeypatch.setattr(
        expanded_metrics,
        "_load_quarterly_facts",
        # concept 103 = revenue: a real but tiny $1 TTM total (all 4
        # trailing quarters present, 3 of them genuinely $0).
        lambda _conn, _company, concept: {
            103: {
                (2025, "Q1"): (Decimal("1"), [1]),
                (2025, "Q2"): (Decimal("0"), [2]),
                (2025, "Q3"): (Decimal("0"), [3]),
                (2025, "Q4"): (Decimal("0"), [4]),
            },
            104: {},
            106: {},
        }[concept],
    )
    conn = PriceConnection()

    stats = expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)
    rows = {r["metric_definition_id"]: r for r in conn.rows}

    assert rows[METRIC_IDS["ebitda_margin"]]["value"] is None
    assert rows[METRIC_IDS["ebitda_margin"]]["is_null_reason"] == "immaterial_revenue_base"


@pytest.mark.unit
def test_expanded_price_metrics_null_when_market_cap_is_missing(monkeypatch):
    monkeypatch.setattr(expanded_metrics, "_latest_instant_fact", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_load_shares_outstanding_fallback", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_ebitda_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_fcf_ttm", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_latest_metric_value", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_institutional_ownership_shares", lambda *_args: None)
    monkeypatch.setattr(expanded_metrics, "_shares_outstanding_now_and_1y_ago", lambda *_args: (None, None))
    monkeypatch.setattr(expanded_metrics, "_load_quarterly_facts", lambda *_args: {})
    conn = PriceConnection()

    stats = expanded_metrics.calculate_expanded_metrics_for_company(conn, 1, METRIC_IDS, CONCEPT_IDS)
    rows = {r["metric_definition_id"]: r for r in conn.rows}

    assert stats == {"computed": 0, "null": 15}
    assert rows[METRIC_IDS["ebitda"]]["is_null_reason"] == "missing:4_consecutive_quarters"
    assert rows[METRIC_IDS["cash_conversion_cycle"]]["is_null_reason"] == "missing:debtor_days"
    for name in ("ev_ebitda", "ev_sales", "peg_ratio", "buyback_yield", "total_shareholder_yield"):
        assert rows[METRIC_IDS[name]]["is_null_reason"] == "missing:market_cap"
    # Added 2026-09-05 -- all 5 new metrics are price-INDEPENDENT, so they
    # null for their own specific missing-input reasons, not market_cap.
    assert rows[METRIC_IDS["ebitda_margin"]]["is_null_reason"] == "missing:ebitda_ttm"
    assert rows[METRIC_IDS["debt_to_ebitda"]]["is_null_reason"] == "missing:total_debt"
    assert rows[METRIC_IDS["fcf_per_share"]]["is_null_reason"] == "missing:fcf_ttm"
    assert rows[METRIC_IDS["share_repurchases_pct_fcf"]]["is_null_reason"] == "missing:share_buybacks_ttm"
    assert rows[METRIC_IDS["dividends_pct_fcf"]]["is_null_reason"] == "missing:dividends_paid_ttm"


class _FetchCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, _sql, _params=()):
        pass

    def fetchall(self):
        return self._rows


class _FetchConnection:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FetchCursor(self._rows)


@pytest.mark.unit
def test_ebitda_ttm_nulls_when_most_recent_quarter_is_stale():
    """2026-10-05 fix (doc/planning/51 Finding 22): SITE Centers Corp's real
    case -- 4 real quarters from 2020, summed and presented as a current
    "TTM" with no flag at all. Confirmed systemic: 532/3,330 companies (16%)
    had their "most recent" quarter more than 15 months stale."""
    from datetime import date, timedelta

    stale_end = date.today() - timedelta(days=400)
    rows = [
        (Decimal("10"), stale_end),
        (Decimal("10"), stale_end - timedelta(days=90)),
        (Decimal("10"), stale_end - timedelta(days=180)),
        (Decimal("10"), stale_end - timedelta(days=270)),
    ]
    conn = _FetchConnection(rows)

    assert expanded_metrics._ebitda_ttm(conn, 1, 99) is None


@pytest.mark.unit
def test_ebitda_ttm_computes_when_most_recent_quarter_is_fresh():
    from datetime import date, timedelta

    fresh_end = date.today() - timedelta(days=30)
    rows = [
        (Decimal("10"), fresh_end),
        (Decimal("10"), fresh_end - timedelta(days=90)),
        (Decimal("10"), fresh_end - timedelta(days=180)),
        (Decimal("10"), fresh_end - timedelta(days=270)),
    ]
    conn = _FetchConnection(rows)

    assert expanded_metrics._ebitda_ttm(conn, 1, 99) == Decimal("40")


@pytest.mark.unit
def test_fcf_ttm_nulls_when_most_recent_quarter_is_stale():
    """Same staleness guard as _ebitda_ttm -- see that test's docstring."""
    from datetime import date, timedelta

    stale_end = date.today() - timedelta(days=400)
    rows = [
        (Decimal("5"), stale_end),
        (Decimal("5"), stale_end - timedelta(days=90)),
        (Decimal("5"), stale_end - timedelta(days=180)),
        (Decimal("5"), stale_end - timedelta(days=270)),
    ]
    conn = _FetchConnection(rows)

    assert expanded_metrics._fcf_ttm(conn, 1, 99) is None


@pytest.mark.unit
def test_fcf_ttm_computes_when_most_recent_quarter_is_fresh():
    from datetime import date, timedelta

    fresh_end = date.today() - timedelta(days=30)
    rows = [
        (Decimal("5"), fresh_end),
        (Decimal("5"), fresh_end - timedelta(days=90)),
        (Decimal("5"), fresh_end - timedelta(days=180)),
        (Decimal("5"), fresh_end - timedelta(days=270)),
    ]
    conn = _FetchConnection(rows)

    assert expanded_metrics._fcf_ttm(conn, 1, 99) == Decimal("20")


_OLD_WINDOW_SQL = """
    select source_zip from core.institutional_ownership
    where company_id = %s
    group by source_zip
    order by max(filing_date) desc nulls last
    limit 1
"""


@pytest.mark.integration
def test_latest_window_query_equals_old_group_by_and_uses_the_new_index(isolated_database_url):
    """The ordered LIMIT 1 picks the same source_zip as the old group-by on every shape (nulls, one window, many,
    a null-dated row in the newest window), and its plan is an index scan on the 0147 index."""
    from pathlib import Path

    import psycopg

    mig = Path(__file__).resolve().parents[2] / "db/migrations/0147_institutional_ownership_latest_window_index.sql"
    index_sql = mig.read_text().split("set statement_timeout = 0;")[1]
    cases = {
        1: [("z1", "2025-03-01"), ("z2", "2025-06-01"), ("z2", "2025-05-01"), ("z1", None)],
        2: [("z1", None), ("z2", None)],  # all-null dates: an arbitrary window either way
        3: [("z9", "2024-01-01")],
        4: [("a", "2025-01-01"), ("b", None), ("b", "2024-12-01"), ("c", "2025-04-01"), ("c", None)],
        5: [],
    }
    with psycopg.connect(isolated_database_url, autocommit=True) as c:
        c.execute("create schema if not exists core")
        c.execute("drop table if exists core.institutional_ownership cascade")
        c.execute(
            "create table core.institutional_ownership (id bigserial primary key, company_id bigint not null,"
            " filing_date date, source_zip text not null)"
        )
        for cid, rows in cases.items():
            for z, d in rows:
                c.execute(
                    "insert into core.institutional_ownership (company_id, filing_date, source_zip) values (%s,%s,%s)",
                    (cid, d, z),
                )
        c.execute(index_sql)  # autocommit, so CREATE INDEX CONCURRENTLY runs exactly as written
        c.execute("analyze core.institutional_ownership")
        for cid in cases:
            old = c.execute(_OLD_WINDOW_SQL, (cid,)).fetchall()
            new = c.execute(expanded_metrics.LATEST_WINDOW_SQL, (cid,)).fetchall()
            if cid == 2:
                assert len(old) == len(new) == 1
            else:
                assert old == new, cid
        c.execute("set enable_seqscan = off")
        plan = "\n".join(
            r[0] for r in c.execute("explain " + expanded_metrics.LATEST_WINDOW_SQL, (1,)).fetchall()
        )
        assert "idx_institutional_ownership_company_filing_date" in plan, plan
        c.execute("drop table core.institutional_ownership")
