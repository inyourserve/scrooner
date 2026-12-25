"""Federal Reserve H.10 daily exchange rates: fetch, parse, store raw (reporting-currency decision 2026-12-25).

Collector rules: lossless, immutable, dumb. The rate is stored as published with its quote direction; nothing is inverted,
averaged or converted here (common/fx_convert.py does that downstream). One HTTP request per run (the DDP CSV of the daily
exchange-rate package). Days printed as ND (no data, holidays) are not stored. No new dependency: httpx and the csv module.

The CSV (layout=seriescolumn, label=include) has a header block: 'Series Description', 'Unit:', 'Multiplier:', 'Currency:' (the ISO
code of the foreign currency), 'Unique Identifier:' (H10/H10/RXI$US_N.B.EU: the `RXI$US_` prefix is US dollars per one foreign
unit, `RXI_` is foreign units per one US dollar), then 'Time Period' and one row per day. Verified against the live download
2026-12-25 (fixture tests/fixtures/fx/h10_daily_sample.csv).
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx

SERIES = "60f32914ab61dfab590e0e470153e3ae"  # H.10 daily exchange rates package, every currency
BASE_URL = "https://www.federalreserve.gov/datadownload/Output.aspx"
USER_AGENT = "scrooner-fx-fetch/1.0 (Federal Reserve H.10 daily rates)"
USD_PER_CCY, CCY_PER_USD = "usd_per_ccy", "ccy_per_usd"
NO_DATA = {"ND", "NC", "", "NA"}


@dataclass(frozen=True)
class FxRow:
    rate_date: date
    currency: str
    rate: Decimal
    quote_basis: str
    series_id: str


def source_url(
    from_date: date | None = None,
    to_date: date | None = None,
    lastobs: int | None = None,
) -> str:
    """The DDP download URL. Verified live 2026-12-25: a date range needs the `lastobs=` parameter present (empty) and dates as
    MM/DD/YYYY; without them the service answers 200 with an empty body (run() refuses an empty body)."""
    f = from_date.strftime("%m/%d/%Y") if from_date else ""
    t = to_date.strftime("%m/%d/%Y") if to_date else ""
    return (
        f"{BASE_URL}?rel=H10&series={SERIES}&lastobs={lastobs or ''}&from={f}&to={t}"
        "&filetype=csv&label=include&layout=seriescolumn"
    )


def quote_basis_of(series_id: str) -> str:
    if series_id.startswith("RXI$US_"):
        return USD_PER_CCY
    if series_id.startswith("RXI_"):
        return CCY_PER_USD
    raise ValueError(
        f"unrecognised H.10 series id {series_id!r}: cannot tell the quote direction"
    )


def parse_h10_csv(text: str) -> list[FxRow]:
    """Every (date, currency, rate) of the file, rates as Decimal exactly as printed. A rate that is ND is skipped; a rate that is
    not a number, a currency that is not an ISO code or an unknown series id raises (a format change must be visible)."""
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    cur_row = next(
        (r for r in rows if r and r[0].strip().rstrip(":") == "Currency"), None
    )
    id_row = next(
        (r for r in rows if r and r[0].strip().rstrip(":") == "Unique Identifier"), None
    )
    head = next(
        (i for i, r in enumerate(rows) if r and r[0].strip() == "Time Period"), None
    )
    if cur_row is None or id_row is None or head is None:
        raise ValueError(
            "not an H.10 download: Currency, Unique Identifier or Time Period row missing"
        )
    ccys = [c.strip() for c in cur_row[1:]]
    ids = [i.strip().rsplit("/", 1)[-1] for i in id_row[1:]]
    for c in ccys:
        if len(c) != 3 or not c.isalpha() or not c.isupper():
            raise ValueError(f"currency {c!r} is not an ISO-4217 code")
    bases = [quote_basis_of(i) for i in ids]
    out: list[FxRow] = []
    for r in rows[head + 1 :]:
        if not r or not r[0].strip():
            continue
        d = date.fromisoformat(r[0].strip())
        for k, v in enumerate(r[1:]):
            v = v.strip()
            if v.upper() in NO_DATA:
                continue
            try:
                rate = Decimal(v)
            except InvalidOperation as e:
                raise ValueError(
                    f"rate {v!r} on {d} for {ccys[k]} is not a number"
                ) from e
            if rate <= 0:
                raise ValueError(f"rate {v!r} on {d} for {ccys[k]} is not positive")
            out.append(FxRow(d, ccys[k], rate, bases[k], ids[k]))
    return out


def fetch(url: str, client: httpx.Client | None = None) -> tuple[str, str]:
    """ONE request. Returns (text, sha256 of the exact bytes)."""
    own = client is None
    client = client or httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60.0)
    try:
        resp = client.get(url)
        resp.raise_for_status()
        if not resp.content.strip():
            raise ValueError(
                "empty H.10 response (bad date range or parameters): nothing stored"
            )
        return resp.text, hashlib.sha256(resp.content).hexdigest()
    finally:
        if own:
            client.close()


INSERT_SQL = """
insert into raw.fx_rate_h10 (rate_date, currency, rate, quote_basis, series_id, source_url, fetched_at, sha256)
values (%s, %s, %s, %s, %s, %s, %s, %s)
on conflict (rate_date, currency, rate) do nothing
"""


def store(
    conn,
    rows: list[FxRow],
    url: str,
    sha256: str,
    fetched_at: datetime | None = None,
    batch: int = 2000,
) -> int:
    """Batched insert (never a query per row). A rate already stored for that day is skipped, a revised rate is a new row.
    Returns the number of rows offered; the caller commits."""
    at = fetched_at or datetime.now(timezone.utc)
    params = [
        (r.rate_date, r.currency, r.rate, r.quote_basis, r.series_id, url, at, sha256)
        for r in rows
    ]
    with conn.cursor() as cur:
        for i in range(0, len(params), batch):
            cur.executemany(INSERT_SQL, params[i : i + batch])
    return len(params)


def run(
    conn,
    from_date: date | None = None,
    to_date: date | None = None,
    lastobs: int | None = 10,
) -> int:
    """The daily job: one request (default the last 10 observations, so a missed day heals), parse, store."""
    url = source_url(from_date, to_date, None if from_date else lastobs)
    text, sha = fetch(url)
    n = store(conn, parse_h10_csv(text), url, sha)
    conn.commit()
    return n


if __name__ == "__main__":  # pragma: no cover
    import argparse

    import psycopg

    from scrooner_pipeline.common.config import settings

    ap = argparse.ArgumentParser(
        description="Fetch the Federal Reserve H.10 daily rates into raw.fx_rate_h10"
    )
    ap.add_argument("--from", dest="frm", type=date.fromisoformat)
    ap.add_argument("--to", dest="to", type=date.fromisoformat)
    ap.add_argument("--lastobs", type=int, default=10)
    a = ap.parse_args()
    with psycopg.connect(settings.database_url) as c:
        print(run(c, a.frm, a.to, a.lastobs), "rows offered")
