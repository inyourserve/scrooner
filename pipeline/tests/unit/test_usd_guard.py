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
                (cid, *row, *([None] if len(row) < 8 else []))
                for cid in params["ids"]
                for row in c.sources.get(cid, [])
            ]
        elif "select distinct f.company_id, p.end_date" in sql:
            self.rows = [
                (cid, END)
                for cid in params["ids"]
                if {a for (c_, _), a in c.filed.items() if c_ == cid}
                & set(params["accessions"])
            ]
        elif "with facts as materialized" in sql:
            self.rows = [
                (cid, end, structured, face, 1)
                for cid in params["ids"]
                for end, structured, face in c.foreign.get(cid, ())
            ]
        elif "from analytics.canonical_fact" in sql:
            self.rows = [
                (cid, name, end, fp, n, *_unit(unit), c.filed.get((cid, name)))
                for cid in params["ids"]
                for n, (name, end, fp, *units) in enumerate(c.inputs.get(cid, ()))
                for unit in units or [None]
                if name in params["names"]
            ]
        elif "from core.fact" in sql:
            self.rows = [(i, u) for i in params["ids"] for u in c.core.get(i, ())]
        elif (
            "update analytics.metric_value v set" in sql
        ):  # the blanket: two rows a company
            self.rows = [(i,) for i in params[1] for _ in range(2)]
        elif "update analytics.metric_value" in sql:
            self.rows = []
        elif "metric_name <> all(%s)" in sql:
            ids, safe = params
            self.rows = [(i,) for i in ids if METRICS[i] not in safe]
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, fsn=None, core=None, sources=None, inputs=None, foreign=None):
        self.fsn, self.core, self.log = fsn or {}, core or {}, []
        self.sources = sources or {}
        self.inputs = inputs or {}
        # (period end, filing structured, on a face statement) of each monetary fact in another currency
        self.foreign = foreign or {}
        self.filed = {}  # (company, input name) -> the accession its fact came from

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
    assert (reason, company_id) == ("non_usd_reporting", [CAD_CO])
    assert "ebitda" not in neutral and "gross_margin" in neutral


def _unit(unit):
    """ "cad" -> (cad, no copies); "aud=" has an equal USD copy in the filing, "usd=cad" an equal CAD copy; "0:usd" is a
    fact of value zero."""
    if unit is None:
        return None, None, None
    zero = unit.startswith("0:")
    code, sep, copy = unit.removeprefix("0:").partition("=")
    return code, (copy or "usd") if sep else None, zero


def _sources(*values, end=None):
    """Rows of SOURCE_UNITS_SQL; a value with no unit has no source fact."""
    return [
        (value_id, metric, end or END, "FY", *_unit(unit))
        for value_id, metric, *units in values
        for unit in units or [None]
    ]


def _input(name, *units, end=None, fp="FY"):
    """One canonical_fact input: (concept, period end, fiscal period, units of its sources)."""
    return (name, end or END, fp, *units)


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
        [
            (1, "ebitda", "usn="),
            (2, "gross_margin", "usn", "usd"),
            (3, "ebitda", "usn"),
        ],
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
        (
            1,
            "net_change_in_cash",
            "cny",
            "usd=",
        ),  # SJ: no equal USD copy of the CNY figure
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
        # CPKC (CIK 16875): CAD reporter, an amount and a ratio from CAD and USD facts
        (CAD_CO, "CAD", [(1, "fcf", "cad", "usd"), (2, "fcf_margin", "cad", "usd")]),
    ],
    ids=["MLGO", "CPKC"],
)
def test_mixed_inputs_hold_every_reporter(company, currency, rows):
    conn = _Conn(fsn={company: currency}, sources={company: _sources(*rows)})
    usd_guard.enforce(conn, company)
    assert _held(conn) == {MIXED: [r[0] for r in rows]}


@pytest.mark.parametrize(
    "company,currency,rows",
    [
        # a non-USD reporter's own currency
        (CAD_CO, "CAD", [(1, "gross_margin", "cad", "cad")]),
        # a share-count denominator
        (CAD_CO, "CAD", [(1, "gross_margin", "cad", "shares")]),
        (CAD_CO, "CAD", [(1, "gross_margin", "cad/shares", "cad", "pure")]),
        # a USD reporter's unit-tag slips
        (
            USD_CO,
            "USD",
            [(1, "gross_margin", "cad=", "usd"), (2, "gross_margin", "usn", "usd")],
        ),
    ],
    ids=["all-CAD", "shares", "per-share", "twin-USN"],
)
def test_one_currency_is_not_mixed(company, currency, rows):
    conn = _Conn(fsn={company: currency}, sources={company: _sources(*rows)})
    usd_guard.enforce(conn, company)
    assert _held(conn) == {}


