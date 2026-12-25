"""Per-company exceptions, as data. company_rules.csv (beside this file) is the only place a rule may name a company:
one row per (rule, cik), with the reason and the evidence. Code reads `rows(<rule>)` and has one path; an exception for
another company is a new row, never a new literal (pipeline/tests/unit/test_no_company_literals.py enforces that).

Stdlib only, so the data-team tools can import it under the system python3.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

RULES_FILE = Path(__file__).with_name("company_rules.csv")
RULES = frozenset(
    {
        "facts.extraction_excluded",
        "sector.override",  # value = the sector name
        "market_price.mock_base",  # value = the mock base price
        "history.ticker_proxy_confirmed",
        "quick_ratio.contract_asset_note_read",
        "total_debt_fixes.keep_prior_row_on_difference",  # value = the ticker the fix files are named by
    }
)


def load(path: Path = RULES_FILE) -> dict[str, dict[str, dict[str, str]]]:
    """rule -> cik -> row. A malformed row stops the import: an ignored exception would change values silently."""
    out: dict[str, dict[str, dict[str, str]]] = {rule: {} for rule in RULES}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rule, cik = row["rule"], row["cik"]
            if rule not in out:
                raise ValueError(f"{path.name}: unknown rule {rule!r}")
            if not re.fullmatch(r"\d{10}", cik):
                raise ValueError(f"{path.name}: {rule}: cik {cik!r} is not 10 digits")
            if not row["reason"].strip() or not row["evidence"].strip():
                raise ValueError(
                    f"{path.name}: {rule} {cik}: reason and evidence are required"
                )
            if cik in out[rule]:
                raise ValueError(f"{path.name}: {rule} {cik}: duplicate row")
            out[rule][cik] = row
    return out


_ROWS = load()


def rows(rule: str) -> dict[str, dict[str, str]]:
    """cik -> row for one rule (KeyError for a rule that is not registered)."""
    return _ROWS[rule]
