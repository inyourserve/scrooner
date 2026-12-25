"""The one input source for calculators that read inputs with their own SQL (one-display-path plan step 5, M3), and the
one place a concept name is turned into the served concept.

NAME RESOLUTION. Rebuilt companies store a data point under its served concept (`diluted_eps_resolved`,
`revenue_sanity_resolved`), not the base name, so a calculator that asked for `diluted_eps` found nothing (audit
2026-12-25 row 8). The relation returned here carries one row per (company, asked concept, period) under the concept id the
caller asked for: asking a BASE concept returns the resolved row where there is one (revenue_sanity_resolved first), else
the base row. No calculator does its own name handling.

Flag `serve.shown_cell_path@1` off (default): `analytics.canonical_fact`. Asking a `*_resolved` concept returns only that
concept (a period the resolver withheld is never filled from the old base mapping).
Flag on: `analytics.shown_cell` (0140/0143) restricted by value_filter() to cell_state = 'value', i.e. cells the page
shows whose latest proof is PROVEN; an unproven cell is absent so the metric gets a null with a reason, never a fallback.
Every row there is proven, so any name of a data point reads it. The view is grain-generic; since 0144 the display state
holds grain Q. Year-to-date spans (6M, 9M) are never display cells and stay absent (PIPELINE.md M3)."""

from __future__ import annotations

from scrooner_pipeline.common.cell_contract import base_name_sql
from scrooner_pipeline.common.rule_flags import rule_enabled

SHOWN_CELL_PATH_RULE = "serve.shown_cell_path@1"

_CONCEPTS = """join analytics.canonical_concept s on s.id = f.canonical_concept_id
join analytics.canonical_concept r on {match}"""
# lower wins: revenue_sanity_resolved, then <name>_resolved, then the concept that was asked for itself
_RANK = "case when s.name = 'revenue_sanity_resolved' then 0 when s.name <> r.name then 1 else 2 end"

_FACT_SQL = f"""(select distinct on (f.company_id, r.id, f.period_id)
       f.company_id, r.id as canonical_concept_id, f.period_id, f.value, f.source_fact_ids
from analytics.canonical_fact f
{_CONCEPTS.format(match=f"r.name in (s.name, {base_name_sql('s.name')})")}
order by f.company_id, r.id, f.period_id, {_RANK})"""

_SHOWN_SQL = f"""(select distinct on (f.company_id, r.id, f.period_id, f.period_end, f.grain)
       f.company_id, r.id as canonical_concept_id, r.name as concept_name, f.period_id, f.start_date, f.period_end,
       f.fiscal_period, f.period_type, f.cell_state, f.value, f.source_fact_ids, f.badge, f.proof_id
from analytics.shown_cell f
{_CONCEPTS.format(match=f"{base_name_sql('r.name')} = {base_name_sql('s.name')}")}
order by f.company_id, r.id, f.period_id, f.period_end, f.grain, (f.cell_state = 'value') desc, {_RANK})"""


def enabled() -> bool:
    return rule_enabled(SHOWN_CELL_PATH_RULE)


def fact_relation() -> str:
    """A parenthesised subquery for `from {fact_relation()} cf`. Filters on cf.company_id and cf.canonical_concept_id
    push down into it."""
    return shown_relation() if enabled() else _FACT_SQL


def shown_relation() -> str:
    """The proven cells with names resolved, including the not_presented rows (metrics/provenance.py rule c)."""
    return _SHOWN_SQL


def value_filter() -> str:
    """An `and ...` fragment (leading space) to add to the where clause; empty with the flag off."""
    return " and cf.cell_state = 'value'" if enabled() else ""
