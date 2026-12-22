"""Reviewer quality page (leads), gold cells, calibration clearance, and comment threads. Included by review/urls.py."""
from datetime import date
from decimal import Decimal

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import audit
from .fields import to_decimal
from .models import BatchCell, Outcome, ReviewBatch, Verdict
from .models_quality import (CalibrationClearance, Comment, GoldCell, GoldPlacement, QualitySetting, active_gold,
                             can_read_cell_comment, can_view_item, cell_thread_id, current_gold, is_blind_cell,
                             item_target, item_thread_id, place_gold, resolve_mentions, reviewer_quality,
                             seed_gold_from_adjudications, visible_cell_comments)
from .roles import is_lead, lead_required, reviewer_required
from .warehouse import Warehouse, WarehouseUnavailable

User = get_user_model()


# ---- forms ---------------------------------------------------------------------------------------------------------
class QualitySettingForm(forms.Form):
    gold_share = forms.CharField(label="Gold share of each reviewer's batch", max_length=12)
    accuracy_threshold = forms.CharField(label="Flag below gold accuracy", max_length=12)
    min_gold = forms.IntegerField(label="Minimum gold answers before flagging", min_value=1, max_value=10_000)

    def _share(self, name):
        try:
            value = to_decimal(self.cleaned_data[name])
        except ValidationError as exc:
            raise forms.ValidationError(exc.messages) from exc
        if value is None:
            raise forms.ValidationError("Required.")
        return value

    def clean_gold_share(self):
        value = self._share("gold_share")
        if not Decimal(0) <= value < Decimal("0.5"):
            raise forms.ValidationError("Use a share from 0 to below 0.5, e.g. 0.05.")
        return value

    def clean_accuracy_threshold(self):
        value = self._share("accuracy_threshold")
        if not Decimal(0) < value <= Decimal(1):
            raise forms.ValidationError("Use a share above 0 and at most 1, e.g. 0.90.")
        return value


class GoldForm(forms.Form):
    expected_outcome = forms.ChoiceField(choices=[(Outcome.CORRECT, "Correct"), (Outcome.WRONG, "Wrong")], widget=forms.RadioSelect)
    expected_value = forms.CharField(label="Right value (full units, Wrong only)", required=False, max_length=64)
    note = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False, max_length=2000)

    def clean(self):
        data = super().clean()
        try:
            value = to_decimal(data.get("expected_value"))
        except ValidationError as exc:
            self.add_error("expected_value", exc.messages[0])
            return data
        if data.get("expected_outcome") == Outcome.WRONG and value is None:
            self.add_error("expected_value", "A Wrong gold cell needs the right value.")
        if data.get("expected_outcome") == Outcome.CORRECT:
            value = None
        data["expected_value"] = value
        return data


class CommentForm(forms.Form):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Write a comment. Mention someone with @username."}),
                           max_length=5000, strip=True)


# ---- helpers -------------------------------------------------------------------------------------------------------
def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise Http404("bad date") from exc


def _safe_next(request, fallback):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return fallback


def _ticker_for(key):
    for model in (Verdict, BatchCell, GoldCell, Comment):
        ticker = (model.objects.filter(company_id=key[0]).exclude(ticker="").values_list("ticker", flat=True).first())
        if ticker:
            return ticker
    return ""


