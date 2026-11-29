-- 0139: restatement = the latest FACE-COLUMN print (founder decision 12, doc 02, 2026-11-29; Ritwik M3 review 2026-11-30).
-- 0134's restatement EXISTS flagged any later periodic filing printing a different value for the tag and period, including note-only
-- figures: MRK FY2019 goodwill 19,425 and ppe_net 15,053 (FY2020 10-K) were invalidated 'restated' by the FY2021 10-K's note
-- (18,069 / 14,297) although its face balance sheet has only 2020 and 2021 columns. Now the undimensioned branch compares the shown
-- copy with the LATEST later filing that holds the face statement's own total at that date and duration, at the coarser XBRL
-- precision of the two copies. The judge runs the same rule (display_cert.restated_keys / restate_findings; parity test
-- test_display_cert_load.py). Only the view and function change; certificate rows are NOT touched here: rows already stamped
-- 'restated' stay stamped until the approver decides (query in M3 note).
-- ROLLBACK: re-apply the 0134 definitions of the view and function.
create or replace view analytics.display_cell_certificate_status as
with latest as (
    select distinct on (company_id) company_id, sample_hash
    from analytics.display_cell_certificate
    order by company_id, certified_at desc, id desc
)
select
    c.*,
    case
        when c.invalidated_at is not null then 'invalidated'::text
        when c.sample_hash <> l.sample_hash then 'superseded'::text
        when c.display = 'SHOWN_VALUE' and f.id is null then 'unverifiable_accession'::text
        when ds.display is distinct from c.display
          or (c.hide_class is not null and ds.hide_class is distinct from c.hide_class) then 'stale_display'::text
        when c.display = 'SHOWN_VALUE' and ds.evidence_accession is distinct from c.accession then 'stale_accession'::text
        when c.display = 'SHOWN_VALUE' and (
            -- undimensioned keys: the LATEST later periodic filing that prints the period AS A FACE COLUMN (it holds the face
            -- statement's own total undimensioned at that date and duration) decides; a note, a multi-year table or a recast
            -- mention that is not a face column never supersedes (decision 12, doc 02, 2026-11-29). A difference below the
            -- coarser XBRL precision of the two copies is rounding, not a restatement. Mirrors display_cert.restated_keys.
            exists (
                select 1
                from jsonb_to_recordset(c.restate_keys) as k(tag text, dims text)
                join fsn.tag bt on bt.tag = k.tag
                join fsn.filing bf on bf.accession = c.accession
                join fsn.value base on base.filing_id = bf.id and base.tag_id = bt.id and base.ddate = c.period_end
                                   and base.qtrs = case c.grain when 'I' then 0 else 4 end and base.dim_id = 0
                cross join lateral (
                    select later.value, later.dcml
                    from fsn.tag lt
                    join fsn.value later on later.company_id = c.company_id and later.tag_id = lt.id and later.ddate = base.ddate
                                        and later.qtrs = base.qtrs and later.dim_id = 0 and later.uom = base.uom
                                        and later.iprx = base.iprx and later.coreg = base.coreg and later.filing_id <> base.filing_id
                    join fsn.filing lf on lf.id = later.filing_id and lf.company_id = c.company_id and lf.accepted > bf.accepted
                                      and lf.form ~ '^(10-K|10-Q|20-F|40-F)'
                    where lt.tag = bt.tag and later.value is not null
                      and exists (
                          select 1 from fsn.value a join fsn.tag at on at.id = a.tag_id
                          where a.filing_id = lf.id and a.ddate = base.ddate and a.qtrs = base.qtrs and a.dim_id = 0
                            and coalesce(a.coreg, '') = '' and a.value is not null
                            and at.tag = any(case when base.qtrs = 0 then array['Assets', 'LiabilitiesAndStockholdersEquity']
                                else array['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss',
                                           'ProfitLoss', 'NetCashProvidedByUsedInOperatingActivities'] end))
                    order by lf.accepted desc
                    limit 1
                ) lat
                where coalesce(k.dims, '') = ''
                  and lat.value is distinct from base.value
                  and not (least(coalesce(base.dcml, 32767), coalesce(lat.dcml, 32767)) < 0
                           and round(base.value / power(10::numeric, -least(coalesce(base.dcml, 32767), coalesce(lat.dcml, 32767))))
                             = round(lat.value / power(10::numeric, -least(coalesce(base.dcml, 32767), coalesce(lat.dcml, 32767)))))
            )
            -- dimensioned keys: unchanged from 0134 (any later periodic filing with a different value)
            or exists (
                select 1
                from jsonb_to_recordset(c.restate_keys) as k(tag text, dims text)
                join fsn.tag bt on bt.tag = k.tag
                join fsn.dim d on d.segments = k.dims and d.id <> 0
                join fsn.filing bf on bf.accession = c.accession
                join fsn.value base on base.filing_id = bf.id and base.tag_id = bt.id and base.ddate = c.period_end
                                   and base.qtrs = case c.grain when 'I' then 0 else 4 end and base.dim_id = d.id
                join fsn.tag lt on lt.tag = bt.tag
                join fsn.filing lf on lf.company_id = c.company_id and lf.accepted > bf.accepted and lf.id <> bf.id
                                  and lf.form ~ '^(10-K|10-Q|20-F|40-F)'
                join fsn.value later on later.filing_id = lf.id and later.tag_id = lt.id and later.ddate = base.ddate
                                    and later.qtrs = base.qtrs and later.uom = base.uom and later.dim_id = base.dim_id
                                    and later.iprx = base.iprx and later.coreg = base.coreg
                where later.value is distinct from base.value
            )
        ) then 'stale_restated'::text
        else 'valid'::text
    end as status
from analytics.display_cell_certificate c
join latest l on l.company_id = c.company_id
left join core.filing f on f.accession_number = c.accession
left join analytics.cell_display_state ds
       on ds.company_id = c.company_id and ds.data_point = c.data_point
      and ds.period_end = c.period_end and ds.grain = c.grain
;

-- Same contract as 0132. The status is computed once per candidate row (a materialised CTE restricted to open cells and
-- the company first), so the restatement subplans run once, not again in the filter.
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
        select id, status from cand where status in ('stale_restated', 'superseded')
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
