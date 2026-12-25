-- 0141: invalidate_display_cell_certificates also stamps stale_display and stale_accession (Ritwik, LRCX drift 2026-11-30).
-- DRAFT, NOT APPLIED: applying it, and then calling the function, invalidates certificate cells in production and needs the
-- founder's typed words. The function body is 0139's except the stale set: 0132/0134/0139 stamped only 'stale_restated' and
-- 'superseded', so a certified-SHOWN cell whose live cell_display_state went OPEN (LRCX weighted_basic_shares and
-- weighted_diluted_shares FY2015-2022, 16 cells, OPEN since 2026-11-29 10:32Z) stayed 'valid' forever. invalidated_reason becomes
-- 'display' or 'accession' (replace(status, 'stale_', ''), as for 'restated'). The status view is NOT changed here.
-- ROLLBACK: re-apply the 0139 definition of analytics.invalidate_display_cell_certificates.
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
