from django.core.management.base import BaseCommand

from coverage.scoreboard import refresh


class Command(BaseCommand):
    help = "Scan analytics.cell_display_state once (1 to 3 minutes) and store a cell scoreboard snapshot for /coverage/."

    def handle(self, *args, **options):
        snapshot = refresh()
        done = snapshot.cells_verified + snapshot.cells_hidden
        self.stdout.write(
            f"stored snapshot {snapshot.pk}: {snapshot.companies} companies, {snapshot.cells_in_scope} cells in scope, "
            f"{snapshot.cells_verified} verified, {snapshot.cells_hidden} hidden with reason, {snapshot.cells_open} open "
            f"({done * 100 / snapshot.cells_in_scope:.1f}% done)"
        )
