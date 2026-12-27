"""X269 (3): the reporting-currency column wins (mapper/cell_rules.foreign_column_ids), in every resolver that picks or adds
core.fact values. Fixtures are the filing-read cases of .runs/2026-12-27-x269-usd-mixed-check.json."""

import inspect
import random
from datetime import date
from decimal import Decimal

import pytest

from scrooner_pipeline.common import unit_choice as uc
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.fsn_store import select as sel
from scrooner_pipeline.mapper import balance_identity as bi
from scrooner_pipeline.mapper import cell_rules as cr
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import concept_fallback as cf
from scrooner_pipeline.mapper import conflict_resolution as cres
from scrooner_pipeline.mapper import dedup_majority_resolver as dedup
from scrooner_pipeline.mapper import resolve
from scrooner_pipeline.sanity import tag_investigator as ti

pytestmark = pytest.mark.unit

# (fact id, company, concept, period, unit, value, authoritative) as core.fact + core.unit return them


def _rows(*cols):
    """Each column of a line has its own value (ids differ), as two currencies do."""
    return [(i, c, k, p, u, Decimal(i), True) for i, c, k, p, u in cols]


TRUSTS = _rows(
    # CurrencyShares Japanese Yen: USD on the face, the JPY principal only in Note 4 (0001193125-26-338718)
    (11, 1, 5, 100, "usd"), (12, 1, 5, 100, "jpy"),
    (13, 2, 5, 100, "gbp"), (14, 2, 5, 100, "usd"),  # British Pound
    (15, 3, 5, 100, "usd"), (16, 3, 5, 100, "eur"),  # Euro
)  # fmt: skip
CHUBB = _rows(
    (21, 4, 7, 2024, "chf/shares"),
    (22, 4, 7, 2024, "usd/shares"),
    (23, 4, 7, 2014, "usd/shares"),
    (24, 4, 7, 2014, "chf/shares"),
)
BEONE = _rows(
    (31, 5, 9, 2023, "cny"),
    (32, 5, 9, 2023, "usd"),
    (33, 5, 9, 2022, "cny"),
    (34, 5, 9, 2022, "usd"),
)
CAD_FILER = _rows((41, 6, 5, 100, "usd"), (42, 6, 5, 100, "cad"))
# Recon Technology (CIK 1442620-type RMB filer): CNY statements, a US$ translation of the latest year only
RECON = _rows(
    (51, 8, 5, 100, "cny"),
    (52, 8, 5, 100, "usd"),
    (53, 8, 9, 100, "usd"),
    (54, 8, 9, 100, "cny"),
)
ANCHORS = {
    1: {"usd": 5},
    2: {"usd": 5},
    3: {"usd": 5},
    4: {"usd": 6},
    5: {"usd": 8},
    8: {"cny": 5, "usd": 2},
}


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
        company = "x.company_id = any(%(company_id)s)"
        scopes = (company, company + " and x.concept_id = any(%(concept_id)s)")
        if sql in [uc.DUAL_CURRENCY_FACTS_SQL.format(scope=x) for x in scopes]:
            self.rows = self.conn.order(
                [
                    r
                    for r in self.conn.facts
                    if r[1] in params["company_id"]
                    and ("concept_id" not in params or r[2] in params["concept_id"])
                ]
            )
        elif sql == "select id from core.company order by id":
            self.rows = sorted({(r[1],) for r in self.conn.facts})
        elif sql == uc.ANCHOR_PERIODS_SQL:
            self.rows = self.conn.order(
                [
                    (c, u, n)
                    for c in params["ids"]
                    for u, n in ANCHORS.get(c, {}).items()
                ]
            )

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return (0,)

    def executemany(self, sql, rows):
        pass


class _Conn:
    def __init__(self, facts=()):
        self.facts, self.executed = list(facts), []
        self.order = list  # a shuffle in the row-order test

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
        (BEONE, [5], [31, 33]),
        (
            CAD_FILER,
            [6],
            [41],
        ),  # the non-USD reporter keeps CAD; its USD twin is the column left out
    ],
    ids=["currencyshares", "chubb", "beone", "cad_reporter"],
)
def test_the_reporting_currency_column_wins(facts, companies, foreign):
    assert uc.foreign_column_ids(_Conn(facts), companies) == foreign


