"""Rank set as an input (PIPELINE.md section 5 cohort ladder): which companies a run covers.

`--ranks 1-100` (default), `101-500`, `1-5000`. Ranks 1..N of the rank source
(doc/data-moat/team/top1000/universe_5000.csv, ranks 1-5,000; top100_coverage reads it through `--rank-source`, set by the flow from TOP100_RANK_SOURCE) come from that file;
beyond it the order is market cap in the latest analytics.company_screening_snapshot dataset (DATA-INFERRED ranking,
read-only). The cohort only decides WHICH companies are planned; every stage still takes a company id, so the rank set
does not change a stage. top100_coverage takes any rank set (b2d3956f5, scrooner-f1) from the same rank source; a company
outside it fails fast with a named dead letter (`cohort_unsupported`) instead of exporting nothing.
"""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SUMMARY = "doc/data-moat/team/top1000/universe_5000.csv"  # rank source: ranks 1-5,000 (rank, company_id, cik, ticker); top100_coverage reads it through --rank-source


def rank_source_path(root: Path = ROOT) -> Path:
    """THE rank source of every reader (coverage export, flow, certified re-check, orchestrator, certify queue):
    TOP100_RANK_SOURCE when a run gives its own universe file, else SUMMARY. A second default list here or in a caller
    made the export refuse companies the orchestrator had resolved, proven and certified (runs 51832376152, 51832930946)."""
    return Path(os.environ.get("TOP100_RANK_SOURCE") or root / SUMMARY)


@dataclass(frozen=True)
class Member:
    rank: int
    ticker: str
    company_id: int
    cik: str


