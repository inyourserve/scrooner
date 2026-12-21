"""Approver draw order for Stage 5 certify requests (PIPELINE.md section 8: Ritwik works ops.certify_request, status open).

ops.certify_request has no priority column, and the request files were drawn in file-name order, so by 2026-12-16 26 of
29 open requests were SPAC shells with 13 template cells while PFE (rank 75) waited. The order is decided here, in the
code that selects requests (no migration):

  1. rank ascending in the rank source (cohort.SUMMARY, universe_5000.csv): top 100 first, then 101-1,000, then 1,001-5,000;
  2. a request for a company outside the rank source after every ranked one;
  3. last: a shell (SIC 6770 blank check, or the shell class: yfinance industry "Shell Companies", which coverage_matrix
     maps to pre_revenue_spac) whose request has fewer than SHELL_MIN_CELLS template cells (the request's `rows:`).
     A shell with a full template keeps its rank: it is a real filer, not a blank check.

Shells stay in the universe (founder 2026-11-28: all ~5,000); only their place in the queue moves.

CLI (DATABASE_URL; one read-only connection, statement_timeout 30 s):
  python -m scrooner_pipeline.orchestrator.certify_queue open            open requests in draw order + counts by band
  python -m scrooner_pipeline.orchestrator.certify_queue files F1 F2 ...  the request files in draw order, space separated
                                                                          (display-certify.yml); without a database it
                                                                          still orders by rank, shells not detected
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

from . import cohort

SHELL_MIN_CELLS = 15
SHELL_SIC = "6770"
SHELL_INDUSTRY = "Shell Companies"
BANDS = ("1-100", "101-1000", "1001-5000", "unranked", "shells")

_ROWS = re.compile(r"^- rows:\s*(\d+)\s*$", re.MULTILINE)
_COMPANY = re.compile(
    r"^# Certification request: (\S+) \(company (\d+)\)", re.MULTILINE
)


@dataclass(frozen=True)
class Request:
    ticker: str
    rank: int | None  # rank-source rank; None = not in the rank source
    cells: int | None  # template cells in the request (`- rows: N`); None = unreadable
    shell: bool  # SIC 6770 or shell class
    ref: str = ""  # request path or id, carried through

    @property
    def shell_last(self) -> bool:
        return self.shell and (self.cells is None or self.cells < SHELL_MIN_CELLS)


def is_shell(sic_code: str | None, y_industry: str | None) -> bool:
    return (sic_code or "").strip() == SHELL_SIC or (
        y_industry or ""
    ).strip() == SHELL_INDUSTRY


def priority(r: Request) -> tuple[int, int, str]:
    tier = (
        1 if r.shell_last else 0
    )  # an unranked request sorts after every ranked one by its sys.maxsize rank
    return (tier, r.rank if r.rank is not None else sys.maxsize, r.ticker)


def band(r: Request) -> str:
    if r.shell_last:
        return "shells"
    if r.rank is None:
        return "unranked"
    return "1-100" if r.rank <= 100 else "101-1000" if r.rank <= 1000 else "1001-5000"


def order(reqs: list[Request]) -> list[Request]:
    return sorted(reqs, key=priority)


def band_counts(reqs: list[Request]) -> dict[str, int]:
    out = dict.fromkeys(BANDS, 0)
    for r in reqs:
        out[band(r)] += 1
    return out


def rank_source(root: Path | None = None) -> tuple[dict[str, int], dict[int, int]]:
    """(ticker -> rank, company_id -> rank) from the rank source, every row with a rank (an excluded row still has an
    importance; exclusion decides planning, not queue order)."""
    root = root or cohort.ROOT
    by_t: dict[str, int] = {}
    by_c: dict[int, int] = {}
    src = os.environ.get("TOP100_RANK_SOURCE") or str(root / cohort.SUMMARY)
    with Path(src).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not (row.get("rank") or "").isdigit():
                continue
            rk = int(row["rank"])
            t = (row.get("ticker") or "").strip().upper()
            if t:
                by_t.setdefault(t, rk)
            if (row.get("company_id") or "").isdigit():
                by_c.setdefault(int(row["company_id"]), rk)
    return by_t, by_c


def parse_request(text: str) -> tuple[str | None, int | None, int | None]:
    """(ticker, company_id, template cells) from a request md written by scripts/ci/top100_gate.py."""
    m = _COMPANY.search(text)
    n = _ROWS.search(text)
    return (
        m.group(1).upper() if m else None,
        int(m.group(2)) if m else None,
        int(n.group(1)) if n else None,
    )


def _ticker_from_path(p: str) -> str:
    return Path(p).name.split("-request-")[0].upper()


def build(
    ref: str,
    ticker: str,
    text: str | None,
    ranks: tuple[dict[str, int], dict[int, int]],
    shells: dict[int, bool],
    company_id: int | None = None,
) -> Request:
    t, cid, cells = parse_request(text) if text else (None, None, None)
    ticker = (ticker or t or "").upper()
    cid = company_id if company_id is not None else cid
    by_t, by_c = ranks
    rank = by_c.get(cid) if cid is not None and cid in by_c else by_t.get(ticker)
    shell = cid is not None and shells.get(cid, False)
    return Request(ticker, rank, cells, shell, ref)


OPEN_SQL = """
select r.id, r.ticker, r.request_path, c.id, c.sic_code, c.y_industry
from ops.certify_request r
join ops.work_item w on w.id = r.work_item_id
left join core.company c on c.cik = w.cik
where r.status = 'open'
order by r.id"""


def open_requests(conn, root: Path | None = None) -> list[Request]:
    root = root or cohort.ROOT
    ranks = rank_source(root)
    out = []
    for rid, ticker, path, cid, sic, ind in conn.execute(OPEN_SQL).fetchall():
        f = root / path if path else None
        text = f.read_text(encoding="utf-8") if f is not None and f.is_file() else None
        out.append(
            build(
                path or f"id {rid}",
                ticker,
                text,
                ranks,
                {cid: is_shell(sic, ind)} if cid else {},
                cid,
            )
        )
    return order(out)


def order_files(paths: list[str], conn=None, root: Path | None = None) -> list[Request]:
    root = root or cohort.ROOT
    ranks = rank_source(root)
    parsed = []
    for p in paths:
        f = Path(p) if Path(p).is_absolute() else root / p
        text = f.read_text(encoding="utf-8") if f.is_file() else None
        t, cid, _ = parse_request(text) if text else (None, None, None)
        parsed.append((p, t or _ticker_from_path(p), text, cid))
    shells: dict[int, bool] = {}
    ids = sorted({c for *_, c in parsed if c is not None})
    if conn is not None and ids:
        shells = {
            int(c): is_shell(s, i)
            for c, s, i in conn.execute(
                "select id, sic_code, y_industry from core.company where id = any(%s)",
                (ids,),
            ).fetchall()
        }
    return order([build(p, t, text, ranks, shells, cid) for p, t, text, cid in parsed])


def _connect():
    url = os.environ.get("SCROONER_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        return None
    c = psycopg.connect(url, autocommit=True, connect_timeout=10)
    c.execute("set statement_timeout = 30000")
    c.execute("set default_transaction_read_only = on")
    return c


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("open")
    f = sub.add_parser("files")
    f.add_argument("paths", nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "files":
        try:
            conn = _connect()
        except (
            psycopg.Error
        ) as e:  # ordering by rank alone is still better than file-name order
            print(
                f"certify_queue: no database ({type(e).__name__}); shells not detected",
                file=sys.stderr,
            )
            conn = None
        try:
            reqs = order_files(a.paths, conn)
        finally:
            if conn is not None:
                conn.close()
        print(" ".join(r.ref for r in reqs))
        print("draw bands:", band_counts(reqs), file=sys.stderr)
        return 0
    conn = _connect()
    if conn is None:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    with conn:
        reqs = open_requests(conn)
    for i, r in enumerate(reqs, 1):
        print(
            f"{i:3d} {band(r):9s} rank={r.rank if r.rank is not None else '-':>5} cells={r.cells} {r.ticker} {r.ref}"
        )
    print("open requests by band:", band_counts(reqs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
