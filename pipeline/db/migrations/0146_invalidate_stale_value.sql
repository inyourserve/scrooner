-- 0146: invalidate_display_cell_certificates also stamps a certified SHOWN_VALUE cell whose served VALUE changed under the same
-- accession (Ritwik condition 2026-12-24, work/audit-other-income: MA other_income_expense_net FY2015-25 gain the printed
-- 'Investment income' line; their accession is unchanged, so neither stale_display nor stale_accession fires and the certified
-- old value would stay 'valid' beside a new served value). invalidated_reason 'value'. The status view is NOT changed here;
-- registry_check reports the same cells as stale_value (certification/registry_check.STALE_SQL).
-- DRAFT, NOT APPLIED: applying it, and then calling the function, invalidates certificate cells in production and needs the
-- founder's typed words.
-- ROLLBACK: re-apply the 0141 definition of analytics.invalidate_display_cell_certificates.
create or replace function analytics.invalidate_display_cell_certificates(p_company_id bigint default null)
returns bigint
language plpgsql
set search_path = pg_catalog, analytics, core, fsn
as $$
declare
    n bigint;
begin
    with cand as materialized (
        select id, status from analytics.display_cell_certificate_status
        where invalidated_at is null
          and (p_company_id is null or company_id = p_company_id)
    ), stale as (
        select id, status from cand
        where status in ('stale_restated', 'stale_display', 'stale_accession', 'superseded')
        union
        -- a certified shown value that is no longer the served value (same display, same accession)
        select c.id, 'stale_value' from analytics.display_cell_certificate c
        join cand on cand.id = c.id and cand.status = 'valid'
        join analytics.cell_display_state ds
          on ds.company_id = c.company_id and ds.data_point = c.data_point
         and ds.period_end = c.period_end and ds.grain = c.grain
        where c.display = 'SHOWN_VALUE' and ds.display = 'SHOWN_VALUE' and ds.value is distinct from c.shown_value
    ), u as (
        update analytics.display_cell_certificate c
           set invalidated_at = now(), invalidated_reason = replace(stale.status, 'stale_', '')
          from stale where c.id = stale.id
        returning 1
    )
    select count(*) into n from u;
    return n;
end;
$$;