def _guard(company, currency, rows, inputs=(), foreign=()):
    conn = _Conn(
        fsn={company: currency},
        sources={company: rows},
        inputs={company: list(inputs)},
        foreign={company: list(foreign)},
    )
    usd_guard.enforce(conn, company)
    return _held(conn)


def test_a_ratio_without_lineage_is_traced_to_its_canonical_inputs():
    """The row's own period is all CAD; a USD input elsewhere does not matter."""
    rows = _sources((1, "effective_tax_rate_gap"), (2, "zero_debt"))
    inputs = [
        _input("effective_tax_rate_reported", "pure"),
        _input("income_tax_expense", "cad"),
        _input("income_before_tax_resolved", "cad"),  # the _resolved name is traced
        _input("total_debt_resolved", "cad"),
        _input("total_debt", "usd", end=date(2024, 12, 31)),
    ]
    assert _guard(CAD_CO, "CAD", rows, inputs) == {}
    inputs[1] = _input("income_tax_expense", "usd")
    assert _guard(CAD_CO, "CAD", rows, inputs) == {MIXED: [1]}


@pytest.mark.parametrize(
    "inputs,expected",
    [
        ([("cad", "cad"), ("cad", "cad")], {}),
        ([("cad", "cad"), ("usd", "usd")], {MIXED: [1]}),  # across the periods
        ([("cad", "cad"), ("cad", None)], {UNPROVEN: [1]}),  # no lineage
        ([("cad", "cad")], {UNPROVEN: [1]}),  # the base year is not there
    ],
    ids=["one", "mixed-across-years", "no-lineage", "year-missing"],
)
def test_a_growth_ratio_is_traced_over_both_years(inputs, expected):
    ends = (END, date(2024, 12, 31))
    rows = [
        _input(name, unit, end=end)
        for end, units in zip(ends, inputs)
        for name, unit in zip(("cfo", "capex"), units)
    ]
    rows.append(_input("cfo", "usd", end=date(2020, 12, 31)))  # not read by yoy
    assert _guard(CAD_CO, "CAD", _sources((1, "fcf_growth_yoy")), rows) == expected


def test_a_trailing_ratio_needs_four_quarters():
    quarters = [date(2025, m, 28) for m in (3, 6, 9, 12)]
    inputs = [
        _input(name, "cad", end=end, fp=f"Q{n}")
        for n, end in enumerate(quarters, 1)
        for name in ("cfo_resolved", "capex_resolved", "share_buybacks_resolved")
    ] + [_input("revenue", "usd", end=date(2019, 12, 31))]
    rows = _sources((1, "share_repurchases_pct_fcf"))
    assert _guard(CAD_CO, "CAD", rows, inputs) == {}
    inputs.append(_input("revenue", "cad", end=quarters[-1], fp="Q4"))
    # a quarter short: unproven, a non-USD reporter gets no company-wide pass
    assert _guard(CAD_CO, "CAD", rows, inputs[3:]) == {UNPROVEN: [1]}


# (period end, the filing has a presentation structure, the fact is on a face statement)
FACE, NOTE, NO_STRUCTURE = (END, True, True), (END, True, False), (END, False, False)


@pytest.mark.parametrize(
    "foreign,held",
    [
        ((), {}),
        ((NOTE,), {}),  # a note or a subsidiary disclosure
        ((FACE,), {UNPROVEN: [1, 2]}),
        ((NO_STRUCTURE,), {UNPROVEN: [1, 2]}),  # not told apart: no proof
        ((NOTE, FACE), {UNPROVEN: [1, 2]}),
        (((date(2016, 12, 31), True, True),), {}),  # a period neither metric reads
        (
            ((date(2024, 12, 31), True, True),),
            {UNPROVEN: [1]},
        ),  # the prior year: growth
    ],
    ids=["none", "note", "face", "no-structure", "both", "other-period", "prior-year"],
)
def test_the_proof_reads_the_face_of_the_periods_the_metric_reads(foreign, held):
    # no prior year and no depreciation: neither trace is complete
    inputs = [_input(name, "usd") for name in ("cfo", "capex", "operating_income")]
    rows = _sources((1, "fcf_growth_yoy"), (2, "ebitda"))  # a ratio and an amount
    assert _guard(USD_CO, "USD", rows, inputs, foreign) == held


