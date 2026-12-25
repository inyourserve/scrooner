"""Non-USD reporters (ruling 2026-12-25, doc 02): monetary cells of a company reporting in another currency are hidden rows with
the class `non_usd_reporting`; share counts follow the normal rules. Mutation checks: drop the apply_display branch, the
is_monetary test, or the _family_hit guard and these fail."""

import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from scrooner_pipeline.common import fx_convert as fx
from scrooner_pipeline.common import reporting_currency as rc
from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import top100_coverage as t100

DB = Path(__file__).resolve().parents[2] / "db"
SERVES = rc.USD_LAYER_SERVES  # the committed value, read before the fixture below patches it


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    """The tests below pin the hide path (the switch off); a test of the serving path turns it on itself."""
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", False)


def test_a_non_usd_cell_is_shown_natively_and_its_usd_figure_carries_the_converted_badge(monkeypatch):
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", SERVES)
    assert SERVES is True  # the founder-approved flip (2026-12-25)
    # Canopy Growth FY2026 net revenue, CAD as printed (10-K 0001193125-26-270260 R4)
    native = D("284603000")
    rows = [_cell("revenue", shown_value=str(native), _badge="as_printed", period_end="2026-03-31")]
    t100.attach_non_usd(rows, {1: "CAD"})
    t100.apply_display(rows)
    assert rows[0]["display"] == t100.SHOWN_VALUE and rows[0]["hide_class"] == ""
    state = dict(zip(cds.COLUMNS + cds.BADGE_COLUMNS + cds.CURRENCY_COLUMNS, cds.state_rows(rows, [], "run", "v")[0]))
    assert (state["display"], state["value"], state["reporting_currency"]) == (t100.SHOWN_VALUE, native, "CAD")
    assert state["badge"] == "as_printed" and state["hide_class"] is None
    table = fx.build_table(
        [fx.Rate(date(2025, 4, 1), "CAD", D("1.25"), "ccy_per_usd"), fx.Rate(date(2026, 3, 31), "CAD", D("1.25"), "ccy_per_usd")]
    )
    monkeypatch.setattr(fx, "MIN_DURATION_COVERAGE", D(0))  # two fixture rates, not a full year
    monkeypatch.setattr(fx, "MAX_INSTANT_GAP_DAYS", 7)
    usd = fx.convert(state["value"], state["reporting_currency"], "money", fx.DURATION, table, date(2026, 3, 31), date(2025, 4, 1))
    assert usd.usd_value == D("227682400.0")
    assert usd.badge == "converted:CAD→USD@0.8 (Federal Reserve H.10 avg of 2 daily rates 2025-04-01..2026-03-31)"
    assert state["value"] == native  # the conversion is derived: the cell keeps the printed figure


def test_currency_of_uom():
    assert rc.currency_of_uom("CAD") == "CAD"
    assert rc.currency_of_uom("cad") == "CAD"
    for u in ("USD/shares", "CAD/shares", "shares", "pure", "", None, "iso4217:CAD"):
        assert rc.currency_of_uom(u) is None


def test_reporting_currency_rules():
    assert rc.reporting_currency(["CAD", "CAD"]) == "CAD"
    assert rc.reporting_currency(["CAD", "shares", "pure"]) == "CAD"
    assert rc.reporting_currency(["USD"]) is None
    assert (
        rc.reporting_currency(["CAD", "USD"]) is None
    )  # a USD anchor: the normal proof decides
    assert (
        rc.reporting_currency(["CAD", "EUR"]) is None
    )  # two currencies: not flagged by this rule
    assert rc.reporting_currency([]) is None


def test_shares_outstanding_is_not_monetary_though_unit_class_says_money():
    from scrooner_pipeline.proof.prove import unit_class

    assert unit_class("shares_outstanding") == "money"  # the gap the name set closes
    assert not rc.is_monetary_data_point("shares_outstanding", "money")
    assert rc.is_monetary_data_point("share_buybacks", "money")
    rows = [_cell("shares_outstanding")]
    t100.attach_non_usd(rows, {1: "CAD"})
    t100.apply_display(rows)
    assert rows[0]["display"] == t100.SHOWN_VALUE


