"""The one input source for calculators that read inputs with their own SQL (one-display-path plan step 5, M3), and the
one place a concept name is turned into the served concept.

NAME RESOLUTION. Rebuilt companies store a data point under its served concept (`diluted_eps_resolved`,
`revenue_sanity_resolved`), not the base name, so a calculator that asked for `diluted_eps` found nothing (audit
2026-12-25 row 8). The relation returned here carries one row per (company, asked concept, period) under the concept id the
caller asked for: asking a BASE concept returns the resolved row where there is one (revenue_sanity_resolved first), else
the base row. No calculator does its own name handling.

Flag `serve.shown_cell_path@1` off (default): `analytics.canonical_fact`. Asking a `*_resolved` concept returns only that
concept (a period the resolver withheld is never filled from the old base mapping).

METRIC INPUTS COME FROM THE SHOWN CELL (0156, design .runs/2026-12-26-metric-input-from-shown.md). Where a shown cell
points at the fact, `value` is the page's value (split re-based or scale corrected), matched on the filed value
(`as_filed_value`, else `value`), and `basis_factor` / `usd_value` come with it. A share or per-share input whose page
cell is held OPEN (split_basis.HELD_INPUT_REASONS) is absent. The new columns are read through to_jsonb, so this SQL is
valid before migration 0156.
Flag on: `analytics.shown_cell` (0140/0143) restricted by value_filter() to cell_state = 'value', i.e. cells the page
shows whose latest proof is PROVEN; an unproven cell is absent so the metric gets a null with a reason, never a fallback.
Every row there is proven, so any name of a data point reads it. The view is grain-generic; since 0144 the display state
holds grain Q. Year-to-date spans (6M, 9M) are never display cells and stay absent (PIPELINE.md M3)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from scrooner_pipeline.common.cell_contract import base_name_sql
from scrooner_pipeline.common.rule_flags import rule_enabled
from scrooner_pipeline.mapper import split_basis

SHOWN_CELL_PATH_RULE = "serve.shown_cell_path@1"

_CONCEPTS = """join analytics.canonical_concept s on s.id = f.canonical_concept_id
join analytics.canonical_concept r on {match}"""
# lower wins: revenue_sanity_resolved, then <name>_resolved, then the concept that was asked for itself
_RANK = "case when s.name = 'revenue_sanity_resolved' then 0 when s.name <> r.name then 1 else 2 end"

_SHARE_INPUTS = ", ".join(f"'{d}'" for d in sorted(split_basis.DATA_POINTS))
_HELD = "|".join(split_basis.HELD_INPUT_REASONS)
_AS_FILED = "coalesce((to_jsonb(d) ->> 'as_filed_value')::numeric, d.value)"

_FACT_SQL = f"""(select distinct on (f.company_id, r.id, f.period_id)
       f.company_id, r.id as canonical_concept_id, f.period_id, coalesce(d.value, f.value) as value, f.source_fact_ids,
       (to_jsonb(d) ->> 'basis_factor')::numeric as basis_factor, (to_jsonb(d) ->> 'usd_value')::numeric as usd_value
from analytics.canonical_fact f
{_CONCEPTS.format(match=f"r.name in (s.name, {base_name_sql('s.name')})")}
left join analytics.cell_display_state d
  on d.company_id = f.company_id and d.canonical_fact_id = f.id and d.display = 'SHOWN_VALUE' and {_AS_FILED} = f.value
where not ({base_name_sql("s.name")} in ({_SHARE_INPUTS}) and exists (
    select 1 from core.period p
    join analytics.cell_display_state x
      on x.company_id = f.company_id and x.period_end = p.end_date and x.data_point = {base_name_sql("s.name")}
     and x.grain = case when p.period_type = 'instant' then 'I' when p.end_date - p.start_date between 60 and 120 then 'Q'
                        when p.end_date - p.start_date between 300 and 400 then 'FY' end
    where p.id = f.period_id and x.display = 'OPEN' and x.evidence ~ '^({_HELD}):'))
order by f.company_id, r.id, f.period_id, {_RANK}, (d.value is distinct from f.value and d.value is not null) desc)"""

_SHOWN_SQL = f"""(select distinct on (f.company_id, r.id, f.period_id, f.period_end, f.grain)
       f.company_id, r.id as canonical_concept_id, r.name as concept_name, f.period_id, f.start_date, f.period_end,
       f.fiscal_period, f.period_type, f.cell_state, f.value, f.source_fact_ids, f.badge, f.proof_id,
       (to_jsonb(f) ->> 'basis_factor')::numeric as basis_factor, (to_jsonb(f) ->> 'usd_value')::numeric as usd_value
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


BASIS_MISMATCH = "split_basis_mismatch"


def basis_factors(
    conn: Any, company_id: int, data_point: str
) -> dict[tuple[date, str], Decimal]:
    """(period end, grain) -> the split factor between the shown per-share value and the latest share basis; only cells
    whose factor is not 1. Empty for a company without a split, and before migration 0156."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select d.period_end, d.grain, (to_jsonb(d) ->> 'basis_factor')::numeric
            from analytics.cell_display_state d
            where d.company_id = %s and d.data_point = %s and d.display = 'SHOWN_VALUE'
              and (to_jsonb(d) ->> 'basis_factor') is not null
            """,
            (company_id, data_point),
        )
        return {
            (end, grain): Decimal(f)
            for end, grain, f in cur.fetchall()
            if Decimal(f) != 1
        }


def basis_of(
    factors: dict[tuple[date, str], Decimal], end: date | None, fiscal_period: str
) -> Decimal:
    if end is None:
        return Decimal(1)
    return factors.get((end, "FY" if fiscal_period == "FY" else "Q"), Decimal(1))
