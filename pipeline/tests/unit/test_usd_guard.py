"""A non-USD reporter yields no USD money metric (common/usd_guard.py)."""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import scrooner_pipeline
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.screener import missing_reasons, resolve

CAD_CO, USD_CO = 241, 5
END = date(2025, 12, 31)
MIXED, UNPROVEN = usd_guard.MIXED_INPUTS_REASON, usd_guard.UNPROVEN_INPUTS_REASON
METRICS = {
    1: "ebitda",
    2: "ev_ebitda",
    3: "gross_margin",
    4: "market_cap",
    5: "unknown_metric",
}
WITHHELD_IDS = {1, 2, 5}


class _Cursor:
    def __init__(self, conn):
        self.conn, self.rows, self.rowcount = conn, [], 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        c = self.conn
        c.log.append((sql, params))
        if (
            "from unnest(%(ids)s::bigint[]) as c(cid)\ncross join lateral (\n    select f.id"
            in sql
        ):
            self.rows = [(i, c.fsn[i]) for i in params["ids"] if i in c.fsn]
        elif "unnest(v.source_fact_ids)" in sql:
            self.rows = [
                (cid, *row) for cid in params[0] for row in c.sources.get(cid, [])
            ]
        elif "from analytics.canonical_fact" in sql:
            self.rows = [
                (cid, unit.rstrip("="), unit.endswith("="))
                for cid in params["ids"]
                for unit in c.inputs.get(cid, ())
            ]
        elif "from core.fact" in sql:
            self.rows = [(i, u) for i in params["ids"] for u in c.core.get(i, ())]
        elif "update analytics.metric_value" in sql:
            self.rows, self.rowcount = [], 2
        elif "metric_name <> all(%s)" in sql:
            ids, safe = params
            self.rows = [(i,) for i in ids if METRICS[i] not in safe]
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, fsn=None, core=None, sources=None, inputs=None):
        self.fsn, self.core, self.log = fsn or {}, core or {}, []
        self.sources = sources or {}
        self.inputs = inputs or {}

    def cursor(self):
        return _Cursor(self)

    def updates(self):
        return [p for s, p in self.log if "update analytics.metric_value" in s]


def test_neutral_set_holds_no_money_and_no_price_ratio():
    neutral = usd_guard.currency_neutral_metrics()
    for name in (
        "ebitda", "fcf", "net_cash", "working_capital", "book_value_per_share", "fcf_per_share",
        "cash_returned_to_shareholders", "ev_ebitda", "ev_sales", "trailing_pe", "price_to_sales",
        "price_to_book", "dividend_yield", "buyback_yield", "total_shareholder_yield", "fcf_yield",
        "peg_ratio", "ar_change_reconciliation_gap", "net_interest_income",
    ):  # fmt: skip
        assert name not in neutral, name
    for name in (
        "gross_margin",
        "roe",
        "current_ratio",
        "revenue_growth_yoy",
        "market_cap",
    ):
        assert name in neutral, name


def test_enforce_blanks_a_cad_company_and_leaves_usd_alone():
    conn = _Conn(fsn={CAD_CO: "CAD", USD_CO: "USD"})
    assert usd_guard.enforce(conn, USD_CO) == 0
    assert conn.updates() == []
    usd_guard.enforce(conn, CAD_CO)
    ((reason, company_id, neutral),) = conn.updates()
    assert (reason, company_id) == ("non_usd_reporting", CAD_CO)
    assert "ebitda" not in neutral and "gross_margin" in neutral


def _sources(*values):
    """Rows of SOURCE_UNITS_SQL: a unit ending "=" has an equal USD copy in the same filing; no unit: no source fact."""
    return [
        (
            value_id,
            metric,
            END,
            "FY",
            unit and unit.rstrip("="),
            bool(unit) and unit.endswith("="),
        )
        for value_id, metric, *units in values
        for unit in units or [None]
    ]


def test_a_usd_reporters_value_from_another_currency_is_held():
    """MLGO FY2021: cfo/cfi/cff only in CNY, capex in USD, the company read as a USD reporter."""
    rows = _sources(
        (1, "ebitda", "cny"),  # an amount in another currency
        (2, "ev_ebitda", "cny", "usd"),
        (3, "gross_margin", "cny"),  # one currency over itself: a ratio stands
        (4, "gross_margin", "cny", "usd"),  # a ratio that mixes two
        (5, "ebitda", "usd"),
        (6, "gross_margin", "cny/shares", "cny"),
        (7, "ebitda", "usd", "shares"),
    )
    conn = _Conn(fsn={USD_CO: "USD"}, sources={USD_CO: rows})
    assert usd_guard.enforce(conn, USD_CO) == 3
    assert _held(conn) == {
        "not yet verified: printed_currency_mismatch": [1],
        MIXED: [2, 4],
    }


