"""Rank set as an input (PIPELINE.md section 5 cohort ladder): which companies a run covers.

`--ranks 1-100` (default), `101-500`, `all`. Ranks 1..N of the rank source
(doc/data-moat/team/top1000/universe_5000.csv; top100_coverage reads it through `--rank-source`, set by the flow from TOP100_RANK_SOURCE) come from that file;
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
SUMMARY = "doc/data-moat/team/top1000/universe_5000.csv"  # rank source (rank, company_id, cik, ticker); top100_coverage reads it through --rank-source


def rank_source_path(root: Path = ROOT) -> Path:
    """THE rank source of every reader (coverage export, flow, certified re-check, orchestrator, certify queue):
    TOP100_RANK_SOURCE when a run gives its own universe file, else SUMMARY. A second default list here or in a caller
    made the export refuse companies the orchestrator had resolved, proven and certified (runs 51832376152, 51832930946)."""
    return Path(os.environ.get("TOP100_RANK_SOURCE") or root / SUMMARY)


ALL_RANKS = "all"  # `--ranks all`: every rank of the rank source
# stored name of that scope (the stale-proof watermark and rank_change event rows in ops.pipeline_event): a name kept so
# a longer list does not start a new watermark and event set. Not a bound.
ALL_RANKS_SCOPE = "1-5000"


def scope_name(ranks: str) -> str:
    return ALL_RANKS_SCOPE if ranks.strip() == ALL_RANKS else ranks


@dataclass(frozen=True)
class Member:
    rank: int
    ticker: str
    company_id: int
    cik: str


def rank_bound(root: Path = ROOT) -> int:
    """THE upper bound of a rank range, for every reader: the highest rank in the rank source. The list is the limit
    (its size cap is soft, orchestrator/universe.WARN_SIZE), so never write a number here or in a caller."""
    return max((int(r["rank"]) for r in _rank_rows(root)), default=0)


def parse_ranks(text: str, root: Path = ROOT) -> tuple[int, int]:
    bound = rank_bound(root)
    if (text or "").strip() == ALL_RANKS:
        text = f"1-{bound}"
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", text or "")
    if not m:
        raise ValueError(f"ranks must look like 1-100, got {text!r}")
    lo, hi = int(m.group(1)), int(m.group(2))
    if lo < 1 or hi < lo or hi > bound:
        raise ValueError(f"bad rank range {lo}-{hi} (1 <= lo <= hi <= {bound})")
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


# the part of an `excluded` reason that says SEC has no structured data for the company: nothing to ingest. The other
# reasons (delisted, no listed equity, wrong market cap, ...) say nothing about its filings.
NO_SOURCE_DATA_REASON = "annual filings have no XBRL"


def no_source_data_ciks(root: Path = ROOT) -> list[str]:
    """CIKs (10 digits) excluded in the rank source because their filings carry no XBRL."""
    return sorted(
        {
            r["cik"].strip().zfill(10)
            for r in _rank_rows(root)
            if excluded(r.get("excluded"))
            and NO_SOURCE_DATA_REASON in r["excluded"]
            and (r.get("cik") or "").strip().isdigit()
        }
    )


def resolve(conn, ranks: str = "1-100", root: Path = ROOT) -> list[Member]:
    lo, hi = parse_ranks(ranks, root)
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


def certification_count(conn, root: Path = ROOT) -> dict[str, int]:
    """THE headline, over the launch denominator. A launch member whose latest registry.csv verdict is PASS falls in
    exactly one CertState (certification/cert_state.py, the rule the certified guard holds cells by): certified, partial,
    withdrawn or unloaded; a shown cell the weekly re-check lists as uncovered makes it partial. A PASS stays in the file after the certificate is withdrawn (31 PASS but 8 certified,
    2026-12-26). Read-only."""
    from scrooner_pipeline.certification.cert_state import company_states

    from .certify_status import REGISTRY

    # the rank source only: a range past its last planned rank is filled from the screening snapshot, which would
    # bring excluded companies back into the count
    top = max((m[0] for m in summary_members(root)), default=1)
    members = resolve(conn, f"1-{top}", root)
    launch = launch_members(conn, members)
    states = company_states(
        conn, {m.company_id: m.ticker for m in launch}, root / REGISTRY
    )
    out = {"certified": 0, "partial": 0, "withdrawn": 0, "unloaded": 0}
    for state in states.values():
        out[state.state] += 1
    return {
        **out,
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
