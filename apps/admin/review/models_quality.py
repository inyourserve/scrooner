"""Reviewer quality: known-answer (gold) cells, calibration flags, and comment threads.

Gold cells
* A lead marks a served cell as gold with the expected outcome (Correct, or Wrong with the right value), or seeds gold
  from cells a lead already adjudicated. Gold rows are append-only: a correction or retirement is a new row for the
  same cell key; the newest row wins.
* ``place_gold`` adds gold cells to an open sample batch as ordinary ``BatchCell`` + ``BatchAssignment`` rows, about
  ``gold_share`` of each reviewer's share of the batch, at random positions. Which cells are gold is recorded only in
  ``GoldPlacement``, which no reviewer-facing page reads, so the reviewer cannot tell a gold cell from a sampled one.
* A gold answer is the reviewer's FIRST verdict on the placed cell in that batch, and counts only while the served
  value still equals the value the expected answer was recorded for. Correct matches Correct; Wrong matches Wrong
  with the same right value (Decimal equality). Unsure and Can't verify count as misses.
* Accuracy has a 95% lower bound = 1 - Wilson upper bound of the miss rate (stats.py, Decimal).
* A reviewer is "needs calibration" when, over gold answered since their last calibration clearance, n >= min_gold
  and accuracy < threshold. While flagged, all their verdicts are left out of the measured error rate
  (``measurable_verdicts``); gold verdicts are always left out (they are calibration, not a random sample).

Comments
* Append-only threads on a cell or on a lead-queue item (addition / proposal / mapping review).
* Cells: any desk user may read and post. Blind rule: on a blind double-review cell (a double-review batch cell, or a
  company with two or more active reviewers) a reviewer sees only their own and leads' comments until a lead
  adjudicates the cell. A reviewer with an unanswered gold placement on the cell does not see comments posted before
  the placement.
* Lead-queue items: the item's reviewer and leads only.
* ``@username`` mentions e-mail users who are allowed to read the comment; nobody is told about a comment they may
  not see.
"""
import random
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from . import stats
from .fields import DecimalTextField
from .models import (Addition, Adjudication, AppendOnlyModel, BatchAssignment, BatchCell, CompanyAssignment,
                     MappingProposal, MappingReview, Outcome, ReviewBatch, Verdict)
from .roles import PERM_LEAD, PERM_REVIEW
from .sampling import STRATA_DIMENSIONS, stratum_of


# ==================================================================================================== settings
class QualitySetting(models.Model):
    """Singleton (pk=1)."""

    gold_share = DecimalTextField(max_length=12, default=Decimal("0.05"), help_text="Share of each reviewer's batch cells that are gold, e.g. 0.05")
    accuracy_threshold = DecimalTextField(max_length=12, default=Decimal("0.90"), help_text="Gold accuracy below this flags 'needs calibration'")
    min_gold = models.PositiveIntegerField(default=20, help_text="Gold answers needed before a reviewer can be flagged")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def clean(self):
        if self.gold_share is None or not (Decimal(0) <= self.gold_share < Decimal("0.5")):
            raise ValidationError({"gold_share": "Use a share from 0 to below 0.5."})
        if self.accuracy_threshold is None or not (Decimal(0) < self.accuracy_threshold <= Decimal(1)):
            raise ValidationError({"accuracy_threshold": "Use a share above 0 and at most 1."})
        if self.min_gold < 1:
            raise ValidationError({"min_gold": "At least 1."})