@pytest.mark.parametrize(
    "rows",
    [
        # UNM 10-Q 0000005513-23-000126: EPS 1.19 / 1.18 tagged AUD/shares, the same figures in USD/shares
        [(1, "ebitda", "aud/shares="), (2, "gross_margin", "aud/shares=", "usd")],
        # LFWD 10-K 0001178913-24-000730: EPS (0.27) tagged ILS/shares beside USD/shares
        [(1, "ebitda", "ils/shares="), (2, "gross_margin", "ils/shares=", "usd")],
        # URG 10-K 0001558370-20-001802: equity 51,847,000 tagged CAD in the equity statement, USD on the balance sheet
        [(1, "ebitda", "cad="), (2, "gross_margin", "cad=", "usd")],
        # SMTK 10-K/A 0001558370-22-013870: pretax loss (17,126,000) tagged USN, with and without a USD copy
        [(1, "ebitda", "usn="), (2, "gross_margin", "usn", "usd"), (3, "ebitda", "usn")],
    ],
    ids=["UNM", "LFWD", "URG", "SMTK"],
)
def test_a_unit_tag_slip_on_a_us_dollar_amount_is_served(rows):
    conn = _Conn(fsn={USD_CO: "USD"}, sources={USD_CO: _sources(*rows)})
    assert usd_guard.enforce(conn, USD_CO) == 0
    assert not conn.updates()


@pytest.mark.parametrize(
    "row",
    [
        (1, "fcf", "cny", "usd"),  # MLGO FY2025: a mixed subtraction
        (1, "ebitda", "eur"),  # FOCL FY2023
        (1, "net_change_in_cash", "cny"),  # MLGO FY2021
        (1, "net_change_in_cash", "cny", "usd="),  # SJ: no equal USD copy of the CNY figure
    ],
    ids=["MLGO-FY25", "FOCL", "MLGO-FY21", "SJ"],
)
def test_a_figure_in_another_currency_stays_held(row):
    conn = _Conn(fsn={USD_CO: "USD"}, sources={USD_CO: _sources(row)})
    assert usd_guard.enforce(conn, USD_CO) == 1


@pytest.mark.parametrize(
    "units,expected",
    [
        (["cad"], "CAD"),
        (["cny", "usd"], "CNY"),
        (["usd"], None),
        (["shares"], None),
        ([], None),
    ],
)
def test_filer_without_an_fsn_annual_report_is_read_from_core(units, expected):
    conn = _Conn(core={7: units})
    assert usd_guard.non_usd_companies(conn, [7]).get(7) == expected


def test_screener_never_resolves_a_cad_amount():
    conn = _Conn(fsn={CAD_CO: "CAD", USD_CO: "USD"})
    result = {
        (cid, mid): {"value": Decimal("7909000000"), "is_null_reason": None}
        for cid in (CAD_CO, USD_CO)
        for mid in METRICS
    }
    hidden = resolve._suppress_non_usd(conn, result, list(METRICS))
    assert hidden == len(WITHHELD_IDS)
    for (cid, mid), data in result.items():
        gone = cid == CAD_CO and mid in WITHHELD_IDS
        assert (data["value"] is None) is gone, (cid, mid)
        assert data["is_null_reason"] == ("non_usd_reporting" if gone else None)


def test_resolve_applies_the_rule(monkeypatch):
    seen = []
    monkeypatch.setattr(resolve, "_suppress_non_usd", lambda *a: seen.append(a) or 0)
    monkeypatch.setattr(resolve, "_suppress_for_banks", lambda *a: 0)
    monkeypatch.setattr(resolve, "_suppress_stale", lambda *a: 0)

    class Plain(_Conn):
        def cursor(self):
            cur = _Cursor(self)
            cur.execute = lambda *a: None
            return cur

    resolve.resolve_most_recent_values(Plain(), [1], as_of=date(2026, 12, 25))
    assert len(seen) == 1


def test_the_reason_has_its_own_label():
    entry = missing_reasons.reason_entry("non_usd_reporting")
    assert entry["label"].startswith("Reported in a non-USD currency")


def test_every_metric_value_writer_enforces_the_guard():
    root = Path(scrooner_pipeline.__file__).parent
    writers = [
        p
        for p in root.rglob("*.py")
        if re.search(r"insert\s+into\s+analytics\.metric_value\b", p.read_text())
        and p.name
        != "shown_path_dry_run.py"  # intercepts the statements, writes nothing
    ]
    assert len(writers) >= 10
    for path in writers:
        text = path.read_text()
        start = re.search(r"insert\s+into\s+analytics\.metric_value\b", text).start()
        tail = text[start:]
        assert re.search(
            r"usd_guard\.enforce\(conn, company_id\)\n\s+conn\.commit\(\)", tail
        ), path.name


def _held(conn):
    """reason -> value ids of the per-row holds (the non_usd_reporting blanket is by company)."""
    return {p[0]: p[1] for p in conn.updates() if len(p) == 2}


