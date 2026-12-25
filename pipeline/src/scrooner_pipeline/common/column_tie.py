"""X164, the narrow exception to decision 12 (latest restated face print wins): a later column that does not add up is no
source. ONE definition: the resolver (line_map apply_latest_print) and display_cert.restate_decisions both call it. The
check results are read from fsn.filing_check (fsn_store/checks), never recomputed here."""

from __future__ import annotations

from typing import Any, TypeVar

C = TypeVar("C")

# a statement column's own printed-totals check
TOTALS_CHECK_IDS = {
    "BS": "bs_assets_eq_liabilities_equity",
    "IS": "is_gross_profit",
    "CF": "cf_parts_eq_change",
}
LATEST_FAILS_TIE = "latest_column_fails_own_tie"


def tying_source(candidates: list[C], tie_of: Any) -> tuple[C, list[C]]:
    """`candidates` are the columns that print one period of one statement, LATEST first; tie_of(candidate) is True /
    False / None (no check) for that column's own printed-totals check. The latest wins unless its column FAILS the
    check AND an earlier column PASSES it: then the latest passing one. A different value alone never moves the source.
    Returns (chosen, the later candidates rejected)."""
    if tie_of(candidates[0]) is False:
        for i, c in enumerate(candidates[1:], 1):
            if tie_of(c) is True:
                return c, candidates[:i]
    return candidates[0], []
