#!/usr/bin/env python3
"""DB connection watchdog (added 2026-12-25 after the 2026-12-22..24 EAUTHQUERY outage).

  probe   one read-only connection (connect_timeout 15s, statement_timeout 10s); writes JSON with the connection count
          and the top holders (application_name, state, age; NEVER query text). A failed connect is recorded, not raised.
  decide  prints quiet | alert | recovered from the previous and current probe. Alert = the connection failed, or
          connections > limit on two consecutive probes. Never terminates a session.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def probe(out: Path) -> int:
    import psycopg

    try:
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=15, autocommit=True,
                             options="-c default_transaction_read_only=on -c statement_timeout=10000") as conn:
            total = conn.execute("select count(*) from pg_stat_activity").fetchone()[0]
            maxc = int(conn.execute("show max_connections").fetchone()[0])
            rows = conn.execute(
                "select coalesce(nullif(application_name, ''), '(none)'), coalesce(state, '(none)'), count(*), "
                "max(extract(epoch from now() - coalesce(state_change, backend_start)))::int "
                "from pg_stat_activity where pid <> pg_backend_pid() "
                "group by 1, 2 order by 3 desc, 4 desc nulls last limit 15"
            ).fetchall()
        result = {"ok": True, "connections": total, "max_connections": maxc,
                  "holders": [{"application_name": a, "state": s, "sessions": c, "oldest_age_s": age} for a, s, c, age in rows]}
    except Exception as exc:  # the outage mode: the connect itself fails
        result = {"ok": False, "error": " ".join(str(exc).split())[:500]}
    out.write_text(json.dumps(result))
    print(json.dumps({k: v for k, v in result.items() if k != "holders"}))
    return 0


def decide(previous: Path, current: Path, limit: int) -> str:
    now = json.loads(current.read_text())
    prev = json.loads(previous.read_text()) if previous.exists() else None

    def bad(r: dict | None) -> bool:
        return bool(r) and (not r.get("ok") or r.get("connections", 0) > limit)

    if not now.get("ok"):
        return "alert"
    if now["connections"] > limit and prev is not None and bad(prev):
        return "alert"
    if not bad(now) and bad(prev):
        return "recovered"
    return "quiet"


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe").add_argument("--out", type=Path, required=True)
    d = sub.add_parser("decide")
    d.add_argument("--previous", type=Path, required=True)
    d.add_argument("--current", type=Path, required=True)
    d.add_argument("--limit", type=int, default=70)
    a = ap.parse_args()
    if a.cmd == "probe":
        return probe(a.out)
    print(decide(a.previous, a.current, a.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