# ==================================================================================================== gold
class GoldCell(AppendOnlyModel):
    class Source(models.TextChoices):
        MANUAL = "manual", "Marked by a lead"
        ADJUDICATION = "adjudication", "Seeded from an adjudication"

    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    cik = models.CharField(max_length=10, blank=True)
    data_point = models.CharField(max_length=200)
    statement = models.CharField(max_length=40, blank=True)
    grain = models.CharField(max_length=4)
    period_end = models.DateField()
    served_value = DecimalTextField(help_text="Served value the expected answer is about; a different served value voids the gold")
    pipeline_verdict = models.CharField(max_length=20, blank=True)
    expected_outcome = models.CharField(max_length=16, choices=[(Outcome.CORRECT, "Correct"), (Outcome.WRONG, "Wrong")])
    expected_value = DecimalTextField(null=True, blank=True, help_text="Right value (full units) when the expected outcome is Wrong")
    active = models.BooleanField(default=True, help_text="A newer row with active=False retires the gold cell")
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    adjudication = models.ForeignKey(Adjudication, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    supersedes = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["company_id", "data_point", "grain", "period_end"])]

    @property
    def key(self):
        return (self.company_id, self.data_point, self.grain, self.period_end)

    def clean(self):
        if self.expected_outcome == Outcome.WRONG and self.expected_value is None:
            raise ValidationError({"expected_value": "A Wrong gold cell needs the right value."})
        if self.expected_outcome != Outcome.WRONG and self.expected_value is not None:
            raise ValidationError({"expected_value": "Only a Wrong gold cell carries a right value."})
        if self.supersedes_id and self.supersedes.key != self.key:
            raise ValidationError("A gold row can only supersede a gold row on the same cell.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def matches(self, verdict):
        if verdict.outcome != self.expected_outcome:
            return False
        if self.expected_outcome == Outcome.WRONG:
            return verdict.reviewer_value is not None and verdict.reviewer_value == self.expected_value
        return True


class GoldPlacement(AppendOnlyModel):
    """One gold cell placed in one reviewer's batch. Leads only; never read by a reviewer-facing page."""

    gold = models.ForeignKey(GoldCell, on_delete=models.PROTECT, related_name="placements")
    batch_cell = models.ForeignKey(BatchCell, on_delete=models.PROTECT, related_name="+")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    placed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["batch_cell", "reviewer"], name="review_gold_placement_unique")]


class CalibrationClearance(AppendOnlyModel):
    """A lead clears a reviewer's 'needs calibration' flag; gold scoring for the flag restarts after it."""

    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    lead = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    gold_n = models.PositiveIntegerField(default=0)
    gold_correct = models.PositiveIntegerField(default=0)
    note = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


def current_gold(keys=None):
    """{key: newest GoldCell row} (retired rows included; check .active)."""
    qs = GoldCell.objects.all()
    if keys is not None:
        keys = list(keys)
        if not keys:
            return {}
        qs = qs.filter(company_id__in={k[0] for k in keys})
    out = {}
    for g in qs.order_by("created_at", "id"):
        out[g.key] = g
    if keys is not None:
        wanted = set(keys)
        out = {k: v for k, v in out.items() if k in wanted}
    return out


def active_gold():
    return [g for g in current_gold().values() if g.active]


