"""Display gate: the app shows only proven values (launch rule; founder 2026-11-14/16/22).

A number is read from analytics.shown_cell only (display SHOWN_VALUE whose latest proof is PROVEN and still matches the
canonical value); the state, badge and reason of a cell come from analytics.cell_display_state:

  SHOWN_VALUE  the value is shown, with its badge
  OPEN         a visible "not yet verified" state with its reason, never a number
  HIDDEN_ROW / HIDDEN_YEAR / OUT   not shown

A cell with NO display-state row has not been through the resolver: it is treated
like OPEN (not yet verified), never as a value. Grains: FY, I (instant) and, since 0144, Q.

Metrics (analytics.metric_value) carry no display state of their own. A metric value
is gated by its registry inputs (analytics.metric_definition_input): when the latest
display-state cell at or before the metric's period end of any input is OPEN, the
metric is "not yet verified" -- shown without a number on the company page and
excluded from a screener filter with its own reason bucket (founder 2026-11-22:
filters show excluded counts). An input with no display-state row at all (a quarter
grain, a concept outside the 54 resolver data points) does not gate here; that gap
belongs to the serving layer (serve.shown_cell_path@1, quarter grain).

Read-only. Every query is batched (one round trip per call).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

NOT_VERIFIED = "not_verified"

SHOWN_VALUE = "SHOWN_VALUE"
OPEN = "OPEN"
HIDDEN_ROW = "HIDDEN_ROW"
HIDDEN_YEAR = "HIDDEN_YEAR"
OUT = "OUT"
UNVERIFIED = "UNVERIFIED"  # no display-state row: treated as OPEN, never a value

NOT_VERIFIED_LABEL = "Not yet verified against the filing"


def page_cells_ctes(company_id_expr: str) -> str:
    """The two CTEs every company-page number comes from. `page_shown`: the company's proven values (analytics.shown_cell).
    `page_cells`: its display-state cells with the value taken from page_shown only; a cell marked SHOWN_VALUE with no
    proven value behind it is UNVERIFIED. There is no canonical_fact fallback."""
    return f"""page_shown as materialized (
  select sc.data_point, sc.period_end, sc.grain, sc.value, sc.badge
  from analytics.shown_cell sc
  where sc.company_id = {company_id_expr} and sc.cell_state = 'value'
),
page_cells as materialized (
  select d.company_id, d.data_point, d.period_end, d.grain,
         case when d.display = '{SHOWN_VALUE}' and ps.value is null then '{UNVERIFIED}' else d.display end as display,
         case when d.display = '{SHOWN_VALUE}' then ps.value end as value,
         case when d.display = '{SHOWN_VALUE}' and ps.value is not null then coalesce(ps.badge, d.badge) end as badge,
         d.evidence
  from analytics.cell_display_state d
  left join page_shown ps
    on ps.data_point = d.data_point and ps.period_end = d.period_end and ps.grain = d.grain
  where d.company_id = {company_id_expr}
)"""


def base_data_point(concept_name: str) -> str:
    """analytics.canonical_concept name -> cell_display_state.data_point (shown_cell view rule)."""
    if concept_name == "revenue_sanity_resolved":
        return "revenue"
    return (
        concept_name[: -len("_resolved")]
        if concept_name.endswith("_resolved")
        else concept_name
    )


def base_data_point_sql(column: str) -> str:
    return (
        f"(case when {column} = 'revenue_sanity_resolved' then 'revenue' "
        f"else regexp_replace({column}, '_resolved$', '') end)"
    )


def open_inputs_sql(
    company_expr: str, metric_definition_id_expr: str, period_end_expr: str
) -> str:
    """A scalar SQL expression: the sorted text[] of a metric's input data points whose latest
    display-state cell at or before the period end is OPEN, or NULL when none is."""
    return f"""(
      select array_agg(distinct gi.base order by gi.base)
      from (
        select {base_data_point_sql("gcc.name")} as base
        from analytics.metric_definition_input gmdi
        join analytics.canonical_concept gcc on gcc.id = gmdi.canonical_concept_id
        where gmdi.metric_definition_id = {metric_definition_id_expr}
      ) gi
      join lateral (
        select gd.display
        from analytics.cell_display_state gd
        where gd.company_id = {company_expr} and gd.data_point = gi.base
          and gd.period_end <= {period_end_expr}
        order by gd.period_end desc, gd.grain
        limit 1
      ) gd on true
      where gd.display = 'OPEN'
    )"""


def not_verified_reason(inputs: Iterable[str]) -> str:
    names = ", ".join(sorted({n.replace("_", " ") for n in inputs}))
    return f"{NOT_VERIFIED}: {names} not yet verified against the filing"


def load_open_metric_inputs(
    conn, triples: list[tuple[int, int, date | str | None]]
) -> dict[tuple[int, int], list[str]]:
    """(company_id, metric_definition_id, period_end) -> the OPEN input data points, for every
    triple that has one. One round trip; triples with no period end are skipped."""
    triples = sorted(
        {t for t in triples if t[2] is not None}, key=lambda t: (t[0], t[1], str(t[2]))
    )
    if not triples:
        return {}
    # Set-based (one distinct-on over the PK index), measured 1.7s vs 8.3s for a per-row
    # lateral on 3,677 live triples with identical output.
    with conn.cursor() as cur:
        cur.execute(
            f"""
            with t as (
              select * from unnest(%s::bigint[], %s::bigint[], %s::date[]) as t(cid, mid, pe)
            ),
            inp as (
              select distinct t.cid, t.mid, t.pe, {base_data_point_sql("cc.name")} as base
              from t
              join analytics.metric_definition_input mdi on mdi.metric_definition_id = t.mid
              join analytics.canonical_concept cc on cc.id = mdi.canonical_concept_id
            ),
            latest as (
              select distinct on (inp.cid, inp.mid, inp.base) inp.cid, inp.mid, inp.base, d.display
              from inp
              join analytics.cell_display_state d
                on d.company_id = inp.cid and d.data_point = inp.base and d.period_end <= inp.pe
              order by inp.cid, inp.mid, inp.base, d.period_end desc, d.grain
            )
            select cid, mid, array_agg(base order by base)
            from latest where display = 'OPEN' group by cid, mid
            """,
            ([t[0] for t in triples], [t[1] for t in triples], [t[2] for t in triples]),
        )
        rows = cur.fetchall()
    return {(r[0], r[1]): list(r[2]) for r in rows if r[2]}
