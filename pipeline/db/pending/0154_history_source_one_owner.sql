-- 0154 (pending, NOT applied): one source CIK period belongs to one company (ruling Dhairya 2026-12-25).
-- 0121's trigger compared predecessor windows of one company only, so Dow Chemical (0000029915) was given to
-- DuPont de Nemours (2014-01-01..2017-06-30) and to Dow Inc (2014-01-01..2018-12-31) at once, and the loader
-- filed all of its filings under DuPont. The 29915 filings are Dow Inc's only.
-- Extends the function: predecessor windows of one source CIK must not overlap across companies. 'exclude' rows
-- are not compared (a CIK excluded from its own company may be another company's predecessor).
-- Run AFTER the data fix (python -m scrooner_pipeline.onboarding.history_reassign --apply): this file refuses to
-- apply while an overlap is stored.
-- Rollback: re-run the `create or replace function core.company_history_source_no_overlap` block of 0121.

do $$
declare bad text;
begin
    select string_agg(format('source %s: companies %s and %s', a.source_cik, a.company_id, b.company_id), '; ')
      into bad
      from core.company_history_source a
      join core.company_history_source b
        on b.source_cik = a.source_cik and b.company_id > a.company_id and b.relation = 'predecessor'
       and b.valid_from <= a.valid_to and a.valid_from <= b.valid_to
     where a.relation = 'predecessor';
    if bad is not null then
        raise exception 'cross-company predecessor overlap stored, fix the rows first: %', bad;
    end if;
end;
$$;

create or replace function core.company_history_source_no_overlap() returns trigger
language plpgsql set search_path = pg_catalog, core as $$
begin
    if new.relation = 'predecessor' and exists (
        select 1 from core.company_history_source s
        where s.company_id = new.company_id and s.relation = 'predecessor'
          and (s.source_cik, s.valid_from) <> (new.source_cik, new.valid_from)
          and s.valid_from <= new.valid_to and new.valid_from <= s.valid_to
    ) then
        raise exception 'overlapping predecessor window for company % (% to %)', new.company_id, new.valid_from, new.valid_to;
    end if;
    if new.relation = 'predecessor' and exists (
        select 1 from core.company_history_source s
        where s.source_cik = new.source_cik and s.company_id <> new.company_id and s.relation = 'predecessor'
          and s.valid_from <= new.valid_to and new.valid_from <= s.valid_to
    ) then
        raise exception 'source cik % already belongs to another company between % and %', new.source_cik, new.valid_from, new.valid_to;
    end if;
    return new;
end;
$$;
