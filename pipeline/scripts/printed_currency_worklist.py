"""The filings whose printed currency read_currency.py should read: the periodic filings of every company with a
foreign-currency fact. Tier 1 carries a fact in a currency other than the US dollar (a disagreement can show there) and is
listed first; tier 2 is the same company's US-dollar-only filings (a wholly mis-tagged one hides there). Read-only, one
connection, a batch of companies per query.

Usage (from pipeline/): uv run python scripts/printed_currency_worklist.py out.json"""

from __future__ import annotations

import json
import sys
import time

import psycopg

from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.common.config import get_settings

FORMS = ("10-K", "10-Q", "20-F", "40-F", "6-K")  # amendments and transition reports included
BATCH = 10
FOREIGN_UNITS_SQL = "select id from core.unit where upper(split_part(unit_name, '/', 1)) = any(%s)"
COMPANIES_SQL = "select distinct company_id from core.fact where company_id = any(%s) and unit_id = any(%s)"
FILINGS_SQL = """
with found as materialized (
    select filing_id, bool_or(unit_id = any(%(foreign)s)) as foreign_unit
    from core.fact where company_id = any(%(ids)s)
    group by filing_id
)
select c.cik, fl.accession_number, fl.form, found.foreign_unit
from found
join core.filing fl on fl.id = found.filing_id
join core.company c on c.id = fl.company_id
"""


def _read(url: str, conn: psycopg.Connection | None, sql: str, params: object):
    """One query, retried with a growing wait when the pooler is busy."""
    for attempt in range(1, 8):
        try:
            if conn is None or conn.closed or conn.broken:
                conn = psycopg.connect(
                    url,
                    autocommit=True,
                    options="-c statement_timeout=240s -c default_transaction_read_only=on",
                )
            return conn, conn.execute(sql, params).fetchall()
        except psycopg.OperationalError:
            if attempt == 7:
                raise
            time.sleep(60 * attempt)


def main(out: str) -> None:
    url = get_settings().database_url
    codes = sorted(usd_guard.CURRENCIES - set(usd_guard.USD_UNITS))
    conn, rows = _read(url, None, FOREIGN_UNITS_SQL, (codes,))
    foreign = [r[0] for r in rows]
    conn, rows = _read(url, conn, "select id from core.company order by id", None)
    ids = [r[0] for r in rows]
    companies: list[int] = []
    for i in range(0, len(ids), 50):
        conn, rows = _read(url, conn, COMPANIES_SQL, (ids[i : i + 50], foreign))
        companies += [r[0] for r in rows]
    print(f"{len(companies)} companies with a foreign-currency fact", flush=True)
    filings: dict[str, dict] = {}
    for i in range(0, len(companies), BATCH):
        conn, rows = _read(
            url, conn, FILINGS_SQL, {"ids": companies[i : i + BATCH], "foreign": foreign}
        )
        for cik, accession, form, foreign_unit in rows:
            if form.startswith(FORMS):
                filings[accession] = dict(
                    cik=cik, a=accession, form=form, tier=1 if foreign_unit else 2
                )
        print(f"{min(i + BATCH, len(companies))}/{len(companies)}", flush=True)
    worklist = sorted(filings.values(), key=lambda f: (f["tier"], f["cik"], f["a"]))
    with open(out, "w") as fh:
        json.dump(worklist, fh)
    for tier in (1, 2):
        print(f"tier {tier}: {sum(f['tier'] == tier for f in worklist)} filings")


if __name__ == "__main__":
    main(sys.argv[1])