@pytest.mark.parametrize(
    "company,currency,rows",
    [
        # MLGO FY2025 (0001829126-26-002991): fcf 17,440,565 = RMB 17,441,724 - US$1,159
        (USD_CO, "USD", [(1, "fcf", "cny", "usd")]),
        # Enbridge (CIK 1009922): CAD reporter, fcf from CAD and USD facts; a ratio too
        (CAD_CO, "CAD", [(1, "fcf", "cad", "usd"), (2, "fcf_margin", "cad", "usd")]),
    ],
    ids=["MLGO", "ENB"],
)
def test_mixed_inputs_hold_every_reporter(company, currency, rows):
    conn = _Conn(fsn={company: currency}, sources={company: _sources(*rows)})
    usd_guard.enforce(conn, company)
    assert _held(conn) == {MIXED: [r[0] for r in rows]}


@pytest.mark.parametrize(
    "rows",
    [
        [(1, "gross_margin", "cad", "cad")],  # a non-USD reporter's own currency
        [(1, "gross_margin", "cad", "shares")],  # a share-count denominator
        [(1, "gross_margin", "cad/shares", "cad", "pure")],
        [(1, "gross_margin", "cad=", "usd"), (2, "gross_margin", "usn", "usd")],
    ],
    ids=["all-CAD", "shares", "per-share", "twin-USN"],
)
def test_one_currency_is_not_mixed(rows):
    conn = _Conn(fsn={CAD_CO: "CAD"}, sources={CAD_CO: _sources(*rows)})
    usd_guard.enforce(conn, CAD_CO)
    assert _held(conn) == {}


@pytest.mark.parametrize(
    "company,currency,inputs",
    [
        (USD_CO, "USD", ["usd", "shares"]),
        (CAD_CO, "CAD", ["cad", "cad/shares"]),
        (CAD_CO, "CAD", ["aud=", "usd"]),
    ],
)
def test_a_ratio_without_lineage_inherits_a_single_input_currency(
    company, currency, inputs
):
    conn = _Conn(
        fsn={company: currency},
        sources={company: _sources((1, "roe"), (2, "zero_debt"))},
        inputs={company: inputs},
    )
    usd_guard.enforce(conn, company)
    assert _held(conn) == {}


@pytest.mark.parametrize("company,currency", [(USD_CO, "USD"), (CAD_CO, "CAD")])
def test_a_ratio_without_lineage_is_held_as_unproven(company, currency):
    rows = _sources(
        (1, "roe"),  # inputs are concepts, not metrics
        (2, "debt_to_ebitda"),  # a ttm formula
        (3, "share_dilution_trend"),  # share counts only
    )
    conn = _Conn(
        fsn={company: currency},
        sources={company: rows},
        inputs={company: ["cad", "usd"]},
    )
    usd_guard.enforce(conn, company)
    assert _held(conn) == {UNPROVEN: [1, 2]}


def test_a_ratio_without_any_known_input_currency_is_held_as_unproven():
    conn = _Conn(fsn={USD_CO: "USD"}, sources={USD_CO: _sources((1, "roe"))})
    usd_guard.enforce(conn, USD_CO)
    assert _held(conn) == {UNPROVEN: [1]}


@pytest.mark.parametrize(
    "units,expected",
    [
        (("usd", "usd", "usd"), {}),
        (("cad", "usd", "cad"), {MIXED: [4]}),
        (("usd", "usd", None), {UNPROVEN: [4]}),
    ],
    ids=["all-one", "mixed", "one-input-missing"],
)
def test_a_ratio_without_lineage_inherits_from_its_input_metrics(units, expected):
    names = ("debtor_days", "inventory_days", "payables_days")
    rows = [(i + 1, name, unit) for i, (name, unit) in enumerate(zip(names, units)) if unit]
    # the company has a second currency elsewhere, so only the input metrics can prove the ratio
    rows += [(9, "gross_margin", "cad"), (4, "cash_conversion_cycle")]
    conn = _Conn(fsn={CAD_CO: "CAD"}, sources={CAD_CO: _sources(*rows)}, inputs={CAD_CO: ["cad", "usd"]})
    usd_guard.enforce(conn, CAD_CO)
    assert _held(conn) == expected


def test_a_usd_price_over_cny_inputs_is_mixed_only_when_two_currencies_are_seen():
    conn = _Conn(
        fsn={USD_CO: "USD"},
        sources={USD_CO: _sources((1, "ev_ebitda"))},
        inputs={USD_CO: ["cny"]},
    )
    usd_guard.enforce(conn, USD_CO)
    assert _held(conn) == {UNPROVEN: [1]}


@pytest.mark.parametrize(
    "reason,badge",
    [
        (MIXED, "not yet verified: input currencies are mixed"),
        (UNPROVEN, "not yet verified: input currency not proven"),
    ],
)
def test_the_hold_reasons_are_registered_with_their_badge_text(reason, badge):
    assert usd_guard.HOLD_REASONS[reason] == badge
    assert missing_reasons.reason_entry(reason)["label"] == badge
