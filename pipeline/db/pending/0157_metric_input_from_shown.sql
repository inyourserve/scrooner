-- 0157_metric_input_from_shown (rendered by cell_display_state.proposed_0157_sql(); depends on 0140, 0143, 0150)
-- PENDING: not applied. Needs Dhairya's review and the founder's typed approval.
-- as_filed_value = the filed value when the shown value differs from it; basis_factor = splits reported after the source
-- filing (null = 1); usd_value / usd_badge = the derived USD layer of a non-USD reporter; metric_value.native_value = the
-- filing-currency figure of a converted metric. All nullable, no backfill: null means "value is as filed".
-- ROLLBACK: update analytics.metric_value set value = null, badge = null, is_null_reason = 'non_usd_reporting'
--             where native_value is not null;
--           drop view analytics.shown_cell; recreate it with the statement below;
--           alter table analytics.cell_display_state drop constraint cell_display_state_shown_extras,
--             drop column as_filed_value, drop column basis_factor, drop column usd_value, drop column usd_badge;
--           alter table analytics.shown_cell_store drop column as_filed_value, drop column basis_factor,
--             drop column usd_value, drop column usd_badge, drop column reporting_currency;
--           alter table analytics.metric_value drop column native_value;
--   create or replace view analytics.shown_cell as
--   select s.company_id, s.data_point, s.period_end, s.grain, s.cell_state, s.canonical_concept_id, s.concept_name, s.period_id, s.start_date, s.fiscal_period, s.period_type, s.value, s.source_fact_ids, s.badge, s.evidence_accession, s.r_page, s.proof_id, s.verdict
--   from analytics.shown_cell_store s
--   join analytics.cell_proof q
--     on q.id = s.proof_id and q.proved_at = s.proof_proved_at and q.verdict = s.verdict and q.basis = 'latest'
--    and q.shown_value is not distinct from s.proof_shown_value
--   where (s.cell_state <> 'value'
--          or exists (select 1 from analytics.canonical_fact f
--                     where f.id = s.canonical_fact_id and f.company_id = s.company_id and f.value = s.value))
--     and not exists (select 1 from analytics.cell_proof n
--                     where n.company_id = s.company_id and n.data_point_name = any(s.proof_names)
--                       and n.period_grain = s.grain and n.period_start = s.start_date and n.period_end = s.period_end
--                       and n.basis = 'latest' and (n.proved_at, n.id) > (s.proof_proved_at, s.proof_id));
alter table analytics.cell_display_state
    add column if not exists as_filed_value numeric,
    add column if not exists basis_factor numeric,
    add column if not exists usd_value numeric,
    add column if not exists usd_badge text;
alter table analytics.cell_display_state add constraint cell_display_state_shown_extras
    check (display = 'SHOWN_VALUE'
           or (as_filed_value is null and basis_factor is null and usd_value is null and usd_badge is null)) not valid;
alter table analytics.shown_cell_store
    add column if not exists as_filed_value numeric,
    add column if not exists basis_factor numeric,
    add column if not exists usd_value numeric,
    add column if not exists usd_badge text,
    add column if not exists reporting_currency text;
alter table analytics.metric_value add column if not exists native_value numeric;
create or replace view analytics.shown_cell as
select s.company_id, s.data_point, s.period_end, s.grain, s.cell_state, s.canonical_concept_id, s.concept_name, s.period_id, s.start_date, s.fiscal_period, s.period_type, s.value, s.source_fact_ids, s.badge, s.evidence_accession, s.r_page, s.proof_id, s.verdict, s.usd_value, s.usd_badge, s.basis_factor, s.reporting_currency
from analytics.shown_cell_store s
join analytics.cell_proof q
  on q.id = s.proof_id and q.proved_at = s.proof_proved_at and q.verdict = s.verdict and q.basis = 'latest'
 and q.shown_value is not distinct from s.proof_shown_value
where (s.cell_state <> 'value'
       or exists (select 1 from analytics.canonical_fact f
                  where f.id = s.canonical_fact_id and f.company_id = s.company_id and f.value = coalesce(s.as_filed_value, s.value)))
  and not exists (select 1 from analytics.cell_proof n
                  where n.company_id = s.company_id and n.data_point_name = any(s.proof_names)
                    and n.period_grain = s.grain and n.period_start = s.start_date and n.period_end = s.period_end
                    and n.basis = 'latest' and (n.proved_at, n.id) > (s.proof_proved_at, s.proof_id));
