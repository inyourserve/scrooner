"""The filings read_currency.py should read, in reading order (read-only, one connection):

pending  the filings of printed_currency_pending.csv: earlier unit-tag cases nobody has read
non_usd  the non-USD reporters of scripts/ci/usd_guard_ciks.txt
held     US dollar reporters with a mixed_currency_inputs, unit_tag_conflict or printed_currency_mismatch hold
control  a seeded random sample of the OTHER US dollar reporters with a foreign-currency fact
For non_usd and held: the latest annual report (10-K, 20-F, 40-F) and the periodic filings of the held periods; for
control: the latest annual report. Each filing carries its unit majority, for the control group's comparison.

Usage (from pipeline/): uv run python scripts/printed_currency_worklist.py dryrun.csv out.json [seed]
dryrun.csv: the guard's dry-run rows (columns cik, reporting_currency, reason, period_end)."""

from __future__ import annotations

import collections
import csv
import json
import random
import sys
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import psycopg
from scrooner_pipeline.common import usd_guard
from scrooner_pipeline.common.config import settings

PENDING = Path(__file__).with_name("printed_currency_pending.csv")
NON_USD = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "usd_guard_ciks.txt"
HELD_REASONS = {
    "mixed_currency_inputs",
    "unit_tag_conflict",
    "printed_currency_mismatch",
}
ANNUAL = ("10-K", "20-F", "40-F")
PERIODIC = (*ANNUAL, "10-Q", "6-K")  # amendments and transition reports included
CONTROL_SIZE, SEED, BATCH = 30, 20261227, 50
FOREIGN_UNITS_SQL = (
    "select id from core.unit where upper(split_part(unit_name, '/', 1)) = any(%s)"
)
COMPANIES_SQL = "select distinct company_id from core.fact where company_id = any(%s) and unit_id = any(%s)"
FILINGS_SQL = """
select c.cik, f.company_id, f.accession_number, f.form, f.period_of_report, f.filing_date
from core.filing f join core.company c on c.id = f.company_id
where f.company_id = any(%s)
"""
# the picked filings first (materialized): their facts through the filing_id index, not every fact of the companies
UNITS_SQL = """
with fl as materialized (
    select id, accession_number from core.filing
    where company_id = any(%(ids)s) and accession_number = any(%(accessions)s)
)
select fl.accession_number, split_part(u.unit_name, '/', 1), count(*)
from fl
join core.fact f on f.filing_id = fl.id
join core.unit u on u.id = f.unit_id
group by 1, 2
"""


def pick(filings: list[tuple], held_ends: set[date]) -> set[str]:
    """Of one company's (accession, form, period, filed): the latest annual report, and the periodic filings whose report
    period is a held period's end."""
    periodic = [f for f in filings if f[1].startswith(PERIODIC)]
    annual = [f for f in periodic if f[1].startswith(ANNUAL)]
    out = {max(annual, key=lambda f: (f[3] or date.min, f[0]))[0]} if annual else set()
    slack = timedelta(days=20)
    out |= {
        f[0]
        for f in periodic
        if f[2] and any(abs(f[2] - end) <= slack for end in held_ends)
    }
    return out


def control_group(
    candidates: list[str],
    has_foreign: Callable[[list[str]], set[str]],
    seed: int = SEED,
) -> list[str]:
    """A seeded random sample of the candidates that have a foreign-currency fact: walk them in a seeded random order, a
    batch at a time, and take the first ones found. No read of the whole population."""
    order = sorted(candidates)
    random.Random(seed).shuffle(order)
    out: list[str] = []
    for i in range(0, len(order), BATCH):
        chunk = order[i : i + BATCH]
        found = has_foreign(chunk)
        out += [c for c in chunk if c in found]
        if len(out) >= CONTROL_SIZE:
            break
    return sorted(out[:CONTROL_SIZE])


def majority(counts: dict[str, int]) -> str | None:
    """The currency most of a filing's monetary facts are tagged in."""
    found: collections.Counter = collections.Counter()
    for unit, n in counts.items():
        if code := usd_guard.fact_currency(unit):
            found[code] += n
    return max(sorted(found), key=found.__getitem__) if found else None


