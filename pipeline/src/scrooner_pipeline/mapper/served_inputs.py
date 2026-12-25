"""When a calculator may delete its stored rows (2026-12-25). Which concept it reads is decided in one place,
mapper/shown_source.py; a calculator whose inputs are not found must not erase or blank what is stored."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

import structlog

from scrooner_pipeline.mapper import shown_source

logger = structlog.get_logger()

# Data window (founder 2026-10-25: January 2015 to date). Older stored rows have no inputs any more, so they do not
# count when a new row set is compared with the stored one.
DATA_WINDOW_START = date(2015, 1, 1)
# A new row set below this share of the stored one is read as missing inputs, not as a real change.
REPLACE_MIN_SHARE = Decimal("0.8")
# Blank reasons that say an input was not found.
MISSING_INPUT_REASONS = ("incomplete:", "missing:", "no_dividend_history")


def metrics_to_keep(
    conn: Any,
    company_id: int,
    metric_ids: list[int],
    rows: list[dict],
    scope: str,
) -> set[int]:
    """Metrics whose stored rows must be neither deleted nor replaced, judged one metric at a time over the data
    window: the new rows are fewer than REPLACE_MIN_SHARE of the stored ones, or none has a value although some stored
    one does and every new one says an input is missing (`incomplete:...` or `missing:...`). A blank with any other reason is a real
    result and is written. `scope` is the caller's own fixed period_label condition.
    Flag serve.shown_cell_path@1 on: nothing is kept, a stored value may rest on an input that is no longer proven."""
    if shown_source.enabled():
        return set()
    with conn.cursor() as cur:
        cur.execute(
            "select metric_definition_id, count(*), count(value) from analytics.metric_value "
            f"where company_id = %s and metric_definition_id = any(%s) and {scope} and period_end >= %s group by 1",
            (company_id, metric_ids, DATA_WINDOW_START),
        )
        stored = {m: (n, v) for m, n, v in cur.fetchall()}
    new: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        if r["period_end"] >= DATA_WINDOW_START:
            new[r["metric_definition_id"]].append(r)
    kept: dict[int, dict] = {}
    for metric_id, (count, valued) in stored.items():
        got = new[metric_id]
        starved = (
            valued > 0
            and bool(got)
            and all(
                r["value"] is None
                and str(r["is_null_reason"]).startswith(MISSING_INPUT_REASONS)
                for r in got
            )
        )
        if len(got) < count * REPLACE_MIN_SHARE or starved:
            kept[metric_id] = {"stored": count, "new": len(got), "starved": starved}
    if kept:
        logger.warning("metric.stored_rows_kept", company_id=company_id, metrics=kept)
    return set(kept)
