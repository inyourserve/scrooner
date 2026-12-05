"""Role label-fit (rule X145, Tag Expert ruling X144 finding 2026-12-05): ONE function the resolver and the cell proof both call.

A filer's element name alone does not make a printed line the data point's role (C tags 'Total provisions for credit losses and for
benefits and claims' CostOfRevenue). data-team/tags/line_map/rules/roles.csv carries, per data point, `fallback_label` (the normalized
face label must match) and `fallback_label_not` (it must not match); both blank = no label check. Pure apart from reading roles.csv.
"""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

ROLES_CSV = (
    Path(__file__).resolve().parents[4]
    / "data-team"
    / "tags"
    / "line_map"
    / "rules"
    / "roles.csv"
)


def norm_label(label: str | None) -> str:
    """Same normalization as the resolver's (resolve_all.norm_label): parentheses out, lower case, letters, commas and & only."""
    s = re.sub(r"\(.*?\)", "", label or "").lower()
    s = re.sub(r"[^a-z ,&]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" ,")


def misfit(fit: str | None, notfit: str | None, label: str | None) -> bool:
    """True when the printed label does not fit the role under the given patterns (no patterns: never)."""
    fit, notfit = (fit or "").strip(), (notfit or "").strip()
    if not (fit or notfit):
        return False
    lb = norm_label(label)
    return bool(
        (fit and not re.search(fit, lb, re.I))
        or (notfit and re.search(notfit, lb, re.I))
    )


@lru_cache(maxsize=4)
def _patterns(path: str) -> dict[str, tuple[str, str]]:
    with open(path, newline="") as fh:
        return {
            r["data_point"]: (
                r.get("fallback_label") or "",
                r.get("fallback_label_not") or "",
            )
            for r in csv.DictReader(fh)
            if (r.get("fallback_label") or r.get("fallback_label_not"))
        }


def label_misfit(
    data_point: str, label: str | None, roles_csv: Path | None = None
) -> bool:
    """The proof's entry: `data_point` may carry the `_resolved` suffix of a stored concept name."""
    base = data_point.removesuffix("_resolved")
    fit, notfit = _patterns(str(roles_csv or ROLES_CSV)).get(base, ("", ""))
    return misfit(fit, notfit, label)


def has_rule(data_point: str, roles_csv: Path | None = None) -> bool:
    """The data point carries a label rule in roles.csv (the proof records the check as having run only then)."""
    return data_point.removesuffix("_resolved") in _patterns(
        str(roles_csv or ROLES_CSV)
    )
