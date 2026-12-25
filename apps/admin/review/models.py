"""Reviewer Desk data. Lives only in Django's `default` database; the pipeline never sees it.

Cell key = (company_id, data_point, grain, period_end), the same key as analytics.cell_display_state.
Verdicts, adjudications, additions, addition decisions, sign-offs and audit events are append-only: an edit is a new
row that points at the row it supersedes, so the full history is kept.
"""
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .fields import DecimalTextField


class AppendOnlyError(RuntimeError):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **_kwargs):
        raise AppendOnlyError(f"{self.model.__name__} rows are append-only")

    def delete(self):
        raise AppendOnlyError(f"{self.model.__name__} rows are append-only")


class AppendOnlyModel(models.Model):
    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None and type(self).objects.filter(pk=self.pk).exists():
            raise AppendOnlyError(f"{type(self).__name__} rows are append-only; record a new row instead")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError(f"{type(self).__name__} rows are append-only")


class Statement(models.TextChoices):
    INCOME = "income_statement", "Income statement"
    BALANCE = "balance_sheet", "Balance sheet"
    CASH_FLOW = "cash_flow", "Cash flow"
    OTHER = "other", "Other"


class Grain(models.TextChoices):
    FY = "FY", "Fiscal year (duration)"
    INSTANT = "I", "Instant (balance sheet date)"
    QUARTER = "Q", "Quarter (duration)"


class Outcome(models.TextChoices):
    CORRECT = "correct", "Correct"
    WRONG = "wrong", "Wrong"
    UNSURE = "unsure", "Unsure"
    CANT_VERIFY = "cant_verify", "Can't verify"


class WrongReason(models.TextChoices):
    WRONG_LINE = "wrong_line", "Wrong line"
    WRONG_PERIOD = "wrong_period", "Wrong period"
    SIGN = "sign", "Sign"
    SCALE = "scale", "Scale"
    RESTATED = "restated", "Restated value"
    SHOULD_BE_HIDDEN = "should_be_hidden", "Should be hidden"
    OTHER = "other", "Other"


class DeskSetting(models.Model):
    """Singleton (pk=1) for desk-wide switches."""

    hide_pipeline_verdict = models.BooleanField(
        default=True, help_text="Hide the pipeline's own verdict and checks from reviewers (avoids anchoring). Leads always see it.")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("review_cells", "Can review served cells (Reviewer)"),
            ("lead_review", "Can adjudicate, sign off companies and manage batches (Lead reviewer)"),
            ("admin_desk", "Can invite reviewers and manage the desk (Admin)"),
            ("export_findings", "Can export confirmed findings"),
        ]

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class CompanyAssignment(models.Model):
    """A whole company handed to a reviewer. Two active reviewers on one company = blind double review."""

    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    company_name = models.CharField(max_length=300, blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="company_assignments")
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    assigned_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company_id", "reviewer"], name="review_company_assignment_unique")]
        ordering = ["ticker", "company_id"]


