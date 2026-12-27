"""REPORT ONLY: non-USD monetary facts outside the statement anchors, by company (ruling 2026-12-27, PR 34).

The non-USD hide (common/reporting_currency.py) looks at anchor facts presented on a face statement alone. A debt note in
EUR, or a EUR threshold tagged Revenues, is ordinary for a USD reporter, so these facts never hide anything; this lists them
so they can be looked at. "Note-level" means: an authoritative fact whose element its filing presents on no face statement
(reporting_currency.face_line_sql), a filing without FSN structure included.

  python pipeline/scripts/note_foreign_facts.py --out note-foreign-facts.csv     # reads the database, writes a local file
"""

from __future__ import annotations

import argparse
import csv
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import psycopg

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.common import usd_guard

# an explicit list: core.unit also holds three-letter units that are no currency (bbl, day, ton)
CURRENCIES = frozenset(
    "AED ARS AUD BDT BGN BHD BMD BRL BWP CAD CHF CLP CNY COP CRC CZK DKK DOP EGP EUR FJD GBP GHS GTQ HKD HRK HUF IDR ILS "
    "INR ISK JMD JOD JPY KES KHR KRW KWD KYD KZT LKR MAD MMK MNT MOP MUR MXN MYR NAD NGN NOK NPR NZD OMR PAB PEN PGK PHP "
    "PKR PLN PYG QAR RON RUB RWF SAR SEK SGD THB TND TRY TTD TWD TZS UAH UGX UYU VND XAF XOF ZAR ZMW".split()
)
HEADER = ("company_id", "cik", "ticker", "currency", "facts", "hidden_as_non_usd")
CHUNK = 20

# Unit ids, not a unit-name join: the (company_id, concept_id, unit_id, ...) index then drops USD facts without
# reading the table. The join read every fact of each company and did not finish.
UNITS_SQL = "select id, unit_name from core.unit where upper(split_part(unit_name, '/', 1)) = any(%s)"
FACTS_SQL = f"""
select f.company_id, f.unit_id, count(*)
from core.fact f
join core.concept c on c.id = f.concept_id
join core.filing fl on fl.id = f.filing_id
where f.company_id = any(%(ids)s) and f.unit_id = any(%(units)s) and f.is_authoritative
  and not exists (
      select 1 from fsn.filing x
      join fsn.line l on l.filing_id = x.id and {rcur.face_line_sql("l")}
      join fsn.tag t on t.id = l.tag_id and t.tag = c.tag
      where x.accession = fl.accession_number)
group by 1, 2
"""


def _facts(conn: Any, ids: list[int], units: list[int], unread: list[int]) -> list:
    """One batch; a batch past the statement cap is halved, and a company that still is goes to `unread`."""
    try:
        with conn.transaction():
            params = {
                "ids": ids,
                "units": units,
                "statements": list(rcur.FACE_STATEMENTS),
            }
            return conn.execute(FACTS_SQL, params).fetchall()
    except psycopg.errors.QueryCanceled:
        if len(ids) == 1:
            unread.append(ids[0])
            return []
        half = len(ids) // 2
        return _facts(conn, ids[:half], units, unread) + _facts(
            conn, ids[half:], units, unread
        )


def report(
    conn: Any,
    company_ids: Iterable[int],
    chunk: int = CHUNK,
    unread: list[int] | None = None,
) -> list[dict[str, Any]]:
    """One row per company and currency. Read-only. Companies that could not be read are appended to `unread`."""
    unread = [] if unread is None else unread
    ids = sorted(set(company_ids))
    counts: dict[tuple[int, str], int] = {}
    names = dict(conn.execute(UNITS_SQL, (sorted(CURRENCIES),)).fetchall())
    units = sorted(names)
    for i in range(0, len(ids), chunk):
        batch = ids[i : i + chunk]
        for cid, unit_id, n in _facts(conn, batch, units, unread):
            unit = names[unit_id]
            key = (cid, rcur.currency_of_uom(unit.split("/")[0]) or unit)
            counts[key] = counts.get(key, 0) + n
    found = sorted({cid for cid, _ in counts})
    hidden = usd_guard.non_usd_companies(conn, found)
    who = {
        r[0]: (r[1], r[2] or "")
        for r in conn.execute(
            "select id, cik, primary_ticker from core.company where id = any(%s)",
            (found,),
        ).fetchall()
    }
    return [
        dict(zip(HEADER, (cid, *who[cid], ccy, n, cid in hidden)))
        for (cid, ccy), n in sorted(counts.items())
    ]


def main(argv: list[str] | None = None) -> None:
    from scrooner_pipeline.db.connection import get_connection

    args = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    args.add_argument("--out", type=Path, required=True)
    a = args.parse_args(argv)
    with get_connection() as conn:
        conn.execute("set default_transaction_read_only = on")
        conn.execute("set statement_timeout = '25s'")
        conn.commit()  # a cancelled batch must not roll the two settings back
        conn.prepare_threshold = None  # a cached generic plan over any(ids) is slow
        ids = [r[0] for r in conn.execute("select id from core.company").fetchall()]
        unread: list[int] = []
        rows = report(conn, ids, unread=unread)
    with a.out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, HEADER)
        w.writeheader()
        w.writerows(rows)
    print(f"{len({r['company_id'] for r in rows})} companies, {len(rows)} rows")
    print(f"not read within the statement cap: {len(unread)} {unread}")


if __name__ == "__main__":
    main()