# ---- reviewer quality page (leads) ---------------------------------------------------------------------------------
@lead_required
def quality(request):
    setting = QualitySetting.load()
    rows = reviewer_quality(setting=setting)
    gold_now = sorted(current_gold().values(), key=lambda g: (g.ticker, g.data_point, g.period_end))
    by_key_count = {}
    for p in GoldPlacement.objects.select_related("gold"):
        by_key_count[p.gold.key] = by_key_count.get(p.gold.key, 0) + 1
    gold_rows = [{"gold": g, "placed": by_key_count.get(g.key, 0)} for g in gold_now]
    open_batches = []
    gold_cells = set(GoldPlacement.objects.values_list("batch_cell_id", flat=True))
    for b in ReviewBatch.objects.filter(status=ReviewBatch.Status.OPEN).order_by("-created_at")[:20]:
        ids = list(b.cells.values_list("id", flat=True))
        open_batches.append({"batch": b, "cells": len(ids), "gold": len([i for i in ids if i in gold_cells])})
    form = QualitySettingForm(initial={"gold_share": setting.gold_share, "accuracy_threshold": setting.accuracy_threshold,
                                       "min_gold": setting.min_gold})
    audit.record(request, "quality.view", "desk", "")
    return render(request, "review/quality/index.html", {
        "rows": rows, "flagged": [r for r in rows if r["flagged"]], "setting": setting, "form": form,
        "gold_rows": [r for r in gold_rows if r["gold"].active], "retired": len([r for r in gold_rows if not r["gold"].active]),
        "open_batches": open_batches,
        "clearances": CalibrationClearance.objects.select_related("reviewer", "lead").order_by("-created_at", "-id")[:20],
    })


@lead_required
@require_POST
def quality_settings(request):
    form = QualitySettingForm(request.POST)
    if not form.is_valid():
        for field, errors in form.errors.items():
            messages.error(request, f"{form.fields[field].label if field in form.fields else field}: {' '.join(errors)}")
        return redirect("review:quality")
    setting = QualitySetting.load()
    before = {"gold_share": setting.gold_share, "accuracy_threshold": setting.accuracy_threshold, "min_gold": setting.min_gold}
    for name, value in form.cleaned_data.items():
        setattr(setting, name, value)
    setting.updated_by = request.user
    setting.full_clean()
    setting.save()
    audit.record(request, "quality.settings", "desk", "quality", before=before, after=form.cleaned_data)
    messages.success(request, "Quality settings saved.")
    return redirect("review:quality")


@lead_required
@require_POST
def quality_clear(request, user_id):
    reviewer = get_object_or_404(User, pk=user_id)
    note = request.POST.get("note", "").strip()
    if not note:
        messages.error(request, "Clearing a reviewer needs a note (what calibration was done).")
        return redirect("review:quality")
    row = next((r for r in reviewer_quality() if r["user"].pk == reviewer.pk), None)
    window = row["window"] if row else {"n": 0, "correct": 0}
    clearance = CalibrationClearance.objects.create(reviewer=reviewer, lead=request.user, gold_n=window["n"],
                                                    gold_correct=window["correct"], note=note)
    audit.record(request, "quality.clear", "user", reviewer.pk, clearance=clearance.pk, gold_n=window["n"], gold_correct=window["correct"],
                 was_flagged=bool(row and row["flagged"]))
    messages.success(request, f"{reviewer.get_username()} cleared; their verdicts count again and gold scoring for the flag restarts.")
    return redirect("review:quality")


@lead_required
def gold_new(request, company_id, data_point, grain, period_end):
    period = _parse_date(period_end)
    key = (company_id, data_point, grain, period)
    try:
        cell = Warehouse().cell(company_id, data_point, grain, period)
    except WarehouseUnavailable as exc:
        return render(request, "review/warehouse_error.html", {"error": str(exc)}, status=503)
    if cell is None or cell.get("display") != "SHOWN_VALUE" or cell.get("shown_value") is None:
        raise Http404("Only a served cell can be gold")
    previous = current_gold([key]).get(key)
    form = GoldForm(request.POST or None, initial={
        "expected_outcome": previous.expected_outcome if previous else Outcome.CORRECT,
        "expected_value": previous.expected_value if previous and previous.expected_value is not None else "",
    })
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        gold = GoldCell.objects.create(
            company_id=company_id, ticker=cell.get("ticker") or "", cik=cell.get("cik") or "", data_point=data_point,
            statement=cell.get("statement") or "", grain=grain, period_end=period, served_value=to_decimal(cell["shown_value"]),
            pipeline_verdict=cell.get("pipeline_verdict") or "", expected_outcome=data["expected_outcome"],
            expected_value=data["expected_value"], note=data["note"], created_by=request.user, supersedes=previous)
        audit.record(request, "quality.gold_mark", "cell", f"{company_id}|{data_point}|{grain}|{period}", gold=gold.pk,
                     expected=gold.expected_outcome, expected_value=gold.expected_value, served_value=gold.served_value,
                     supersedes=previous.pk if previous else None)
        messages.success(request, "Gold cell recorded.")
        return redirect(_safe_next(request, reverse("review:quality")))
    return render(request, "review/quality/gold_form.html", {"cell": cell, "form": form, "previous": previous, "key": key,
                                                             "next": request.GET.get("next", "")})


