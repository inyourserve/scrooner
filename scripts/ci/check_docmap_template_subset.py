#!/usr/bin/env python3
"""Every docmap template point must be a data point of metrics/registry/data_points.csv (the one template source).

Sources checked:
  data-team/companies/reads/<T>-docmap-*.csv   the latest file per ticker, what top100_coverage.company_template reads;
                                               rows with status OUT are not cells. Exact id only: a suffixed id would be
                                               a second row in the template.
  data-team/47-fsn-store/company_tag_map/template_points*.csv
                                               concept-grain lists; `<dp>_resolved` and revenue_sanity_resolved name the
                                               same data point as <dp> (top100_coverage.candidates).

The baseline file (data_point,source) holds the points that were outside the registry when the check was added. It only
shrinks: a new (point, source) fails, and so does an entry that is no longer outside the registry. Standard library only.

Usage: check_docmap_template_subset.py [repo root]
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

REGISTRY = "pipeline/src/scrooner_pipeline/metrics/registry/data_points.csv"
READS = "data-team/companies/reads"
TEMPLATE_DIR = "data-team/47-fsn-store/company_tag_map"
BASELINE = "scripts/ci/docmap_template_outside_registry_baseline.csv"
ALIASES = {"revenue_sanity_resolved": "revenue"}


def _rows(path: Path, *need: str) -> list[dict[str, str]]:
    with path.open(newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in need if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"{path}: missing column(s) {missing}")
        return list(reader)


def outside_registry(root: Path) -> set[tuple[str, str]]:
    """(data_point, source path) of every template point that the registry does not have."""
    registry = {r["data_point"] for r in _rows(root / REGISTRY, "data_point")}
    latest: dict[str, Path] = {}
    for f in sorted((root / READS).glob("*-docmap-*.csv")):
        latest[f.name.split("-docmap-")[0]] = f
    # an empty source would pass silently (moved directory, sparse checkout)
    if not registry or not latest:
        raise SystemExit(
            f"nothing to check: {len(registry)} registry points, {len(latest)} docmaps under {root}"
        )
    found: set[tuple[str, str]] = set()
    for f in latest.values():
        for r in _rows(f, "data_point", "status"):
            if r["status"] != "OUT" and r["data_point"] not in registry:
                found.add((r["data_point"], f.relative_to(root).as_posix()))
    for f in sorted((root / TEMPLATE_DIR).glob("template_points*.csv")):
        for r in _rows(f, "data_point"):
            dp = r["data_point"]
            if ALIASES.get(dp, dp.removesuffix("_resolved")) not in registry:
                found.add((dp, f.relative_to(root).as_posix()))
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[2]
    found = outside_registry(root)
    entries = [
        (r["data_point"], r["source"])
        for r in _rows(root / BASELINE, "data_point", "source")
    ]
    allowed = set(entries)
    new = sorted(found - allowed)
    stale = sorted(allowed - found)
    repeated = sorted({e for e in entries if entries.count(e) > 1})
    for dp, src in new:
        print(
            f"NOT IN REGISTRY: {dp} ({src}). Add it to {REGISTRY} or take it out of the template."
        )
    for dp, src in stale:
        print(
            f"STALE BASELINE ENTRY: {dp},{src}. It is no longer outside the registry: delete the line from {BASELINE}."
        )
    for dp, src in repeated:
        print(f"REPEATED BASELINE ENTRY: {dp},{src} in {BASELINE}.")
    if new or stale or repeated:
        return 1
    print(
        f"docmap templates: {len(found)} baselined points outside the registry, none new"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
