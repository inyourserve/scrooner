-- 0142_badge_iff_shown (rendered by cell_display_state.proposed_0142_sql(); depends on 0140 and a clean writer run)
-- ROLLBACK: alter table analytics.cell_display_state drop constraint cell_display_state_badge_iff_shown;
alter table analytics.cell_display_state add constraint cell_display_state_badge_iff_shown
    check ((badge is not null) = (display = 'SHOWN_VALUE')) not valid;