@lead_required
@require_POST
def gold_seed(request):
    created = seed_gold_from_adjudications(request.user)
    audit.record(request, "quality.gold_seed", "desk", "", created=[g.pk for g in created])
    messages.success(request, f"Seeded {len(created)} gold cell(s) from adjudicated cells.")
    return redirect("review:quality")


@lead_required
@require_POST
def gold_retire(request, gold_id):
    row = get_object_or_404(GoldCell, pk=gold_id)
    newest = current_gold([row.key]).get(row.key)
    if newest is None or not newest.active:
        messages.info(request, "Already retired.")
        return redirect("review:quality")
    retired = GoldCell.objects.create(
        company_id=newest.company_id, ticker=newest.ticker, cik=newest.cik, data_point=newest.data_point, statement=newest.statement,
        grain=newest.grain, period_end=newest.period_end, served_value=newest.served_value, pipeline_verdict=newest.pipeline_verdict,
        expected_outcome=newest.expected_outcome, expected_value=newest.expected_value, active=False, source=newest.source,
        adjudication=newest.adjudication, note=request.POST.get("note", "").strip() or "retired", created_by=request.user, supersedes=newest)
    audit.record(request, "quality.gold_retire", "gold", newest.pk, row=retired.pk)
    messages.success(request, "Gold cell retired; answers to it no longer count.")
    return redirect("review:quality")


@lead_required
@require_POST
def gold_place(request, batch_id):
    batch = get_object_or_404(ReviewBatch, pk=batch_id)
    gold = active_gold()
    current_values = None
    try:
        companies = sorted({g.company_id for g in gold})
        if companies:
            rows = Warehouse().served_population(company_ids=companies)
            current_values = {(int(r["company_id"]), r["data_point"], r["grain"], r["period_end"]): to_decimal(r["shown_value"]) for r in rows}
    except WarehouseUnavailable as exc:
        messages.error(request, f"Warehouse unavailable, gold not placed (served values must be checked first): {exc}")
        return redirect("review:quality")
    try:
        placed = place_gold(batch, placed_by=request.user, current_values=current_values)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("review:quality")
    audit.record(request, "quality.gold_place", "batch", batch.pk, placed={str(k): v for k, v in placed.items()})
    total = sum(placed.values())
    messages.success(request, f"Placed {total} gold cell(s) in {batch.name}." if total else
                     "No gold placed: every reviewer already has their share, or no unused gold cell matches the batch.")
    return redirect("review:quality")


# ---- comments ------------------------------------------------------------------------------------------------------
def _comment_json(c, user):
    return {"id": c.pk, "author": c.author.get_username(), "body": c.body, "created_at": c.created_at.isoformat(), "mine": c.author_id == user.pk}


def _notify(request, comment, users, url):
    sent = []
    for u in users:
        if u.pk == comment.author_id or not u.email:
            continue
        send_mail(
            subject=f"[Reviewer Desk] {comment.author.get_username()} mentioned you",
            message=f"{comment.author.get_username()} mentioned you in a comment:\n\n{comment.body}\n\nOpen the thread: {request.build_absolute_uri(url)}\n",
            from_email=settings.DEFAULT_FROM_EMAIL, recipient_list=[u.email], fail_silently=True)
        sent.append(u.pk)
    return sent