def parse_ranks(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", text or "")
    if not m:
        raise ValueError(f"ranks must look like 1-100, got {text!r}")
    lo, hi = int(m.group(1)), int(m.group(2))
    if lo < 1 or hi < lo or hi > 5000:
        raise ValueError(f"bad rank range {lo}-{hi} (1 <= lo <= hi <= 5000)")
    return lo, hi


def excluded(text: str | None) -> bool:
    """A rank-source row with an exclusion reason (wrong market cap, not a company of the cohort) is not planned, exactly as
    top100_coverage.load_top treats it; a reason that starts with `keep` ("excluded:keep: mcap understated") stays in."""
    t = (text or "").strip()
    if not t:
        return False
    t = t.removeprefix("excluded:").strip()
    return not t.lower().startswith("keep")


def _rank_rows(root: Path) -> list[dict[str, str]]:
    with rank_source_path(root).open(newline="", encoding="utf-8") as fh:
        return [
            r
            for r in csv.DictReader(fh)
            if r["rank"].isdigit() and r["company_id"].isdigit()
        ]


def summary_members(root: Path = ROOT) -> list[tuple[int, str, int]]:
    """Planned rank-source rows: not excluded and with a ticker (every stage-3 input and output is named by ticker, so a
    row without one could only ever be dead-lettered `cohort_no_ticker`: 52 such rows, ranks 4392-4999, 2026-12-21)."""
    return sorted(
        (int(r["rank"]), r["ticker"].strip(), int(r["company_id"]))
        for r in _rank_rows(root)
        if not excluded(r.get("excluded")) and (r.get("ticker") or "").strip()
    )


def retired(root: Path = ROOT) -> dict[str, str]:
    """cik (10 digits) -> reason, for rank-source rows that are never planned (excluded, or no ticker). Their queued items
    and open dead letters are closed by planner.retire_excluded; a rank-source fix (a ticker added, an exclusion lifted)
    puts them back in the cohort."""
    out = {}
    rows = _rank_rows(root)
    planned = {
        (r.get("cik") or "").strip().zfill(10)
        for r in rows
        if not excluded(r.get("excluded")) and (r.get("ticker") or "").strip()
    }
    for r in rows:
        cik = (r.get("cik") or "").strip()
        # another planned row of the same filer keeps it
        if not cik.isdigit() or cik.zfill(10) in planned:
            continue
        if excluded(r.get("excluded")):
            out[cik.zfill(10)] = (r.get("excluded") or "").strip()[:300]
        elif not (r.get("ticker") or "").strip():
            out[cik.zfill(10)] = (
                "no ticker in the rank source (stage 3 names its files by ticker)"
            )
    return out


def resolve(conn, ranks: str = "1-100", root: Path = ROOT) -> list[Member]:
    lo, hi = parse_ranks(ranks)
    base = [m for m in summary_members(root) if lo <= m[0] <= hi]
    rows: list[tuple[int, str, int]] = list(base)
    top_file = max((m[0] for m in summary_members(root)), default=0)
    if hi > top_file:
        have = {m[2] for m in summary_members(root)}
        conn.execute("set statement_timeout = '60s'")
        extra = conn.execute(
            """select s.company_id, s.ticker from analytics.company_screening_snapshot s
               where s.dataset_version = (select max(dataset_version) from analytics.company_screening_snapshot)
                 and s.market_cap is not null order by s.market_cap desc, s.company_id"""
        ).fetchall()
        r = top_file
        for cid, tk in extra:
            if cid in have:
                continue
            r += 1
            if lo <= r <= hi:
                rows.append((r, tk or "", int(cid)))
    ids = [r[2] for r in rows]
    ciks = dict(
        conn.execute(
            "select id, cik from core.company where id = any(%s)", (ids,)
        ).fetchall()
    )
    return [Member(r, t, c, ciks[c]) for r, t, c in sorted(rows) if c in ciks]


def in_rank_source(company_id: int, root: Path = ROOT) -> bool:
    return any(m[2] == company_id for m in summary_members(root))


def awaiting_first_annual(conn, members: list[Member]) -> list[Member]:
    """Planned members with no XBRL annual report in fsn.filing yet: a new registrant, or a first 10-K filed without XBRL.
    They stay planned, so the filing is still asked for when it arrives, and they are only left out of the certification
    denominator. Derived at read time and never written to `excluded` (an excluded row is not planned and would never come
    back): the first XBRL annual loaded puts the company back. Matched on fsn.filing.company_id, not cik, so a company
    reorganised under a new CIK keeps its predecessor's annual reports (XOM, 2026-12-26)."""
    from .store import ANNUAL_FORMS, ANNUAL_SINCE

    have = {
        r[0]
        for r in conn.execute(
            "select distinct company_id from fsn.filing"
            " where company_id = any(%s) and form = any(%s) and period >= %s::date",
            ([m.company_id for m in members], list(ANNUAL_FORMS), ANNUAL_SINCE),
        ).fetchall()
    }
    return [m for m in members if m.company_id not in have]


def launch_members(conn, members: list[Member]) -> list[Member]:
    """The certification denominator: planned members less those awaiting their first annual report."""
    waiting = {m.cik for m in awaiting_first_annual(conn, members)}
    return [m for m in members if m.cik not in waiting]


def withdrawn_cells(
    conn, tickers: list[str], shas: list[str]
) -> dict[str, tuple[int, int]]:
    """ticker -> (cells withdrawn, cells still valid) of its certificate `sha`, for those with a withdrawn cell."""
    if (
        not tickers
        or not (
            conn.execute(
                "select to_regclass('analytics.display_cell_certificate')"
            ).fetchone()[0]
        )
    ):
        return {}
    conn.execute("set statement_timeout = '60s'")
    rows = conn.execute(
        """select w.ticker, count(*) filter (where d.invalidated_at is not null),
                  count(*) filter (where d.invalidated_at is null)
           from unnest(%s::text[], %s::text[]) as w(ticker, sha)
           join core.company c on upper(c.primary_ticker) = w.ticker
           join analytics.display_cell_certificate d on d.company_id = c.id and d.sample_hash = w.sha
           group by 1 having count(*) filter (where d.invalidated_at is not null) > 0""",
        (tickers, shas),
    ).fetchall()
    return {t: (gone, valid) for t, gone, valid in rows}


def certification_count(conn, root: Path = ROOT) -> dict:
    """THE headline: certified companies over the launch denominator. Certified = the company's latest registry.csv
    verdict is PASS (the rule of certified_guard and the coverage summary) and no cell of that certificate is withdrawn,
    counted among launch members only. partially_certified: ticker -> withdrawn cells, some still valid;
    withdrawn: certificates with no valid cell left. Neither is in `certified`."""
    from scrooner_pipeline.certification.registry_check import (
        latest_registry,
        read_registry,
    )
    from scrooner_pipeline.common.verifier_verdicts import load_verifier_verdicts

    from .certify_status import REGISTRY

    # the rank source only: a range past its last planned rank is filled from the screening snapshot, which would
    # bring excluded companies back into the count
    top = max((m[0] for m in summary_members(root)), default=1)
    members = resolve(conn, f"1-{top}", root)
    launch = launch_members(conn, members)
    verdicts = load_verifier_verdicts(root / REGISTRY)
    passed = [m.ticker for m in launch if verdicts.get(m.ticker) == "PASS"]
    latest = latest_registry(read_registry(root / REGISTRY)) if passed else {}
    gone = withdrawn_cells(
        conn,
        passed,
        [(latest.get(t, {}).get("coverage_sha256") or "").strip() for t in passed],
    )
    return {
        "certified": sum(t not in gone for t in passed),
        "partially_certified": {
            t: n for t, (n, valid) in sorted(gone.items()) if valid
        },
        "withdrawn": sum(not valid for _n, valid in gone.values()),
        "launch": len(launch),
        "awaiting_first_annual": len(members) - len(launch),
        "excluded": sum(excluded_by_reason(root).values()),
    }


def excluded_by_reason(root: Path = ROOT) -> dict[str, int]:
    """Count of rank-source rows left out by `excluded`, keyed by the reason up to its first ':' or '('."""
    out: dict[str, int] = {}
    for r in _rank_rows(root):
        if excluded(r.get("excluded")):
            text = (r.get("excluded") or "").strip().removeprefix("excluded:")
            key = re.split(r"[:(]", text)[0].strip()
            out[key] = out.get(key, 0) + 1
    return out


CANARIES = "data-team/tags/line_map/canary/companies.csv"


def canary_company_ids(root: Path = ROOT) -> list[int]:
    """The 10 fixed canary companies (top100_canary.py's file): run first on a resolver or rule change; the rest only
    after they pass."""
    with (root / CANARIES).open(newline="", encoding="utf-8") as fh:
        return [
            int(r["company_id"])
            for r in csv.DictReader(fh)
            if (r.get("company_id") or "").strip().isdigit()
        ]
