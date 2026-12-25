"""0156 (Dhairya 2026-12-26): metric inputs come from the shown cell, and two per-share values compare only on one share
basis. The DB tests run the pending migration on the CI database, with the statement and the store before and after it."""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import dividend_streak, price_metrics, shown_source, ttm

from tests.unit.display_schema import before_display_migrations

DB = Path(__file__).parents[2] / "db"
Y23 = (date(2023, 1, 1), date(2023, 12, 31))
Y24 = (date(2024, 1, 1), date(2024, 12, 31))


def _file(n: str) -> str:
    found = list(DB.glob(f"pending/{n}_*.sql")) + list(DB.glob(f"migrations/{n}_*.sql"))
    assert len(found) == 1, n
    return found[0].read_text()


def test_pending_0156_is_the_rendered_sql():
    sql = _file("0156")
    assert sql == cds.proposed_0156_sql()
    assert "-- ROLLBACK:" in sql and sql.rstrip().endswith(";")


def test_state_rows_carry_the_filed_value_and_basis():
    base = dict(company_id=1, ticker="X", data_point="weighted_basic_shares", period_end="2023-12-31",
                display="SHOWN_VALUE", shown_value="200", _filed_value="100", _basis_factor=Decimal(2),
                _badge="derived:split_rebased(2, a)")
    hidden = {**base, "period_end": "2022-12-31", "display": "OPEN"}
    rows = cds.state_rows([base, hidden], [], "run", "v")
    assert [r[-2:] for r in rows] == [(Decimal(100), Decimal(2)), (None, None)]


@pytest.fixture
def db(isolated_database_url):
    """One company: a share count (2023, later rebased), a share count held OPEN (2024) and an EPS."""
    with psycopg.connect(isolated_database_url) as c:
        before_display_migrations(c)
        for n in ("0130", "0133", "0140", "0142", "0143", "0144", "0150"):
            c.execute(_file(n))
        cid = c.execute(
            "insert into core.company (cik, company_name) values ('0000000156', 'INPUT TEST') returning id"
        ).fetchone()[0]
        con = {}
        for n in ("weighted_basic_shares", "diluted_eps"):
            c.execute(
                "insert into analytics.canonical_concept (name, statement, combination_mode) "
                "values (%s, 'income_statement', 'first_match') on conflict (name) do nothing", (n,)
            )
            con[n] = c.execute("select id from analytics.canonical_concept where name = %s", (n,)).fetchone()[0]

        def period(start, end):
            return c.execute(
                "insert into core.period (company_id, start_date, end_date, period_type, fiscal_period, fiscal_year) "
                "values (%s, %s, %s, 'duration', 'FY', %s) returning id", (cid, start, end, end.year)
            ).fetchone()[0]

        def fact(name, pid, value):
            return c.execute(
                "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
                "values (%s, %s, %s, %s, '{7}') returning id", (cid, con[name], pid, value)
            ).fetchone()[0]

        p23, p24 = period(*Y23), period(*Y24)
        ids = {
            "s23": fact("weighted_basic_shares", p23, 100),
            "s24": fact("weighted_basic_shares", p24, 77),
            "e23": fact("diluted_eps", p23, Decimal("4.00")),
        }
        for dp, end, value, fid, name in (
            ("weighted_basic_shares", Y23[1], 100, ids["s23"], "weighted_basic_shares"),
            ("diluted_eps", Y23[1], Decimal("4.00"), ids["e23"], "diluted_eps"),
        ):
            c.execute(
                "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, badge, value, "
                "canonical_fact_id) values (%s, %s, %s, 'FY', 'SHOWN_VALUE', 'as_printed', %s, %s)", (cid, dp, end, value, fid)
            )
            c.execute(
                "insert into analytics.cell_proof (company_id, data_point_name, period_grain, period_start, period_end, "
                "shown_value, position_value, position_is_expected_line, verdict, rule_id, detector_version) "
                "values (%s, %s, 'FY', %s, %s, %s, %s, true, 'PROVEN', 'proof.cell_proof@1', 'd1')",
                (cid, name, *Y23, value, value),
            )
        c.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, evidence) "
            "values (%s, 'weighted_basic_shares', %s, 'FY', 'OPEN', 'share_count_implausible: 77 shares')", (cid, Y24[1])
        )
        c.commit()
        yield c, cid, con


def _inputs(c, cid, concept_id):
    return c.execute(
        f"select value, basis_factor, usd_value from {shown_source.fact_relation()} cf join core.period p on p.id = cf.period_id "
        "where cf.company_id = %s and cf.canonical_concept_id = %s order by p.end_date", (cid, concept_id)
    ).fetchall()


