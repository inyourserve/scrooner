"""Which companies have a value owner (analytics.company_value_owner, 0119/0123), for writers that are not it.

The owner guard drops such a writer's canonical_fact rows without an error, while whatever it writes beside them
(reasons, protection, evidence, run stats) commits. So a writer that is not the owner asks first: it skips the company
or refuses the whole run before its first write. It never sets the writer flag to get past the guard.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

_HAS_TABLE_SQL = "select to_regclass('analytics.company_value_owner') is not null"


def owned_company_ids(cur: Any, company_ids: Iterable[int]) -> list[int]:
    """The given companies that have an owner, sorted. A read failure raises (the writer stops)."""
    ids = sorted(set(company_ids))
    if not ids:
        return []
    cur.execute(_HAS_TABLE_SQL)
    if not cur.fetchone()[0]:  # before migration 0119 there is no guard either
        return []
    cur.execute(
        "select company_id from analytics.company_value_owner where company_id = any(%s) order by company_id",
        (ids,),
    )
    return [r[0] for r in cur.fetchall()]


def all_owned_company_ids(cur: Any) -> list[int]:
    """Every company that has an owner, for a population-wide writer to leave out."""
    cur.execute(_HAS_TABLE_SQL)
    if not cur.fetchone()[0]:
        return []
    cur.execute(
        "select company_id from analytics.company_value_owner order by company_id"
    )
    return [r[0] for r in cur.fetchall()]


def run_company_ids(
    cur: Any, run_id: str, *, blank_reasons: bool = False, demoted_facts: bool = False
) -> list[int]:
    """The companies an apply run touched: its archived cells, its protected cells and, on request, its blank
    reasons and its fact demotions (a run can demote a fact and change no cell). For a restore, which has a run id
    and no company list."""
    sql = (
        "select company_id from analytics.canonical_fact_retired where run_id = %(run)s "
        "union select company_id from analytics.slot_protected_cell where run_id = %(run)s"
    )
    if blank_reasons:
        sql += " union select company_id from analytics.cell_blank_reason where run_id = %(run)s::uuid"
    if demoted_facts:
        sql += " union select company_id from analytics.fact_authority_retired where run_id = %(run)s"
    cur.execute(sql, {"run": run_id})
    return [r[0] for r in cur.fetchall()]


def refusal(writer: str, owned: list[int]) -> str:
    sample = ", ".join(str(i) for i in owned[:10])
    more = f" and {len(owned) - 10} more" if len(owned) > 10 else ""
    return (
        f"{writer}: refused, nothing written. {len(owned)} company(ies) are owned in analytics.company_value_owner "
        f"(company_id {sample}{more}), so the owner guard would drop these canonical_fact writes. "
        "Change their values through the owner (scrooner-map tagmap-plan)."
    )
