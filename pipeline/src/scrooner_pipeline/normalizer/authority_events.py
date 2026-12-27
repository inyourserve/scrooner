"""A fact's core.fact.is_authoritative changed: ask the pipeline to re-resolve, and recompute the metrics of, the companies
whose canonical cells OR metric rows cite it.

A canonical_fact cell cites core.fact ids. When Stage 2e (or any other writer of the flag) flips a cited fact after the
cell was written, nothing else notices: 83 cells of companies 5808 and 1432 kept citing facts that had since lost
authority (2026-12-27). EVERY statement that changes is_authoritative calls emit_authority_flips in the same transaction
(tests/unit/test_authority_events.py fails on a writer module that does not).

The event is the orchestrator's own (ops.pipeline_event, migration 0136), one per company, cause rule_version from stage 3
(the planner merges it with whatever is already queued for that company).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import structlog

logger = structlog.get_logger()

EVENT_SOURCE = "normalizer.authority_flip"

# Companies to look in: the flipped facts' own, plus a successor that reads them as 'predecessor' history (its cells cite
# the predecessor row's facts). `at` keeps a later flip of the same facts from collapsing into an already planned event.
_EMIT = """
with flipped as (
    select id, company_id from {core}.fact where id = any(%(ids)s::bigint[])
), companies as (
    select company_id from flipped
    union
    select h.company_id from flipped f
    join {core}.company pc on pc.id = f.company_id
    join {core}.company_history_source h on h.source_cik = pc.cik and h.relation = 'predecessor'
), cited as (
    select c.company_id, c.id as cell_id, null::bigint as metric_row_id, s.fact_id
    from {analytics}.canonical_fact c
    cross join lateral unnest(c.source_fact_ids) as s(fact_id)
    join flipped f on f.id = s.fact_id
    where c.company_id in (select company_id from companies)
    union all
    -- metric rows cite facts too, and some cite a fact no canonical cell cites any more
    select m.company_id, null::bigint, m.id, s.fact_id
    from {analytics}.metric_value m
    cross join lateral unnest(m.source_fact_ids) as s(fact_id)
    join flipped f on f.id = s.fact_id
    where m.company_id in (select company_id from companies)
)
insert into ops.pipeline_event (cik, cause, versions, versions_hash, source)
select co.cik, 'rule_version', x.v, encode(sha256(convert_to(x.v::text, 'UTF8')), 'hex'), '{source}'
from (
    select company_id, jsonb_build_object(
        'from_stage', 3,
        -- stage 6 runs for this item even while serve.shown_cell_path@1 is off (orchestrator/stages.py)
        'recompute_metrics', true,
        'authority_flip', jsonb_build_object(
            'fact_ids', jsonb_agg(distinct fact_id), 'cells', count(distinct cell_id),
            'metric_rows', count(distinct metric_row_id), 'at', now())) as v
    from cited group by company_id
) x
join {core}.company co on co.id = x.company_id
on conflict (cik, cause, versions_hash) do nothing
returning cik
"""


def emit_authority_flips(
    cur: Any,
    fact_ids: Collection[int],
    *,
    core: str = "core",
    analytics: str = "analytics",
) -> int:
    """Queue a re-resolve for every company with a cell citing one of `fact_ids` (the facts whose flag CHANGED). One
    set-based statement per call; call it inside the transaction of the flip, before any step that removes the citing
    cells. Returns the number of companies queued. A database without migration 0136 has no queue: logged, not queued."""
    ids = sorted(set(fact_ids))
    if not ids:
        return 0
    cur.execute(
        "select to_regclass('ops.pipeline_event') is not null "
        f"and to_regclass('{analytics}.canonical_fact') is not null "
        f"and to_regclass('{analytics}.metric_value') is not null "
        f"and to_regclass('{core}.company_history_source') is not null"
    )
    if not cur.fetchone()[0]:
        logger.warning("authority_flip.no_event_queue", facts=len(ids))
        return 0
    cur.execute(
        _EMIT.format(core=core, analytics=analytics, source=EVENT_SOURCE), {"ids": ids}
    )
    ciks = [r[0] for r in cur.fetchall()]
    if ciks:
        logger.info("authority_flip.re_resolve_queued", facts=len(ids), ciks=ciks)
    return len(ciks)