def gold_count(cells, share):
    """Gold cells to add so they are ``share`` of the reviewer's final list: g / (cells + g) ~= share; at least 1."""
    if cells <= 0 or share <= 0:
        return 0
    g = (Decimal(cells) * share / (Decimal(1) - share)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return max(1, int(g))


def _matches_filters(gold, filters):
    filters = filters or {}
    tickers = [t.upper() for t in filters.get("tickers") or []]
    if tickers and (gold.ticker or "").upper() not in tickers:
        return False
    if filters.get("statements") and gold.statement not in filters["statements"]:
        return False
    if filters.get("grains") and gold.grain not in filters["grains"]:
        return False
    return True


def place_gold(batch, placed_by=None, share=None, current_values=None, rng=None):
    """Add gold cells to an open batch for each assigned reviewer, up to ``share``. Idempotent: counts what is there.

    current_values: optional {key: served value now}; a gold cell whose served value changed is skipped.
    Returns {reviewer_id: number placed now}.
    """
    if batch.status != ReviewBatch.Status.OPEN:
        raise ValueError("Gold goes only into an open batch.")
    share = QualitySetting.load().gold_share if share is None else share
    rng = rng or random.SystemRandom()
    with transaction.atomic():
        cells = list(BatchCell.objects.select_for_update().filter(batch=batch).order_by("position", "id"))
        gold_cell_ids = set(GoldPlacement.objects.filter(batch_cell__batch=batch).values_list("batch_cell_id", flat=True))
        per_reviewer, gold_per_reviewer = {}, {}
        for a in BatchAssignment.objects.filter(cell__batch=batch):
            bucket = gold_per_reviewer if a.cell_id in gold_cell_ids else per_reviewer
            bucket[a.reviewer_id] = bucket.get(a.reviewer_id, 0) + 1
        in_batch = {c.key for c in cells}
        candidates = [g for g in active_gold() if g.key not in in_batch and _matches_filters(g, batch.filters)]
        if current_values is not None:
            candidates = [g for g in candidates if g.key in current_values and current_values[g.key] == g.served_value]
        dims = [d for d in (batch.strata or []) if d in STRATA_DIMENSIONS] or ["statement"]
        placed, new_cells = {}, []
        for reviewer_id in sorted(per_reviewer):
            need = gold_count(per_reviewer[reviewer_id], share) - gold_per_reviewer.get(reviewer_id, 0)
            if need <= 0:
                continue
            seen = set(Verdict.objects.filter(reviewer_id=reviewer_id).values_list("company_id", "data_point", "grain", "period_end"))
            seen |= {p.gold.key for p in GoldPlacement.objects.filter(reviewer_id=reviewer_id).select_related("gold")}
            pool = [g for g in candidates if g.key not in seen and g.key not in in_batch]
            rng.shuffle(pool)
            for g in pool[:need]:
                row = {"company_id": g.company_id, "statement": g.statement, "grain": g.grain, "pipeline_verdict": g.pipeline_verdict}
                cell = BatchCell.objects.create(
                    batch=batch, company_id=g.company_id, ticker=g.ticker, data_point=g.data_point, statement=g.statement,
                    grain=g.grain, period_end=g.period_end, served_value=g.served_value, pipeline_verdict=g.pipeline_verdict,
                    stratum=stratum_of(row, dims), double_review=False, position=0)
                BatchAssignment.objects.create(cell=cell, reviewer_id=reviewer_id)
                GoldPlacement.objects.create(gold=g, batch_cell=cell, reviewer_id=reviewer_id, placed_by=placed_by)
                in_batch.add(g.key)
                new_cells.append(cell)
                placed[reviewer_id] = placed.get(reviewer_id, 0) + 1
        if new_cells:
            ordered = list(cells)
            for cell in new_cells:
                ordered.insert(rng.randint(0, len(ordered)), cell)
            for position, cell in enumerate(ordered):
                cell.position = position
            BatchCell.objects.bulk_update(ordered, ["position"])
    return placed


def seed_gold_from_adjudications(lead):
    """One gold row per adjudicated Correct / Wrong-with-value cell that has no gold row yet. Returns the rows created."""
    latest = {}
    for a in Adjudication.objects.order_by("created_at", "id"):
        latest[a.key] = a
    existing = current_gold(latest.keys())
    pipeline = {}
    for v in Verdict.objects.filter(company_id__in={k[0] for k in latest}).order_by("created_at", "id"):
        pipeline[v.key] = v
    created = []
    for key, adj in sorted(latest.items(), key=lambda kv: (kv[1].ticker, kv[0][1], kv[0][3])):
        if key in existing or adj.served_value is None:
            continue
        if adj.outcome == Outcome.CORRECT:
            expected_value = None
        elif adj.outcome == Outcome.WRONG and adj.correct_value is not None:
            expected_value = adj.correct_value
        else:
            continue
        sample = pipeline.get(key)
        created.append(GoldCell.objects.create(
            company_id=adj.company_id, ticker=adj.ticker, cik=adj.cik, data_point=adj.data_point, statement=adj.statement,
            grain=adj.grain, period_end=adj.period_end, served_value=adj.served_value,
            pipeline_verdict=sample.pipeline_verdict if sample else "", expected_outcome=adj.outcome,
            expected_value=expected_value, source=GoldCell.Source.ADJUDICATION, adjudication=adj, created_by=lead,
            note=adj.note))
    return created


# ==================================================================================================== scoring
@dataclass
class GoldAnswer:
    reviewer_id: int
    placement: GoldPlacement
    gold: GoldCell
    verdict: Verdict
    hit: bool

    @property
    def answered_at(self):
        return self.verdict.created_at


def gold_answers(reviewer_ids=None):
    """Scored gold answers: the reviewer's first verdict on each placed gold cell, while the gold is still valid."""
    placements = GoldPlacement.objects.select_related("gold", "batch_cell")
    if reviewer_ids is not None:
        placements = placements.filter(reviewer_id__in=list(reviewer_ids))
    placements = list(placements)
    if not placements:
        return []
    gold_now = current_gold({p.gold.key for p in placements})
    first = {}
    verdicts = Verdict.objects.filter(batch_id__in={p.batch_cell.batch_id for p in placements},
                                      reviewer_id__in={p.reviewer_id for p in placements}).order_by("created_at", "id")
    for v in verdicts:
        first.setdefault((v.reviewer_id, v.batch_id, v.key), v)
    out = []
    for p in placements:
        gold = gold_now.get(p.gold.key)
        verdict = first.get((p.reviewer_id, p.batch_cell.batch_id, p.gold.key))
        if gold is None or not gold.active or verdict is None or verdict.served_value != gold.served_value:
            continue
        out.append(GoldAnswer(p.reviewer_id, p, gold, verdict, gold.matches(verdict)))
    return out


def score(answers):
    """{'n', 'correct', 'accuracy_pct', 'lower_pct', 'accuracy', 'lower'} with Decimals; None rates for n = 0."""
    n = len(answers)
    correct = sum(1 for a in answers if a.hit)
    accuracy = None if n == 0 else Decimal(correct) / Decimal(n)
    upper_miss = stats.wilson_upper(n - correct, n)
    lower = None if upper_miss is None else max(Decimal(0), Decimal(1) - upper_miss)
    return {"n": n, "correct": correct, "accuracy": accuracy, "lower": lower,
            "accuracy_pct": stats.pct(accuracy), "lower_pct": stats.pct(lower)}


def latest_clearances():
    out = {}
    for c in CalibrationClearance.objects.select_related("lead").order_by("created_at", "id"):
        out[c.reviewer_id] = c
    return out


def needs_calibration(window_score, setting):
    return (window_score["n"] >= setting.min_gold and window_score["accuracy"] is not None
            and window_score["accuracy"] < setting.accuracy_threshold)


def reviewer_quality(now=None, setting=None):
    """One row per desk user with gold answers or a desk role: all-time, last 30 days, since clearance, flag."""
    now = now or timezone.now()
    setting = setting or QualitySetting.load()
    since_30 = now - timedelta(days=30)
    answers = gold_answers()
    clearances = latest_clearances()
    by_reviewer = {}
    for a in answers:
        by_reviewer.setdefault(a.reviewer_id, []).append(a)
    users = {u.pk: u for u in get_user_model().objects.filter(pk__in=set(by_reviewer) | set(clearances))}
    rows = []
    for rid, user in sorted(users.items(), key=lambda kv: kv[1].get_username()):
        mine = by_reviewer.get(rid, [])
        cleared = clearances.get(rid)
        window = [a for a in mine if cleared is None or a.answered_at > cleared.created_at]
        window_score = score(window)
        rows.append({
            "user": user, "all": score(mine), "last30": score([a for a in mine if a.answered_at >= since_30]),
            "window": window_score, "cleared": cleared, "flagged": needs_calibration(window_score, setting),
            "misses": [a for a in sorted(mine, key=lambda a: a.answered_at, reverse=True) if not a.hit][:5],
        })
    return rows


def flagged_reviewer_ids(setting=None):
    return {row["user"].pk for row in reviewer_quality(setting=setting) if row["flagged"]}


def gold_batch_keys():
    """{(batch_id, cell key)} of every placed gold cell."""
    return {(p.batch_cell.batch_id, p.batch_cell.key) for p in GoldPlacement.objects.select_related("batch_cell")}


def measurable_verdicts(verdicts, flagged=None, gold_keys=None):
    """Drop verdicts that must not enter the measured error rate: flagged reviewers' and answers to gold cells."""
    flagged = flagged_reviewer_ids() if flagged is None else flagged
    gold_keys = gold_batch_keys() if gold_keys is None else gold_keys
    return [v for v in verdicts if v.reviewer_id not in flagged and (v.batch_id, v.key) not in gold_keys]


def dashboard_summary():
    """Context for the lead dashboard panel."""
    rows = reviewer_quality()
    return {"flagged": [r for r in rows if r["flagged"]], "scored": len([r for r in rows if r["all"]["n"]]),
            "gold_active": len(active_gold()), "setting": QualitySetting.load()}


# ==================================================================================================== comments
class Comment(AppendOnlyModel):
    class Target(models.TextChoices):
        CELL = "cell", "Cell"
        ADDITION = "addition", "Manual addition"
        PROPOSAL = "proposal", "Mapping proposal"
        MAPPING_REVIEW = "mapping_review", "Mapping review"

    target_type = models.CharField(max_length=20, choices=Target.choices)
    thread = models.CharField(max_length=300, db_index=True, help_text="cell|company|data_point|grain|period or <type>|<id>")
    company_id = models.BigIntegerField(db_index=True)
    ticker = models.CharField(max_length=20, blank=True)
    data_point = models.CharField(max_length=200, blank=True)
    grain = models.CharField(max_length=4, blank=True)
    period_end = models.DateField(null=True, blank=True)
    target_id = models.BigIntegerField(null=True, blank=True)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="review_comments")
    body = models.TextField(max_length=5000)
    mentions = models.JSONField(default=list, blank=True, help_text="User ids notified")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def clean(self):
        if not (self.body or "").strip():
            raise ValidationError({"body": "Write something."})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


