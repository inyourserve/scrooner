"""The CI database carries every committed migration, the display objects (0130-0143) included. A test that replays
those migration files to exercise an earlier or intermediate state first takes its throwaway clone back to before 0130."""


def before_display_migrations(c) -> None:
    c.execute("drop view if exists analytics.shown_cell")
    # the display writer calls this function when it exists, and it reads the certificate tables dropped below
    c.execute("drop function if exists analytics.invalidate_display_cell_certificates(bigint)")
    c.execute(
        "drop table if exists analytics.shown_cell_store, analytics.display_cell_certificate, "
        "analytics.cell_display_state cascade"
    )


def replace_shown_cell_view(c) -> None:
    """For reader tests that feed analytics.shown_cell directly: swap the 0143 view for a plain table of the same name."""
    if c.execute("select 1 from pg_views where schemaname = 'analytics' and viewname = 'shown_cell'").fetchone():
        c.execute("drop view analytics.shown_cell")