def test_note_only_facts_are_counted_by_company_and_the_proven_values_listed():
    conn = _Conn(
        sources={USD_CO: _sources((1, "fcf_growth_yoy"))},
        inputs={USD_CO: [_input("cfo", "usd")]},
        foreign={USD_CO: [NOTE, (date(2024, 12, 31), True, False)]},
    )
    report: dict = {}
    assert usd_guard.input_currency_holds(conn, [USD_CO], {}, report=report) == []
    assert report == {"kept_by_proof": [1], "note_only": {USD_CO: 2}}


def test_a_non_usd_reporter_gets_no_proof():
    rows = _sources((1, "fcf_growth_yoy"))
    assert _guard(CAD_CO, "CAD", rows) == {UNPROVEN: [1]}


def test_a_metric_of_unknown_formula_reads_every_period():
    old = (date(2016, 12, 31), True, True)
    rows = _sources((1, "not_a_metric", "usd", None))  # one source read, one gone
    assert _guard(USD_CO, "USD", rows) == {}
    assert _guard(USD_CO, "USD", rows, (), (old,)) == {UNPROVEN: [1]}


def test_a_value_with_no_input_located_has_nothing_to_prove_it_on():
    conn = _Conn(sources={USD_CO: _sources((1, "fcf_growth_yoy"))})
    report: dict = {}
    held = usd_guard.input_currency_holds(conn, [USD_CO], {}, report=report)
    assert [h.reason for h in held] == [UNPROVEN]
    assert report == {"no_input_face_clean": [1]}


@pytest.mark.parametrize(
    "foreign,held",
    [
        ((), {}),
        (((date(2025, 9, 30), True, True),), {UNPROVEN: [1]}),  # inside the year read
        (((date(2023, 9, 30), True, True),), {}),  # before it
    ],
    ids=["clean", "face", "older"],
)
def test_a_trailing_ratio_dated_as_of_its_run_is_proven_on_the_newest_inputs(
    foreign, held
):
    rows = [(1, "price_to_book", date(2027, 6, 1), "TTM", None, None, None)]
    inputs = [_input("stockholders_equity", "usd", end=date(2025, 12, 31))]
    assert _guard(USD_CO, "USD", rows, inputs, foreign) == held


def test_every_calculated_metric_of_amounts_has_inputs_the_trace_knows():
    """A formula with a call reads nothing unless _TRACE says what: its values could then never be located."""
    unknown = {
        name
        for name, m in usd_guard.get_registry().items()
        if m.expression
        and not m.expression.startswith("none")
        and usd_guard.is_derived_from_amounts(name)
        and not usd_guard._inputs(name)
    }
    assert unknown == set()


def _fixture_set():
    ids = range(1, 8)
    sources = {
        1: _sources((11, "fcf_growth_yoy")),
        2: _sources((21, "ebitda", "eur")),
        3: _sources((31, "fcf_margin", "cad", "usd")),
        4: _sources((41, "debt_to_ebitda")),
        5: _sources((51, "roe")),
        6: _sources((61, "fcf")),
        7: _sources((71, "gross_margin", "cny")),
    }
    inputs = {4: [_input("total_debt", "usd")], 6: [_input("cfo", "usd")]}
    foreign = {4: [FACE], 5: [NOTE], 6: [NO_STRUCTURE]}
    return list(ids), dict(
        sources=sources, inputs=inputs, foreign=foreign, fsn={3: "CAD"}
    )


@pytest.mark.parametrize("batch_size", [2, 3, 50])
def test_a_batch_holds_what_one_company_at_a_time_holds(batch_size):
    ids, data = _fixture_set()
    non_usd = {3: "CAD"}
    one, many = {}, {}
    alone = [
        hold
        for cid in ids
        for hold in usd_guard.input_currency_holds(
            _Conn(**data), [cid], non_usd, batch_size=1, report=one
        )
    ]
    conn = _Conn(**data)
    batched = usd_guard.input_currency_holds(
        conn, ids, non_usd, batch_size=batch_size, report=many
    )
    assert sorted(batched) == sorted(alone) and len(alone) > 3
    assert {k: v if k == "note_only" else sorted(v) for k, v in many.items()} == {
        k: v if k == "note_only" else sorted(v) for k, v in one.items()
    }
    # at most three reads a batch, however many companies are in it
    assert len(conn.log) <= 3 * len(range(0, len(ids), batch_size))


