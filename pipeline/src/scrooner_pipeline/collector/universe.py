"""Module 1 — Company Universe (doc 06). Fetches SEC's own ticker/CIK list
and mirrors it into raw.company_universe, verbatim. No interpretation: see
doc 08 for why this table has no exchange/status column.

The table is current-state (upsert; a row SEC drops stays), so the payload itself
is also kept in Storage, byte for byte: that is the history of the list.
"""

import hashlib
import json
from datetime import datetime, timezone

import psycopg
import structlog

from scrooner_pipeline.collector.storage import SupabaseStorageClient
from scrooner_pipeline.common.sec_client import SECClient

logger = structlog.get_logger()

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"


def parse_company_tickers(content: bytes) -> list[dict]:
    """Returns one row per (cik, ticker) pair — company_tickers.json is
    one-to-many (verified live 2026-08-14: 18% of CIKs have >1 ticker)."""
    payload = json.loads(content)
    rows = []
    for entry in payload.values():
        # SEC's cik_str is a plain int (e.g. 320193); normalize to the
        # zero-padded 10-digit form used everywhere else (CIK0000320193 in
        # submissions/filing URLs), so cik is joinable/consistent across
        # every raw.* table without each caller re-deriving the format.
        cik = str(entry["cik_str"]).zfill(10)
        rows.append(
            {
                "cik": cik,
                "ticker": entry["ticker"],
                "company_name": entry["title"],
            }
        )
    return rows


def upsert_company_universe(conn: psycopg.Connection, rows: list[dict]) -> int:
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into raw.company_universe (cik, ticker, company_name, collected_at)
            values (%(cik)s, %(ticker)s, %(company_name)s, now())
            on conflict (cik, ticker) do update
                set company_name = excluded.company_name,
                    collected_at = excluded.collected_at
            """,
            rows,
        )
    conn.commit()
    return len(rows)


def collect_company_universe(conn: psycopg.Connection) -> int:
    with SECClient() as client:
        content = client.get(COMPANY_TICKERS_URL).content
    # Stored before parsing, so even a payload we cannot read is kept. The same bytes on the same day land on the
    # same object, so a re-run adds nothing.
    sha256 = hashlib.sha256(content).hexdigest()
    day = datetime.now(timezone.utc).date().isoformat()
    with SupabaseStorageClient() as storage:
        storage_path = storage.upload(
            f"sec/company_universe/{day}/{sha256}.json", content
        )
    rows = parse_company_tickers(content)
    if not rows:
        # No row would get a new collected_at; fail the run now rather than after 8 days.
        raise ValueError(f"company_tickers.json has no entries ({storage_path})")
    count = upsert_company_universe(conn, rows)
    logger.info("company_universe.collected", rows=count, storage_path=storage_path)
    return count
