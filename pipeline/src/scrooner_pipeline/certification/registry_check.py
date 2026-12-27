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
  WITHDRAWN        NOT_LOADED because the weekly re-check withdrew that certificate (recheck.withdraw_certificates), or
                   because the company was retired (orchestrator/retirement.py).
                   Reported, never a failure and never reloaded: the approver records the next verdict
  STALE_CELLS      a valid certificate cell whose analytics.display_cell_certificate_status is stale_display or stale_accession,
                   or whose live served value differs from its certified shown_value (stale_value; the view has no value branch)
                   (the live cell_display_state no longer shows what was certified; e.g. LRCX share counts OPEN after a split recast)
Read-only, statement_timeout set. Exit 1 on any mismatch unless --report-only.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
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


# invalidated_reason of a certificate the weekly re-check withdrew (recheck.withdraw_certificates)
WITHDRAWN_REASON = "recheck_regression"
RETIRED_REASON = "company_retired"  # orchestrator/retirement.py
WITHDRAWN_SQL = """
select distinct upper(c.primary_ticker), d.sample_hash
from analytics.display_cell_certificate d
join core.company c on c.id = d.company_id
where d.invalidated_reason = any(%s)
"""

# Statuses of analytics.display_cell_certificate_status that mean "certified cell no longer matches the live display".
# stale_restated and superseded are stamped by invalidate_display_cell_certificates; these two are not (until migration 0140).
STALE_STATUSES = ("stale_display", "stale_accession", "stale_value")
# The view analytics.display_cell_certificate_status takes minutes (its restatement subplans run for every row; a live probe did
# not finish), so the two display branches are read directly. This MIRRORS the branches of that view in the same order
# (invalidated, superseded, unverifiable_accession, then stale_display, stale_accession; 0139). test_display_cert_load.py asserts
# the result equals the view's own status on a drifted fixture, so the two cannot diverge unnoticed.
STALE_SQL = """
with latest as (
    select distinct on (company_id) company_id, sample_hash
    from analytics.display_cell_certificate
    order by company_id, certified_at desc, id desc
), drift as (
    select c.company_id, c.data_point, c.fiscal_year, c.sample_hash,
           case
               when ds.display is distinct from c.display
                 or (c.hide_class is not null and ds.hide_class is distinct from c.hide_class) then 'stale_display'
               when c.display = 'SHOWN_VALUE' and ds.evidence_accession is distinct from c.accession then 'stale_accession'
               -- same display, same accession, another served value (work/audit-other-income MA other income; 0146 stamps it)
               when c.display = 'SHOWN_VALUE' and ds.value is distinct from c.shown_value then 'stale_value'
           end as status
    from analytics.display_cell_certificate c
    join latest l on l.company_id = c.company_id and c.sample_hash = l.sample_hash
    left join core.filing f on f.accession_number = c.accession
    left join analytics.cell_display_state ds
           on ds.company_id = c.company_id and ds.data_point = c.data_point
          and ds.period_end = c.period_end and ds.grain = c.grain
    where c.invalidated_at is null
      and not (c.display = 'SHOWN_VALUE' and f.id is null)
)
select upper(co.primary_ticker), d.status, d.data_point, d.sample_hash, count(*), min(d.fiscal_year), max(d.fiscal_year)
from drift d
join core.company co on co.id = d.company_id
where d.status = any(%s)
group by 1, 2, 3, 4
order by 1, 2, 3
"""


def read_stale(conn, rollback: bool = True) -> list[tuple]:
    """(ticker, status, data_point, sample_hash, cells, fy_min, fy_max) for valid cells that drifted from the live display."""
    with conn.cursor() as cur:
        cur.execute(
            "set local statement_timeout = 600000"
        )  # the status view's restatement subplans are slow (minutes)
        cur.execute(STALE_SQL, (list(STALE_STATUSES),))
        res = cur.fetchall()
    if rollback:
        conn.rollback()
    return res


def stale_mismatches(stale: list[tuple]) -> list[tuple[str, str, str]]:
    """One STALE_CELLS mismatch per ticker and status: cell count and the data points (with fiscal-year span)."""
    by: dict[tuple[str, str], list[tuple]] = {}
    for r in stale:
        by.setdefault((r[0], r[1]), []).append(r)
    out = []
    for (t, st), rs in sorted(by.items()):
        n = sum(r[4] for r in rs)
        dps = ", ".join(f"{r[2]} FY{r[5]}-{r[6]} x{r[4]}" for r in rs)
        out.append(
            (
                t,
                "STALE_CELLS",
                f"{st}: {n} cell(s) of certificate {rs[0][3][:12]}: {dps}",
            )
        )
    return out


# a shown cell the certificate never covered, as the weekly re-check lists it in its regression file (recheck._entry)
UNCOVERED_CELL = re.compile(r"^- uncovered cell: `([^`]+)`$", re.MULTILINE)


