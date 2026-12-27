set statement_timeout='115s';
-- which filings belong to the company: the shared rule (common/company_filings.py, fsn_filings_cte), embedded verbatim; `cik` below is the COMPANY's cik
with company_filings as (
 select f.id, co.id as company_id, co.cik, f.cik as filer_cik, f.accession, f.form, f.period, f.fy, f.fp, f.filed,
        case when f.cik = co.cik then 'own' else 'predecessor' end as via,
        case when f.cik <> co.cik and exists (select 1 from fsn.filing s
                         where s.cik = co.cik and s.period = f.period
                           and replace(s.form, '/A', '') = replace(f.form, '/A', '')
                           and not exists (select 1 from core.company_history_source x
                 where x.company_id = co.id and x.relation = 'exclude'
                   and s.period between x.valid_from and x.valid_to))
             then 'shell_successor_report' end as reason
 from core.company co
 join fsn.filing f on f.cik = any(array[co.cik] || array(
      select h.source_cik from core.company_history_source h where h.company_id = co.id and h.relation = 'predecessor'))
 where co.cik::bigint in (__CIKS__)
   and (
     (f.cik = co.cik and not exists (select 1 from core.company_history_source x
                 where x.company_id = co.id and x.relation = 'exclude'
                   and f.period between x.valid_from and x.valid_to)
      and not exists (select 1 from fsn.filing p
                      where p.cik = any(array(select h.source_cik from core.company_history_source h
                              where h.company_id = co.id and h.relation = 'predecessor'
                                and f.period between h.valid_from and h.valid_to))
                        and p.period = f.period and replace(p.form, '/A', '') = replace(f.form, '/A', '')
                        and ((select count(*) from fsn.filing ff join fsn.line fln on fln.filing_id = ff.id
          where ff.accession = f.accession and fln.stmt in ('BS', 'IS', 'CF') and not fln.inpth
            and exists (select 1 from fsn.value fv where fv.filing_id = fln.filing_id and fv.tag_id = fln.tag_id
                        and fv.dim_id = 0 and coalesce(fv.coreg, '') = '' and fv.ddate = ff.period
                        and fv.qtrs = (case when fln.stmt = 'BS' then 0 else 4 end)
                        and fv.value is not null)) * 4 < (select count(*) from fsn.filing ff join fsn.line fln on fln.filing_id = ff.id
          where ff.accession = p.accession and fln.stmt in ('BS', 'IS', 'CF') and not fln.inpth
            and exists (select 1 from fsn.value fv where fv.filing_id = fln.filing_id and fv.tag_id = fln.tag_id
                        and fv.dim_id = 0 and coalesce(fv.coreg, '') = '' and fv.ddate = ff.period
                        and fv.qtrs = (case when fln.stmt = 'BS' then 0 else 4 end)
                        and fv.value is not null)))))
     or (f.cik <> co.cik
         and exists (select 1 from core.company_history_source h
                     where h.company_id = co.id and h.relation = 'predecessor' and h.source_cik = f.cik
                       and f.period between h.valid_from and h.valid_to)
         and not exists (select 1 from fsn.filing s
                         where s.cik = co.cik and s.period = f.period
                           and replace(s.form, '/A', '') = replace(f.form, '/A', '')
                           and not exists (select 1 from core.company_history_source x
                 where x.company_id = co.id and x.relation = 'exclude'
                   and s.period between x.valid_from and x.valid_to)
                           and not ((select count(*) from fsn.filing ff join fsn.line fln on fln.filing_id = ff.id
          where ff.accession = s.accession and fln.stmt in ('BS', 'IS', 'CF') and not fln.inpth
            and exists (select 1 from fsn.value fv where fv.filing_id = fln.filing_id and fv.tag_id = fln.tag_id
                        and fv.dim_id = 0 and coalesce(fv.coreg, '') = '' and fv.ddate = ff.period
                        and fv.qtrs = (case when fln.stmt = 'BS' then 0 else 4 end)
                        and fv.value is not null)) * 4 < (select count(*) from fsn.filing ff join fsn.line fln on fln.filing_id = ff.id
          where ff.accession = f.accession and fln.stmt in ('BS', 'IS', 'CF') and not fln.inpth
            and exists (select 1 from fsn.value fv where fv.filing_id = fln.filing_id and fv.tag_id = fln.tag_id
                        and fv.dim_id = 0 and coalesce(fv.coreg, '') = '' and fv.ddate = ff.period
                        and fv.qtrs = (case when fln.stmt = 'BS' then 0 else 4 end)
                        and fv.value is not null)))))
   )
),
fl as (select id, cik, filer_cik, accession, period, fy, filed from company_filings where form in ('10-K','20-F','40-F') and period>='2014-06-01'),
ln as (select l.filing_id, l.stmt, l.report, l.line, l.inpth, t.tag, t.custom, l.negating, l.prole, replace(replace(coalesce(l.plabel,''),'|',' '),'~',' ') lb, l.tag_id
 from fsn.line l join fl on fl.id=l.filing_id join fsn.tag t on t.id=l.tag_id where l.stmt in ('BS','IS','CF') and not l.inpth),
