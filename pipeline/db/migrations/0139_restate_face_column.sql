-- 0139: restatement = the latest FACE-COLUMN print (founder decision 12, doc 02, 2026-11-29; Ritwik M3 review 2026-11-30).
-- 0134's restatement EXISTS flagged any later periodic filing printing a different value for the tag and period, including note-only
-- figures: MRK FY2019 goodwill 19,425 and ppe_net 15,053 (FY2020 10-K) were invalidated 'restated' by the FY2021 10-K's note
-- (18,069 / 14,297) although its face balance sheet has only 2020 and 2021 columns. Now the undimensioned branch compares the shown
-- copy with the LATEST later filing that holds the face statement's own total at that date and duration, at the coarser XBRL
-- precision of the two copies. The judge runs the same rule (display_cert.restated_keys / restate_findings; parity test
-- test_display_cert_load.py). Only the view and function change; certificate rows are NOT touched here: rows already stamped
-- 'restated' stay stamped until the approver decides (query in M3 note).
-- Revised 2026-11-30 after the approver review (8c12bdad2): (a) a multi-part cell is compared at its own value (signed sum of the
-- same parts in the latest face filing), (b) iprx is not compared across filings, (c) the face test is bounded to the later
-- filing's face window (10-K: instants own and prior year-end, flows own and two prior years; 10-Q: instants own and prior FYE).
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
            -- undimensioned keys (every key of the cell undimensioned): the LATEST later periodic filing that prints the period AS A
            -- FACE COLUMN (face statement total at that date, date inside that filing's face window) rebuilds the cell: the signed
            -- sum of the same parts (a single tag: its magnitude) against the shown value, at the coarser XBRL precision. Parts
            -- are signed by restate_keys.sign (loader >= 2026-11-30); rows without it are skipped for multi-part cells until
            -- backfilled. Mirrors display_cert.restate_findings; face text = display_cert.FACE_FILING_SQL.
            exists (
                select 1
                from fsn.filing bf
                cross join lateral (
                    select lf.id, lf.accepted from fsn.filing lf
                    where lf.company_id = bf.company_id and lf.accepted > bf.accepted and lf.form ~ '^(10-K|10-Q|20-F|40-F)'
  and (case when lf.form ~ '^(10-K|20-F|40-F)' then
        (case when (case c.grain when 'I' then 0 else 4 end) = 0 then (abs(c.period_end - lf.period) <= 10 or abs(c.period_end - (lf.period - interval '1 year')::date) <= 10)
              else (abs(c.period_end - lf.period) <= 10 or abs(c.period_end - (lf.period - interval '1 year')::date) <= 10
                    or abs(c.period_end - (lf.period - interval '2 year')::date) <= 10) end)
      else ((case c.grain when 'I' then 0 else 4 end) = 0 and (abs(c.period_end - lf.period) <= 10
              or (lf.fye is not null and to_char(c.period_end, 'MMDD') = lf.fye and c.period_end < lf.period and c.period_end >= lf.period - 366))) end)
  and exists (select 1 from fsn.value a join fsn.tag at on at.id = a.tag_id
          where a.filing_id = lf.id and a.ddate = c.period_end and a.qtrs = (case c.grain when 'I' then 0 else 4 end) and a.dim_id = 0
            and coalesce(a.coreg, '') = '' and a.value is not null
            and at.tag = any(case when (case c.grain when 'I' then 0 else 4 end) = 0 then array['Assets', 'LiabilitiesAndStockholdersEquity'] else array['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss', 'ProfitLoss', 'NetCashProvidedByUsedInOperatingActivities'] end))
                    order by lf.accepted desc
                    limit 1
                ) face
                cross join lateral (
                    select count(*) as nkeys, count(pv.value) as nfound,
                           sum(coalesce(k.sign, 1) * pv.value) as total,
                           min(coalesce(pv.dcml, 32767)) as dcml,
                           bool_and(k.sign is not null) as signed
                    from jsonb_to_recordset(c.restate_keys) as k(tag text, dims text, sign int)
                    left join lateral (
                        select later.value, later.dcml
                        from fsn.tag lt
                        join fsn.value later on later.filing_id = face.id and later.tag_id = lt.id and later.ddate = c.period_end
                                            and later.qtrs = (case c.grain when 'I' then 0 else 4 end) and later.dim_id = 0 and coalesce(later.coreg, '') = ''
                                            and later.value is not null
                        where lt.tag = k.tag
                        order by later.dcml desc nulls last, later.iprx
                        limit 1
                    ) pv on true
                ) agg
                -- a part tag missing in the face filing (a retagged line): rebuild the TOTAL by an identity of face totals
                -- (display_cert.RESTATE_IDENTITIES; operating_expenses only, other data points are a judge REVIEW)
                cross join lateral (
                    select (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OperatingExpenses'))[1] as opx,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'GrossProfit'))[1] as gp,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OperatingIncomeLoss'))[1] as oi,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'Revenues'))[1] as rev,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'RevenueFromContractWithCustomerExcludingAssessedTax'))[1] as rfc,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'CostOfGoodsAndServicesSold'))[1] as cogs,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'CostsAndExpenses'))[1] as ca,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OtherNonoperatingIncomeExpense'))[1] as onoi,
                           min(coalesce(v.dcml, 32767)) as dcml
                    from fsn.value v join fsn.tag t on t.id = v.tag_id
                    where v.filing_id = face.id and v.ddate = c.period_end and v.qtrs = (case c.grain when 'I' then 0 else 4 end) and v.dim_id = 0
                      and coalesce(v.coreg, '') = '' and v.value is not null and agg.nfound < agg.nkeys
                      and c.data_point = 'operating_expenses'
                      and t.tag in ('OperatingExpenses', 'GrossProfit', 'OperatingIncomeLoss', 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
                                    'CostOfGoodsAndServicesSold', 'CostsAndExpenses', 'OtherNonoperatingIncomeExpense')
                ) idn
                cross join lateral (
                    select (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OperatingExpenses'))[1] as opx,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'GrossProfit'))[1] as gp,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OperatingIncomeLoss'))[1] as oi,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'Revenues'))[1] as rev,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'RevenueFromContractWithCustomerExcludingAssessedTax'))[1] as rfc,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'CostOfGoodsAndServicesSold'))[1] as cogs,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'CostsAndExpenses'))[1] as ca,
                           (array_agg(v.value order by v.dcml desc nulls last, v.iprx) filter (where t.tag = 'OtherNonoperatingIncomeExpense'))[1] as onoi,
                           min(coalesce(v.dcml, 32767)) as dcml
                    from fsn.value v join fsn.tag t on t.id = v.tag_id
                    where v.filing_id = bf.id and v.ddate = c.period_end and v.qtrs = (case c.grain when 'I' then 0 else 4 end) and v.dim_id = 0
                      and coalesce(v.coreg, '') = '' and v.value is not null and agg.nfound < agg.nkeys
                      and c.data_point = 'operating_expenses'
                      and t.tag in ('OperatingExpenses', 'GrossProfit', 'OperatingIncomeLoss', 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax',
                                    'CostOfGoodsAndServicesSold', 'CostsAndExpenses', 'OtherNonoperatingIncomeExpense')
                ) bidn
                -- self-calibration: the FIRST alternative the face filing prints (alt) is used only if the same alternative on the BASE
                -- filing reproduces the shown value at precision; otherwise the total is not rebuilt (the judge says REVIEW)
                cross join lateral (
                    select case when idn.opx is not null then 1
                                when idn.gp is not null and idn.oi is not null then 2
                                when idn.rev is not null and idn.cogs is not null and idn.oi is not null then 3
                                when idn.rfc is not null and idn.cogs is not null and idn.oi is not null then 4
                                when idn.ca is not null and idn.cogs is not null and idn.onoi is not null then 5 end as alt
                ) a
                cross join lateral (
                    select case a.alt when 1 then idn.opx when 2 then idn.gp - idn.oi when 3 then idn.rev - idn.cogs - idn.oi
                                      when 4 then idn.rfc - idn.cogs - idn.oi when 5 then idn.ca - idn.cogs + idn.onoi end as ltotal,
                           case a.alt when 1 then bidn.opx when 2 then bidn.gp - bidn.oi when 3 then bidn.rev - bidn.cogs - bidn.oi
                                      when 4 then bidn.rfc - bidn.cogs - bidn.oi when 5 then bidn.ca - bidn.cogs + bidn.onoi end as btotal
                ) it
                cross join lateral (
                    select case when agg.nfound = agg.nkeys and (agg.nkeys = 1 or agg.signed) then agg.total
                                when agg.nfound < agg.nkeys and it.btotal is not null
                                 and (case when bidn.dcml < 0
                                           then round(c.shown_value / power(10::numeric, -bidn.dcml)) = round(it.btotal / power(10::numeric, -bidn.dcml))
                                           else c.shown_value = it.btotal end) then it.ltotal end as total,
                           case when agg.nfound = agg.nkeys then agg.dcml else idn.dcml end as dcml,
                           (agg.nkeys = 1 and agg.nfound = 1) as single
                ) eff
                where bf.accession = c.accession
                  and not exists (select 1 from jsonb_to_recordset(c.restate_keys) as k2(dims text) where coalesce(k2.dims, '') <> '')
                  and agg.nkeys > 0 and eff.total is not null and (agg.nfound < agg.nkeys or agg.nkeys = 1 or agg.signed)
                  and not (case when eff.dcml < 0
                            then round((case when eff.single then abs(c.shown_value) else c.shown_value end)
                                       / power(10::numeric, -eff.dcml))
                               = round((case when eff.single then abs(eff.total) else eff.total end)
                                       / power(10::numeric, -eff.dcml))
                            else (case when eff.single then abs(c.shown_value) else c.shown_value end)
                               = (case when eff.single then abs(eff.total) else eff.total end) end)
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
                                    and later.coreg = base.coreg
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
