"""ONE tag-equivalence map for the restate check (decision 12: the latest face-column print wins).

A filer that renames the element of a printed line (TMO's 'Long-term Obligations' LongTermDebtAndCapitalLeaseObligations ->
LongTermDebtNoncurrent; PFE's treasury shares TreasuryStockShares -> TreasuryStockCommonShares) leaves the later filing without
the shown copy's part tag, so the restate check could not compare the two prints and sent the cell to an approver (REVIEW;
Ritwik, run 47564297798, commit a1637b23c). The map says which old -> new element pairs MAY be the same line:

- data-team/tags/library/tag-equivalence.csv: filer retags, each with the face line that evidences it;
- data-team/tags/taxonomy/deprecations.csv: every us-gaap element whose deprecation names a successor element (one hop and
  the chain's final successor; a dimension-qualified successor counts by its element, e.g. CostOfGoodsSold ->
  CostOfGoodsAndServicesSold [ProductMember]).

A pair from the map is never enough alone. `face_successor` accepts it for ONE cell only when the two filings show it: the
later filing no longer prints the old element on its face and the base filing does not print the new one, both elements sit
on the same statement, and the lines are the same printed line (same normalized label) or the same calculation slot (same
line position under a shared calc parent and weight). Exactly one candidate must qualify. Pure and Decimal-free.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path

DATA_TEAM = Path(__file__).resolve().parents[4] / "data-team" / "tags"
MAP_CSV = DATA_TEAM / "library" / "tag-equivalence.csv"
DEPRECATIONS_CSV = DATA_TEAM / "taxonomy" / "deprecations.csv"

# a face line: (statement, report, line, label, calc parents as frozenset of "ParentTag:weight")
FaceLine = tuple[str, int, int, str, frozenset[str]]


def _element(s: str) -> str:
    return s.split("[", 1)[0].strip()


def load_map(
    map_csv: Path = MAP_CSV, deprecations_csv: Path | None = DEPRECATIONS_CSV
) -> dict[str, tuple[str, ...]]:
    """old element -> candidate successor elements (sorted). A missing file contributes nothing (the check stays REVIEW)."""
    pairs: set[tuple[str, str]] = set()
    if map_csv.exists():
        with map_csv.open(newline="") as fh:
            for r in csv.DictReader(fh):
                old, new = r["old_tag"].strip(), r["new_tag"].strip()
                if old and new and old != new:
                    pairs.add((old, new))
    if deprecations_csv is not None and deprecations_csv.exists():
        with deprecations_csv.open(newline="") as fh:
            for r in csv.DictReader(fh):
                old = r["element"].strip()
                news = [
                    _element(x) for x in (r.get("replacement_element") or "").split("|")
                ]
                news += [
                    _element(x) for x in (r.get("final_successor") or "").split("|")
                ]
                for chain in (r.get("chain") or "").split(";"):
                    hops = [_element(x) for x in chain.split("->")]
                    if len(hops) > 1 and hops[0] == old:
                        news += hops[1:]
                for new in news:
                    if (
                        new
                        and new != old
                        and not new.endswith(("Abstract", "Member", "Axis"))
                    ):
                        pairs.add((old, new))
    out: dict[str, set[str]] = {}
    for old, new in pairs:
        out.setdefault(old, set()).add(new)
    return {k: tuple(sorted(v)) for k, v in out.items()}


@lru_cache(maxsize=1)
def default_map() -> dict[str, tuple[str, ...]]:
    return load_map()


def successors(
    tag: str, eq: Mapping[str, tuple[str, ...]] | None = None
) -> tuple[str, ...]:
    return (default_map() if eq is None else eq).get(tag, ())


def norm_label(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def same_line(base: FaceLine, later: FaceLine) -> bool:
    """Same printed line: same statement and normalized label, or the same calculation slot (same statement, same line
    position, a shared calc parent with the same weight)."""
    if base[0] != later[0]:
        return False
    if norm_label(base[3]) and norm_label(base[3]) == norm_label(later[3]):
        return True
    return base[2] == later[2] and bool(base[4] & later[4])


def face_successor(
    old: str,
    candidates: Iterable[str],
    base_lines: Mapping[str, list[FaceLine]],
    later_lines: Mapping[str, list[FaceLine]],
) -> str | None:
    """The one candidate the two filings show to be `old`'s line, else None. base_lines / later_lines: tag -> face lines of
    the base filing (the shown copy's) and of the later face-column filing."""
    if later_lines.get(old) or not base_lines.get(old):
        return None  # the old element still prints on the later face (no rename), or the base never printed it
    hits = [
        new
        for new in dict.fromkeys(candidates)
        if new != old
        and not base_lines.get(new)
        and any(
            same_line(b, lt) for b in base_lines[old] for lt in later_lines.get(new, ())
        )
    ]
    return hits[0] if len(hits) == 1 else None


_WORD = re.compile(r"[a-z]+")
_STOP = frozenset({"and", "of", "the", "net", "other", "in", "on", "for", "to", "from"})


def _words(label: str) -> set[str]:
    return {w for w in _WORD.findall((label or "").lower()) if w not in _STOP}


def split_successor(
    base: FaceLine, later_lines: Mapping[str, FaceLine], base_printed: Iterable[str]
) -> list[tuple[str, ...]]:
    """One printed line split into several in a later filing (MRK: FY2018 'Depreciation and amortization' -> FY2020
    'Amortization' + 'Depreciation', CF lines 4 and 5): the runs of 2 to 4 consecutive later lines starting at the base
    line's position, on its statement, each under one of its calc parents with the same weight, each label naming a word
    of the base label, and none printed on the base filing's statement. The caller decides by value (their sum against
    the base print). Pure."""
    if not base[4]:
        return []
    at = {
        lt[2]: tag
        for tag, lt in later_lines.items()
        if lt[0] == base[0] and lt[4] & base[4]
    }
    words = _words(base[3])
    seen = set(base_printed)
    out: list[tuple[str, ...]] = []
    run: list[str] = []
    for pos in range(base[2], base[2] + 4):
        tag = at.get(pos)
        if tag is None or tag in seen or not (_words(later_lines[tag][3]) & words):
            break
        run.append(tag)
        if len(run) >= 2:
            out.append(tuple(run))
    return out
