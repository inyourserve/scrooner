"""Queue a company's display-state rebuild: one proof_only re-run (stage 4: filing checks, proof --write, display state
export) through the orchestrator's own event queue. Used when a canonical_fact write was not followed by a successful
display-state export (scripts/top100_flow.sh rebuild_display, stages.FlowRunner._rebuild_after_flow): until the export
runs, analytics.shown_cell hides the company's rewritten cells.

usage: python -m scrooner_pipeline.orchestrator.display_rebuild --company-ids 3,4
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone

import psycopg

from .store import emit_event


def request(conn: psycopg.Connection, company_ids: Sequence[int]) -> int:
    """One event per company (a new label each time, so a second failure queues a second run). Returns events added."""
    ciks = [
        r[0]
        for r in conn.execute(
            "select cik from core.company where id = any(%s) order by id",
            (list(company_ids),),
        ).fetchall()
    ]
    label = "display_rebuild:" + datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S.%fZ"
    )
    return sum(
        emit_event(
            conn,
            cik=cik,
            cause="rule_version",
            versions={"reprove": label, "proof_only": True, "from_stage": 4},
            source="display_rebuild",
        )
        for cik in ciks
    )


def main(argv: list[str] | None = None) -> int:
    from scrooner_pipeline.db.connection import get_connection

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--company-ids", required=True)
    a = ap.parse_args(argv)
    ids = [int(x) for x in a.company_ids.split(",") if x.strip()]
    with get_connection() as conn:
        conn.execute("set statement_timeout = '60s'")
        print(
            f"display rebuild queued: {request(conn, ids)} events for companies {ids}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
