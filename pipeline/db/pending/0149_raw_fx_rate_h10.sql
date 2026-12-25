-- 0149: raw.fx_rate_h10, the Federal Reserve H.10 daily exchange rates, stored losslessly (reporting-currency decision
-- 2026-12-25, design note data-team/strategy/reporting-currency-design.md). Collector rules: append-only, no normalising, no
-- conversion here; the quote direction is kept as published (quote_basis), the USD layer converts downstream (common/fx_convert.py).
-- One row per (rate_date, currency, published rate); a revised rate is a new row, the converter reads the latest fetched_at.
-- Days the Fed prints ND (holidays) are not stored. Writer: collector/fx_h10.py.
-- ROLLBACK: drop table raw.fx_rate_h10;
create table if not exists raw.fx_rate_h10 (
    id          bigint generated always as identity primary key,
    rate_date   date not null,
    currency    char(3) not null check (currency ~ '^[A-Z]{3}$'),
    rate        numeric(24, 8) not null check (rate > 0),
    quote_basis text not null check (quote_basis in ('usd_per_ccy', 'ccy_per_usd')),
    series_id   text not null,
    source_url  text not null,
    fetched_at  timestamptz not null default now(),
    sha256      text not null
);
create unique index if not exists uq_fx_rate_h10_day_ccy_rate on raw.fx_rate_h10 (rate_date, currency, rate);
create index if not exists idx_fx_rate_h10_ccy_date on raw.fx_rate_h10 (currency, rate_date desc, fetched_at desc);
alter table raw.fx_rate_h10 enable row level security;
