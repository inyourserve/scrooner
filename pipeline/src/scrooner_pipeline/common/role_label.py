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


# X274 (MPLX FY2017-21 'Income from operations' and MTD 'Gross profit' served as revenue): a caption that names a profit is
# never revenue, whatever the element. Judged on the caption alone, because small filers tag a real 'Revenue' or 'Total
# operating revenues' line GrossProfit (LUCD, NI). 'Total income' (funds) and 'Total operating income' (brokers) are kept.
PROFIT_CAPTION = (
    r"^(?!(total |net |gross |operating )*(revenues?|sales)\b)(?!.*\brevenues?\b)(?!total (operating )?income\b(?! before))"
    r"(.*\b(income|earnings|profit|loss|margin)\b.*\b(before|from (continuing )?operations|from continuing|attributable to"
    r"|allocated to|available to)\b"
    r"|(consolidated )?net (income|loss|earnings|profit|decrease|increase)\b"
    r"|(\w+ )?operating (income|profit|loss|earnings)\b(?!.*\bother\b)"
    r"|gross (profit|margin)\b|(loss|losses)\b|from operations$"
    r"|(equity in|equity loss|equity earnings)\b|.*\bequity (method )?investment"
    r"|(limited|general) partner.*\binterest in\b|other comprehensive\b)"
)


def names_a_profit(label: str | None) -> bool:
    """The caption names a profit (or another result), so the line is never revenue (X274). The resolver and the proof
    both call this."""
    return bool(re.search(PROFIT_CAPTION, norm_label(label)))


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
