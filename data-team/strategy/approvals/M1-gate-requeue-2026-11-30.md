# M1 gate: unqueued DISAGREE cells, root fix and re-count (2026-11-30)

Stage 4 / M5 (queue) for the M1 gate part 2 (Ritwik, 8a2088a79).

## Cause
`exception_queue.sync` (2bae629d7) built DISAGREE/OPEN rows only from `data-team/strategy/top100-coverage.csv`, which is rebuilt on a
schedule and listed only `display = OPEN` cells. A cell whose latest live `cell_proof` is DISAGREE was skipped when (a) the file still
said PROVEN/SHOWN_VALUE (proof newer than the last export; 21 cells) or (b) it was HIDDEN_ROW / HIDDEN_YEAR (3 cells).

## Fix (c00e70b1d)
`exception_queue.live_disagree_rows(conn)` reads the live join below; `build(..., conn)` adds a DISAGREE row (owner lane `proof`,
PIPELINE.md section 8) for every template cell with a latest DISAGREE proof, whatever its display state, unless the file already lists the
cell. `sync()` and the CLI `load --apply` pass the connection. A cell whose latest proof is no longer DISAGREE closes on the next sync
(existing `sync_closed`). Test `test_sync_queues_every_template_cell_whose_latest_proof_is_disagree` (DB, Postgres 16) fails with the
live source disabled and with a `display = 'OPEN'` filter.

## Live run and re-count (read at 2026-11-30, one connection, statement_timeout set)
`eq.sync(conn)` -> loaded 2,521 rows (5 new, 2,516 existing); closed 0 in every kind.
Re-count (template cells with a latest DISAGREE proof and no open OPEN/DISAGREE row): **0 of 39**.
Of the 24 listed cells, 5 are still latest DISAGREE (now queued); 19 have no `cell_proof` row any more (re-proved or re-written since 2026-11-29), so they are no longer DISAGREE.

```sql
with latest as (
  select distinct on (company_id, data_point_name, period_grain, period_end)
         company_id, data_point_name, period_grain, period_end, verdict
  from analytics.cell_proof
  order by company_id, data_point_name, period_grain, period_end, proved_at desc, id desc)
select count(*) as template_disagree,
       count(*) filter (where not exists (
         select 1 from ops.exception_queue q
         where q.closed_at is null and q.kind in ('OPEN','DISAGREE')
           and q.company_id = l.company_id and q.data_point = l.data_point_name and q.period_end = l.period_end)) as unqueued
from latest l
join analytics.cell_display_state ds on ds.company_id = l.company_id and ds.data_point = l.data_point_name
 and ds.grain = l.period_grain and ds.period_end = l.period_end
where l.verdict = 'DISAGREE';
-- result: 39 | 0
```
The query is my reconstruction of Ritwik's join (latest proof per company, data point, grain, period; display-state row = template); the numbers
differ from his 159 because proofs have moved since. The exception-queue workflow and every orchestrator plan run now keep it at 0.

## Correction 2026-11-30 (Ritwik's review e674652aa): the `_resolved` names
The first join matched `cell_display_state.data_point = cell_proof.data_point_name` exactly, but most proof rows are named `<dp>_resolved`
(`certification.model.base_name`), so most template DISAGREE cells never entered it. Fix 5c8bae3c1: `live_disagree_rows` and the count both
normalize the proof name with the same expression (`exception_queue.BASE_NAME_SQL`, parity-tested against `base_name`), latest proof per
(company, base name, grain, period). Fixture: a `equity_resolved` proof must queue (fails without the regexp). Live re-sync: 19 new rows,
none closed. Re-count with the corrected join: **167 latest-DISAGREE template cells, 0 unqueued.**
Replace `data_point_name` in the query above by `case when data_point_name = 'revenue_sanity_resolved' then 'revenue' else regexp_replace(data_point_name, '_resolved$', '') end` in the `distinct on` and select.