class CompanySignoff(AppendOnlyModel):
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    lead = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    served_cells = models.PositiveIntegerField()
    reviewed_cells = models.PositiveIntegerField()
    wrong_cells = models.PositiveIntegerField()
    additions = models.PositiveIntegerField(default=0)
    population_sha = models.CharField(max_length=64, help_text="sha256 of the served cell keys and values signed off")
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class ReviewBatch(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    name = models.CharField(max_length=160)
    seed = models.CharField(max_length=64)
    sample_size = models.PositiveIntegerField()
    double_share = DecimalTextField(max_length=12, help_text="Share of cells reviewed blind by two reviewers, e.g. 0.10")
    strata = models.JSONField(default=list, help_text="Stratification dimensions used")
    filters = models.JSONField(default=dict, blank=True)
    population_count = models.PositiveIntegerField(default=0)
    population_sha = models.CharField(max_length=64, blank=True)
    hide_pipeline_verdict = models.BooleanField(default=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class BatchCell(models.Model):
    batch = models.ForeignKey(ReviewBatch, on_delete=models.CASCADE, related_name="cells")
    company_id = models.BigIntegerField()
    ticker = models.CharField(max_length=20, blank=True)
    data_point = models.CharField(max_length=200)
    statement = models.CharField(max_length=40)
    grain = models.CharField(max_length=4)
    period_end = models.DateField()
    served_value = DecimalTextField(null=True, blank=True)
    pipeline_verdict = models.CharField(max_length=20, blank=True)
    stratum = models.CharField(max_length=300)
    double_review = models.BooleanField(default=False)
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ["batch", "position"]
        constraints = [models.UniqueConstraint(fields=["batch", "company_id", "data_point", "grain", "period_end"], name="review_batch_cell_unique")]

    @property
    def key(self):
        return (self.company_id, self.data_point, self.grain, self.period_end)


class BatchAssignment(models.Model):
    cell = models.ForeignKey(BatchCell, on_delete=models.CASCADE, related_name="assignments")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="batch_assignments")
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["cell__position", "id"]
        constraints = [models.UniqueConstraint(fields=["cell", "reviewer"], name="review_batch_assignment_unique")]


class BulkAction(AppendOnlyModel):
    """One bulk "Correct" by a reviewer over a column (one period of one filing statement) or a row (one line, every
    served year). Each covered cell gets its own normal Verdict row pointing here; cells left out are listed with the
    reason they were excluded."""

    class Scope(models.TextChoices):
        COLUMN = "column", "Column matches the filing"
        ROW = "row", "Row correct for all years"

    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bulk_actions")
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    scope = models.CharField(max_length=10, choices=Scope.choices)
    accession = models.CharField(max_length=24, help_text="The filing the reviewer checked against")
    report = models.IntegerField(null=True, blank=True, help_text="FSN report (statement) of the filing")
    stmt = models.CharField(max_length=4, blank=True)
    period = models.DateField(null=True, blank=True, help_text="Column scope: the FSN column date")
    qtrs = models.IntegerField(null=True, blank=True, help_text="Column scope: quarters of the column (0 = instant)")
    line = models.IntegerField(null=True, blank=True, help_text="Row scope: the FSN line")
    data_points = models.JSONField(default=list, blank=True, help_text="Row scope: the data points of the line")
    label = models.CharField(max_length=500, blank=True)
    count = models.PositiveIntegerField(help_text="Verdicts written")
    excluded = models.JSONField(default=list, blank=True, help_text="[{data_point, grain, period_end, reason}] left out")
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class Verdict(AppendOnlyModel):
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    cik = models.CharField(max_length=10, blank=True, help_text="Stored at write time so filing links survive a warehouse outage")
    data_point = models.CharField(max_length=200)
    statement = models.CharField(max_length=40, blank=True)
    grain = models.CharField(max_length=4)
    period_end = models.DateField()
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="review_verdicts")
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    reason = models.CharField(max_length=20, choices=WrongReason.choices, blank=True)
    reviewer_value = DecimalTextField(null=True, blank=True, help_text="The value the reviewer believes is right (full units)")
    location_note = models.CharField(max_length=500, blank=True)
    note = models.TextField(blank=True)
    served_value = DecimalTextField(null=True, blank=True, help_text="Our served value at review time")
    accession = models.CharField(max_length=24, blank=True)
    pipeline_verdict = models.CharField(max_length=20, blank=True)
    batch = models.ForeignKey(ReviewBatch, null=True, blank=True, on_delete=models.PROTECT, related_name="verdicts")
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    bulk = models.ForeignKey(BulkAction, null=True, blank=True, on_delete=models.PROTECT, related_name="verdicts",
                             help_text="Set when the verdict was recorded by a bulk Correct")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company_id", "data_point", "grain", "period_end"])]

    @property
    def key(self):
        return (self.company_id, self.data_point, self.grain, self.period_end)

    def clean(self):
        if self.outcome == Outcome.WRONG and not self.reason:
            raise ValidationError({"reason": "Pick a reason for a Wrong verdict."})
        if self.outcome != Outcome.WRONG and (self.reason or self.reviewer_value is not None):
            raise ValidationError("Reason and reviewer value are only recorded for a Wrong verdict.")
        if self.supersedes_id and self.supersedes.reviewer_id != self.reviewer_id:
            raise ValidationError("A verdict can only supersede the same reviewer's earlier verdict.")
        if self.supersedes_id and self.supersedes.key != self.key:
            raise ValidationError("A verdict can only supersede a verdict on the same cell.")


