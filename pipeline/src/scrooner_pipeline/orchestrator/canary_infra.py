"""Open one ops.exception_queue row when the canary gate failed for INFRASTRUCTURE (the canary flow did not run or left no
result: scripts/ci/top100_canary.py compare exit 3). It is not a data regression, so it is a DEAD_LETTER owned by the data
engineer (the refresh never closes it), idempotent per run head. The gate itself stays fail-closed regardless."""

from __future__ import annotations

import argparse
import os
import sys

import psycopg

SQL = """
insert into ops.exception_queue (idempotency_key, kind, ticker, cell_key, root_cause_family, owner_lane, detail,
    source_sha, source_path, evidence_locator)
values (%(k)s, 'DEAD_LETTER', 'CANARY', 'canary_gate', 'INFRA:canary_flow_no_result', 'data_engineer', %(d)s, %(sha)s,
    %(p)s, %(u)s)
on conflict (idempotency_key) do update set last_seen_at = now(), detail = excluded.detail
"""


def open_row(
    conn: psycopg.Connection, *, sha: str, report: str, run_url: str, detail: str
) -> None:
    conn.execute(
        SQL,
        {
            "k": f"DEAD_LETTER|canary_infra|{sha[:12]}",
            "d": detail[:2000],
            "sha": sha,
            "p": report,
            "u": run_url,
        },
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sha", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--run-url", default="")
    ap.add_argument(
        "--detail",
        default="canary flow did not run for one or more canaries (missing evidence); retried once",
    )
    a = ap.parse_args(argv)
    with psycopg.connect(
        os.environ["DATABASE_URL"], autocommit=True, connect_timeout=30
    ) as c:
        c.execute("set statement_timeout = '30s'")
        open_row(c, sha=a.sha, report=a.report, run_url=a.run_url, detail=a.detail)
    print(f"exception_queue: canary infra row opened for {a.sha[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