def test_an_open_share_cell_is_not_an_input_before_0156(db):
    c, cid, con = db
    assert _inputs(c, cid, con["weighted_basic_shares"]) == [(100, None, None)]
    cds.refresh_shown_cell_store(c, [cid])
    assert c.execute("select count(*) from analytics.shown_cell where company_id = %s", (cid,)).fetchone()[0] == 2


def test_after_0156_the_shown_value_is_the_input(db):
    c, cid, con = db
    cds.refresh_shown_cell_store(c, [cid])
    before = c.execute("select * from analytics.shown_cell where company_id = %s order by data_point", (cid,)).fetchall()
    c.execute(_file("0156"))
    cds.refresh_shown_cell_store(c, [cid])
    view = "select data_point, value, basis_factor from analytics.shown_cell where company_id = %s order by data_point"
    # rows with null new columns are unchanged
    assert c.execute(view, (cid,)).fetchall() == [(r[1], r[11], None) for r in before]
    c.execute(
        "update analytics.cell_display_state set value = 200, as_filed_value = 100, basis_factor = 2, "
        "badge = 'derived:split_rebased(2, a)' where company_id = %s and data_point = 'weighted_basic_shares' "
        "and display = 'SHOWN_VALUE'", (cid,)
    )
    c.execute("update analytics.cell_display_state set basis_factor = 2 where company_id = %s and data_point = 'diluted_eps'", (cid,))
    assert _inputs(c, cid, con["weighted_basic_shares"]) == [(200, 2, None)]
    assert _inputs(c, cid, con["diluted_eps"]) == [(Decimal("4.00"), 2, None)]
    assert shown_source.basis_factors(c, cid, "diluted_eps") == {(Y23[1], "FY"): Decimal(2)}
    cds.refresh_shown_cell_store(c, [cid])
    assert c.execute(view, (cid,)).fetchall() == [("diluted_eps", Decimal("4.00"), 2), ("weighted_basic_shares", 200, 2)]
    # the fact no longer holds the filed value: the store row drops and the input is the fact, never the stale page value
    c.execute("update analytics.canonical_fact set value = 101 where company_id = %s and value = 100", (cid,))
    assert c.execute(view, (cid,)).fetchall() == [("diluted_eps", Decimal("4.00"), 2)]
    assert _inputs(c, cid, con["weighted_basic_shares"]) == [(101, None, None)]


def test_the_writer_writes_the_new_columns_and_rollback_restores_0143(db):
    c, cid, con = db
    c.execute(_file("0156"))
    c.commit()
    row = dict(company_id=cid, ticker="X", data_point="weighted_basic_shares", period_end=str(Y23[1]), display="SHOWN_VALUE",
               shown_value="200", _filed_value="100", _basis_factor=Decimal(2), _badge="derived:split_rebased(2, a)")
    cds.write_display_state(c, cds.state_rows([row], [], "run", "v"))
    assert c.execute(
        "select value, as_filed_value, basis_factor from analytics.cell_display_state where company_id = %s", (cid,)
    ).fetchall() == [(200, 100, 2)]
    header = _file("0156").split("-- ROLLBACK: ")[1].split("\nalter table analytics.cell_display_state\n")[0]
    lines = [ln.removeprefix("--").strip() for ln in header.splitlines()]
    text = "\n".join(lines)
    old_view = text[text.index("create or replace view analytics.shown_cell as"):]
    drops = text[:text.index("create or replace view")].replace("recreate it with the statement below;", "")
    c.execute(drops)
    c.execute(old_view)
    cols = c.execute(
        "select count(*) from information_schema.columns where table_schema = 'analytics' and table_name = 'shown_cell'"
    ).fetchone()[0]
    assert cols == len(cds.VIEW_COLUMNS)


FY = {(2023, "FY"): (Decimal("4"), [1], Y23[0], Y23[1]), (2024, "FY"): (Decimal("5"), [2], Y24[0], Y24[1])}


@pytest.mark.parametrize("factors, reason", [({(Y23[1], "FY"): Decimal(4)}, "split_basis_mismatch"), ({}, None),
                                            ({(Y23[1], "FY"): Decimal(4), (Y24[1], "FY"): Decimal(4)}, None)])
