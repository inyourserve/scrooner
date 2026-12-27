"""Module 1 — Company Universe (doc 06). Fetches SEC's own ticker/CIK list
and mirrors it into raw.company_universe, verbatim. No interpretation: see
doc 08 for why this table has no exchange/status column.

The table is the current view of the list (upsert; a row SEC drops stays). Nothing
stored is lost: each row is copied to raw.company_universe_history before a run
changes it, and every accepted payload is kept in Storage, byte for byte.
A list much smaller than the last accepted one writes nothing.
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
# A fetched list with over this percent fewer distinct CIKs than the last accepted one is taken as partial.
UNIVERSE_MAX_SHRINK_PERCENT = 3
# The last accepted list: one run upserts in one transaction, so its rows share the newest collected_at. Not the whole
# table: rows SEC drops stay in it, so its count only grows.
LAST_LIST_CIKS_SQL = """
    select count(distinct cik) from raw.company_universe
    where collected_at = (select max(collected_at) from raw.company_universe)
"""
# The stored version of every row this run is about to change, in one statement.
KEEP_PRIOR_ROWS_SQL = """
    insert into raw.company_universe_history (cik, ticker, company_name, collected_at)
    select u.cik, u.ticker, u.company_name, u.collected_at
    from raw.company_universe u
    join unnest(%(ciks)s::text[], %(tickers)s::text[]) as k(cik, ticker)
      on u.cik = k.cik and u.ticker = k.ticker
    on conflict (cik, ticker, collected_at) do nothing
"""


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


def require_history_table(conn: psycopg.Connection) -> None:
    """Refuses to run on the old shape, where a refresh would overwrite rows for good."""
    with conn.cursor() as cur:
        cur.execute("select to_regclass('raw.company_universe_history') is not null")
        present = cur.fetchone()[0]
    conn.commit()
    if not present:
        raise RuntimeError(
            "raw.company_universe_history does not exist: migration 0159 is not applied. "
            "Nothing was fetched or written."
        )


def last_list_cik_count(conn: psycopg.Connection) -> int:
    """Distinct CIKs of the last accepted list; 0 before the first run."""
    with conn.cursor() as cur:
        cur.execute(LAST_LIST_CIKS_SQL)
        count = cur.fetchone()[0]
    conn.commit()  # or the upsert's now() would be this read's transaction start
    return count


def check_list_size(rows: list[dict], previous: int) -> None:
    """Raises on an empty list, or one shrunk past the floor. No previous list: any non-empty one passes."""
    fetched = len({row["cik"] for row in rows})
    if not fetched or fetched * 100 < previous * (100 - UNIVERSE_MAX_SHRINK_PERCENT):
        raise ValueError(
            f"company_tickers.json has {fetched} distinct CIKs, the last accepted list had {previous}: empty or more "
            f"than {UNIVERSE_MAX_SHRINK_PERCENT}% smaller. Nothing was written."
        )


def upsert_company_universe(conn: psycopg.Connection, rows: list[dict]) -> int:
    """Keeps the stored rows, then upserts: one transaction, so both happen or neither."""
    with conn.cursor() as cur:
        cur.execute(
            KEEP_PRIOR_ROWS_SQL,
            {
                "ciks": [row["cik"] for row in rows],
                "tickers": [row["ticker"] for row in rows],
            },
        )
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
    require_history_table(conn)
    with SECClient() as client:
        content = client.get(COMPANY_TICKERS_URL).content
    rows = parse_company_tickers(content)
    # Before any write: a partial list must not change rows or move collected_at (the freshness check reads it).
    check_list_size(rows, last_list_cik_count(conn))
    # The same bytes on the same day land on the same object, so a re-run adds nothing.
    sha256 = hashlib.sha256(content).hexdigest()
    day = datetime.now(timezone.utc).date().isoformat()
    with SupabaseStorageClient() as storage:
        storage_path = storage.upload(
            f"sec/company_universe/{day}/{sha256}.json", content
        )
    count = upsert_company_universe(conn, rows)
    logger.info("company_universe.collected", rows=count, storage_path=storage_path)
    return count