def test_coda_unit_error_in_lone_annual_report_is_not_a_currency_change():
    """CODA (CIK 1334325): the FY2025 10-K 0001493152-26-004135 tags every monetary anchor EUR, the FY2026 10-Qs are USD."""
    annual = ["EUR", "EUR", "shares", "pure"]
    assert rc.reporting_currency(annual) == "EUR"  # the annual report alone would flag
    assert rc.corroborated_currency(annual, ["USD", "USD"]) is None
    assert rc.corroborated_currency(annual, ["EUR"]) == "EUR"  # a later filing agrees: a real EUR reporter
    assert rc.corroborated_currency(annual, ["GBP"]) is None  # a different currency contradicts
    assert rc.corroborated_currency(annual, []) == "EUR"  # nothing to contradict (20-F filer)
    assert rc.corroborated_currency(annual, None) == "EUR"
    assert rc.corroborated_currency(["USD"], ["EUR"]) is None


def test_is_monetary():
    assert rc.is_monetary("money") and rc.is_monetary("per_share")
    assert not rc.is_monetary("shares")


def _cell(dp, cls="PROVEN", code="", **kw):
    r = {
        "company_id": 1,
        "rank": 1,
        "ticker": "T",
        "data_point": dp,
        "fiscal_year": 2024,
        "period_end": "2024-12-31",
        "class": cls,
        "reason_code": code,
        "reason": "",
        "shown_value": "5",
        "accession": "",
        "r_page": "",
        "evidence": "",
        "_parts_blank": 0,
    }
    r.update(kw)
    return r


def test_apply_display_hides_monetary_cells_of_a_non_usd_reporter():
    rows = [
        _cell("revenue"),  # money, proven value
        _cell("diluted_eps_resolved"),  # per share
        _cell("weighted_diluted_shares"),  # share count: normal rules
        _cell("total_assets", "REASON", "line_not_presented_on_statement"),
        _cell("revenue", company_id=2, ticker="U"),  # a USD reporter is untouched
    ]
    t100.attach_non_usd(rows, {1: "CAD"})
    t100.apply_display(rows)
    by = {(r["ticker"], r["data_point"]): r for r in rows}
    for dp in ("revenue", "diluted_eps_resolved", "total_assets"):
        r = by[("T", dp)]
        assert (
            r["display"] == t100.HIDDEN_ROW and r["hide_class"] == "non_usd_reporting"
        )
        assert r["reason_code"] == rc.NON_USD_REASON and "CAD" in r["reason"]
    assert by[("T", "weighted_diluted_shares")]["display"] == t100.SHOWN_VALUE
    assert by[("T", "weighted_diluted_shares")]["hide_class"] == ""
    assert by[("U", "revenue")]["display"] == t100.SHOWN_VALUE


def test_a_family_hit_does_not_reopen_the_non_usd_hide():
    rows = [_cell("revenue", _family_hit=True)]
    t100.attach_non_usd(rows, {1: "CAD"})
    t100.apply_display(rows)
    assert rows[0]["display"] == t100.HIDDEN_ROW
    assert rows[0]["hide_class"] == "non_usd_reporting"


def test_state_rows_accept_the_class():
    rows = [_cell("revenue", ticker="T")]
    t100.attach_non_usd(rows, {1: "CAD"})
    t100.apply_display(rows)
    out = cds.state_rows(rows, [], "run", "v")
    assert out and "non_usd_reporting" in out[0]


def test_one_definition_of_the_name():
    assert t100.HC_NON_USD == rc.NON_USD_REASON == "non_usd_reporting"
    assert cds.HIDE_CLASSES >= {rc.NON_USD_REASON}


def test_migration_0148_check_matches_hide_classes():
    sql = (DB / "migrations" / "0148_cell_display_state_non_usd_class.sql").read_text()
    m = re.search(
        r"add constraint cell_display_state_hide_class_check\s+check \(hide_class in \(([^)]*)\)",
        sql,
    )
    assert m and set(re.findall(r"'(\w+)'", m.group(1))) == set(cds.HIDE_CLASSES)


class _Cur:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        self.calls.append(params["ids"])

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, rows):
        self.cur = _Cur(rows)

    def cursor(self):
        return self.cur


