"""X269 (3): the reporting-currency column wins (mapper/cell_rules.foreign_column_ids), in every resolver that picks or adds
core.fact values. Fixtures are the filing-read cases of .runs/2026-12-27-x269-usd-mixed-check.json."""

from datetime import date
from decimal import Decimal

import pytest
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.mapper import cell_rules as cr
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import concept_fallback as cf
from scrooner_pipeline.mapper import resolve

pytestmark = pytest.mark.unit

# (fact id, company, concept, period, unit) as core.fact + core.unit return them
TRUSTS = [
    # CurrencyShares Japanese Yen: USD on the face, the JPY principal only in Note 4 (0001193125-26-338718)
    (11, 1, 5, 100, "usd"), (12, 1, 5, 100, "jpy"),
    (13, 2, 5, 100, "gbp"), (14, 2, 5, 100, "usd"),  # British Pound
    (15, 3, 5, 100, "usd"), (16, 3, 5, 100, "eur"),  # Euro
]  # fmt: skip
CHUBB = [
    (21, 4, 7, 2024, "chf/shares"),
    (22, 4, 7, 2024, "usd/shares"),
    (23, 4, 7, 2014, "usd/shares"),
    (24, 4, 7, 2014, "chf/shares"),
]
BEONE = [
    (31, 5, 9, 2023, "cny"),
    (32, 5, 9, 2023, "usd"),
    (33, 5, 9, 2022, "cny"),
]  # 2022 here: no USD column, left alone
CAD_FILER = [(41, 6, 5, 100, "usd"), (42, 6, 5, 100, "cad")]


class _Cur:
    def __init__(self, conn):
        self.conn, self.rows = conn, []

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        self.rows = []
        if sql == cr.DUAL_CURRENCY_FACTS_SQL.format(
            scope="x.company_id = any(%(company_id)s)"
        ):
            self.rows = [r for r in self.conn.facts if r[1] in params["company_id"]]
        elif sql == cr.DUAL_CURRENCY_FACTS_SQL.format(
            scope="x.concept_id = any(%(concept_id)s)"
        ):
            self.rows = [r for r in self.conn.facts if r[2] in params["concept_id"]]

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return (0,)

    def executemany(self, sql, rows):
        pass


class _Conn:
    def __init__(self, facts=()):
        self.facts, self.executed = list(facts), []

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass


@pytest.fixture(autouse=True)
def currencies(monkeypatch):
    """Company 6 reports in CAD; every other company has USD anchors (not flagged). The shared read is common/usd_guard."""
    monkeypatch.setattr(
        usd_guard,
        "non_usd_companies",
        lambda _c, ids, chunk=40: {i: "CAD" for i in ids if i == 6},
    )


@pytest.mark.parametrize(
    "facts,companies,foreign",
    [
        (TRUSTS, [1, 2, 3], [12, 13, 16]),
        (CHUBB, [4], [21, 24]),
        (BEONE, [5], [31]),
        (
            CAD_FILER,
            [6],
            [41],
        ),  # the non-USD reporter keeps CAD; its USD twin is the column left out
    ],
    ids=["currencyshares", "chubb", "beone", "cad_reporter"],
)
def test_the_reporting_currency_column_wins(facts, companies, foreign):
    assert cr.foreign_column_ids(_Conn(facts), companies) == foreign


def test_a_line_without_a_reporting_currency_column_and_non_money_units_are_left_alone():
    facts = [
        (1, 9, 5, 1, "chf"),
        (2, 9, 5, 2, "usd"),
        (3, 9, 6, 1, "shares"),
        (4, 9, 6, 1, "pure"),
        (5, 9, 8, 1, "usd/eur"),
        (6, 9, 8, 1, "usd"),
    ]
    assert cr.foreign_column_ids(_Conn(facts), [9]) == []
    assert (
        cr.unit_currency("CHF/shares") == "CHF" and cr.unit_currency("usd/eur") is None
    )


def test_no_scope_reads_nothing():
    conn = _Conn(CHUBB)
    assert (
        cr.foreign_column_ids(conn, []) == []
        and cr.foreign_column_ids(conn) == []
        and conn.executed == []
    )


def _param_after(sql, params, clause):
    """The parameter bound to the `%s` of `clause` (a positional query)."""
    assert clause in sql
    return params[sql[: sql.index(clause) + len(clause)].count("%s") - 1]


