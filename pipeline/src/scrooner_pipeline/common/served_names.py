"""The one mapping from a data point to the canonical concept name that is served (and stored) for it.

A company written from the FSN store has canonical_fact rows only under the served name, so any reader that asks for a
base name in this list finds nothing (2026-12-25: growth, calculate and the nightly checks erased or blanked values).
Read values by `served_name("net_income")`, never by the bare string; tests/unit/test_served_names.py enforces it.
Base names still key concept_mapping (tags), proofs and display cells: those are not value reads.
"""

from __future__ import annotations

# Base data points that have a `<name>_resolved` concept (analytics.canonical_concept, read 2026-12-25).
RESOLVED_DATA_POINTS = frozenset(
    """basic_eps capex cash_and_equivalents cash_flow_financing cash_flow_investing cfo cost_of_revenue current_assets
    current_liabilities depreciation_and_amortization diluted_eps dividends_paid dividends_per_share employee_count
    gross_profit income_before_tax income_tax_expense interest_expense net_income operating_expenses operating_income
    ppe_net share_buybacks shares_outstanding stockholders_equity total_assets total_debt total_liabilities""".split()
)
# Served under another name than `<name>_resolved`.
SERVED_ALIASES = {"revenue": "revenue_sanity_resolved"}
# Every base name that must not be used to read values.
BASE_ONLY_BY_SERVED_NAME = RESOLVED_DATA_POINTS | SERVED_ALIASES.keys()


def served_name(name: str) -> str:
    """The served concept name of a data point; a name with no served twin (or already served) is returned as is."""
    if name in SERVED_ALIASES:
        return SERVED_ALIASES[name]
    return f"{name}_resolved" if name in RESOLVED_DATA_POINTS else name
