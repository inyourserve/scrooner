"""The nightly queue of periodic reports that are in SEC's index but not in core.filing
(scripts/reprocess_recent_filers.sh).

How many companies are taken. Until 2026-12-27 it was a fixed 100 a night, so one broken night became a backlog
for many days. Now the cap is what the run can still process:

  whole run:  (REPROCESS_BUDGET_SECS - seconds used - REPROCESS_QUEUE_RESERVE_SECS) / REPROCESS_SECS_PER_COMPANY
  one stage:  STAGE_TIMEOUT_SECS / REPROCESS_STAGE_SECS_PER_COMPANY
  whole job:  (10800 - seconds since JOB_STARTED_AT - reserve) / REPROCESS_SECS_PER_COMPANY, on GitHub only: the index
              (19 to 29 min) and FSN (up to 43 min) steps run first (runs 51984694238, 51832148744, 47970212348)
  new slots:  the smallest of these, less the companies already selected for other reasons,
              at least UNNORMALIZED_FLOOR (100, the old cap) and never above UNNORMALIZED_LIMIT (600, the ceiling)

Measured on pipeline-refresh.yml runs, 4 shards (sum of stage seconds / companies): 42712874321 6.9 (1,017, six
stages skipped), 43969323121 8.2 (827), 44394081011 4.8 (665), 44812535555 4.9 (607), 51832148744 8.5 (142),
51984694238 9.2 (147). The slowest stage, facts, passed its 1,800 s cap at 827 companies (43969323121): 2.2 s each.
Defaults 9 and 2.2: (7000 - 60 - 300) / 9 = 737 and 1800 / 2.2 = 818, so 737 companies in one night.
None of these stages calls the SEC; the database use is unchanged (REPROCESS_SHARDS, default 4).

The scaling needs NIGHTLY_QUEUE_SCALING=on (common/nightly_switches.py); off keeps the fixed 100.

Order: universe rank ascending, unranked after, then CIK. When the queue is larger than the cap, one slot in five
goes to a daily hash rotation over everything the rank order left out, so unranked companies, and companies behind
ranked ones that can never be normalized, all keep a turn.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from scrooner_pipeline.common.nightly_switches import (
    QUEUE_SCALING,
    STATUS_NULL_INGEST,
    reprocess_forms,
    switch_on,
)
from scrooner_pipeline.company_master.status import SELECTABLE_STATUSES

RANKS_CSV = (
    Path(__file__).resolve().parents[4] / "doc/data-moat/team/top1000/universe_5000.csv"
)
ROTATION_EVERY = 5

QUEUE_SQL = """
select distinct d.cik
from raw.sec_filing_documents d
join core.company c on c.cik = d.cik
where (c.status = any(%s) or (c.status is null and %s))
  and d.form = any(%s)
  and not exists (select 1 from core.filing f where f.accession_number = d.accession_number)