class Adjudication(AppendOnlyModel):
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    cik = models.CharField(max_length=10, blank=True, help_text="Stored at write time so filing links survive a warehouse outage")
    data_point = models.CharField(max_length=200)
    statement = models.CharField(max_length=40, blank=True)
    grain = models.CharField(max_length=4)
    period_end = models.DateField()
    lead = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    reason = models.CharField(max_length=20, choices=WrongReason.choices, blank=True)
    correct_value = DecimalTextField(null=True, blank=True)
    note = models.TextField(blank=True)
    served_value = DecimalTextField(null=True, blank=True)
    accession = models.CharField(max_length=24, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    @property
    def key(self):
        return (self.company_id, self.data_point, self.grain, self.period_end)


class CustomField(models.Model):
    """Desk-level field a reviewer can fill per company even though the pipeline does not serve it."""

    name = models.CharField(max_length=120, unique=True)
    definition = models.TextField()
    statement = models.CharField(max_length=40, choices=Statement.choices)
    unit = models.CharField(max_length=40, default="USD")
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["statement", "name"]

    def __str__(self):
        return self.name


class Addition(AppendOnlyModel):
    """Something the reviewer found in the filing that we do not show. One row per period value.

    Rows entered together share ``group``. An edit by the same reviewer is a new row with ``supersedes`` set; another
    reviewer cannot supersede it (only a lead decision can change its fate).
    """

    class Kind(models.TextChoices):
        NEW_LINE = "new_line", "Missing line / field"
        MISSING_PERIOD = "missing_period", "Missing period on a line we show"
        CUSTOM_FIELD = "custom_field", "Desk custom field"

    group = models.UUIDField(default=uuid.uuid4, db_index=True)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    cik = models.CharField(max_length=10, blank=True, help_text="Stored at write time so filing links survive a warehouse outage")
    label = models.CharField(max_length=300)
    statement = models.CharField(max_length=40, choices=Statement.choices)
    maps_to_data_point = models.CharField(max_length=200, blank=True, help_text="One of our served data points, or blank for a new field")
    custom_field = models.ForeignKey(CustomField, null=True, blank=True, on_delete=models.PROTECT, related_name="additions")
    grain = models.CharField(max_length=4, choices=Grain.choices)
    period_end = models.DateField()
    value_as_printed = DecimalTextField()
    scale = DecimalTextField(max_length=24, help_text="Multiplier from printed to full units: 1, 1000, 1000000, 1000000000")
    unit = models.CharField(max_length=40, default="USD")
    accession = models.CharField(max_length=24)
    location = models.CharField(max_length=500, help_text="Page / R-report / table / line in the filing")
    xbrl_tag = models.CharField(max_length=200, blank=True)
    note = models.TextField(blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="review_additions")
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    @property
    def value(self):
        return self.value_as_printed * self.scale

    def clean(self):
        if self.supersedes_id and self.supersedes.reviewer_id != self.reviewer_id:
            raise ValidationError("Only the reviewer who added a row can revise it; a lead decision handles the rest.")
        if self.kind == self.Kind.CUSTOM_FIELD and not self.custom_field_id:
            raise ValidationError("Pick the desk custom field.")
        if self.kind == self.Kind.MISSING_PERIOD and not self.maps_to_data_point:
            raise ValidationError("A missing period must name the line we show.")
        if self.scale is not None and self.scale <= 0:
            raise ValidationError("Scale must be positive.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class FsnLineRef(models.Model):
    """Identifies one presented line of one filing in the FSN store: (company, accession, report, line, tag)."""

    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    cik = models.CharField(max_length=10, blank=True)
    accession = models.CharField(max_length=24)
    stmt = models.CharField(max_length=4)
    report = models.IntegerField()
    line = models.IntegerField()
    tag = models.CharField(max_length=300)
    plabel = models.CharField(max_length=500, blank=True)
    period = models.DateField(null=True, blank=True, help_text="Filing period (balance sheet date)")

    class Meta:
        abstract = True

    @property
    def line_key(self):
        return (self.accession, self.report, self.line, self.tag)


class MappingReview(AppendOnlyModel, FsnLineRef):
    """A reviewer's judgement of OUR mapping of one FSN line (company_tag_map decision)."""

    class Target(models.TextChoices):
        DATA_POINT = "data_point", "Another existing data point"
        NEW_FIELD = "new_field", "A new field"
        EXCLUDE = "exclude", "Should not be mapped"

    our_decision = models.CharField(max_length=20, blank=True)
    our_data_point = models.CharField(max_length=200, blank=True)
    outcome = models.CharField(max_length=16, choices=[(Outcome.CORRECT, "Correct"), (Outcome.WRONG, "Wrong"), (Outcome.UNSURE, "Unsure")])
    right_target_kind = models.CharField(max_length=20, choices=Target.choices, blank=True)
    right_data_point = models.CharField(max_length=200, blank=True)
    note = models.TextField(blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="mapping_reviews")
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def clean(self):
        if self.outcome == Outcome.WRONG and not self.right_target_kind:
            raise ValidationError("Say what the line should map to.")
        if self.right_target_kind == self.Target.DATA_POINT and not self.right_data_point:
            raise ValidationError("Pick the data point the line should map to.")
        if self.supersedes_id and self.supersedes.reviewer_id != self.reviewer_id:
            raise ValidationError("Only the reviewer who recorded a mapping review can revise it.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class MappingProposal(AppendOnlyModel, FsnLineRef):
    """For an FSN line we do NOT map: map it to an existing data point, or to a new field."""

    class Kind(models.TextChoices):
        EXISTING = "existing", "Map to an existing data point"
        NEW_FIELD = "new_field", "New field"
        CUSTOM_FIELD = "custom_field", "Desk custom field"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    data_point = models.CharField(max_length=200, blank=True)
    custom_field = models.ForeignKey(CustomField, null=True, blank=True, on_delete=models.PROTECT, related_name="proposals")
    new_field_name = models.CharField(max_length=120, blank=True)
    definition = models.TextField(blank=True)
    statement = models.CharField(max_length=40, choices=Statement.choices, blank=True)
    unit = models.CharField(max_length=40, blank=True)
    note = models.TextField(blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="mapping_proposals")
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    @property
    def target_label(self):
        if self.kind == self.Kind.EXISTING:
            return self.data_point
        if self.kind == self.Kind.CUSTOM_FIELD and self.custom_field_id:
            return f"custom: {self.custom_field.name}"
        return f"new: {self.new_field_name}"

    def clean(self):
        if self.kind == self.Kind.EXISTING and not self.data_point:
            raise ValidationError("Pick the existing data point.")
        if self.kind == self.Kind.NEW_FIELD and not (self.new_field_name and self.definition and self.statement):
            raise ValidationError("A new field needs a name, a definition and a statement.")
        if self.kind == self.Kind.CUSTOM_FIELD and not self.custom_field_id:
            raise ValidationError("Pick the desk custom field.")
        if self.supersedes_id and self.supersedes.reviewer_id != self.reviewer_id:
            raise ValidationError("Only the reviewer who made a proposal can revise it; a lead decision handles the rest.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class LeadDecision(AppendOnlyModel):
    """A lead's decision on a reviewer addition, mapping proposal or Wrong mapping review. Newest decision wins."""

    class Target(models.TextChoices):
        ADDITION = "addition", "Manual addition"
        PROPOSAL = "proposal", "Mapping proposal"
        MAPPING_REVIEW = "mapping_review", "Mapping review"

    class Decision(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CONFIRMED_CORRECTED = "confirmed_corrected", "Confirmed with correction"
        REJECTED = "rejected", "Rejected"

    target_type = models.CharField(max_length=20, choices=Target.choices)
    target_id = models.BigIntegerField()
    company_id = models.BigIntegerField(db_index=True)
    lead = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    decision = models.CharField(max_length=24, choices=Decision.choices)
    corrected_value = DecimalTextField(null=True, blank=True, help_text="Full units, when the lead corrects an added value")
    corrected_target = models.CharField(max_length=200, blank=True, help_text="Data point / field name when the lead corrects a mapping")
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["target_type", "target_id"])]


class Invitation(models.Model):
    email = models.EmailField()
    role = models.CharField(max_length=40)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class DeskAuditEvent(AppendOnlyModel):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=80, db_index=True)
    target_type = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=200, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]


from .models_quality import *  # noqa: E402,F401,F403  (registers gold / calibration / comment models)
from .models_handoff import *  # noqa: E402,F401,F403  (outbox of reviewer changes sent to the pipeline)