def test_per_share_growth_needs_one_basis(monkeypatch, factors, reason):
    written = []

    class Facts(dict):
        pass

    monkeypatch.setattr(ttm, "GROWTH_METRICS", {"eps_growth_yoy": ("diluted_eps", 1)})
    monkeypatch.setattr(ttm, "_load_concept_ids", lambda c, n: {"diluted_eps": 1})
    monkeypatch.setattr(ttm, "rule_enabled", lambda r: False)
    monkeypatch.setattr(ttm, "_load_company_facts", lambda *a, **k: Facts(FY))
    monkeypatch.setattr(shown_source, "basis_factors", lambda *a: factors)
    monkeypatch.setattr(ttm, "_replace_metric_rows", lambda c, i, m, rows: written.extend(rows) or {})
    monkeypatch.setattr(ttm, "_stats", lambda w: w)
    ttm._compute_growth_for_company(None, 1, {"eps_growth_yoy": 9})
    latest = next(r for r in written if r["period_end"] == Y24[1])
    assert latest["is_null_reason"] == reason
    assert (latest["value"] is None) == (reason is not None)


@pytest.mark.parametrize("factors, value, reason", [({}, 2, None), ({(date(2022, 12, 31), "FY"): Decimal(4)}, None,
                                                                   "split_basis_mismatch")])
def test_a_dividend_streak_across_a_split_is_null(monkeypatch, factors, value, reason):
    kept = []
    history = {2022: Decimal("2.0"), 2023: Decimal("2.1"), 2024: Decimal("2.2")}
    monkeypatch.setattr(dividend_streak, "_load_fy_history", lambda *a: history)
    monkeypatch.setattr(dividend_streak, "_fy_period_dates", lambda c, i, k, fy: (date(fy, 1, 1), date(fy, 12, 31)))
    monkeypatch.setattr(dividend_streak, "metrics_to_keep", lambda c, i, m, rows, w: kept.extend(rows) or True)
    monkeypatch.setattr(shown_source, "enabled", lambda: False)
    monkeypatch.setattr(shown_source, "basis_factors", lambda *a: factors)
    dividend_streak.calculate_streak_for_company(None, 1, 2, 3)
    assert (kept[0]["value"], kept[0]["is_null_reason"]) == (value, reason)


@pytest.mark.parametrize("split", [False, True])
def test_price_ratios_over_a_pre_split_per_share_value_are_null(monkeypatch, split):
    rows: list = []
    quarters = [(2024, f"Q{i}") for i in range(1, 5)]
    ends = {k: date(2024, 3 * int(k[1][1]), 28) for k in quarters}

    def series(*a):
        q = price_metrics.QuarterFacts((k, (Decimal(1), [1])) for k in quarters)
        q.end_dates, q.derived_keys = ends, set()
        return q

    class Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a):
            return self

        def executemany(self, sql, new):
            rows.extend(new)

        def fetchone(self):
            return None

        def fetchall(self):
            return []

    class Conn:
        def cursor(self):
            return Cur()

        def commit(self):
            pass

    monkeypatch.setattr(price_metrics, "_load_latest_price", lambda *a: (Decimal(40), date.today() - timedelta(days=1)))
    monkeypatch.setattr(price_metrics, "_usd_context", lambda *a: None)
    monkeypatch.setattr(price_metrics, "rule_enabled", lambda r: False)
    monkeypatch.setattr(price_metrics, "_load_quarterly_facts", series)
    monkeypatch.setattr(price_metrics, "_latest_instant_fact", lambda *a: None)
    monkeypatch.setattr(price_metrics, "_load_shares_outstanding_fallback", lambda *a: None)
    monkeypatch.setattr(price_metrics, "_load_latest_diluted_weighted_shares", lambda *a: None)
    monkeypatch.setattr(price_metrics, "_choose_shares", lambda *a: (None, "missing:shares"))
    monkeypatch.setattr(price_metrics, "metrics_to_keep", lambda *a, **k: False, raising=False)
    monkeypatch.setattr(price_metrics.usd_guard, "enforce", lambda *a: 0)
    monkeypatch.setattr(shown_source, "enabled", lambda: False)
    monkeypatch.setattr(shown_source, "basis_factors",
                        lambda c, i, name: {(ends[(2024, "Q1")], "Q"): Decimal(4)} if split else {})
    names = ("market_cap", "trailing_pe", "price_to_sales", "price_to_book", "dividend_yield", "fcf_yield")
    metric_ids = {n: i for i, n in enumerate(names)}
    concept_ids = {n: i for i, n in enumerate(price_metrics.TTM_CONCEPTS)}
    price_metrics.calculate_price_metrics_for_company(Conn(), 1, metric_ids, concept_ids)
    got = {names[r["metric_definition_id"]]: (r["value"], r["is_null_reason"]) for r in rows}
    if split:
        assert got["trailing_pe"] == (None, "split_basis_mismatch")
        assert got["dividend_yield"] == (None, "split_basis_mismatch")
    else:
        assert got["trailing_pe"] == (Decimal(10), None)
        assert got["dividend_yield"] == (Decimal("0.1"), None)