@pytest.mark.parametrize("batch_size", [1, 50])
def test_enforce_many_blanks_what_enforce_blanks(batch_size):
    ids, data = _fixture_set()
    alone = {cid: usd_guard.enforce(_Conn(**data), cid) for cid in ids}
    conn = _Conn(**data)
    assert usd_guard.enforce_many(conn, ids, batch_size=batch_size) == alone


def test_every_variant_of_an_input_counts():
    """Recon FY2017: cfo is CNY, cfo_resolved a USD figure; which one the ratio read is not recorded."""
    inputs = [
        _input("cfo", "cny"),
        _input("cfo_resolved", "usd"),
        _input("capex", "usd"),
        _input("cfo", "usd", end=date(2024, 12, 31)),
        _input("capex", "usd", end=date(2024, 12, 31)),
    ]
    rows = _sources((1, "fcf_growth_yoy"))
    assert _guard(CAD_CO, "CNY", rows, inputs) == {MIXED: [1]}


@pytest.mark.parametrize("company,currency", [(USD_CO, "USD"), (CAD_CO, "CAD")])
def test_a_ratio_whose_trace_fails_is_held_as_unproven(company, currency):
    rows = _sources(
        (1, "roe"),
        (2, "debt_to_ebitda"),
        (3, "share_dilution_trend"),  # share counts only
    )
    inputs = [_input("net_income", "cad", end=date(2024, 12, 31))]
    inputs.append(_input("total_debt", "usd", end=date(2024, 12, 31)))
    face = (date(2024, 12, 31), True, True)  # the CAD net income of the prior year
    held = _guard(company, currency, rows, inputs, (face,))
    assert held == {UNPROVEN: [1, 2]}


@pytest.mark.parametrize(
    "metric", ["roe", "ev_ebitda"]
)  # the USD price alone proves nothing
def test_a_ratio_of_a_company_with_no_readable_input_is_held_as_unproven(metric):
    assert _guard(USD_CO, "USD", _sources((1, metric))) == {UNPROVEN: [1]}


def test_a_usd_price_over_cny_inputs_is_mixed():
    quarters = [date(2025, m, 28) for m in (3, 6, 9, 12)]
    inputs = [
        _input("diluted_eps", "cny/shares", end=end, fp=f"Q{n}")
        for n, end in enumerate(quarters, 1)
    ]
    assert _guard(USD_CO, "USD", _sources((1, "trailing_pe")), inputs) == {MIXED: [1]}


@pytest.mark.parametrize(
    "metric,units",
    [
        # NXT Energy (CIK 1009922) FY2021, CAD statements (20-F 0001654954-22-005703): capex and revenue also tagged USD
        ("fcf_margin", ("cad", "usd=cad", "cad=usd")),
        ("pretax_margin", ("cad", "cad=usd")),
    ],
)
def test_a_copy_in_the_reporting_currency_wins_for_a_non_usd_reporter(metric, units):
    assert _guard(CAD_CO, "CAD", _sources((1, metric, *units))) == {}
    conn = _Conn(sources={CAD_CO: _sources((1, metric, *units))})
    held = usd_guard.input_currency_holds(
        conn, [CAD_CO], {CAD_CO: "CAD"}, home_copy_wins=False
    )
    assert [h.reason for h in held] == [MIXED]  # the USD copy winning held it


@pytest.mark.parametrize(
    "company,currency,row",
    [
        # Recon (CIK 1442620) Q4 FY2016 interest_coverage: USD convenience figure over CNY interest (0001144204-16-125768)
        (CAD_CO, "CNY", (1, "interest_coverage_ratio", "usd", "cny")),
        # Recon FY2021 eps_growth_yoy: CNY (1.80) against USD (0.28) (20-F 0001104659-21-139057)
        (CAD_CO, "CNY", (1, "eps_growth_yoy", "cny/shares", "usd/shares")),
        # CPKC (16875) FY2024 debt_to_equity: US$1,102M commercial paper added to C$ debt (0000016875-25-000008)
        (CAD_CO, "CAD", (1, "debt_to_equity", "cad", "usd=usd", "cad")),
        # Canopy (1737927) FY2026 net_margin: USD net income (DEF 14A 0001104659-26-092759) over CAD revenue
        (CAD_CO, "CAD", (1, "net_margin", "usd=usd", "cad")),
    ],
    ids=["Recon-coverage", "Recon-eps", "CPKC", "Canopy"],
)
def test_filing_read_true_positives_stay_held(company, currency, row):
    assert _guard(company, currency, _sources(row)) == {MIXED: [1]}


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