def test_resolve_leaves_the_foreign_column_out():
    conn = _Conn(CHUBB)
    resolve._load_facts(conn, 4, {7})
    sql, params = conn.executed[-1]
    assert _param_after(sql, params, "id <> all(%s::bigint[])") == [21, 24]
    assert "is_authoritative" in sql


def test_company_tag_map_leaves_the_foreign_column_out_before_it_ranks_filings(
    monkeypatch,
):
    conn = _Conn(CHUBB)
    ctm._load_fact_vintages(
        conn, 4, {("us-gaap", "CommonStockDividendsPerShareDeclared")}
    )
    sql, params = conn.executed[-1]
    assert _param_after(sql, params, "f.id <> all(%s::bigint[])") == [21, 24]
    conn = _Conn(CHUBB)
    ctm._merge_predecessor_facts(conn, 4, {("us-gaap", "Cash")}, {})
    sql, params = conn.executed[-1]
    assert "f.id <> all(%s::bigint[])" in sql and len(params) == 3


def test_company_tag_map_predecessor_columns_are_judged_on_the_predecessor():
    class C(_Conn):
        def cursor(self):
            outer = self

            class K(_Cur):
                def execute(self, sql, params=None):
                    super().execute(sql, params)
                    if sql.startswith("select pc.id"):
                        self.rows = [(4,)]

            return K(outer)

    conn = C(CHUBB)
    ctm._merge_predecessor_facts(conn, 99, {("us-gaap", "Cash")}, {})
    sql, params = conn.executed[-1]
    assert _param_after(sql, params, "f.id <> all(%s::bigint[])") == [21, 24]


def test_xbrl_prints_of_a_foreign_column_are_dropped():
    end = date(2024, 12, 31)
    chf = ("Dps", 1, end, 4, Decimal("3.15"), "CHF")
    usd = ("Dps", 2, end, 4, Decimal("3.59"), "USD")
    other_year = ("Dps", 3, date(2013, 12, 31), 4, Decimal("2.02"), "CHF")
    assert ctm._reporting_prints(_Conn(), 4, [chf, usd, other_year]) == [
        usd,
        other_year,
    ]
    assert (
        ctm._reporting_prints(
            _Conn(),
            6,
            [
                ("Cash", 1, end, 0, Decimal(1), "CAD"),
                ("Cash", 2, end, 0, Decimal(2), "USD"),
            ],
        )[0][-1]
        == "CAD"
    )


def test_total_debt_leaves_the_rmb_column_out(monkeypatch):
    conn = _Conn(BEONE)
    monkeypatch.setattr(cf, "_concept_id", lambda _c, _n: 1)
    monkeypatch.setattr(
        _Cur,
        "fetchall",
        lambda self: (
            [(5,)]
            if "select c.id from core.company" in self.conn.executed[-1][0]
            else self.rows
        ),
    )
    cf.resolve_total_debt_components(conn, {"0001651308"})
    sql, params = next(x for x in conn.executed if "distinct on (f.company_id" in x[0])
    assert _param_after(sql, params, "f.id <> all(%s::bigint[])") == [31]


@pytest.mark.parametrize(
    "run,clause",
    [
        (
            lambda c: cf.resolve_depreciation_and_amortization_max(c),
            "f.is_authoritative = true and f.id <> all(%(foreign)s::bigint[])",
        ),
        (
            lambda c: cf.resolve_capex_with_software(c),
            "f.is_authoritative = true and f.id <> all(%(foreign)s::bigint[])",
        ),
        (
            lambda c: cf.resolve_balance_sheet_identity_fallback(c, "r", "a", "o", 1),
            "f.is_authoritative = true and f.id <> all(%(foreign)s::bigint[])",
        ),
    ],
    ids=["d_and_a", "capex_software", "balance_identity"],
)
def test_population_wide_readers_leave_the_foreign_column_out(monkeypatch, run, clause):
    conn = _Conn(CHUBB)
    conn.rowcount = 0
    monkeypatch.setattr(cf, "_concept_id", lambda _c, _n: 1)
    monkeypatch.setattr(_Cur, "rowcount", 0, raising=False)
    monkeypatch.setattr(
        _Cur,
        "fetchall",
        lambda self: (
            [(7,)]
            if self.conn.executed[-1][0].startswith("select id from core.concept")
            else self.rows
        ),
    )
    run(conn)
    sql, params = next(x for x in conn.executed if clause in x[0])
    assert params["foreign"] == [21, 24]


