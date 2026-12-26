"""The element a filer states a data point's discontinued-operations amount under, from the tag library
(data-team/tags/library/concept-discontinued.csv, hand-curated with evidence, never searched).

Reader: derived_quarters' residual-verified quarter-sum check (founder ruling 2026-12-26, option (2)): an original-basis
quarter is served only when the residual between its original-basis input (or the sum of its fiscal year's quarters) and
the served restated figure equals a discontinued amount the filing states, or is zero. A data point with no listed
element has no stated amount: a nonzero residual stays unverified. Pure but for the one file read.
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

DISCONTINUED_CSV = (
    Path(__file__).resolve().parents[4]
    / "data-team"
    / "tags"
    / "library"
    / "concept-discontinued.csv"
)


def _base(name: str) -> str:
    for suffix in ("_sanity_resolved", "_resolved"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


@lru_cache(maxsize=4)
def load(path: Path = DISCONTINUED_CSV) -> dict[str, dict[str, int]]:
    """data point base name -> {element: sign into the data point's served sign}. A missing file: none."""
    out: dict[str, dict[str, int]] = {}
    if not path.exists():
        return out
    with path.open(newline="") as fh:
        for r in csv.DictReader(fh):
            dp, el, sg = (
                r.get(k, "").strip() for k in ("data_point", "element", "sign")
            )
            if dp and el and sg in ("1", "-1"):
                out.setdefault(_base(dp), {})[el] = int(sg)
    return out


def elements(data_point: str, path: Path = DISCONTINUED_CSV) -> dict[str, int]:
    """The library's discontinued-operations elements of `data_point` with their signs (empty when none is listed)."""
    return dict(load(path).get(_base(data_point), {}))
