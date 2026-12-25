"""Send reviewer changes that are not in review.change yet (the outbox retry; safe to run any time, idempotent).

    python manage.py publish_review_changes [--limit 2000] [--batch-size 50]

Run it on a schedule (e.g. every 5 minutes) next to the desk. Exit code 1 when the pipeline database refused or could
not be reached, so a scheduler shows the failure; nothing is lost either way (unsent items stay in the outbox).
"""
from django.core.management.base import BaseCommand, CommandError

from review import handoff
from review.models_handoff import HandoffItem


class Command(BaseCommand):
    help = "Send unsent reviewer changes to the pipeline (review.change). Idempotent."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=2000, help="At most this many changes per run (oldest first)")
        parser.add_argument("--batch-size", type=int, default=50, help="Changes per transaction (one round trip each)")

    def handle(self, *args, limit, batch_size, **options):
        before = HandoffItem.objects.filter(receipt__isnull=True).count()
        result = handoff.publish_pending(limit=limit, batch_size=batch_size)
        if result["disabled"]:
            self.stdout.write(f"REVIEW_PUBLISH_ENABLED=false: nothing sent ({before} unsent change(s) kept in the outbox).")
            return
        self.stdout.write(f"unsent before: {before} · sent now: {result['published']} · waiting: {result['waiting']} · "
                          f"refused: {result['failed']}")
        if result["error"]:
            raise CommandError(result["error"])
