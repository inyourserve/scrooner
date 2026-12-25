"""Ledger of resolver-data-refresh batches the gate refused (refresh-state/refused.csv), so one bad batch cannot block the
backlog drain (2026-12-25): a refused batch was not committed, the chain stopped, and the next orchestrator run picked the same
companies first again.

One row per ticker: ticker,rules,attempts,run_id,reason. Only rows of the CURRENT rules release count, so a new release (the
fix) retries every company. A refused company goes behind all others, and is retried in batches 5 times smaller per refusal (so
companies that were refused only for sharing a batch get committed); after MAX_REFUSALS it is left out and the exceptions queue
holds it with the gate's reason (certification/exception_queue.py).
"""

from __future__ import annotations

import csv
from pathlib import Path

from .versions import LINE_MAP, ROOT, current_rules

LEDGER = f"{LINE_MAP}/refresh-state/refused.csv"
MAX_REFUSALS = 3
SHRINK = 5
COLUMNS = ("ticker", "rules", "attempts", "run_id", "reason")


def _rows(root: Path) -> dict[str, dict[str, str]]:
    p = root / LEDGER
    if not p.is_file():
        return {}
    with p.open(newline="", encoding="utf-8") as fh:
        return {r["ticker"]: r for r in csv.DictReader(fh)}


def _write(root: Path, rows: dict[str, dict[str, str]]) -> None:
    p = root / LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows[t] for t in sorted(rows))


def entries(root: Path = ROOT) -> dict[str, dict]:
    """ticker -> ledger row (attempts as int) of the current rules release."""
    rows = _rows(root)
    if not rows:
        return {}
    want = current_rules(root)
    return {
        t: {**r, "attempts": int(r["attempts"])}
        for t, r in rows.items()
        if int(r["rules"]) == want
    }


def record(reasons: dict[str, str], run_id: str, root: Path = ROOT) -> None:
    """One more refusal for each ticker of `reasons` (ticker -> the gate's reason)."""
    if not reasons:
        return
    rows, have, rules = _rows(root), entries(root), current_rules(root)
    for t, why in reasons.items():
        rows[t] = {
            "ticker": t,
            "rules": str(rules),
            "attempts": str(have.get(t, {}).get("attempts", 0) + 1),
            "run_id": run_id,
            "reason": " ".join(why.split())[:500],
        }
    _write(root, rows)


def clear(tickers, root: Path = ROOT) -> None:
    """These companies passed the gate: forget their refusals."""
    rows = _rows(root)
    gone = set(tickers) & set(rows)
    if gone:
        _write(root, {t: r for t, r in rows.items() if t not in gone})


def split(
    queue: list[str], size: int, refused: dict[str, dict]
) -> tuple[list[str], list[str]]:
    """(next batch, the rest) of a queue: never-refused companies first (queue order), then refused ones by attempts;
    exhausted ones are dropped."""
    attempts = {t: refused[t]["attempts"] for t in queue if t in refused}
    fresh = [t for t in queue if t not in attempts]
    again = sorted(
        (t for t in attempts if attempts[t] < MAX_REFUSALS), key=attempts.__getitem__
    )
    if fresh:
        return fresh[:size], fresh[size:] + again
    if not again:
        return [], []
    least = attempts[again[0]]
    take = max(1, size // SHRINK**least)
    batch = [t for t in again if attempts[t] == least][:take]
    return batch, again[len(batch) :]
