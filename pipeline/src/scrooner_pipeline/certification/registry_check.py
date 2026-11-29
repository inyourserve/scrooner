"""Registry vs database certificate check (read-only).

For every company, the valid certificates in analytics.display_cell_certificate (invalidated_at is null) must carry
exactly one sample_hash, and it must equal the coverage_sha256 of the company's LATEST row in the approver registry
(data-team/strategy/approvals/registry.csv; latest by date, ties broken by file order) when that row is a PASS.
Mismatch kinds:
  STALE_HASH       valid DB hash differs from the latest PASS hash (an older certificate is still valid)
  MULTI_HASH       more than one valid hash for a company
  NOT_PASS         valid DB certificate, but the latest registry row is not PASS (FAIL / withdrawn)
  NO_REGISTRY      valid DB certificate, no registry row at all
  NOT_LOADED       latest registry row is PASS, but no valid DB certificate
Read-only, statement_timeout set. Exit 1 on any mismatch unless --report-only.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
REGISTRY = ROOT / "data-team" / "strategy" / "approvals" / "registry.csv"

SQL = """
select upper(c.primary_ticker), array_agg(distinct d.sample_hash order by d.sample_hash)
from analytics.display_cell_certificate d
join core.company c on c.id = d.company_id
where d.invalidated_at is null
group by 1
"""


def latest_registry(rows: list[dict]) -> dict[str, dict]:
    """Latest row per ticker: greatest date, later file position wins a tie."""
    best: dict[str, dict] = {}
    for r in rows:
        t = r["ticker"].strip().upper()
        if t not in best or r["date"] >= best[t]["date"]:
            best[t] = r
    return best


def compare(
    db: dict[str, list[str]], registry_rows: list[dict]
) -> list[tuple[str, str, str]]:
    """db: ticker -> valid sample_hashes. Returns sorted (ticker, kind, detail); empty means clean."""
    latest = latest_registry(registry_rows)
    out: list[tuple[str, str, str]] = []
    for t in sorted(set(db) | set(latest)):
        hashes = sorted(set(db.get(t, [])))
        reg = latest.get(t)
        if reg is None:
            out.append((t, "NO_REGISTRY", f"db {[h[:12] for h in hashes]}"))
        elif reg["verdict"].strip().upper() != "PASS":
            if hashes:
                out.append(
                    (
                        t,
                        "NOT_PASS",
                        f"latest {reg['verdict']} {reg['date']}; db {[h[:12] for h in hashes]}",
                    )
                )
        elif not hashes:
            out.append(
                (t, "NOT_LOADED", f"PASS {reg['date']} {reg['coverage_sha256'][:12]}")
            )
        elif len(hashes) > 1:
            out.append(
                (
                    t,
                    "MULTI_HASH",
                    f"db {[h[:12] for h in hashes]}; registry {reg['coverage_sha256'][:12]}",
                )
            )
        elif hashes[0] != reg["coverage_sha256"]:
            out.append(
                (
                    t,
                    "STALE_HASH",
                    f"db {hashes[0][:12]}; registry {reg['coverage_sha256'][:12]} ({reg['date']})",
                )
            )
    return out


def read_registry(path: Path = REGISTRY) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def read_db(conn) -> dict[str, list[str]]:
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(SQL)
        res = {t: list(h) for t, h in cur.fetchall()}
    conn.rollback()
    return res


def check(
    conn, registry: Path = REGISTRY, tickers: set[str] | None = None
) -> list[tuple[str, str, str]]:
    mm = compare(read_db(conn), read_registry(registry))
    return [m for m in mm if tickers is None or m[0] in tickers]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--registry", type=Path, default=REGISTRY)
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument(
        "--report-only", action="store_true", help="print mismatches but exit 0"
    )
    args = ap.parse_args(argv)
    if not args.db_url:
        print("DATABASE_URL required", file=sys.stderr)
        return 2
    import psycopg

    with psycopg.connect(
        args.db_url, options="-c default_transaction_read_only=on"
    ) as conn:
        mm = check(conn, args.registry)
    for t, k, d in mm:
        print(f"MISMATCH {t} {k}: {d}")
    print(f"registry_check: {len(mm)} mismatch(es)")
    return 0 if (not mm or args.report_only) else 1


if __name__ == "__main__":
    sys.exit(main())