def test_chubb_usd_series_gives_a_streak_of_ten():
    # 0000896159 dividend table, CHF and USD columns 2014..2025 (check file, FILING_READ)
    usd = "2.70 2.66 2.74 2.82 2.90 2.98 3.09 3.18 3.29 3.41 3.59 3.82".split()
    chf = "2.47 2.56 2.70 2.76 2.84 2.94 2.89 2.88 3.11 3.05 3.15 3.18".split()
    facts = []
    for n, year in enumerate(range(2014, 2026)):
        # the CHF row comes last: a selector that keys by (concept, period) alone takes it
        facts += [
            (100 + n, 4, 7, year, "usd/shares"),
            (200 + n, 4, 7, year, "chf/shares"),
        ]
    drop = set(cr.foreign_column_ids(_Conn(facts), [4]))
    value = {
        i: Decimal(v)
        for base, col in ((100, usd), (200, chf))
        for i, v in enumerate(col, base)
    }
    series = {year: value[i] for i, _c, _k, year, _u in facts if i not in drop}
    streak, fy = 0, max(series)
    while fy - 1 in series and series[fy] > series[fy - 1]:
        streak, fy = streak + 1, fy - 1
    assert streak == 10


def test_authority_inputs_keep_only_prints_in_the_cited_currency():
    end = date(2024, 12, 31)
    copy = (
        22,
        4,
        7,
        9,
        2024,
        Decimal("3.59"),
        False,
        False,
        "acc",
        "10-K",
        date(2025, 2, 1),
        "Dps",
        date(2024, 1, 1),
        end,
        "duration",
        "usd/shares",
    )
    prints = [
        ("acc", "Dps", end, 4, Decimal("3.15"), 2, 1, "CHF"),
        ("acc", "Dps", end, 4, Decimal("3.59"), 2, 2, "USD"),
    ]

    class C(_Conn):
        def cursor(self):
            outer = self

            class K(_Cur):
                def execute(self, sql, params=None):
                    self.rows = [copy] if sql == cr.AUTHORITY_COPIES_SQL else prints

            return K(outer)

    copies, _siblings, fsn = cr.authority_inputs(C(), [{"source_fact_ids": [22]}])
    assert copies[22].currency == "USD"
    assert fsn[("acc", "Dps", end, 4)] == [(Decimal("3.59"), 2, 2)]


@pytest.mark.parametrize(
    "periods,code",
    [
        (
            {"cny": 5, "usd": 2},
            "CNY",
        ),  # Scienjoy, MicroAlgo: RMB statements, US$ translation of the latest year
        ({"usd": 5}, None),
        ({"eur": 5}, None),  # Coda Octopus: a mistagged unit, no USD beside it
        (
            {"chf": 5, "usd": 5},
            None,
        ),  # a full second column is not a translation: USD wins
        ({"usd": 5, "cad": 1}, None),
    ],
)
def test_a_convenience_translation_does_not_make_a_usd_reporter(periods, code):
    class C(_Conn):
        def cursor(self):
            outer = self

            class K(_Cur):
                def execute(self, sql, params=None):
                    self.rows = (
                        [(8, u, n) for u, n in periods.items()]
                        if sql == cr.ANCHOR_PERIODS_SQL
                        else []
                    )

            return K(outer)

    assert cr.resolver_currencies(C(), [8]).get(8) == code
    # the lines of an RMB statement company keep RMB
    facts = [(1, 8, 5, 1, "cny"), (2, 8, 5, 1, "usd")]

    class D(C):
        def cursor(self):
            inner, outer = C.cursor(self), self

            class K(_Cur):
                def execute(self, sql, params=None):
                    if sql == cr.ANCHOR_PERIODS_SQL:
                        inner.execute(sql, params)
                        self.rows = inner.rows
                    else:
                        super().execute(sql, params)

            return K(outer)

    if set(periods) == {"cny", "usd"}:
        assert cr.foreign_column_ids(D(facts), [8]) == [2]
