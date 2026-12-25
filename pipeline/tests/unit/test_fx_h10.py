"""Federal Reserve H.10 raw rates: parser on the live-format fixture (2026-12-25) and the lossless store. Mutation checks: flip the
quote-direction map, keep ND values, or drop the dedupe key and these fail."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.collector import fx_h10 as fx

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "fx" / "h10_daily_sample.csv"


def _rows():
    return fx.parse_h10_csv(FIX.read_text())


def test_parses_every_currency_and_day():
    rows = _rows()
    assert len(rows) == 23 * 3
    assert {r.currency for r in rows} >= {"EUR", "JPY", "CAD", "GBP", "AUD", "CHF"}
    assert {r.rate_date for r in rows} == {date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)}


def test_rate_is_decimal_as_printed_and_direction_kept():
    by = {(r.currency, r.rate_date): r for r in _rows()}
    eur = by[("EUR", date(2026, 12, 17))]
    assert eur.rate == Decimal("1.0713") and eur.quote_basis == "usd_per_ccy" and eur.series_id == "RXI$US_N.B.EU"
    jpy = by[("JPY", date(2026, 12, 17))]
    assert jpy.rate == Decimal("161.6400") and jpy.quote_basis == "ccy_per_usd"
    assert isinstance(jpy.rate, Decimal)
    assert by[("GBP", date(2026, 12, 16))].quote_basis == "usd_per_ccy"
    assert by[("CHF", date(2026, 12, 16))].quote_basis == "ccy_per_usd"


def test_nd_days_are_skipped():
    text = FIX.read_text().replace("2026-12-17,0.6434,1.0713", "2026-12-17,ND,ND", 1)
    rows = fx.parse_h10_csv(text)
    assert len(rows) == 23 * 3 - 2
    assert not [r for r in rows if r.currency == "EUR" and r.rate_date == date(2026, 12, 17)]


def test_format_change_is_loud():
    with pytest.raises(ValueError):
        fx.parse_h10_csv("a,b\n1,2\n")
    with pytest.raises(ValueError):
        fx.parse_h10_csv(FIX.read_text().replace("RXI$US_N.B.EU", "WEIRD_N.B.EU"))
    with pytest.raises(ValueError):
        fx.parse_h10_csv(FIX.read_text().replace("1.0713", "abc"))
    with pytest.raises(ValueError):
        fx.parse_h10_csv(FIX.read_text().replace("0.6386", "-1"))


def test_source_url_one_request_shape():
    u = fx.source_url(lastobs=10)
    assert u.startswith("https://www.federalreserve.gov/datadownload/Output.aspx?rel=H10&series=") and "lastobs=10" in u
    ranged = fx.source_url(date(2026, 1, 1), date(2026, 2, 1))
    assert "lastobs=&from=01/01/2026&to=02/01/2026" in ranged  # the live service needs lastobs present and MM/DD/YYYY


class _Cur:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def executemany(self, sql, params):
        self.calls.append((sql, list(params)))


class _Conn:
    def __init__(self):
        self.cur = _Cur()

    def cursor(self):
        return self.cur


def test_store_batches_and_keeps_provenance():
    conn = _Conn()
    n = fx.store(conn, _rows(), "http://x", "ab" * 32, batch=30)
    assert n == 69 and [len(c[1]) for c in conn.cur.calls] == [30, 30, 9]
    sql, params = conn.cur.calls[0]
    assert "on conflict (rate_date, currency, rate) do nothing" in sql
    assert params[0][5:] [0] == "http://x" and params[0][7] == "ab" * 32


def test_empty_response_is_refused():
    import httpx

    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b""))
    with httpx.Client(transport=transport) as c:
        with pytest.raises(ValueError):
            fx.fetch("http://x", c)
    ok = httpx.MockTransport(lambda req: httpx.Response(200, content=FIX.read_bytes()))
    with httpx.Client(transport=ok) as c:
        text, sha = fx.fetch("http://x", c)
    assert len(sha) == 64 and text.startswith('"Series Description"')


def test_workflow_provides_every_required_setting():
    """The first dispatch (run 51807250464) died at import: config.Settings had only DATABASE_URL."""
    from pathlib import Path

    from scrooner_pipeline.common.config import Settings

    workflow = Path(__file__).resolve().parents[3] / ".github/workflows/fx-h10-daily.yml"
    text = workflow.read_text()
    missing = [
        name.upper()
        for name, field in Settings.model_fields.items()
        if field.is_required() and f"{name.upper()}: ${{{{ secrets." not in text
    ]
    assert not missing