def test_non_money_units_are_left_alone():
    facts = _rows(
        (3, 9, 6, 1, "shares"),
        (4, 9, 6, 1, "pure"),
        (5, 9, 8, 1, "usd/eur"),
        (6, 9, 8, 1, "usd"),
    )
    assert uc.foreign_column_ids(_Conn(facts), [9]) == []
    assert (
        uc.unit_currency("CHF/shares") == "CHF" and uc.unit_currency("usd/eur") is None
    )
    assert uc.unit_currency("usn") == "USD"


def _col(ref, unit, value, authoritative=True, line=1):
    return (ref, line, unit, Decimal(value), authoritative)


@pytest.mark.parametrize(
    "columns,reporting,excluded",
    [
        ([_col(1, "chf", 1)], "USD", []),  # a lone column is the line
        (
            [_col(1, "chf", 1), _col(2, "eur", 2)],
            "USD",
            [1, 2],
        ),  # two foreign currencies, no USD: held
        (
            [_col(1, "usd", 1), _col(2, "eur", 2)],
            "CAD",
            [2],
        ),  # the company's column is not there: USD
        (
            [_col(1, "usd", 5), _col(2, "usd/shares", 5)],
            "USD",
            [1],
        ),  # one figure twice: kept once
        (
            [_col(1, "usd", 5), _col(2, "usd/shares", 6)],
            "USD",
            [1, 2],
        ),  # two figures: never pick one
        (
            [_col(1, "usd", 5), _col(2, "usd", 6, False)],
            "USD",
            [],
        ),  # one unit: authority decides, not this
        (
            [_col(1, "usd", 5, False), _col(2, "chf", 6)],
            "USD",
            [2],
        ),  # the twin counts though not authoritative
    ],
)
def test_excluded_columns(columns, reporting, excluded):
    assert sorted(uc.excluded_columns(columns, reporting)) == excluded


