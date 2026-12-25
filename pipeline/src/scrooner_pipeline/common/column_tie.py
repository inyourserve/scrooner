"""X164, the narrow exception to decision 12 (latest restated face print wins): a later cash-flow column whose SIGN
ERROR ALONE breaks its own printed totals is no source. The check result (lhs, rhs, tolerance, terms) is read from
fsn.filing_check / fsn.value by the standard extract (extract.sql `ties`), never recomputed from another definition.

Narrow on purpose (verifier 2026-12-25: a failing check alone was wrong on 18 of 20 switches, the gaps were the
checker's and the later columns were real recasts)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, TypeVar

C = TypeVar("C")

LATEST_FAILS_TIE = "latest_column_fails_own_tie"


@dataclass(frozen=True)
class ColumnCheck:
    """One column's cf_parts_eq_change: its result and the printed terms, {tag: (weight, value)}."""

    ok: bool
    lhs: Decimal
    rhs: Decimal
    tol: Decimal
    terms: dict[str, tuple[Decimal, Decimal]]


def parse_ties(raw: str | None) -> list[tuple[str, int, ColumnCheck]]:
    """extract.sql `ties` of one filing, 'date|qtrs|ok|lhs|rhs|tol|tag:weight:value;...~...' -> (date, qtrs, check)."""
    out = []
    for row in (raw or "").split("~"):
        if not row:
            continue
        date_, qtrs, ok, lhs, rhs, tol, terms = row.split("|")
        parts = [t.split(":") for t in terms.split(";") if t]
        out.append(
            (
                date_,
                int(qtrs),
                ColumnCheck(
                    ok == "1",
                    Decimal(lhs),
                    Decimal(rhs),
                    Decimal(tol),
                    {t: (Decimal(w), Decimal(v)) for t, w, v in parts},
                ),
            )
        )
    return out


def _sign_error_alone(
    bad: ColumnCheck, good: ColumnCheck, cell_tags: Collection[str]
) -> bool:
    """(a) every part of the cell is printed by `bad` as the exact negative of `good`, and (b) flipping back the
    lines `bad` prints as exact negatives, and nothing else, makes `bad`'s own failing check pass. AMD FY2021 needs
    its two flipped totals together (investing and financing), so (b) is judged on the column's sign errors."""
    flipped = {
        t: (w, v)
        for t, (w, v) in bad.terms.items()
        if v != 0 and t in good.terms and good.terms[t][1] == -v
    }
    if not cell_tags or not set(cell_tags) <= set(flipped):
        return False
    repaired = bad.rhs - 2 * sum((w * v for w, v in flipped.values()), Decimal(0))
    return abs(bad.lhs - repaired) <= bad.tol


def sign_error_source(
    candidates: list[C], check_of: Any, cell_tags: Collection[str]
) -> tuple[C, list[C]]:
    """`candidates` are the columns that print one period, LATEST first; check_of(candidate) is its ColumnCheck or
    None. The latest wins unless its column fails, an earlier column passes (the latest such one) and every column
    passed over fails by the sign error alone. Returns (chosen, the later candidates rejected)."""
    for i, c in enumerate(candidates[1:], 1):
        good = check_of(c)
        if good is None or not good.ok:
            continue
        passed_over = [check_of(x) for x in candidates[:i]]
        if all(
            bad is not None and not bad.ok and _sign_error_alone(bad, good, cell_tags)
            for bad in passed_over
        ):
            return c, candidates[:i]
        break
    return candidates[0], []
