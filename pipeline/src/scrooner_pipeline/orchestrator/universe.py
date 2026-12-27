"""Builds the rank source (doc/data-moat/team/top1000/universe_5000.csv). The committed file came from a one-off session script
(commit 10c47c55b); this is that rule as code, with one change (2026-12-27): a company with no market cap is ordered by ALL its
periodic reports. Counting only 10-K and 10-Q left every 20-F and 40-F filer at zero, so it was never ranked at all.

Membership is STICKY (ruling 2026-12-27): every member of the previous file stays, whatever its market cap or filing count
today, unless it is in the retirement ledger (orchestrator/retirement.py, the one way out). The size limit applies to
newcomers only: they take the slots retirements free. A member without a market cap today is ordered by its last known one.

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


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def retired_ids(ledger: Path) -> set[int]:
    """The companies in the retirement ledger (written only by orchestrator/retirement.py). No file: none."""
    return {int(r["company_id"]) for r in read_csv(ledger)}


def rank_universe(
    shards: Iterable[Mapping[str, str]],
    companies: Mapping[int, Company],
    market_caps: Mapping[int, tuple[Decimal, Any]],
    report_counts: Mapping[int, int],
    loaded: Iterable[int],
    previous: Iterable[Mapping[str, str]] = (),
    size: int = SIZE,
    retired: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """Pure. market_caps: company_id -> (latest market cap, its period end). Returns every non-retired member of
    `previous`, plus newcomers up to `size` rows in all."""
    gone = set(retired)
    before = {
        int(r["company_id"]): r for r in previous if int(r["company_id"]) not in gone
    }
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
        (r for r in shards if r["rank"].strip() and int(r["company_id"]) not in gone),
        key=lambda r: int(r["rank"]),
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
    newcomers = {
        cid
        for cid in companies
        if cid not in used
        and cid not in before
        and cid not in gone
        and (cid in held or report_counts.get(cid))
    }
    caps = {
        c: (v, f"market_cap def15 period_end {end}")
        for c, (v, end) in market_caps.items()
    }
    for cid, old in before.items():
        if cid not in caps and (old.get("mcap_bn") or "").strip():
            caps[cid] = (
                Decimal(old["mcap_bn"]) * 10**9,
                "no market_cap value today; previous one kept",
            )
    eligible = newcomers | (set(before) - used)
    capped = sorted((c for c in eligible if c in caps), key=lambda c: (-caps[c][0], c))
    tail = sorted(
        (
            c
            for c in eligible
            if c not in caps and (c in before or report_counts.get(c))
        ),
        key=lambda c: (-report_counts.get(c, 0), c),
    )
    free = max(0, size - len(used | set(before)))
    let_in = set([c for c in capped + tail if c not in before][:free])
    for cid in capped + tail:
        if cid not in before and cid not in let_in:
            continue
        old = before.get(cid, {})
        c = companies.get(cid) or Company(
            cid, old.get("cik", ""), old.get("ticker", ""), old.get("name", "")
        )
        if cid in caps:
            value, basis = caps[cid]
            add(cid, c.cik, c.ticker, c.name, basis, f"{value / 10**9:.3f}")
        else:
            basis = f"no market_cap metric; ordered by periodic report count since 2015 ({report_counts.get(cid, 0)})"
            add(cid, c.cik, c.ticker, c.name, basis, "")
    return out


def dropped_members(
    previous: Iterable[Mapping[str, str]],
    rows: Iterable[Mapping[str, Any]],
    retired: Iterable[int],
) -> list[Mapping[str, str]]:
    """Members of `previous` that `rows` would drop without a retirement."""
    kept = {int(r["company_id"]) for r in rows} | set(retired)
    return [r for r in previous if int(r["company_id"]) not in kept]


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
    args.add_argument("--retired", type=Path, default=top / "retired.csv")
    a = args.parse_args(argv)
    if not a.previous.exists():
        raise SystemExit(
            f"--previous {a.previous} not found: membership is carried from it"
        )
    with get_connection() as conn:
        conn.execute("set transaction read only")
        inputs = read_inputs(conn)
    with a.shards.open(newline="") as s, a.previous.open(newline="") as p:
        previous = list(csv.DictReader(p))
        gone = retired_ids(a.retired)
        rows = rank_universe(
            list(csv.DictReader(s)), previous=previous, retired=gone, **inputs
        )
    lost = dropped_members(previous, rows, gone)
    if lost:
        raise SystemExit(
            f"refused, nothing written: {len(lost)} member(s) would be dropped without a retirement "
            f"(orchestrator/retirement.py): "
            + ", ".join(f"{r['ticker'] or r['cik']} ({r['company_id']})" for r in lost)
        )
    with a.out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, HEADER)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} rows -> {a.out}")


if __name__ == "__main__":
    main()
