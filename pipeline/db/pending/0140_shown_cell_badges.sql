-- 0140_shown_cell_badges (rendered by cell_display_state.proposed_0135_sql(); depends on 0130 and 0133; adds the `restated` kind, decision 12)
-- ROLLBACK: drop view analytics.shown_cell; alter table analytics.metric_value drop column badge;
--           alter table analytics.cell_display_state drop column badge, drop column value, drop column canonical_fact_id;
alter table analytics.cell_display_state
    add column if not exists badge text,
    add column if not exists value numeric,
    add column if not exists canonical_fact_id bigint;
alter table analytics.cell_display_state add constraint cell_display_state_badge_kind_check
    check (badge is null or badge in ('as_printed', 'restated') or badge ~ '^(as_printed|combined|derived|perimeter):.*[^[:space:]]');
alter table analytics.cell_display_state add constraint cell_display_state_badge_iff_shown
    check ((badge is not null) = (display = 'SHOWN_VALUE')) not valid;
alter table analytics.cell_display_state add constraint cell_display_state_value_only_shown
    check (display = 'SHOWN_VALUE' or (value is null and canonical_fact_id is null));
alter table analytics.metric_value add column if not exists badge text;
create or replace view analytics.shown_cell as
with latest_proof as (
    select distinct on (company_id, data_point_name, period_grain, period_start, period_end)
           id as proof_id, company_id, data_point_name, period_grain, period_start, period_end, verdict, shown_value
    from analytics.cell_proof
    where basis = 'latest'
    order by company_id, data_point_name, period_grain, period_start, period_end, proved_at desc, id desc
)
select d.company_id, d.data_point, d.period_end, d.grain, 'value'::text as cell_state,
       f.canonical_concept_id, c.name as concept_name, f.period_id, p.start_date, p.fiscal_period, p.period_type,
       f.value, f.source_fact_ids, d.badge, d.evidence_accession, d.r_page, lp.proof_id, lp.verdict
from analytics.cell_display_state d
join analytics.canonical_fact f
  on f.id = d.canonical_fact_id and f.company_id = d.company_id and f.value = d.value
join analytics.canonical_concept c on c.id = f.canonical_concept_id
join core.period p on p.id = f.period_id
join latest_proof lp
  on lp.company_id = d.company_id and lp.data_point_name = c.name and lp.period_grain = d.grain
 and lp.period_start = p.start_date and lp.period_end = p.end_date
where d.display = 'SHOWN_VALUE' and lp.verdict = 'PROVEN' and lp.shown_value = f.value
union all
select d.company_id, d.data_point, d.period_end, d.grain, 'not_presented'::text as cell_state,
       c.id, c.name, p.id, p.start_date, p.fiscal_period, p.period_type,
       null::numeric, '{}'::bigint[], null::text, d.evidence_accession, d.r_page, lp.proof_id, lp.verdict
from analytics.cell_display_state d
join analytics.canonical_concept c on c.name = d.data_point
join latest_proof lp
  on lp.company_id = d.company_id and lp.data_point_name = d.data_point and lp.period_grain = d.grain
 and lp.period_end = d.period_end
join core.period p
  on p.company_id = d.company_id and p.start_date = lp.period_start and p.end_date = lp.period_end
 and p.period_type = case d.grain when 'I' then 'instant' else 'duration' end
where d.display = 'HIDDEN_ROW' and d.hide_class in ('structural_not_presented', 'verified_absent')
  and lp.verdict = 'NOT_PRESENTED';