def test_no_scope_reads_nothing():
    conn = _Conn(CHUBB)
    assert (
        uc.foreign_column_ids(conn, []) == []
        and uc.foreign_column_ids(conn) == []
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
    assert _param_after(sql, params, "f.id <> all(%s::bigint[])") == [31, 33]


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
    drop = set(uc.foreign_column_ids(_Conn(_rows(*facts)), [4]))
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
def test_a_convenience_translation_does_not_make_a_usd_reporter(
    monkeypatch, periods, code
):
    monkeypatch.setitem(ANCHORS, 8, periods)
    assert uc.resolver_currencies(_Conn(), [8])[8] == (code or "USD")


def test_recon_keeps_its_statement_currency():
    assert uc.foreign_column_ids(_Conn(RECON), [8]) == [52, 53]


@pytest.mark.parametrize(
    "periods,expected",
    [({"usd": 5, "eur": 1}, "USD"), ({"eur": 5}, "USD")],
    ids=["stray_eur_fact", "mistagged_unit"],
)
def test_a_fail_closed_hide_does_not_turn_usd_columns_foreign(
    monkeypatch, periods, expected
):
    """The hide may flag a company with USD anchors (fail closed): the column choice still keeps USD."""
    monkeypatch.setitem(ANCHORS, 8, periods)
    monkeypatch.setattr(
        usd_guard,
        "non_usd_companies",
        lambda _c, ids, chunk=40: {i: "EUR" for i in ids} if "usd" in periods else {},
    )
    assert uc.resolver_currencies(_Conn(), [8])[8] == expected


# ---- row order never changes what a resolver reads -------------------------------------------------------------------

MIXED = (
    CHUBB
    + BEONE
    + _rows(
        (61, 9, 5, 1, "chf"),
        (62, 9, 5, 1, "eur"),
        (63, 9, 5, 2, "usd"),
        (64, 9, 5, 2, "usd/shares"),
    )
    + [
        (65, 9, 7, 3, "usd", Decimal(7), True),
        (66, 9, 7, 3, "usd/shares", Decimal(7), True),
    ]
)


def _shuffled(seed):
    def order(rows):
        rows = list(rows)
        random.Random(seed).shuffle(rows)
        return rows

    return order


def _ids(seed):
    conn = _Conn(MIXED)
    conn.order = _shuffled(seed)
    return uc.foreign_column_ids(conn, [4, 5, 9])


def test_row_order_never_changes_the_unit_choice():
    first = _ids(0)
    assert first == [21, 24, 31, 33, 61, 62, 63, 64, 65]
    for seed in range(1, 60):
        assert _ids(seed) == first, seed


def test_row_order_never_changes_what_the_resolvers_select():
    """resolve, total_debt and company_tag_map, with every row the database returns shuffled."""
    results = []
    for seed in range(25):
        conn = _Conn(MIXED)
        conn.order = _shuffled(seed)
        excluded = uc.foreign_column_ids(conn, [9])
        conn.executed.clear()
        resolve._load_facts(conn, 9, {5, 7})
        ctm._load_fact_vintages(conn, 9, {("us-gaap", "Cash")})
        bound = [
            p
            for _s, params in conn.executed
            for p in (params if isinstance(params, tuple) else ())
            if p == excluded
        ]
        results.append((excluded, len(bound)))
    assert len({repr(r) for r in results}) == 1 and results[0][1] == 2


def test_row_order_never_changes_the_xbrl_print_chosen():
    end = date(2024, 12, 31)
    rows = [
        ("Dps", 1, end, 4, Decimal("3.15"), "CHF"),
        ("Dps", 2, end, 4, Decimal("3.59"), "USD"),
        ("Cash", 3, end, 0, Decimal(1), "CHF"),
        ("Cash", 4, end, 0, Decimal(2), "EUR"),
    ]
    kept = {
        tuple(
            sorted(r[1] for r in ctm._reporting_prints(_Conn(), 4, _shuffled(s)(rows)))
        )
        for s in range(25)
    }
    assert kept == {(2,)}


def test_row_order_never_changes_the_gate_prints():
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
        ("acc", "Dps", end, 4, Decimal(v), 2, i, u)
        for i, v, u in ((1, "3.15", "CHF"), (3, "3.59", "USD"), (2, "3.6", "USD"))
    ]
    seen = set()
    for seed in range(12):

        class C(_Conn):
            def cursor(self, seed=seed):
                outer = self

                class K(_Cur):
                    def execute(self, sql, params=None):
                        self.rows = (
                            [copy]
                            if sql == cr.AUTHORITY_COPIES_SQL
                            else _shuffled(seed)(prints)
                        )

                return K(outer)

        fsn = cr.authority_inputs(C(), [{"source_fact_ids": [22]}])[2]
        seen.add(tuple(p[2] for p in fsn[("acc", "Dps", end, 4)]))
    assert seen == {(2, 3)}


# ---- the FSN select path ---------------------------------------------------------------------------------------------


def test_fsn_select_reads_the_resolver_column():
    assert sel.column_unit("USD", "CNY") == ("CNY", "CNY")
    assert sel.column_unit("USD/shares", "CNY") == ("CNY/shares", "CNY")
    assert sel.column_unit("USD/shares", "USD") == ("USD/shares", "USD")
    assert sel.column_unit("shares", "CNY") == ("shares", "shares")


def test_select_company_filters_prints_by_the_company_column(monkeypatch):
    seen = []
    monkeypatch.setattr(
        sel,
        "load_company",
        lambda _c, _i: {"prints": {"revenue": []}, "filings": {}, "members": {}},
    )
    monkeypatch.setattr(
        sel,
        "select_concept",
        lambda *_a, **k: seen.append((k["unit"], k["derive"])) or [],
    )
    monkeypatch.setattr(sel, "apply_period_rules", lambda _n, cells, *_a, **_k: cells)
    monkeypatch.setattr(sel, "load_period_rules", lambda *_a: [])
    sel.select_company(_Conn(), 8)
    sel.select_company(_Conn(), 4)
    assert seen == [("CNY", True), ("USD", True)]