lv as (select ln.*, (select v.value from fsn.value v join fl f2 on f2.id=ln.filing_id where v.filing_id=ln.filing_id and v.tag_id=ln.tag_id and v.dim_id=0 and coalesce(v.coreg,'')='' and v.ddate=f2.period and v.qtrs=(case when ln.stmt='BS' then 0 else 4 end) limit 1) val from ln),
ii as (select distinct a.filing_id, a.grp from fsn.calc_arc a join fl on fl.id=a.filing_id join fsn.tag ct on ct.id=a.child_tag_id where ct.tag ~ '(InterestIncome|InvestmentIncome|InterestAndDividendIncome|DividendsAndInterest)'),
ca as (select a.filing_id, a.grp, pt.tag p, ct.tag c, a.weight w from fsn.calc_arc a join fl on fl.id=a.filing_id join fsn.tag pt on pt.id=a.parent_tag_id join fsn.tag ct on ct.id=a.child_tag_id
 where exists (select 1 from ln where ln.filing_id=a.filing_id and ln.tag_id=a.parent_tag_id) )
select fl.cik::text cik, fl.filer_cik::text fcik, fl.accession a, fl.period::text p, fl.filed::text fd, (select x.accepted::text from fsn.filing x where x.id=fl.id) acc,
 -- income-statement and cash-flow facts whose XBRL footnote says the year was restated or recast (LAKE "[1] Restated for discontinued
 -- operations" sits on an income-statement fact of the year and labels the cash-flow column too)
 (select string_agg(distinct concat_ws('|',v.ddate,v.qtrs,translate(left(v.footnote,200),E'|~\n\r','    ')),'~')
    from ln join fsn.value v on v.filing_id=ln.filing_id and v.tag_id=ln.tag_id
   where ln.filing_id=fl.id and ln.stmt in ('IS','CF') and v.dim_id=0 and coalesce(v.coreg,'')='' and v.footnote ~* 'restat|recast') rfoot,
 (select string_agg(concat_ws('|',stmt,report,line,tag,custom::int,negating::int,coalesce(prole,''),lb,coalesce(val::text,'')),'~' order by stmt,report,line) from lv where lv.filing_id=fl.id) lines,
 (select string_agg(concat_ws('|',grp,p,c,w),'~') from ca where ca.filing_id=fl.id) calc,
 -- X245: the calculation groups holding an interest-income child, with this filing's own-period values (the note table that reconciles a combined line)
 (select string_agg(concat_ws('|',a.grp,pt.tag,ct.tag,a.weight,
    coalesce((select v.value::text from fsn.value v where v.filing_id=a.filing_id and v.tag_id=a.parent_tag_id and v.dim_id=0 and coalesce(v.coreg,'')='' and v.ddate=fl.period and v.qtrs=4 limit 1),''),
    coalesce((select v.value::text from fsn.value v where v.filing_id=a.filing_id and v.tag_id=a.child_tag_id and v.dim_id=0 and coalesce(v.coreg,'')='' and v.ddate=fl.period and v.qtrs=4 limit 1),'')),'~' order by a.grp,pt.tag,ct.tag)
   from ii join fsn.calc_arc a on a.filing_id=ii.filing_id and a.grp=ii.grp join fsn.tag pt on pt.id=a.parent_tag_id join fsn.tag ct on ct.id=a.child_tag_id where ii.filing_id=fl.id) iicalc,
 -- X164 (common/column_tie.parse_ties): each cash-flow column's cf_parts_eq_change and its printed terms (calc children, plus the section totals)
 (select string_agg(concat_ws('|',k.ddate,k.qtrs,k.ok::int,k.lhs,k.rhs,k.tol,coalesce((select string_agg(concat_ws(':',x.tag,x.w,v.value),';')
     from (select distinct on (u.tag) u.tag, u.w from (
             select c->>0 tag, (c->>1)::numeric w, 0 o from jsonb_array_elements(coalesce(k.detail->'children','[]'::jsonb)) c
             union all select s.tag, 1, 1 from unnest(array['NetCashProvidedByUsedInOperatingActivities','NetCashProvidedByUsedInInvestingActivities',
               'NetCashProvidedByUsedInFinancingActivities','NetCashProvidedByUsedInOperatingActivitiesContinuingOperations',
               'NetCashProvidedByUsedInInvestingActivitiesContinuingOperations','NetCashProvidedByUsedInFinancingActivitiesContinuingOperations']) s(tag)) u
           order by u.tag, u.o) x
     join lateral (select v.value from fsn.value v where v.filing_id=k.filing_id and v.tag_id = any(array(select t.id from fsn.tag t where t.tag=x.tag))
                   and v.ddate=k.ddate and v.qtrs=k.qtrs and v.dim_id=0 and coalesce(v.coreg,'')='' and v.value is not null order by v.iprx limit 1) v on true),'')),'~')
   from fsn.filing_check k where k.filing_id=fl.id and k.check_id='cf_parts_eq_change') ties,
 -- balance-sheet line tags with NO undimensioned value at a date: their single-member facts (total_debt claims a debt line the
 -- face tags only with a member; total_debt.member_parts keeps only members the statement itself presents). 'tag|ddate|value|Axis=Member'
 (select string_agg(concat_ws('|',t.tag,v.ddate::text,v.value::text,rtrim(d.segments,';')),'~')
   from (select distinct tag_id from ln where ln.filing_id=fl.id and ln.stmt='BS') g
   join fsn.value v on v.filing_id=fl.id and v.tag_id=g.tag_id join fsn.dim d on d.id=v.dim_id join fsn.tag t on t.id=v.tag_id
  where v.dim_id<>0 and coalesce(v.coreg,'')='' and v.iprx=0 and v.qtrs=0 and v.value is not null
    and v.ddate between fl.period - interval '400 days' and fl.period + interval '20 days'
    and d.segments ~ '^[A-Za-z0-9_]+=[^;=|~]+;$'
    and (t.custom or t.tag ~* '(debt|borrow|notes|loan|credit|lease|financ|bond|advance|obligation|warehouse)')
    and not exists (select 1 from fsn.value u where u.filing_id=v.filing_id and u.tag_id=v.tag_id and u.ddate=v.ddate and u.qtrs=0
                    and u.dim_id=0 and coalesce(u.coreg,'')='' and u.value is not null)) dims,
 -- the royalty / future-revenue liability's own single-member facts BESIDE a face value (total_debt.royalty_note_excess: the note's
 -- total can exceed the face line when part of the liability sits in accrued or other liabilities). 'tag|ddate|value|Axis=Member'
 (select string_agg(concat_ws('|',t.tag,v.ddate::text,v.value::text,rtrim(d.segments,';')),'~')
   from (select distinct tag_id from ln where ln.filing_id=fl.id and ln.stmt='BS') g
   join fsn.value v on v.filing_id=fl.id and v.tag_id=g.tag_id join fsn.dim d on d.id=v.dim_id join fsn.tag t on t.id=v.tag_id
  where v.dim_id<>0 and coalesce(v.coreg,'')='' and v.iprx=0 and v.qtrs=0 and v.value is not null
    and v.ddate between fl.period - interval '400 days' and fl.period + interval '20 days'
    and d.segments ~ '^[A-Za-z0-9_]+=[^;=|~]+;$'
    and t.tag ~* '(royalt|futurerevenue|revenueinterest|revenueparticipation|saleoffuture|salesoffuture)') notes,
 -- every instant fact of a balance-sheet line tag: 'tag|ddate|value' when consolidated with no dimension, else
 -- 'tag|ddate||coregistrant|segments|value'. A record with segments lets a reader tell a co-registrant's or a segment's
 -- figure from the line's own; a reader of the three-field form skips them.
 (select string_agg(x.rec,'~')
   from (select distinct case when v.dim_id=0 and coalesce(v.coreg,'')='' then concat_ws('|',t.tag,v.ddate::text,v.value::text)
                else concat_ws('|',t.tag,v.ddate::text,'',coalesce(v.coreg,''),replace(replace(coalesce(d.segments,''),'|',' '),'~',' '),v.value::text) end as rec
           from (select distinct tag_id from ln where ln.filing_id=fl.id and ln.stmt='BS') g
           join fsn.value v on v.filing_id=fl.id and v.tag_id=g.tag_id join fsn.tag t on t.id=v.tag_id
           left join fsn.dim d on d.id=v.dim_id
          where v.qtrs=0 and v.value is not null and v.ddate between fl.period - interval '400 days' and fl.period + interval '20 days'
            and (v.iprx=0 or (v.dim_id=0 and coalesce(v.coreg,'')=''))) x) facts
from fl;