ITEM_MODELS = {Comment.Target.ADDITION: Addition, Comment.Target.PROPOSAL: MappingProposal,
               Comment.Target.MAPPING_REVIEW: MappingReview}
MENTION_RE = re.compile(r"(?<![\w.@])@([\w.+-]+)")


def cell_thread_id(key):
    company_id, data_point, grain, period_end = key
    return f"cell|{int(company_id)}|{data_point}|{grain}|{period_end.isoformat()}"


def item_thread_id(target_type, target_id):
    return f"{target_type}|{int(target_id)}"


def _is_lead(user):
    return user.has_perm(PERM_LEAD)


def is_blind_cell(key):
    """Blind double review not yet adjudicated: a double-review batch cell, or a company with >= 2 active reviewers."""
    company_id, data_point, grain, period_end = key
    if Adjudication.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period_end).exists():
        return False
    if BatchCell.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period_end, double_review=True).exists():
        return True
    return CompanyAssignment.objects.filter(company_id=company_id, active=True).count() >= 2


def _open_gold_since(user, key):
    """When the user has a gold placement on this cell they have not answered yet: the placement time; else None."""
    company_id, data_point, grain, period_end = key
    placements = GoldPlacement.objects.filter(reviewer=user, batch_cell__company_id=company_id, batch_cell__data_point=data_point,
                                              batch_cell__grain=grain, batch_cell__period_end=period_end).select_related("batch_cell")
    for p in placements:
        if not Verdict.objects.filter(reviewer=user, batch_id=p.batch_cell.batch_id, company_id=company_id, data_point=data_point,
                                      grain=grain, period_end=period_end).exists():
            return p.created_at
    return None


