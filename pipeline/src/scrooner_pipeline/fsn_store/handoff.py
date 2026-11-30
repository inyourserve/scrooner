"""What the nightly FSN stage did not finish becomes orchestrator work, never a silent loss (PIPELINE.md M1/M4).

The nightly has a wall-clock budget (scripts/fsn_nightly_incremental.sh). A filing it deferred, failed or built but
did not load, and a company the budgeted `pilot` did not reach, are recorded as `ops.pipeline_event` rows
(cause `new_filing`, the same shape the collector producer emits), so the orchestrator's planner turns them into
work items and the next run picks them up. Without this a deferred filing older than the nightly's 7-day lookback
was never retried by anything.

Events are idempotent on (cik, cause, versions), so running the handoff twice adds nothing. A company outside the
rank set of the planning run stays an unplanned event until a run for its rank set takes it (planner.plan_events).
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

SOURCE = "fsn_nightly"


def unloaded_filings(conn: Any, report: dict) -> dict[str, list[str]]:
    """cik -> accessions the nightly selected (report['filings']) that fsn.filing still lacks: deferred by the time
    budget, failed to build, or built and not loaded. One read-only indexed query on fsn.filing."""
    by_cik: dict[str, set[str]] = defaultdict(set)
    for f in report.get("filings", []):
        by_cik[str(f["cik"]).zfill(10)].add(f["accession"])
    accs = sorted({a for s in by_cik.values() for a in s})
    if not accs:
        return {}
    have = {
        r[0]
        for r in conn.execute(
            "select accession from fsn.filing where accession = any(%s)", (accs,)
        ).fetchall()
    }
    out = {c: sorted(s - have) for c, s in by_cik.items()}
    return {c: a for c, a in out.items() if a}


def emit(
    conn: Any,
    filings: dict[str, list[str]],
    pilot_left: list[str],
    fsn_set: str,
    source: str = SOURCE,
) -> dict[str, int]:
    """Record the leftovers: stage 1 (ingest) for unloaded filings, stage 2 (know) for loaded companies the budgeted
    pilot did not reach. One transaction; returns how many events were new."""
    from scrooner_pipeline.orchestrator.store import emit_event

    new_filing = new_pilot = 0
    with conn.transaction():
        for cik, accs in sorted(filings.items()):
            new_filing += bool(
                emit_event(
                    conn,
                    cik=cik.zfill(10),
                    cause="new_filing",
                    versions={"accessions": accs, "from_stage": 1},
                    source=source,
                )
            )
        for cik in sorted(set(pilot_left)):
            new_pilot += bool(
                emit_event(
                    conn,
                    cik=cik.zfill(10),
                    cause="new_filing",
                    versions={"nightly_set": fsn_set, "from_stage": 2},
                    source=source,
                )
            )
    return {
        "unloaded_companies": len(filings),
        "unloaded_filings": sum(len(a) for a in filings.values()),
        "pilot_left_companies": len(set(pilot_left)),
        "new_events": new_filing + new_pilot,
    }


def run(conn: Any, report_path: Path, pilot_left_path: Path | None) -> dict[str, Any]:
    report = json.loads(report_path.read_text())
    left = unloaded_filings(conn, report)
    pilot_left: list[str] = []
    if pilot_left_path is not None and pilot_left_path.exists():
        pilot_left = [c for c in pilot_left_path.read_text().split(",") if c.strip()]
    return emit(conn, left, pilot_left, str(report.get("fsn_set", "")))
