-- 0150: native reporting currency on the display row, and the `converted` badge kind (reporting-currency decision 2026-12-25).
-- reporting_currency = the ISO code of the filing's own unit for the cell (USD for a USD reporter); the cell value stays the
-- value as printed. The USD layer is derived and carries the badge converted:<CCY>→USD@<rate> (<source> <date or range>); it is
-- never a canonical fact. Depends on 0140 (badge column and CHECK). Value set of the badge CHECK = registry.BADGE_KINDS.
-- ROLLBACK: alter table analytics.cell_display_state drop column reporting_currency;
--           alter table analytics.cell_display_state drop constraint cell_display_state_badge_kind_check;
--           alter table analytics.cell_display_state add constraint cell_display_state_badge_kind_check
--               check (badge is null or badge in ('as_printed', 'restated') or badge ~ '^(as_printed|combined|derived|perimeter):.*[^[:space:]]');
alter table analytics.cell_display_state add column if not exists reporting_currency char(3)
    check (reporting_currency is null or reporting_currency ~ '^[A-Z]{3}$');
alter table analytics.cell_display_state drop constraint if exists cell_display_state_badge_kind_check;
alter table analytics.cell_display_state add constraint cell_display_state_badge_kind_check
    check (badge is null or badge in ('as_printed', 'restated') or badge ~ '^(as_printed|combined|derived|perimeter|converted):.*[^[:space:]]');