def uncovered_cells(regressions: Path, ticker: str, coverage_sha256: str) -> list[str]:
    """The shown cells without a certificate in the ticker's latest regression file, when that file is about the
    certificate of `coverage_sha256`."""
    files = sorted(regressions.glob(f"{ticker}-????-??-??.md"))
    if not files:
        return []
    text = files[-1].read_text(encoding="utf-8")
    if f"- certified coverage sha256: `{coverage_sha256}`" not in text:
        return []
    return UNCOVERED_CELL.findall(text)


def latest_registry(rows: list[dict]) -> dict[str, dict]:
    """Latest row per ticker: greatest date, later file position wins a tie."""
    best: dict[str, dict] = {}
    for r in rows:
        t = r["ticker"].strip().upper()
        if t not in best or r["date"] >= best[t]["date"]:
            best[t] = r
    return best


def compare(
    db: dict[str, list[str]],
    registry_rows: list[dict],
    withdrawn: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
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
            gone = (t, reg["coverage_sha256"]) in withdrawn
            out.append(
                (
                    t,
                    "WITHDRAWN" if gone else "NOT_LOADED",
                    f"PASS {reg['date']} {reg['coverage_sha256'][:12]}",
                )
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


def read_db(conn, rollback: bool = True) -> dict[str, list[str]]:
    """rollback=False keeps the caller's open transaction (the pre-commit check inside display_cert_load)."""
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(SQL)
        res = {t: list(h) for t, h in cur.fetchall()}
    if rollback:
        conn.rollback()
    return res


def read_withdrawn(conn, rollback: bool = True) -> set[tuple[str, str]]:
    """(ticker, sample_hash) of every certificate withdrawn by the weekly re-check or by a retirement."""
    with conn.cursor() as cur:
        cur.execute("set local statement_timeout = 60000")
        cur.execute(WITHDRAWN_SQL, ([WITHDRAWN_REASON, RETIRED_REASON],))
        res = {(t, h) for t, h in cur.fetchall()}
    if rollback:
        conn.rollback()
    return res


def check(
    conn,
    registry: Path = REGISTRY,
    tickers: set[str] | None = None,
    rollback: bool = True,
    with_stale: bool = True,
) -> list[tuple[str, str, str]]:
    mm = compare(
        read_db(conn, rollback),
        read_registry(registry),
        read_withdrawn(conn, rollback),
    )
    if with_stale:
        mm += stale_mismatches(read_stale(conn, rollback))
    return [m for m in mm if tickers is None or m[0] in tickers]


# Withdrawal direction: a DB-valid certificate the latest registry row no longer backs. Never auto-withdrawn (founder's call);
# the run fails and one ops.exception_queue row per item is opened. The owner lane 'certify' is not allowed by the 0135
# CHECK (owner_lane), so the row is owned by 'approver' (the registry is the approver's) until a migration adds the lane.
WITHDRAWAL_KINDS = (
    "NOT_PASS",
    "STALE_HASH",
    "MULTI_HASH",
    "NO_REGISTRY",
    "STALE_CELLS",
)
JUDGE = "registry_check_v1"


def exception_rows(mm: list[tuple[str, str, str]], registry_rows: list[dict]):
    from scrooner_pipeline.certification.exception_queue import Row

    latest = latest_registry(registry_rows)
    out = []
    for t, k, d in mm:
        if k not in WITHDRAWAL_KINDS:
            continue
        reg = latest.get(t)
        sha = (reg or {}).get("coverage_sha256", "").strip() or "no_registry_row"
        n = 1
        family = f"cert_withdrawal:{k}"
        if k == "STALE_CELLS":  # "<status>: <n> cell(s) of certificate ..."
            status, rest = d.split(": ", 1)
            n = max(1, int(rest.split(" ", 1)[0]))
            family = f"cert_stale:{status}"
            k = f"{k}:{status}"
        out.append(
            Row(
                idempotency_key=f"CERT_WITHDRAWAL|{t}|{k}|{sha}",
                kind="CENSUS_FAIL",
                cell_key=f"{t}|{k}",
                root_cause_family=family,
                cells_affected=n,
                owner_lane="approver",
                ticker=t,
                detail=d,
                source_sha=sha,
                source_path="data-team/strategy/approvals/registry.csv",
                judge_version=JUDGE,
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--registry", type=Path, default=REGISTRY)
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument(
        "--report-only", action="store_true", help="print mismatches but exit 0"
    )
    ap.add_argument(
        "--open-exceptions",
        action="store_true",
        help="open an ops.exception_queue row for each withdrawal-direction mismatch (writes the queue only)",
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
    rows = exception_rows(mm, read_registry(args.registry))
    if args.open_exceptions and rows:
        from scrooner_pipeline.certification import exception_queue

        with psycopg.connect(args.db_url) as wconn:
            print(f"exception_queue: {exception_queue.load(wconn, rows, True)}")
    for t, k, d in mm:
        print(f"MISMATCH {t} {k}: {d}")
    print(f"registry_check: {len(mm)} mismatch(es)")
    failing = [m for m in mm if m[1] != "WITHDRAWN"]
    return 0 if (not failing or args.report_only) else 1


if __name__ == "__main__":
    sys.exit(main())
