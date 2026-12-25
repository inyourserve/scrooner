"""My changes: every change a reviewer sent to the pipeline, with the pipeline's status (review/handoff.py).

A reviewer sees only their own changes; a lead sees everyone's with a reviewer filter. Included by review/urls.py.
"""
from collections import Counter

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import audit, handoff
from .models_handoff import HandoffItem
from .roles import is_lead, reviewer_required

MAX_ROWS = 500
FILTERS = [("", "All"), ("open", "Open")] + [(key, label) for key, label in handoff.STATUS_LABELS.items()]


@reviewer_required
def my_changes(request):
    lead = is_lead(request.user)
    status_filter = request.GET.get("status", "")
    if status_filter not in dict(FILTERS):
        status_filter = ""
    reviewer = request.GET.get("reviewer", "") if lead else ""
    company = request.GET.get("company", "").strip()
    qs = handoff.heads(handoff.visible_items(request.user, lead, reviewer_id=int(reviewer) if reviewer.isdigit() else None))
    if company:
        qs = qs.filter(company_id=int(company)) if company.isdigit() else qs.filter(ticker__iexact=company)
    items = list(qs.order_by("-created_at", "-id")[: MAX_ROWS + 1])
    truncated = len(items) > MAX_ROWS
    rows, error = handoff.describe(items[:MAX_ROWS])
    counts = Counter(r["status"] for r in rows)
    counts["open"] = sum(1 for r in rows if not r["terminal"])
    if status_filter == "open":
        rows = [r for r in rows if not r["terminal"]]
    elif status_filter:
        rows = [r for r in rows if r["status"] == status_filter]
    reviewers = []
    if lead:
        ids = HandoffItem.objects.values_list("reviewer_id", flat=True).distinct()
        reviewers = list(get_user_model().objects.filter(pk__in=ids).order_by("username"))
    return render(request, "review/changes.html", {
        "rows": rows, "error": error, "is_lead": lead, "truncated": truncated, "lead_gate": handoff.lead_gate(),
        "filters": [(key, label, counts.get(key, 0) if key else sum(counts[s] for s in handoff.STATUS_LABELS)) for key, label in FILTERS],
        "params": {"status": status_filter, "reviewer": reviewer, "company": company}, "reviewers": reviewers,
    })


@reviewer_required
@require_POST
def withdraw_change(request, item_id):
    item = get_object_or_404(HandoffItem, pk=item_id)
    if item.reviewer_id != request.user.id:
        raise PermissionDenied("Only the reviewer who made a change can withdraw it.")
    note = request.POST.get("note", "").strip()[:1000]
    with transaction.atomic():
        withdrawal = handoff.withdraw(item, request.user, note or "Withdrawn by the reviewer.")
    if withdrawal is None:
        messages.error(request, "This change was already withdrawn or replaced by a newer one.")
    else:
        handoff.try_publish([withdrawal])
        audit.record(request, "change.withdraw", "handoff_item", item.pk, desk_item_id=item.desk_item_id)
        messages.success(request, "Change withdrawn.")
    return redirect(reverse("review:changes") + f"#ch-{item.pk}")


def attach_statement_badges(statements, badges, accession):
    """Company statements view: a badge on each line / served cell that has a change (badges: company_badges())."""
    lines, cells = badges["lines"], badges["cells"]
    if not lines and not cells:
        return
    for statement in statements:
        for row in statement["rows"]:
            row["change"] = lines.get((accession, row["report"], row["line"]))
            for cell in row["cells"]:
                served = cell.get("served")
                if served:
                    cell["change"] = cells.get((served["data_point"], served["grain"], served["period_end"]))