@pytest.mark.parametrize(
    "prior,expected",
    [("usd", {MIXED: [1]}), ("cad", {}), (None, {UNPROVEN: [1]})],
    ids=["mixed", "one", "missing"],
)
def test_a_source_id_that_names_no_fact_is_traced(prior, expected):
    """Recon revenue_growth_yoy: one cited fact is gone from core.fact, so the lineage proves only its own year."""
    rows = _sources((1, "revenue_growth_yoy", "cad", None))
    inputs = [_input("revenue", "cad")]
    if prior:
        inputs.append(_input("revenue", prior, end=date(2024, 12, 31)))
    assert _guard(CAD_CO, "CAD", rows, inputs) == expected


def test_three_letters_alone_are_not_a_currency():
    assert usd_guard.fact_currency("bbl") is None
    assert usd_guard.fact_currency("day/shares") is None
    assert usd_guard.fact_currency("rmb") == "RMB"


@pytest.mark.parametrize(
    "company,currency,units,expected",
    [
        (USD_CO, "USD", ("usd", "usd"), {}),
        (USD_CO, "USD", ("usd", "eur"), {MIXED: [1]}),
        (
            USD_CO,
            "USD",
            ("cny", "cny"),
            {"not yet verified: printed_currency_mismatch": [1]},
        ),
        (USD_CO, "USD", ("usd", None), {UNPROVEN: [1]}),
        (CAD_CO, "CAD", ("cad", "usd"), {MIXED: [1]}),
        # left to the non_usd_reporting blank
        (CAD_CO, "CAD", ("cad", "cad"), {}),
        (CAD_CO, "CAD", ("cad", None), {}),
    ],
)
def test_an_amount_without_lineage_takes_the_same_test(
    company, currency, units, expected
):
    inputs = [_input(name, unit) for name, unit in zip(("cfo", "capex"), units)]
    assert _guard(company, currency, _sources((1, "fcf")), inputs, (FACE,)) == expected


def test_a_ttm_amount_is_traced_over_four_quarters():
    quarters = [date(2025, m, 28) for m in (3, 6, 9, 12)]
    inputs = [
        _input(name, "usd", end=end, fp=f"Q{n}")
        for n, end in enumerate(quarters, 1)
        for name in (
            "operating_income_resolved",
            "depreciation_and_amortization_resolved",
        )
    ]
    rows = [(1, "ebitda", quarters[-1], "TTM", None, None, None)]
    face = ((quarters[-1], True, True),)
    assert _guard(USD_CO, "USD", rows, inputs, face) == {}
    assert _guard(USD_CO, "USD", rows, inputs[2:], face) == {UNPROVEN: [1]}


@pytest.mark.parametrize(
    "metric",
    [
        "ar_change_reconciliation_gap",
        "inventory_change_reconciliation_gap",
        "ap_change_reconciliation_gap",
    ],
)
def test_a_reconciliation_gap_is_traced_over_two_balance_sheets(metric):
    line = metric.split("_")[0]
    balance = {"ar": "accounts_receivable", "ap": "accounts_payable"}.get(line, line)
    inputs = [
        _input(balance, "usd"),
        _input(balance, "usd", end=date(2024, 12, 31)),
        _input(f"cf_{line}_change", "usd"),
    ]
    assert _guard(USD_CO, "USD", _sources((1, metric)), inputs, (FACE,)) == {}
    inputs[1] = _input(balance, "eur", end=date(2024, 12, 31))
    assert _guard(USD_CO, "USD", _sources((1, metric)), inputs, (FACE,)) == {MIXED: [1]}


CONFLICT = usd_guard.UNIT_TAG_CONFLICT_REASON
NXT_FILING, RECON_FILING = "0001654954-22-005703", "0001104659-21-139057"


