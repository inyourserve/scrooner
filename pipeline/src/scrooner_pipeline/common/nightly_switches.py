"""Off switches for the nightly behaviour added 2026-12-27. Each is a repository variable passed by
pipeline-refresh.yml; only the exact value "on" turns it on, so merging changes nothing by itself.

NIGHTLY_NEW_FORMS          10-KT/10-QT into core.filing, and 20-F/40-F/10-KT/10-QT in the reprocess selectors
NIGHTLY_LIVE_REFETCH       per-company submissions refetch from data.sec.gov
NIGHTLY_QUEUE_SCALING      never-normalized queue cap follows the backlog (off: fixed 100 a night, as before)
NIGHTLY_STATUS_NULL_INGEST identity/facts for companies with no status; identity recheck of stale/unknown ones
                           on a new report. Never writes a status (those rows are dry-run only).
"""

import os

from scrooner_pipeline.common.periodic_forms import PERIODIC_FORMS_ALL_ORDERED

NEW_FORMS = "NIGHTLY_NEW_FORMS"
LIVE_REFETCH = "NIGHTLY_LIVE_REFETCH"
QUEUE_SCALING = "NIGHTLY_QUEUE_SCALING"
STATUS_NULL_INGEST = "NIGHTLY_STATUS_NULL_INGEST"

_SELECTED_BEFORE = ("10-K", "10-K/A", "10-Q", "10-Q/A")
TRANSITION_FORMS = frozenset({"10-KT", "10-KT/A", "10-QT", "10-QT/A"})


def switch_on(name: str) -> bool:
    return os.environ.get(name, "") == "on"


def reprocess_forms() -> list[str]:
    """The forms the nightly selects and refetches."""
    return list(
        PERIODIC_FORMS_ALL_ORDERED if switch_on(NEW_FORMS) else _SELECTED_BEFORE
    )