def _read(conn: psycopg.Connection | None, sql: str, params: object):
    """One query, retried with a growing wait when the pooler is busy."""
    for attempt in range(1, 8):
        try:
            if conn is None or conn.closed or conn.broken:
                conn = psycopg.connect(
                    settings.database_url,
                    autocommit=True,
                    options="-c statement_timeout=240s -c default_transaction_read_only=on",
                )
            return conn, conn.execute(sql, params).fetchall()
        except psycopg.OperationalError:
            if attempt == 7:
                raise
            time.sleep(60 * attempt)


def main(dryrun: str, out: str, seed: int = SEED) -> None:
    held: dict[str, set[date]] = collections.defaultdict(set)
    with open(dryrun, newline="") as fh:
        for row in csv.DictReader(fh):
            if row["reason"] in HELD_REASONS and row["period_end"]:
                held[row["cik"]].add(date.fromisoformat(row["period_end"]))
    non_usd = sorted(
        line.strip()
        for line in NON_USD.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    with PENDING.open(newline="") as fh:
        pending = [row["accession"] for row in csv.DictReader(fh)]

    codes = sorted(usd_guard.CURRENCIES - set(usd_guard.USD_UNITS))
    conn, rows = _read(None, FOREIGN_UNITS_SQL, (codes,))
    foreign = [r[0] for r in rows]
    conn, rows = _read(conn, "select id, cik from core.company order by id", None)
    cik_of = dict(rows)
    id_of = {cik: cid for cid, cik in cik_of.items()}

    def has_foreign(ciks: list[str]) -> set[str]:
        nonlocal conn
        conn, rows = _read(conn, COMPANIES_SQL, ([id_of[c] for c in ciks], foreign))
        print(
            f"control: {len(rows)} of {len(ciks)} have a foreign-currency fact",
            flush=True,
        )
        return {cik_of[r[0]] for r in rows}

    others = [c for c in cik_of.values() if c not in set(non_usd) | set(held)]
    control = control_group(others, has_foreign, seed)
    print(f"control CIKs {control}", flush=True)

    conn, rows = _read(
        conn,
        "select c.cik from core.filing f join core.company c on c.id = f.company_id where f.accession_number = any(%s)",
        (pending,),
    )
    wanted = sorted({*non_usd, *held, *control, *(r[0] for r in rows)})
    conn, rows = _read(conn, FILINGS_SQL, ([id_of[c] for c in wanted if c in id_of],))
    filings: dict[str, list[tuple]] = collections.defaultdict(list)
    owner: dict[str, str] = {}
    for cik, _, accession, form, period, filed in rows:
        filings[cik].append((accession, form, period, filed))
        owner[accession] = cik

    picked: dict[str, str] = {}  # accession -> group, in reading order
    missing = [a for a in pending if a not in owner]
    if missing:
        raise SystemExit(f"pending filings not in core.filing: {missing}")
    picked.update({a: "pending" for a in pending})
    for group, ciks in (
        ("non_usd", non_usd),
        ("held", sorted(set(held) - set(non_usd))),
        ("control", control),
    ):
        for cik in ciks:
            ends = set() if group == "control" else held.get(cik, set())
            for accession in sorted(pick(filings.get(cik, []), ends)):
                picked.setdefault(accession, group)

    units: dict[str, dict[str, int]] = collections.defaultdict(dict)
    accessions = list(picked)
    companies = sorted({id_of[owner[a]] for a in accessions})
    for i in range(0, len(companies), BATCH):
        conn, rows = _read(
            conn,
            UNITS_SQL,
            {"ids": companies[i : i + BATCH], "accessions": accessions},
        )
        for accession, unit, n in rows:
            units[accession][unit] = n
    worklist = [
        dict(
            cik=owner[a],
            a=a,
            group=group,
            majority=majority(units.get(a, {})),
            seed=seed,
        )
        for a, group in picked.items()
    ]
    with open(out, "w") as fh:
        json.dump(worklist, fh)
    for group in ("pending", "non_usd", "held", "control"):
        part = [w for w in worklist if w["group"] == group]
        print(
            f"{group}: {len(part)} filings, {len({w['cik'] for w in part})} companies"
        )
    print(f"total {len(worklist)} filings, seed {seed}, control CIKs {control}")


if __name__ == "__main__":
    main(*sys.argv[1:3], *[int(x) for x in sys.argv[3:4]])
