-- 0157: the certificate status view takes the restate judge's two sum rules (display_cert.restate_decisions), on top of 0156.
--   X256: an unprinted part of a sum that repeats a printed part's signed amount is not an addend (WMT FY2019 other income).
--   X259: a later filing replaces a sum only when it prints the same line: every part keeps its calculation children
--         (BIIB FY2015 other income). A filing that does not is passed over, the next later face filing decides.
-- The view text is 0156's (95061c15a) with these two changes in the undimensioned branch. 0156's rules are unchanged:
-- amendment order is X233 as ruled 2026-12-26 (every face-eligible filing, 10-K/A and 10-Q/A included, stands at its own
-- filing date; acceptance time only breaks a tie) and print precision is X237, which both new sum comparisons use.
-- If 0156's view text changes before it is applied, this file must be regenerated on the new text.
-- Depends on 0156 (apply 0152, 0156, 0157; on 0152's text alone this would silently bring 0156's changes with it).
-- Needs the founder's typed words. View only, changes no rows.
-- NOT READY TO APPLY: the amendment order was ruled again after 95061c15a (an amendment takes its original filing's
-- place). This file is rebased on the new 0156 text, and this header rewritten, before any apply.
-- ROLLBACK: re-apply the view statement of pending/0156_restate_prints_one_selector.sql.
set lock_timeout = '10s';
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
                    select face.id as face_id, agg.nkeys, agg.nfound, agg.total, agg.dcml, agg.signed
                    from (
                    select lf.id, coalesce(array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC'], array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC']) as k1, array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC'] as k2 from fsn.filing lf
                    where lf.company_id = bf.company_id and lf.id <> bf.id and row(coalesce(array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC'], array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC']), array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC']) > row(coalesce(array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC'], array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC']), array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC']) and lf.form ~ '^(10-K|10-Q|20-F|40-F)'
  and (case when lf.form ~ '^(10-K|20-F|40-F)' then
        (case when (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) = 0 then (abs(c.period_end - lf.period) <= 10 or abs(c.period_end - (lf.period - interval '1 year')::date) <= 10)
              when (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) = 4 then (abs(c.period_end - lf.period) <= 10 or abs(c.period_end - (lf.period - interval '1 year')::date) <= 10
                    or abs(c.period_end - (lf.period - interval '2 year')::date) <= 10)
              else false end)
      else (((case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) = 0 and (abs(c.period_end - lf.period) <= 10
              or (lf.fye is not null and to_char(c.period_end, 'MMDD') = lf.fye and c.period_end < lf.period and c.period_end >= lf.period - 366)))
            or ((case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) = 1 and (abs(c.period_end - lf.period) <= 10 or abs(c.period_end - (lf.period - interval '1 year')::date) <= 10))) end)
  and exists (select 1 from fsn.value a join fsn.tag at on at.id = a.tag_id
          where a.filing_id = lf.id and a.ddate = c.period_end and a.qtrs = (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) and a.dim_id = 0
            and coalesce(a.coreg, '') = '' and a.value is not null
            and at.tag = any(case when (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) = 0 then array['Assets', 'LiabilitiesAndStockholdersEquity'] else array['Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss', 'ProfitLoss', 'NetCashProvidedByUsedInOperatingActivities'] end))
                    ) face
                    cross join lateral (
                        -- X256: a part of a sum that the face filing does not print on any line, whose signed amount repeats a
                        -- part it does print, is one print tagged twice: the filing says nothing about that part (as if missing).
                        with part as (
                            select k.tag, k.sign, pv.value, pv.dcml,
                                   exists (select 1 from (select * from fsn.line x where x.filing_id = face.id offset 0) pl
                                           join fsn.tag pt on pt.id = pl.tag_id where pt.tag = k.tag) as printed
                            from jsonb_to_recordset(c.restate_keys) as k(tag text, dims text, sign int)
                    left join lateral (
                        select later.value, later.dcml
                        from fsn.tag lt
                        join fsn.value later on later.filing_id = face.id and later.tag_id = lt.id and later.ddate = c.period_end
                                            and later.qtrs = (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) and later.dim_id = 0 and coalesce(later.coreg, '') = ''
                                            and later.value is not null
                        where lt.tag = k.tag
                        order by later.dcml desc nulls last, later.iprx
                        limit 1
                    ) pv on true
                        ), used as (
                            select p.tag, p.sign,
                                   case when d.dropped then null else p.value end as value,
                                   case when d.dropped then null else p.dcml end as dcml
                            from part p
                            cross join lateral (
                                select (select count(*) from part) > 1 and not p.printed and p.value is not null and p.value <> 0
                                       and exists (select 1 from part o where o.tag <> p.tag and o.printed and o.value is not null
                                           and (coalesce(p.sign, 1) * p.value = coalesce(o.sign, 1) * o.value or coalesce(
                                                   least(coalesce(p.dcml, 32767), coalesce(o.dcml, 32767)) between -32766 and 32766
                                                   and abs(coalesce(p.sign, 1) * p.value - coalesce(o.sign, 1) * o.value)
                                                       <= 0.5 * power(10::numeric, -least(coalesce(p.dcml, 32767), coalesce(o.dcml, 32767))),
                                                   false))) as dropped
                            ) d
                        )
                        select count(*) as nkeys, count(value) as nfound,
                               sum(coalesce(sign, 1) * value) as total,
                               min(coalesce(dcml, 32767)) as dcml,
                               bool_and(sign is not null) as signed
                        from used
                    ) agg
                    -- X259: a later filing replaces a sum only when it prints the same line. One where every part is present,
                    -- the re-sum differs and a part's calculation children differ from the cell's own filing says nothing: the
                    -- next later face filing decides (display_cert.same_components).
                    where not (
                        agg.nkeys > 1 and agg.nfound = agg.nkeys and agg.signed
                        and not (c.shown_value = agg.total or coalesce(agg.dcml > -32767 and agg.dcml < 32767
                                 and abs(c.shown_value - agg.total) <= 0.5 * power(10::numeric, -agg.dcml), false))
                        and exists (
                            select 1 from jsonb_to_recordset(c.restate_keys) as k4(tag text)
                            where array(select distinct ct.tag || ':' || sign(ca.weight)::int
                                        from (select * from fsn.calc_arc x where x.filing_id = face.id offset 0) ca
                                        join fsn.tag pt on pt.id = ca.parent_tag_id join fsn.tag ct on ct.id = ca.child_tag_id
                                        where pt.tag = k4.tag order by 1)
                                  is distinct from
                                  array(select distinct ct.tag || ':' || sign(ca.weight)::int
                                        from (select * from fsn.calc_arc x where x.filing_id = bf.id offset 0) ca
                                        join fsn.tag pt on pt.id = ca.parent_tag_id join fsn.tag ct on ct.id = ca.child_tag_id
                                        where pt.tag = k4.tag order by 1)
                        )
                    )
                    order by face.k1 desc, face.k2 desc
                    limit 1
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
                    where v.filing_id = agg.face_id and v.ddate = c.period_end and v.qtrs = (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) and v.dim_id = 0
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
                    where v.filing_id = bf.id and v.ddate = c.period_end and v.qtrs = (case c.grain when 'I' then 0 when 'Q' then 1 else 4 end) and v.dim_id = 0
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
                  and not ((case when eff.single then abs(c.shown_value) else c.shown_value end) = (case when eff.single then abs(eff.total) else eff.total end) or coalesce(not ((agg.nkeys = 1 and agg.nfound = 1) and exists (select 1 from (select * from fsn.line x where x.filing_id = agg.face_id offset 0) rl left join fsn.report rr on rr.filing_id = rl.filing_id and rr.report = rl.report where rl.tag_id in (select t3.id from fsn.tag t3 join jsonb_to_recordset(c.restate_keys) as k3(tag text) on k3.tag = t3.tag) and (rl.plabel ~* 'restat|reclassif|recast|\yrevised\y|as adjusted' or rr.shortname ~* 'restated'))) and eff.dcml > -32767 and eff.dcml < 32767 and abs((case when eff.single then abs(c.shown_value) else c.shown_value end) - (case when eff.single then abs(eff.total) else eff.total end)) <= least(0.5 * (coalesce(case when (agg.nkeys = 1 and agg.nfound = 1) then (select max(n) from (select count(*) n from (select * from fsn.calc_arc x where x.filing_id = agg.face_id offset 0) ca where ca.parent_tag_id in (select t3.id from fsn.tag t3 join jsonb_to_recordset(c.restate_keys) as k3(tag text) on k3.tag = t3.tag) group by ca.parent_tag_id, ca.grp) per_role) end, 0) + 1), 1.5) * power(10::numeric, -eff.dcml), false))
            )
            -- dimensioned keys: unchanged from 0134 (any later periodic filing with a different value)
            or exists (
                select 1
                from jsonb_to_recordset(c.restate_keys) as k(tag text, dims text)
                join fsn.tag bt on bt.tag = k.tag
                join fsn.dim d on d.segments = k.dims and d.id <> 0
                join fsn.filing bf on bf.accession = c.accession
                join fsn.value base on base.filing_id = bf.id and base.tag_id = bt.id and base.ddate = c.period_end
                                   and base.qtrs = case c.grain when 'I' then 0 when 'Q' then 1 else 4 end and base.dim_id = d.id
                join fsn.tag lt on lt.tag = bt.tag
                join fsn.filing lf on lf.company_id = c.company_id and row(coalesce(array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC'], array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC']), array[coalesce(lf.filed, lf.accepted::date)::timestamp, lf.accepted at time zone 'UTC']) > row(coalesce(array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC'], array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC']), array[coalesce(bf.filed, bf.accepted::date)::timestamp, bf.accepted at time zone 'UTC']) and lf.id <> bf.id
                                  and lf.form ~ '^(10-K|10-Q|20-F|40-F)'
                join fsn.value later on later.filing_id = lf.id and later.tag_id = lt.id and later.ddate = base.ddate
                                    and later.qtrs = base.qtrs and later.uom = base.uom and later.dim_id = base.dim_id
                                    and later.coreg = base.coreg
                where later.value is distinct from base.value and not (base.value = later.value or coalesce(not (false) and later.dcml > -32767 and later.dcml < 32767 and abs(base.value - later.value) <= least(0.5 * (coalesce(0, 0) + 1), 1.5) * power(10::numeric, -later.dcml), false))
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
