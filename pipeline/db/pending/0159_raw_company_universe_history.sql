-- 0159: raw.company_universe_history, every superseded version of a raw.company_universe row. Collector rule: raw data is
-- never lost. raw.company_universe stays the current view of SEC's list (its readers are unchanged); before a refresh
-- changes a row, collector/universe.py copies the stored row here in the same transaction. Append-only: no code updates or
-- deletes it. collected_at is the run that last saw that version; replaced_at is when the next run superseded it.
-- The collector refuses to run until this table exists.
-- ROLLBACK: drop table raw.company_universe_history;
create table if not exists raw.company_universe_history (
    cik          text not null,
    ticker       text not null,
    company_name text not null,
    collected_at timestamptz not null,
    replaced_at  timestamptz not null default now(),
    primary key (cik, ticker, collected_at)
);
alter table raw.company_universe_history enable row level security;