@pytest.fixture
def shown(tmp_path, monkeypatch):
    """NXT and Recon as read from the documents (test_read_currency); "synthetic-usd" is no filing, only the logic's
    other side. UNM, LFWD, URG and SMTK are pending until their filings are read."""
    path = tmp_path / "printed_currency.csv"
    rows = [
        (NXT_FILING, "established", "CAD"),
        (RECON_FILING, "established", "CNY|USD"),
        ("synthetic-usd", "established", "USD"),
        ("vague", "ambiguous", "CAD"),
    ]
    path.write_text(
        "accession,cik,status,printed\n"
        + "".join(f"{a},1,{s},{p}\n" for a, s, p in rows)
    )
    monkeypatch.setattr(usd_guard.printed_currency, "PATH", path)
    usd_guard.printed_currency.printed.cache_clear()
    yield
    usd_guard.printed_currency.printed.cache_clear()


def _filed(accession, *units, metric="gross_margin"):
    """A stored value whose source facts are in `units` in filing `accession`."""
    return [(1, metric, END, "FY", *_unit(unit), accession) for unit in units]


@pytest.mark.parametrize(
    "accession,units,metric,expected",
    [
        # NXT: printed CAD. USD tags are wrong, alone or beside CAD, a ratio included
        (NXT_FILING, ("usd", "cad"), "fcf_margin", {CONFLICT: [1]}),
        (NXT_FILING, ("usd", "usd"), "pretax_margin", {CONFLICT: [1]}),
        (NXT_FILING, ("usd",), "ebitda", {CONFLICT: [1]}),
        # a USD tag with a CAD copy of the same figure is the CAD figure
        (NXT_FILING, ("usd=cad", "cad"), "fcf_margin", {}),
        # Recon prints both: a real mixed case
        (RECON_FILING, ("cny", "usd"), "interest_coverage", {MIXED: [1]}),
        # not established, or no filing read: the tags stand
        ("vague", ("usd", "usd"), "fcf_margin", {}),
        ("unread", ("usd", "usd"), "fcf_margin", {}),
        ("synthetic-usd", ("aud=", "usd"), "diluted_eps", {}),
        ("synthetic-usd", ("aud",), "diluted_eps", {CONFLICT: [1]}),
        ("synthetic-usd", ("usn",), "pretax_margin", {}),
    ],
)
def test_the_printed_currency_wins_over_the_tag(
    shown, accession, units, metric, expected
):
    assert _guard(USD_CO, "USD", _filed(accession, *units, metric=metric)) == expected


def test_a_traced_input_in_an_unprinted_unit_is_a_conflict(shown):
    conn = _Conn(
        fsn={CAD_CO: "CAD"},
        sources={CAD_CO: _sources((1, "fcf_margin"))},  # no lineage: traced
        inputs={
            CAD_CO: [
                _input("cfo", "usd"),
                _input("capex", "cad"),
                _input("revenue", "cad"),
            ]
        },
    )
    conn.filed = {(CAD_CO, "cfo"): NXT_FILING}
    holds = usd_guard.input_currency_holds(conn, [CAD_CO], {CAD_CO: "CAD"})
    assert [(h.value_id, h.reason) for h in holds] == [(1, CONFLICT)]


def test_a_filing_that_prints_no_dollar_breaks_the_proof(shown):
    conn = _Conn()
    assert usd_guard._face_scope(conn, [USD_CO]) == {}
    conn.filed = {(USD_CO, "cfo"): NXT_FILING}
    assert usd_guard._face_scope(conn, [USD_CO]) == {USD_CO: [(END, True, 0)]}


def test_the_conflict_reason_has_a_badge():
    label = missing_reasons.reason_entry(CONFLICT)["label"]
    assert label == usd_guard.HOLD_REASONS[CONFLICT]


@pytest.mark.parametrize(
    "zero_units,held",
    [(("0:cny=usd", "0:usd"), {}), (("usd",), {MIXED: [1]})],
    ids=["zero-twin", "a-USD-amount"],
)
def test_a_zero_fact_in_a_second_currency_mixes_nothing(zero_units, held):
    """Ambow FY2017 (20-F 0001144204-18-021186): capex cites 640,000 CNY and a zero tagged in both CNY and USD."""
    inputs = [
        _input("capex_resolved", "cny", *zero_units),
        _input("cfo", "cny"),
        _input("net_income", "cny"),
    ]
    rows = _sources((1, "fcf_gt_net_income"))
    assert _guard(USD_CO, "USD", rows, inputs) == held
    # the same on the value's own source facts
    assert _guard(USD_CO, "USD", _sources((1, "gross_margin", "cny", "0:usd"))) == {}


