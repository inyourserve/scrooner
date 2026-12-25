-- 0148: add hide class 'non_usd_reporting' to analytics.cell_display_state (ruling 2026-12-25, Dhairya under delegation, from the
-- standing V1 scope "English and USD only": the monetary cells of a company whose financial statements are reported in a non-USD
-- currency are not served; no FX conversion, no own-currency display). Detection: pipeline/src/scrooner_pipeline/common/reporting_currency.py
-- (the unit of the latest annual report's anchor facts). 0133 is the current CHECK; applied files are not edited (ledger rule, doc 53).
-- Value set = cell_display_state.HIDE_CLASSES (pipeline/src/scrooner_pipeline/mapper/cell_display_state.py).
-- Until this is applied, a write of a hidden cell of the new class fails the old CHECK.
-- ROLLBACK: alter table analytics.cell_display_state drop constraint cell_display_state_hide_class_check;
--           alter table analytics.cell_display_state add constraint cell_display_state_hide_class_check check (hide_class in
--           ('structural_not_presented', 'line_presented_combined', 'pre_filing', 'verified_absent', 'only_after_tax_disclosed'));
alter table analytics.cell_display_state drop constraint if exists cell_display_state_hide_class_check;
alter table analytics.cell_display_state add constraint cell_display_state_hide_class_check
    check (hide_class in ('structural_not_presented', 'line_presented_combined', 'pre_filing', 'verified_absent',
                          'only_after_tax_disclosed', 'non_usd_reporting'));