# ---- the other canonical_fact writers go through the same function ---------------------------------------------------

FILL_GROUP = (
    5,
    2023,
    [Decimal(31), Decimal(32)],
    [31, 32],
    [date(2024, 1, 1), date(2024, 2, 1)],
)


def test_conflict_fill_groups_lose_the_foreign_column(monkeypatch):
    mapped = [(c,) for c in sorted({r[2] for r in BEONE})]
    monkeypatch.setattr(
        _Cur,
        "fetchall",
        lambda self: (
            mapped
            if "analytics.concept_mapping" in self.conn.executed[-1][0]
            else self.rows
        ),
    )
    conn = _Conn(BEONE)
    assert (
        cres._drop_foreign_columns(conn, 1, [FILL_GROUP]) == []
    )  # one value left: no conflict to fill
    wide = (
        5,
        2023,
        [Decimal(31), Decimal(32), Decimal(99)],
        [31, 32, 999],
        [date(2024, 1, 1)] * 3,
    )
    (kept,) = cres._drop_foreign_columns(conn, 1, [wide])
    assert kept[3] == [32, 999] and kept[2] == [Decimal(32), Decimal(99)]


def test_conflict_group_loader_routes_through_it(monkeypatch):
    seen = []
    monkeypatch.setattr(
        cres,
        "_drop_foreign_columns",
        lambda _c, p, g: seen.append((p, g)) or ["filtered"],
    )
    assert cres._load_conflict_groups(_Conn(), 3, periodic_only=False) == [
        "filtered"
    ] and seen == [(3, [])]


@pytest.mark.parametrize(
    "load",
    [
        lambda c: ti.find_candidate_tags(c, 4, "dividends_per_share", 2024),
        lambda c: ti._load_all_facts_for_tag(c, 4, "us-gaap", "Dps"),
        lambda c: ti._load_tags_for_company(c, 4, "dividends_per_share"),
    ],
    ids=["candidates", "facts_for_tag", "tags_for_company"],
)
def test_tag_investigator_leaves_the_foreign_column_out(load):
    conn = _Conn(CHUBB)
    load(conn)
    sql, params = conn.executed[-1]
    assert "f.id <> all(%s::bigint[])" in sql and params[-1] == [21, 24]


def test_dedup_majority_leaves_the_foreign_column_out(monkeypatch):
    concepts = sorted({r[2] for r in CHUBB})

    def answer(cur):
        sql = cur.conn.executed[-1][0]
        if "candidate_periods" in sql:
            return [(4, 2024)]
        return cur.rows

    monkeypatch.setattr(dedup, "_concept_id", lambda _c, _n: 7)
    monkeypatch.setattr(dedup, "_mapped_concept_ids", lambda _c, _i: concepts)
    monkeypatch.setattr(_Cur, "fetchall", answer)
    conn = _Conn(CHUBB)
    dedup.resolve_majority_vote_for_concept(
        conn, "dividends_per_share", "dividends_per_share_resolved"
    )
    sql, params = next(x for x in conn.executed if "f.period_id = any(%s)" in x[0])
    assert params[-1] == [21, 24]


def test_balance_identity_read_is_filtered():
    """plan_identity's by-filing read binds the excluded ids (the whole plan needs a schema: DB tests cover it)."""
    src = inspect.getsource(bi.plan_identity)
    assert (
        "f.id <> all(%s::bigint[])" in src
        and "unit_choice.foreign_column_ids(conn, part)" in src
    )


def test_company_and_concept_scope_reads_only_those_concepts():
    conn = _Conn(CHUBB)
    assert uc.foreign_column_ids(conn, [4], [7]) == [21, 24]
    assert uc.foreign_column_ids(conn, [4], [999]) == []


@pytest.mark.parametrize("currency", ["USD", "CNY"])
def test_note_values_are_read_in_the_resolver_currency(currency):
    seen = []

    class Rows:
        def fetchall(self):
            return []

    class Conn:
        def execute(self, sql, params):
            seen.append(params)
            return Rows()

    sel.load_note_values(Conn(), 4, "interest_expense_resolved", currency=currency)
    assert seen[0][1] == currency