def _scienjoy(*more):
    """FY net income in CNY; the pre-merger SPAC's quarters in USD."""
    years = [date(y, 12, 31) for y in (2023, 2024, 2025)]
    quarters = [date(2019, 3, 31), date(2019, 9, 30), date(2020, 3, 31)]
    return [
        *(_input("net_income_resolved", "cny", end=end) for end in years),
        *(_input("net_income_resolved", "usd", end=q, fp="Q1") for q in quarters),
        _input("net_income_resolved", "usd", end=date(2025, 12, 31), fp="Q4"),
        *more,
    ]


@pytest.mark.parametrize(
    "metric", ["profitable_streak_years", "dividend_growth_streak_years"]
)
def test_interim_rows_a_streak_never_reads_do_not_count(metric):
    name = "net_income" if metric.startswith("profit") else "dividends_per_share"
    inputs = [(name, *row[1:]) for row in _scienjoy()]
    rows = _sources((1, metric))
    assert _guard(USD_CO, "USD", rows, inputs) == {}
    inputs.append(_input(name, "usd", end=date(2022, 12, 31)))  # a fiscal year
    assert _guard(USD_CO, "USD", rows, inputs) == {MIXED: [1]}


@pytest.mark.parametrize(
    "foreign_end,held",
    [(date(2024, 6, 30), {}), (date(2024, 12, 31), {UNPROVEN: [1]})],
    ids=["interim", "fiscal-year-end"],
)
def test_the_streak_proof_looks_at_fiscal_year_ends_only(foreign_end, held):
    inputs = [_input("net_income", "usd", end=date(y, 12, 31)) for y in (2023, 2025)]
    inputs.append(_input("net_income", None, end=date(2024, 12, 31)))  # no lineage
    rows = _sources((1, "profitable_streak_years"))
    face = ((foreign_end, True, True),)
    assert _guard(USD_CO, "USD", rows, inputs, face) == held


def test_a_fiscal_year_ratio_reads_the_row_of_its_own_kind():
    """A Q4 row ending on the year end is not what the FY value read."""
    inputs = [
        _input("net_income", "usd"),
        _input("cfo", "usd"),
        _input("capex", "usd"),
        _input("cfo", "eur", fp="Q4"),
    ]
    assert _guard(USD_CO, "USD", _sources((1, "fcf_gt_net_income")), inputs) == {}
    # a balance with no row of the value's kind is still read
    inputs = [_input("total_debt", "eur", fp="Q4")]
    assert _guard(USD_CO, "USD", _sources((1, "zero_debt")), inputs) == {}


def test_a_zero_source_is_still_a_located_input():
    """Hongchang (CIK 1086303) eps growth: one cited fact gone, the others zero. Zero has no currency, but it was read."""
    conn = _Conn(sources={USD_CO: _sources((1, "eps_growth_5y_cagr", "0:usd", None))})
    report: dict = {}
    assert usd_guard.input_currency_holds(conn, [USD_CO], {}, report=report) == []
    assert report == {"kept_by_proof": [1]}


def test_the_face_proof_uses_the_one_face_statement_predicate():
    assert usd_guard.rcur.face_line_sql("l") in usd_guard.FACE_SCOPE_SQL


def test_the_blanket_writes_one_update_per_hold_reason(monkeypatch):
    reasons = {CAD_CO: "non_usd_reporting", 9: "reporting_currency_unverified"}
    monkeypatch.setattr(
        usd_guard.rcur, "hold_reasons", lambda conn, ids: {c: reasons[c] for c in ids}
    )
    conn = _Conn(fsn={CAD_CO: "CAD", 9: "CAD"})
    assert usd_guard.enforce_many(conn, [CAD_CO, 9]) == {CAD_CO: 2, 9: 2}
    assert [p[:2] for p in conn.updates()] == [
        ("non_usd_reporting", [CAD_CO]),
        ("reporting_currency_unverified", [9]),
    ]


def test_the_face_proof_uses_the_one_face_statement_predicate():
    assert usd_guard.rcur.face_line_sql("l") in usd_guard.FACE_SCOPE_SQL