def test_reporting_currencies_chunks_and_flags():
    conn = _Conn([(1, "CAD"), (1, "shares"), (2, "USD"), (3, "EUR"), (3, "USD")])
    out = rc.reporting_currencies(conn, [3, 2, 1, 1], chunk=2)
    assert out == {1: "CAD"}
    assert conn.cur.calls == [[1, 2], [1], [3]]  # the flagged company 1 is re-read on the periodic forms
    assert rc.reporting_currencies(_Conn([]), []) == {}


def _qcell(dp, grain, **kw):
    r = _cell(dp, **kw)
    r.update(
        {"_grain": grain, "_quarter_instant": grain == "I", "period_end": "2024-09-30"}
    )
    return r


def test_quarter_and_quarter_instant_grains_hide_monetary_cells_too():
    fy = [_cell("revenue")]
    t100.attach_non_usd(fy, {1: "EUR"})
    t100.apply_display(fy)
    q = [
        _qcell("revenue", "Q"),
        _qcell("diluted_eps_resolved", "Q"),
        _qcell("total_assets", "I"),
        _qcell("weighted_diluted_shares", "Q"),
    ]
    t100.apply_quarter_display(q, fy)
    by = {r["data_point"]: r for r in q}
    for dp in ("revenue", "diluted_eps_resolved", "total_assets"):
        assert by[dp]["display"] == t100.HIDDEN_ROW
        assert by[dp]["hide_class"] == "non_usd_reporting"
    assert by["weighted_diluted_shares"]["display"] != t100.HIDDEN_ROW
    assert by["weighted_diluted_shares"]["hide_class"] == ""


def test_quarter_display_untouched_for_a_usd_reporter():
    fy = [_cell("revenue")]
    t100.apply_display(fy)
    q = [_qcell("revenue", "Q")]
    t100.apply_quarter_display(q, fy)
    assert q[0]["hide_class"] != "non_usd_reporting"


class _FwdCur:
    def __init__(self, annual, periodic):
        self.annual, self.periodic, self.rows = annual, periodic, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        src = self.annual if "10-Q" not in params["forms"] else self.periodic
        self.rows = [(c, u) for c in params["ids"] for u in src.get(c, ())]

    def fetchall(self):
        return self.rows


class _FwdConn:
    def __init__(self, annual, periodic):
        self.c = _FwdCur(annual, periodic)

    def cursor(self):
        return self.c


def test_reporting_currencies_uses_the_corroboration_read():
    annual = {1: ["EUR"], 2: ["CAD"], 3: ["USD"]}
    periodic = {1: ["USD"], 2: ["CAD"]}
    assert rc.reporting_currencies(_FwdConn(annual, periodic), [1, 2, 3]) == {2: "CAD"}


def test_native_currency_is_carried_on_every_row_and_the_hide_stays_until_the_switch(monkeypatch):
    rows = [_cell("revenue", company_id=1), _cell("revenue", company_id=2)]
    t100.attach_non_usd(rows, {1: "CAD"})
    assert [r["_native_currency"] for r in rows] == ["CAD", "USD"]
    t100.apply_display(rows)
    assert rows[0]["display"] == t100.HIDDEN_ROW and rows[0]["hide_class"] == t100.HC_NON_USD
    assert rows[1]["display"] == t100.SHOWN_VALUE
    # the one switch: with the USD layer serving, the same cell is shown (native value, currency carried)
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", True)
    again = [_cell("revenue", company_id=1)]
    t100.attach_non_usd(again, {1: "CAD"})
    t100.apply_display(again)
    assert again[0]["display"] == t100.SHOWN_VALUE and again[0]["_native_currency"] == "CAD"


def test_quarter_grains_follow_the_one_switch_too(monkeypatch):
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", True)
    fy = [_cell("revenue")]
    t100.attach_non_usd(fy, {1: "EUR"})
    t100.apply_display(fy)
    q = [_qcell("revenue", "Q"), _qcell("total_assets", "I")]
    t100.apply_quarter_display(q, fy)
    assert all(r["hide_class"] != "non_usd_reporting" for r in q)
    assert all(r["display"] != t100.HIDDEN_ROW or r["hide_class"] != "non_usd_reporting" for r in q)
