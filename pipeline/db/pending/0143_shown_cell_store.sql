-- 0143_shown_cell_store (rendered by cell_display_state.proposed_0143_sql(); depends on 0140; launch item 4)
-- The 0140 view analytics.shown_cell computed every read live (DISTINCT ON over all of analytics.cell_proof): 340-625 ms
-- for one company, past 170 s for count(*). This adds a serving table the display writer fills in the same company
-- transaction as analytics.cell_display_state (and the proof runner refreshes after a company's proofs), and redefines
-- the view over it with the same 18 columns plus a fail-closed guard (proof row unchanged, no newer proof for the key,
-- canonical_fact id and value unchanged). The table is empty after apply until the backfill runs:
--   python -m scrooner_pipeline.mapper.cell_display_state --refresh-store
-- ROLLBACK: re-run the view statement of pending/0140_shown_cell_badges.sql (create or replace view analytics.shown_cell
--           ..., the live-join definition), then: drop table analytics.shown_cell_store;
create table if not exists analytics.shown_cell_store (
    company_id           bigint      not null references core.company (id),
    data_point           text        not null,
    period_end           date        not null,
    grain                text        not null,
    cell_state           text        not null check (cell_state in ('value', 'not_presented')),
    canonical_concept_id bigint,
    concept_name         text,
    period_id            bigint,
    start_date           date,
    fiscal_period        text,
    period_type          text,
    value                numeric,
    source_fact_ids      bigint[],
    badge                text,
    evidence_accession   text,
    r_page               text,
    proof_id             bigint      not null,
    verdict              text        not null,
    canonical_fact_id    bigint,
    proof_names          text[]      not null,
    proof_proved_at      timestamptz not null,
    proof_shown_value    numeric,
    written_at           timestamptz not null default now(),
    constraint shown_cell_store_value_has_fact
        check ((cell_state = 'value') = (canonical_fact_id is not null and value is not null))
);
create index if not exists shown_cell_store_company_idx on analytics.shown_cell_store (company_id);
comment on table analytics.shown_cell_store is
    'Serving rows behind analytics.shown_cell: written per company by the display writer (same transaction as cell_display_state) and the proof runner; never by hand.';
create or replace view analytics.shown_cell as
select s.company_id, s.data_point, s.period_end, s.grain, s.cell_state, s.canonical_concept_id, s.concept_name, s.period_id, s.start_date, s.fiscal_period, s.period_type, s.value, s.source_fact_ids, s.badge, s.evidence_accession, s.r_page, s.proof_id, s.verdict
from analytics.shown_cell_store s
join analytics.cell_proof q
  on q.id = s.proof_id and q.proved_at = s.proof_proved_at and q.verdict = s.verdict and q.basis = 'latest'
 and q.shown_value is not distinct from s.proof_shown_value
where (s.cell_state <> 'value'
       or exists (select 1 from analytics.canonical_fact f
                  where f.id = s.canonical_fact_id and f.company_id = s.company_id and f.value = s.value))
  and not exists (select 1 from analytics.cell_proof n
                  where n.company_id = s.company_id and n.data_point_name = any(s.proof_names)
                    and n.period_grain = s.grain and n.period_start = s.start_date and n.period_end = s.period_end
                    and n.basis = 'latest' and (n.proved_at, n.id) > (s.proof_proved_at, s.proof_id));