def item_target(target_type, target_id):
    model = ITEM_MODELS.get(target_type)
    if model is None:
        return None
    return model.objects.select_related("reviewer").filter(pk=target_id).first()


def can_view_item(user, target):
    return _is_lead(user) or target.reviewer_id == user.pk


def can_view_cell(user):
    return user.has_perm(PERM_REVIEW)


def visible_cell_comments(user, key, comments=None):
    comments = list(Comment.objects.filter(thread=cell_thread_id(key)).select_related("author")) if comments is None else comments
    if _is_lead(user):
        return comments
    if is_blind_cell(key):
        comments = [c for c in comments if c.author_id == user.pk or _is_lead(c.author)]
    gold_since = _open_gold_since(user, key)
    if gold_since is not None:
        comments = [c for c in comments if c.author_id == user.pk or c.created_at >= gold_since]
    return comments


def can_read_cell_comment(user, key, author):
    """Would ``user`` see a comment ``author`` posts now on this cell? (mention notifications use this)"""
    if not user.is_active or not user.has_perm(PERM_REVIEW):
        return False
    if _is_lead(user) or user.pk == author.pk:
        return True
    if is_blind_cell(key) and not _is_lead(author):
        return False
    return True


def resolve_mentions(body, can_read):
    """(notify, skipped): active users named with @username; those who may not read the comment are skipped."""
    names = {m.rstrip(".") for m in MENTION_RE.findall(body or "")}
    if not names:
        return [], []
    users = list(get_user_model().objects.filter(username__in=names, is_active=True))
    notify = [u for u in users if can_read(u)]
    skipped = [u for u in users if not can_read(u)]
    return notify, skipped