def _post_comment(request, form, thread, url, can_read, **fields):
    notify, skipped = resolve_mentions(form.cleaned_data["body"], can_read)
    with transaction.atomic():
        comment = Comment(thread=thread, author=request.user, body=form.cleaned_data["body"], mentions=[u.pk for u in notify], **fields)
        comment.save()
        audit.record(request, "comment.add", fields["target_type"], thread, comment=comment.pk, mentions=[u.pk for u in notify],
                     mentions_withheld=[u.pk for u in skipped])
    _notify(request, comment, notify, url)
    if skipped:
        messages.info(request, "Not notified (cannot see this thread yet): " + ", ".join(u.get_username() for u in skipped))
    return comment


def cell_thread_context(request, key):
    """Context for review/quality/_thread.html on the cell page. Never carries a gold marker for a reviewer."""
    user = request.user
    comments = visible_cell_comments(user, key)
    ctx = {"comments": comments, "post_url": reverse("review:comments_cell", args=[key[0], key[1], key[2], key[3].isoformat()]),
           "form": CommentForm(), "blind": not is_lead(user) and is_blind_cell(key), "next": request.get_full_path()}
    if is_lead(user):
        gold = current_gold([key]).get(key)
        ctx["lead_gold"] = gold if gold is not None and gold.active else None
        ctx["gold_url"] = reverse("review:gold_new", args=[key[0], key[1], key[2], key[3].isoformat()])
    return ctx


def item_thread_context(request, target_type, target):
    return {"comments": list(Comment.objects.filter(thread=item_thread_id(target_type, target.pk)).select_related("author")),
            "post_url": reverse("review:comments_item", args=[target_type, target.pk]), "form": CommentForm(),
            "blind": False, "next": request.get_full_path()}


@reviewer_required
def comments_cell(request, company_id, data_point, grain, period_end):
    period = _parse_date(period_end)
    key = (company_id, data_point, grain, period)
    thread = cell_thread_id(key)
    url = reverse("review:comments_cell", args=[company_id, data_point, grain, period.isoformat()])
    form = CommentForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            _post_comment(request, form, thread, url, lambda u: can_read_cell_comment(u, key, request.user),
                          target_type=Comment.Target.CELL, company_id=company_id, ticker=_ticker_for(key), data_point=data_point,
                          grain=grain, period_end=period)
            return redirect(_safe_next(request, url))
    ctx = cell_thread_context(request, key)
    if request.GET.get("format") == "json":
        return JsonResponse({"thread": thread, "blind": ctx["blind"], "comments": [_comment_json(c, request.user) for c in ctx["comments"]]})
    ctx["form"] = form
    return render(request, "review/quality/thread.html", {
        "thread": ctx, "title": f"{_ticker_for(key) or company_id} · {data_point} · {grain} {period.isoformat()}",
        "kind": "Cell", "open_url": reverse("review:cell", args=[company_id, data_point, grain, period.isoformat()]),
    })


@reviewer_required
def comments_item(request, target_type, target_id):
    target = item_target(target_type, target_id)
    if target is None or not can_view_item(request.user, target):
        raise Http404
    thread = item_thread_id(target_type, target.pk)
    url = reverse("review:comments_item", args=[target_type, target.pk])
    form = CommentForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            _post_comment(request, form, thread, url, lambda u: u.is_active and can_view_item(u, target),
                          target_type=target_type, company_id=target.company_id, ticker=target.ticker, target_id=target.pk)
            return redirect(_safe_next(request, url))
    ctx = item_thread_context(request, target_type, target)
    if request.GET.get("format") == "json":
        return JsonResponse({"thread": thread, "blind": False, "comments": [_comment_json(c, request.user) for c in ctx["comments"]]})
    ctx["form"] = form
    label = getattr(target, "label", "") or getattr(target, "plabel", "") or getattr(target, "tag", "")
    open_url = reverse("review:lead_item", args=[target_type, target.pk]) if is_lead(request.user) else ""
    return render(request, "review/quality/thread.html", {
        "thread": ctx, "title": f"{target.ticker or target.company_id} · {label}", "kind": Comment.Target(target_type).label,
        "open_url": open_url, "target": target,
    })
