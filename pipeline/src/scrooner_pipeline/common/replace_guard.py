"""The one guard of every replace-style write of analytics.canonical_fact and of the served cells (Dhairya 2026-12-27
guard ruling, within founder 11-04/11-11/11-16): deleted - (rebuilt with a value + rebuilt as a hold with a valid
cell-grain reason) = 0. Anything else is a silent disappearance: the writer raises before it commits, so its
transaction rolls back.

Writers with no per-cell reason to give are not guarded: they are disabled while SCROONER_DRAIN_WINDOW=on."""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Collection, Hashable
from datetime import date

import structlog

logger = structlog.get_logger(__name__)

DRAIN_ENV = "SCROONER_DRAIN_WINDOW"
DATA_WINDOW_START = date(
    2015, 1, 1
)  # invariant I11: a row ending earlier is outside the served data window


class ReplaceWouldDropCells(RuntimeError):
    """A replace-style write would delete cells it rebuilds neither as a value nor as a reasoned hold."""


class WriterDisabled(RuntimeError):
    """An operator write that is not guarded was started inside the drain window."""


def assert_replace_keeps(
    writer: str,
    company_id: int,
    old_keys: Collection[Hashable],
    value_keys: Collection[Hashable],
    hold_keys: Collection[Hashable],
    period_end: Callable[[Hashable], object],
    *,
    floor: date | None = DATA_WINDOW_START,
) -> None:
    """THE shared no-delete assertion (deleted - rebuilt = 0); import it, never copy it. A writer of anything other
    than served cells (a loader of filings, for one) passes value_keys = what it writes back, hold_keys = () and
    floor=None, so no key is excused by its date.

    old_keys: what the write deletes. value_keys: what it writes back. hold_keys: what it leaves blank WITH a
    reason row at the cell's own grain (the caller decides which reasons are holds). period_end(key) is used to
    report and to ignore rows that end before `floor` (deleting those is not a loss)."""
    lost = set(old_keys) - set(value_keys) - set(hold_keys)
    if floor is not None:  # ISO text: a date or its string compares
        lost = {key for key in lost if str(period_end(key)) >= floor.isoformat()}
    if not lost:
        return
    by_end: dict[str, int] = {}
    for key in lost:
        end = str(period_end(key))
        by_end[end] = by_end.get(end, 0) + 1
    newest = dict(sorted(by_end.items(), reverse=True))
    logger.error(
        "replace_guard.would_drop_cells",
        writer=writer,
        company_id=company_id,
        cells_not_rebuilt=len(lost),
        by_period_end=newest,
        sample=sorted(map(str, lost))[:12],
    )
    raise ReplaceWouldDropCells(
        f"{writer}: company {company_id}: {len(lost)} cells would be deleted and rebuilt neither as a value nor as a "
        "reasoned hold; by period end: "
        + ", ".join(f"{k}:{v}" for k, v in list(newest.items())[:12])
    )


def in_drain_window() -> bool:
    return os.environ.get(DRAIN_ENV, "").strip().lower() == "on"


def refuse_in_drain_window(writer: str) -> None:
    """For an operator write: fail loudly."""
    if in_drain_window():
        raise WriterDisabled(f"{writer} is disabled while {DRAIN_ENV}=on")


def disabled_in_drain_window(skipped: Callable[[], object]):
    """For a pipeline stage: inside the drain window it writes nothing, logs that it did not run, and returns
    skipped()."""

    def wrap(fn):
        @functools.wraps(fn)
        def run(*args, **kwargs):
            if in_drain_window():
                logger.warning(
                    "replace_guard.writer_disabled",
                    writer=f"{fn.__module__}.{fn.__name__}",
                )
                return skipped()
            return fn(*args, **kwargs)

        return run

    return wrap
