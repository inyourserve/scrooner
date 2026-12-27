"""A company with any non-USD anchor is never read as a USD reporter (common/reporting_currency.py, 2026-12-27). CHNR, SIFY and
RCON print a USD convenience translation beside their CNY / INR statements; loading them into the FSN store would otherwise
have un-hidden them. Anchor units as core.fact holds them for the latest 20-F: CHNR 0001079973-25-000827, SIFY
0001575872-25-000398, RCON 0001104659-25-099502."""

import pytest

from scrooner_pipeline.common import reporting_currency as rc
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.mapper import top100_coverage as t100
from scrooner_pipeline.screener import resolve

FILERS = {
    "CHNR": (1480, "CNY"),
    "SIFY": (1, "INR"),
    "RCON": (5878, "CNY"),
}
USD_CO = 9999
# FSN anchor rows (company, uom), the shape of LATEST_ANNUAL_ANCHOR_UOMS_SQL; the latest periodic filing is the 20-F itself
ROWS = [(cid, u) for cid, ccy in FILERS.values() for u in (ccy, "USD")] + [
    (USD_CO, "USD")
]
IDS = [cid for cid, _ in FILERS.values()] + [USD_CO]
EXPECTED = {cid: ccy for cid, ccy in FILERS.values()}


class _Cur:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "metric_name <> all(%s)" in sql:
            self.rows = [(1,)]
        else:
            self.rows = [r for r in ROWS if r[0] in params["ids"]]

    def fetchall(self):
        return self.rows


class _Conn:
    def cursor(self):
        return _Cur()


@pytest.mark.parametrize("ticker", list(FILERS))
def test_a_convenience_translation_does_not_make_a_usd_reporter(ticker):
    cid, ccy = FILERS[ticker]
    assert rc.reporting_currencies(_Conn(), [cid, USD_CO]) == {cid: ccy}


def test_the_guard_and_the_screener_read_hide_them():
    assert usd_guard.non_usd_companies(_Conn(), IDS) == EXPECTED
    result = {(cid, 1): {"value": 5, "is_null_reason": None} for cid in IDS}
    assert resolve._suppress_non_usd(_Conn(), result, [1]) == 3
    assert result[(USD_CO, 1)]["value"] == 5
    assert all(result[(cid, 1)]["value"] is None for cid in EXPECTED)


def test_the_display_hide_by_company_hides_them():
    rows = [
        {
            "company_id": cid,
            "data_point": "revenue",
            "class": "SHOWN_PROVEN",
            "shown_value": "1",
        }
        for cid in IDS
    ]
    t100.attach_non_usd(rows, rc.reporting_currencies(_Conn(), IDS))
    assert {r["company_id"]: r["_native_currency"] for r in rows} == {
        **EXPECTED,
        USD_CO: "USD",
    }


def test_a_mixed_company_stays_hidden_and_is_never_converted_once_the_layer_serves(
    monkeypatch,
):
    monkeypatch.setattr(rc, "USD_LAYER_SERVES", True)
    assert rc.reporting_currencies(_Conn(), IDS, convertible_only=True) == {}
    rows = [
        {
            "company_id": FILERS["CHNR"][0],
            "data_point": "revenue",
            "class": "SHOWN_PROVEN",
            "shown_value": "1",
            "_grain": "Q",
            "period_end": "2024-09-30",
        }
    ]
    t100.attach_non_usd(rows, EXPECTED, convertible=set())
    fy = [dict(rows[0], rank=1, ticker="CHNR", fiscal_year=2024, reason_code="")]
    fy[0].update(reason="", accession="", r_page="", evidence="", _parts_blank=0)
    del fy[0]["_grain"]
    t100.apply_display(fy)
    assert fy[0]["hide_class"] == rc.NON_USD_REASON
    q = [dict(rows[0])]
    t100.apply_quarter_display(q, rows)
    assert q[0]["hide_class"] == rc.NON_USD_REASON


def test_a_later_usd_filing_does_not_clear_a_mixed_annual_report():
    assert rc.corroborated_currency(["CNY", "USD"], ["USD"]) == "CNY"


def test_only_a_printed_usd_proof_lifts_the_hide_and_there_is_none_today(monkeypatch):
    cid = FILERS["CHNR"][0]
    assert rc.printed_usd_proven(_Conn(), IDS) == frozenset()
    monkeypatch.setattr(rc, "printed_usd_proven", lambda conn, ids: frozenset({cid}))
    assert cid not in usd_guard.non_usd_companies(_Conn(), IDS)
    assert set(usd_guard.non_usd_companies(_Conn(), IDS)) == set(EXPECTED) - {cid}
