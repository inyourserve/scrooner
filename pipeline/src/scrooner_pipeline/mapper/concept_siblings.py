"""Known sibling elements of a concept, from the tag library (data-team/tags/library/concept-siblings.csv).

A sibling is another element a filer uses for the SAME printed line of a data point (MKTX prints CFO under
NetCashProvidedByUsedInOperatingActivitiesContinuingOperations in its 10-K and under the total element in its 10-Qs). The
list is hand-curated in the tag library with its evidence, never found by search (Dhairya ruling 2026-12-26 on derived
quarters option (2), condition (a)). Readers: derived_quarters (an own-period print under a sibling element) and
proof.prove.prove_derived (the prior year-to-date line under a sibling element). Pure but for the one file read.
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

SIBLINGS_CSV = (
    Path(__file__).resolve().parents[4]
    / "data-team"
    / "tags"
    / "library"
    / "concept-siblings.csv"
)


def _base(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


@lru_cache(maxsize=4)
def load(path: Path = SIBLINGS_CSV) -> dict[str, frozenset[frozenset[str]]]:
    """data point base name -> sibling groups (each group: the elements of one printed line). A missing file: none."""
    groups: dict[str, set[frozenset[str]]] = {}
    if not path.exists():
        return {}
    with path.open(newline="") as fh:
        for r in csv.DictReader(fh):
            dp, a, b = (
                r.get(k, "").strip() for k in ("data_point", "element", "sibling_of")
            )
            if dp and a and b and a != b:
                groups.setdefault(_base(dp), set()).add(frozenset({a, b}))
    return {k: frozenset(v) for k, v in groups.items()}


def siblings(
    data_point: str, element: str, path: Path = SIBLINGS_CSV
) -> frozenset[str]:
    """The library's sibling elements of `element` for `data_point` (never `element` itself)."""
    out: set[str] = set()
    for g in load(path).get(_base(data_point), ()):
        if element in g:
            out |= g - {element}
    return frozenset(out)
