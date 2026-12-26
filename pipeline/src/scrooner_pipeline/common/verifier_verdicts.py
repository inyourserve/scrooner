"""The approver's verdicts (data-team/strategy/approvals/registry.csv), read with the standard library only.

Import-light on purpose: `orchestrator report` runs with DATABASE_URL alone, and importing mapper.top100_coverage builds
Settings (SUPABASE_*, SEC_USER_AGENT), which crashed that job (review of 472c0649b, 2026-12-26).
"""

from __future__ import annotations

import csv
from pathlib import Path

CERT_REGISTRY = Path("data-team/strategy/approvals/registry.csv")


def load_verifier_verdicts(path: Path = CERT_REGISTRY) -> dict[str, str]:
    """ticker -> the verdict of its LATEST registry line (latest date; same date: the later line). Missing file:
    empty."""
    if not path.exists():
        return {}
    latest: dict[str, tuple[str, int, str]] = {}
    with path.open(newline="") as fh:
        for i, r in enumerate(csv.DictReader(fh)):
            tk, key = (r.get("ticker") or "").strip(), (r.get("date") or "").strip()
            if tk and (tk not in latest or (key, i) >= latest[tk][:2]):
                latest[tk] = (key, i, (r.get("verdict") or "").strip().upper())
    return {tk: v[2] for tk, v in latest.items()}
