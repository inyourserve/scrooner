"""Rule rows for reviewer mapping changes: a company `override` row in rules/inbox/review-desk.csv (PIPELINE.md stage 2:
"a special case is a rule row, not code"). Accepting it into rules/company.csv is the Tag Expert's backtest gate, not
this module. Stdlib only; paths injectable for tests."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
RULES_DIR = ROOT / "data-team/tags/rules"
INBOX_FILE = "review-desk.csv"
INBOX_COLUMNS = [
    "rule_id", "version", "namespace", "data_point", "scope", "era", "kind", "when", "then", "precedence",
    "evidence", "author", "date", "note", "proposed_by", "finding",
]  # fmt: skip
STORE_COLUMNS = INBOX_COLUMNS[:14]


@dataclass(frozen=True)
class RuleRow:
    rule_id: str
    version: int
    data_point: str
    cik: str
    tag: str

    @property
    def key(self) -> tuple[str, int]:
        return (self.rule_id, self.version)


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def known_data_points(rules_dir: Path = RULES_DIR) -> set[str]:
    out: set[str] = set()
    for f in sorted(rules_dir.glob("*.csv")):
        for r in _read(f):
            if r.get("data_point"):
                out.add(r["data_point"])
            then = json.loads(r.get("then") or "{}")
            for k in ("concept", "data_point"):
                if isinstance(then.get(k), str) and then[k]:
                    out.add(then[k].removesuffix("_resolved"))
    return out


def store_overrides(
    rules_dir: Path = RULES_DIR,
) -> dict[tuple[str, str], tuple[str, str, int]]:
    """(cik, tag) -> (concept, rule_id, version) of the accepted company overrides."""
    out: dict[tuple[str, str], tuple[str, str, int]] = {}
    for r in _read(rules_dir / "company.csv"):
        if r.get("kind") != "override":
            continue
        w, t = json.loads(r["when"] or "{}"), json.loads(r["then"] or "{}")
        out[(w.get("cik", ""), w.get("tag", ""))] = (
            t.get("concept", ""),
            r["rule_id"],
            int(r["version"] or 1),
        )
    return out


def store_has(rule_id: str, version: int, rules_dir: Path = RULES_DIR) -> bool:
    return any(
        r["rule_id"] == rule_id and int(r["version"] or 1) >= version
        for r in _read(rules_dir / "company.csv")
    )


def inbox_status(rule_id: str, rules_dir: Path = RULES_DIR) -> tuple[str, str] | None:
    """(status, note) of the latest STATUS.csv row of this rule, or None."""
    last = None
    for r in _read(rules_dir / "inbox" / "STATUS.csv"):
        if r.get("rule_id") == rule_id:
            last = (r.get("status", ""), r.get("note", ""))
    return last


def next_version(rule_id: str, rules_dir: Path = RULES_DIR) -> int:
    vs = [
        int(r["version"] or 1)
        for r in _read(rules_dir / "company.csv")
        if r["rule_id"] == rule_id
    ]
    vs += [
        int(r["version"] or 1)
        for r in _read(rules_dir / "inbox" / INBOX_FILE)
        if r["rule_id"] == rule_id
    ]
    return max(vs, default=0) + 1


def build_row(
    *, rule_id: str, version: int, data_point: str, ticker: str, cik: str, tag: str, stmt: str, evidence: str,
    desk_item_id: str, reviewer: str, today: str, finding: str,
) -> dict:  # fmt: skip
    return {
        "rule_id": rule_id, "version": str(version), "namespace": "company", "data_point": data_point,
        "scope": ticker, "era": "", "kind": "override",
        "when": json.dumps({"cik": cik, "tag": tag, "stmt": stmt}, separators=(",", ":")),
        "then": json.dumps({"concept": data_point, "status": "REVIEWER-PROPOSED", "value_source": "sec_api"}, separators=(",", ":")),
        "precedence": "company", "evidence": evidence, "author": f"Reviewer Desk ({reviewer})", "date": today,
        "note": "proposed by a CFA reviewer; accepted only through the backtest and the proof",
        "proposed_by": f"review:{desk_item_id}", "finding": finding,
    }  # fmt: skip


def append_row(row: dict, rules_dir: Path = RULES_DIR) -> bool:
    """Append once per (rule_id, version): False when the row is already in the file (idempotent re-run)."""
    path = rules_dir / "inbox" / INBOX_FILE
    rows = _read(path)
    if any(
        r["rule_id"] == row["rule_id"] and r["version"] == row["version"] for r in rows
    ):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.is_file()
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, INBOX_COLUMNS, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)
    return True


def remove_proposed_by(desk_item_id: str, rules_dir: Path = RULES_DIR) -> list[str]:
    """Drop the still-unaccepted inbox row a withdrawn or revised change proposed; returns the rule_ids removed."""
    path = rules_dir / "inbox" / INBOX_FILE
    rows = _read(path)
    drop = [
        r for r in rows
        if r.get("proposed_by") == f"review:{desk_item_id}" and not store_has(r["rule_id"], int(r["version"]), rules_dir)
    ]  # fmt: skip
    if not drop:
        return []
    keep = [r for r in rows if r not in drop]
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, INBOX_COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(keep)
    return [r["rule_id"] for r in drop]
