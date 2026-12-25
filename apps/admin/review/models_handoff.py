"""Outbox of reviewer changes sent to the pipeline (``review.change`` in Supabase; see review/handoff.py).

One ``HandoffItem`` per desk change, written in the desk database in the same transaction as the desk row it comes
from, so a change is never lost when the pipeline database is down. ``HandoffReceipt`` records that the item reached
``review.change`` (and the id it got there); an item without a receipt is "Not yet sent" and is retried by the next
save or by ``manage.py publish_review_changes``. Both are append-only.
"""
from django.conf import settings
from django.db import models

from .models import AppendOnlyModel


class HandoffItem(AppendOnlyModel):
    class Kind(models.TextChoices):
        VALUE_WRONG = "value_wrong", "Wrong value"
        MAPPING_CHANGE = "mapping_change", "Mapping change"
        NEW_FIELD = "new_field", "New value or field"
        WITHDRAW = "withdraw", "Withdrawal"

    desk_item_id = models.CharField(max_length=120, unique=True, help_text="review.change.desk_item_id, e.g. verdict:123")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    source_type = models.CharField(max_length=20, help_text="verdict / mapping_review / proposal / addition / adjudication / decision / withdraw")
    source_id = models.BigIntegerField(null=True, blank=True)
    chain_key = models.CharField(max_length=400, db_index=True,
                                 help_text="Same thing changed by the same owner: a revision or withdrawal supersedes the open item of its chain")
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="handoff_items")
    label = models.CharField(max_length=500, blank=True, help_text="What changed, in words, for the My changes page")
    data_point = models.CharField(max_length=200, blank=True)
    grain = models.CharField(max_length=4, blank=True)
    period_end = models.DateField(null=True, blank=True)
    accession = models.CharField(max_length=24, blank=True)
    fsn_report = models.IntegerField(null=True, blank=True)
    fsn_line = models.IntegerField(null=True, blank=True)
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="successors")
    payload = models.JSONField(help_text="The review.change columns as sent (decimals as text)")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company_id", "data_point", "grain", "period_end"]),
                   models.Index(fields=["company_id", "accession", "fsn_report", "fsn_line"])]

    def __str__(self):
        return self.desk_item_id


class HandoffReceipt(AppendOnlyModel):
    item = models.OneToOneField(HandoffItem, on_delete=models.PROTECT, related_name="receipt")
    change_id = models.BigIntegerField(help_text="review.change.id in the pipeline database")
    published_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["published_at", "id"]