"""


def load_ranks(path: Path = RANKS_CSV) -> dict[str, int]:
    """cik -> universe rank. A missing file ranks nobody (order is then by CIK) and says so."""
    try:
        with path.open(newline="") as fh:
            return {r["cik"].zfill(10): int(r["rank"]) for r in csv.DictReader(fh)}
    except OSError as exc:
        print(
            f"reprocess_queue: no universe ranks ({exc}); ordering by CIK",
            file=sys.stderr,
        )
        return {}


def queue_cap(
    env: dict[str, str], others: int, now: float | None = None
) -> tuple[int, str]:
    """(new slots, what bounds them)."""
    ceiling = int(env.get("UNNORMALIZED_LIMIT", "600"))
    floor = int(env.get("UNNORMALIZED_FLOOR", "100"))
    budget = int(env.get("REPROCESS_BUDGET_SECS", "7000"))
    stage = int(env.get("STAGE_TIMEOUT_SECS", "1800"))
    if env.get(QUEUE_SCALING) != "on":
        return min(floor, ceiling), f"fixed cap, {QUEUE_SCALING} off"
    bounds: list[tuple[float, str]] = [(ceiling, "ceiling UNNORMALIZED_LIMIT")]
    if budget > 0:  # 0 = no run budget
        left = (
            budget
            - int(env.get("ELAPSED_SECS", "0"))
            - int(env.get("REPROCESS_QUEUE_RESERVE_SECS", "300"))
        )
        bounds.append(
            (
                left // float(env.get("REPROCESS_SECS_PER_COMPANY", "9")) - others,
                "run time budget",
            )
        )
    if stage > 0:
        bounds.append(
            (
                stage // float(env.get("REPROCESS_STAGE_SECS_PER_COMPANY", "2.2"))
                - others,
                "stage time cap",
            )
        )
    started = env.get(
        "JOB_STARTED_AT"
    )  # pipeline-refresh.yml: the steps before this script spend the job's 180 min
    if started:
        left = (
            int(env.get("REPROCESS_JOB_CAP_SECS", "10800"))
            - int((time.time() if now is None else now) - int(started))
            - int(env.get("REPROCESS_QUEUE_RESERVE_SECS", "300"))
        )
        bounds.append(
            (
                left // float(env.get("REPROCESS_SECS_PER_COMPANY", "9")) - others,
                "job time cap",
            )
        )
    room, bound = min(bounds, key=lambda b: b[0])
    if room < min(floor, ceiling):
        return min(floor, ceiling), "floor UNNORMALIZED_FLOOR"
    return int(room), bound


def pick(
    queue: list[str], cap: int, ranks: dict[str, int], day: date
) -> tuple[list[str], list[str]]:
    """(taken by rank, taken by rotation)."""
    ordered = sorted(queue, key=lambda cik: (cik not in ranks, ranks.get(cik, 0), cik))
    if len(ordered) <= cap:
        return ordered, []
    rotation = cap // ROTATION_EVERY
    head = ordered[: cap - rotation]
    rest = sorted(
        ordered[cap - rotation :],
        key=lambda cik: hashlib.md5(f"{cik}{day.isoformat()}".encode()).hexdigest(),
    )
    return head, rest[:rotation]


def _queue(cur: Any) -> list[str]:
    cur.execute(
        QUEUE_SQL,
        (list(SELECTABLE_STATUSES), switch_on(STATUS_NULL_INGEST), reprocess_forms()),
    )
    return [r[0] for r in cur.fetchall()]


def _say(line: str) -> None:
    """stderr (stdout carries the CIK list) and the run's step summary."""
    print(line, file=sys.stderr)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(line + "\n\n")


def select_for_run(cur: Any, others: list[str]) -> list[str]:
    """`others` (selected for other reasons) plus this night's share of the queue."""
    queue = _queue(cur)
    cap, bound = queue_cap(dict(os.environ), len(others))
    waiting = sorted(set(queue) - set(others))
    by_rank, by_rotation = pick(waiting, cap, load_ranks(), date.today())
    taken = by_rank + by_rotation
    _say(
        f"reprocess queue before: {len(queue)} companies with an indexed periodic report absent from core.filing; "
        f"{len(queue) - len(waiting)} already selected for other reasons, {len(taken)} taken "
        f"({len(by_rank)} by rank, {len(by_rotation)} by rotation), {len(waiting) - len(taken)} left over the cap "
        f"of {cap} ({bound})"
    )
    selected = list(dict.fromkeys([*others, *taken]))
    state = os.environ.get("QUEUE_STATE_FILE")
    if state:
        Path(state).write_text(
            json.dumps(
                {"before": queue, "selected": selected, "cap": cap, "bound": bound}
            )
        )
    return selected


def summarize_after(state: dict, after: list[str]) -> str:
    selected = set(state["selected"])
    still = sorted(set(after) & selected)
    over = sorted(set(after) - selected)
    return (
        f"reprocess queue after: {len(after)} companies (was {len(state['before'])}); "
        f"{len(over)} not selected (over the cap of {state['cap']}, {state['bound']}); "
        f"{len(still)} selected but still absent from core.filing (identity failed, was skipped, or the stored "
        f"submissions payload lacks the accession){': ' + ','.join(still[:20]) if still else ''}"
    )


def report_after_run() -> None:
    import psycopg

    from scrooner_pipeline.common.config import settings

    path = Path(os.environ["QUEUE_STATE_FILE"])
    if not path.exists() or not path.stat().st_size:
        return
    with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
        cur.execute("set statement_timeout = '300s'")
        _say(summarize_after(json.loads(path.read_text()), _queue(cur)))
