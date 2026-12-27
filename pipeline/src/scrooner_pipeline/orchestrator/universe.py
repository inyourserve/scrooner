"""Builds the rank source (doc/data-moat/team/top1000/universe_5000.csv). The committed file came from a one-off session script
(commit 10c47c55b); this is that rule as code, with one change (2026-12-27): a company with no market cap is ordered by ALL its
periodic reports. Counting only 10-K and 10-Q left every 20-F and 40-F filer at zero, so it was never ranked at all.

Order: (1) the ranked rows of shards.csv; (2) companies with a market_cap value that are in fsn.company_load or have a periodic
report since 2015, largest first; (3) everyone else with a periodic report since 2015, most reports first; cut at 5,000.
`excluded` and `flags` are carried over from the previous file: both hold decisions made by hand since it was built.

6-K is NOT counted: core.filing holds no 6-K row, so a 6-K with financial statements cannot be told from any other.

  python -m scrooner_pipeline.orchestrator.universe --out /tmp/universe.csv   # reads the database, writes a local file only
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

SIZE = 5000
SINCE = "2015-01-01"
PERIODIC_REPORTS = ("10-K", "10-KT", "10-Q", "10-QT", "20-F", "40-F")
HEADER = "rank,company_id,cik,ticker,name,rank_basis,mcap_bn,excluded,flags".split(",")
TRUST = re.compile(
    r"\b(TRUST|ETF|FUND|GOLD|BITCOIN|ETHEREUM|SILVER|SHARES)\b", re.IGNORECASE
)
CHUNK = 500


@dataclass(frozen=True)
class Company:
    company_id: int
    cik: str
    ticker: str
    name: str


def rank_universe(
    shards: Iterable[Mapping[str, str]],
    companies: Mapping[int, Company],
    market_caps: Mapping[int, tuple[Decimal, Any]],
    report_counts: Mapping[int, int],
    loaded: Iterable[int],
    previous: Iterable[Mapping[str, str]] = (),
    size: int = SIZE,
) -> list[dict[str, Any]]:
    """Pure. market_caps: company_id -> (latest market cap, its period end)."""
    before = {int(r["company_id"]): r for r in previous}
    out: list[dict[str, Any]] = []

    def add(cid, cik, ticker, name, basis, mcap_bn, excluded=""):
        old = before.get(cid, {})
        flags = old.get("flags")
        if flags is None:
            flags = "trust_or_fund_name" if TRUST.search(name or "") else ""
        out.append(
            dict(
                zip(
                    HEADER,
                    (
                        len(out) + 1,
                        cid,
                        cik,
                        ticker or old.get("ticker") or "",
                        name,
                        basis,
                        mcap_bn,
                        old.get("excluded", excluded),
                        flags,
                    ),
                )
            )
        )

    ranked = sorted(
        (r for r in shards if r["rank"].strip()), key=lambda r: int(r["rank"])
    )
    for r in ranked:
        why = f"excluded:{r['excluded']}" if r.get("excluded") else ""
        add(
            int(r["company_id"]),
            r["cik"],
            r["ticker"],
            r["name"],
            f"shards.csv rank {r['rank']}",
            r["mcap_bn"],
            why,
        )
    used = {row["company_id"] for row in out}
    held = set(loaded) | {int(r["company_id"]) for r in shards}
    eligible = {
        cid
        for cid in companies
        if cid not in used and (cid in held or report_counts.get(cid))
    }
    capped = sorted(
        (c for c in eligible if c in market_caps),
        key=lambda c: (-market_caps[c][0], c),
    )
    for cid in capped:
        value, end = market_caps[cid]
        c = companies[cid]
        add(
            cid,
            c.cik,
            c.ticker,
            c.name,
            f"market_cap def15 period_end {end}",
            f"{value / 10**9:.3f}",
        )
    tail = sorted(
        (c for c in eligible if c not in market_caps and report_counts.get(c)),
        key=lambda c: (-report_counts[c], c),
    )
    for cid in tail:
        c = companies[cid]
        basis = f"no market_cap metric; ordered by periodic report count since 2015 ({report_counts[cid]})"
        add(cid, c.cik, c.ticker, c.name, basis, "")
    return out[:size]


def read_inputs(conn: Any, forms: tuple[str, ...] = PERIODIC_REPORTS) -> dict[str, Any]:
    """Read-only; market caps in chunks so each statement stays short."""
    companies = {
        r[0]: Company(r[0], r[1], r[2] or "", r[3])
        for r in conn.execute(
            "select id, cik, primary_ticker, company_name from core.company"
        ).fetchall()
    }
    ids = sorted(companies)
    caps: dict[int, tuple[Decimal, Any]] = {}
    for i in range(0, len(ids), CHUNK):
        for cid, value, end in conn.execute(
            "select distinct on (v.company_id) v.company_id, v.value, v.period_end from analytics.metric_value v"
            " join analytics.metric_definition d on d.id = v.metric_definition_id"
            " where d.metric_name = 'market_cap' and v.value is not null and v.company_id = any(%s)"
            " order by v.company_id, v.period_end desc",
            (ids[i : i + CHUNK],),
        ).fetchall():
            caps[cid] = (value, end)
    counts = dict(
        conn.execute(
            "select company_id, count(*) from core.filing where form = any(%s) and filing_date >= %s::date group by 1",
            (list(forms), SINCE),
        ).fetchall()
    )
    loaded = [
        r[0] for r in conn.execute("select company_id from fsn.company_load").fetchall()
    ]
    return {
        "companies": companies,
        "market_caps": caps,
        "report_counts": counts,
        "loaded": loaded,
    }


def main(argv: list[str] | None = None) -> None:
    import argparse

    from scrooner_pipeline.db.connection import get_connection

    root = Path(__file__).resolve().parents[4]
    top = root / "doc/data-moat/team/top1000"
    args = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    args.add_argument("--out", type=Path, required=True)
    args.add_argument("--shards", type=Path, default=top / "shards.csv")
    args.add_argument("--previous", type=Path, default=top / "universe_5000.csv")
    a = args.parse_args(argv)
    with get_connection() as conn:
        conn.execute("set transaction read only")
        inputs = read_inputs(conn)
    with a.shards.open(newline="") as s, a.previous.open(newline="") as p:
        rows = rank_universe(
            list(csv.DictReader(s)), previous=list(csv.DictReader(p)), **inputs
        )
    with a.out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, HEADER)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} rows -> {a.out}")


if __name__ == "__main__":
    main()
