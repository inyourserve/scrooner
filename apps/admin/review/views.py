import csv
import secrets
from collections import Counter, defaultdict
from datetime import date

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import Group
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.views.decorators.http import require_POST

from . import audit, outcomes, stats
from .filing_view import load_filing_view, pick_filing
from .forms import AdditionForm, BatchForm, CustomFieldForm, MappingReviewForm, ProposalForm, VerdictForm
from .models import (Addition, Adjudication, BatchAssignment, BatchCell, CompanyAssignment, CompanySignoff, CustomField,
                     DeskAuditEvent, DeskSetting, Invitation, LeadDecision, MappingProposal, MappingReview, Outcome,
                     ReviewBatch, Verdict, WrongReason)
from .roles import (ADMIN, LEAD, REVIEWER, admin_required, export_required, is_lead, lead_required, reviewer_required,
                    role_of)
from .sampling import draw, split_reviewers
from .warehouse import (STATEMENT_ORDER, STATEMENT_SHORT, Warehouse, WarehouseUnavailable, population_sha, sec_links)

User = get_user_model()
SERVED_CACHE_SECONDS = 300


# ---- helpers -------------------------------------------------------------------------------------------------------
def _wh():
    return Warehouse()


def _served_companies():
    def load():
        return _wh().served_companies()
    return cache.get_or_set("review:served_companies", load, SERVED_CACHE_SECONDS)


def _data_points():
    def load():
        return _wh().data_point_catalog()
    return cache.get_or_set("review:data_points", load, 3600)


def _data_point_names():
    return [row["data_point"] for row in _data_points()]


def _warehouse_error(request, exc):
    return render(request, "review/warehouse_error.html", {"error": str(exc)}, status=503)


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise Http404("bad date") from exc


def _hide_verdict_for(user, batch=None):
    if is_lead(user):
        return False
    if batch is not None:
        return batch.hide_pipeline_verdict
    return DeskSetting.load().hide_pipeline_verdict


def _desk_users(role=None):
    users = User.objects.filter(is_active=True, groups__name__in=[REVIEWER, LEAD, ADMIN]).distinct().order_by("username")
    if role:
        users = users.filter(groups__name=role)
    return users


def _expected_reviews(company_id):
    return max(1, CompanyAssignment.objects.filter(company_id=company_id, active=True).count())


def _latest_signoff(company_id):
    return CompanySignoff.objects.filter(company_id=company_id).first()


# ---- home + search ------------------------------------------------------------------------------------------------------
@reviewer_required
def home(request):
    mine = list(CompanyAssignment.objects.filter(reviewer=request.user, active=True))
    progress, served = {}, {}
    error = None
    if mine:
        try:
            served = {row["company_id"]: row["served_cells"] for row in _served_companies()}
        except WarehouseUnavailable as exc:
            error = str(exc)
        progress = outcomes.company_progress([a.company_id for a in mine], served)
    my_queue = BatchAssignment.objects.filter(reviewer=request.user, cell__batch__status=ReviewBatch.Status.OPEN)
    done_keys = set(Verdict.objects.filter(reviewer=request.user, batch__isnull=False).values_list("batch_id", "company_id", "data_point", "grain", "period_end"))
    pending = [a for a in my_queue.select_related("cell") if (a.cell.batch_id, *a.cell.key) not in done_keys]
    rows = []
    for a in mine:
        p = progress.get(a.company_id, {"served": 0, "reviewed": 0, "wrong": 0, "pct": 0, "additions": 0, "proposals": 0, "final": 0, "needs_lead": 0})
        rows.append({"assignment": a, "progress": p, "status": outcomes.status_label(p, _latest_signoff(a.company_id) is not None)})
    return render(request, "review/home.html", {
        "assigned": rows, "pending_batch": len(pending), "error": error,
        "recent": Verdict.objects.filter(reviewer=request.user).order_by("-created_at")[:8],
    })


@reviewer_required
def company_search_api(request):
    query = request.GET.get("q", "").strip()
    if len(query) < 1:
        return JsonResponse({"results": []})
    try:
        rows = _wh().search_companies(query, limit=12)
    except WarehouseUnavailable as exc:
        return JsonResponse({"error": str(exc), "results": []}, status=503)
    return JsonResponse({"results": [
        {"id": r["company_id"], "ticker": r["ticker"], "name": r["company_name"], "cik": r["cik"],
         "served": r["served"], "fsn": r["has_fsn"], "url": reverse("review:company", args=[r["company_id"]])}
        for r in rows]})


@reviewer_required
def search(request):
    query = request.GET.get("q", "").strip()
    results = []
    if query:
        try:
            results = _wh().search_companies(query, limit=50)
        except WarehouseUnavailable as exc:
            return _warehouse_error(request, exc)
        if len(results) == 1:
            return redirect("review:company", results[0]["company_id"])
    return render(request, "review/search.html", {"query": query, "results": results})


# ---- company page ------------------------------------------------------------------------------------------------------
def _viewer_mapping_overlay(user, company_id, accession):
    reviews = outcomes.current_mapping_reviews(company_id=company_id, accession=accession,
                                               reviewer=None if is_lead(user) else user)
    review_map = {}
    for r in sorted(reviews, key=lambda r: (r.created_at, r.id)):
        review_map[(r.report, r.line, r.tag)] = r
    proposals, decided = outcomes.open_proposals(company_id)
    prop_map = {}
    for p in proposals:
        if p.accession == accession and (is_lead(user) or p.reviewer_id == user.id):
            p.decision = decided.get(p.id)
            prop_map[(p.report, p.line, p.tag)] = p
    return review_map, prop_map


def _cell_grid(cells, states, user, hide_verdict, lead=False):
    """Served-cell grid per statement: rows = data points, columns = period ends."""
    by_statement = defaultdict(lambda: {"rows": {}, "periods": set()})
    for c in cells:
        block = by_statement[c["statement"]]
        block["periods"].add((c["period_end"], c["grain"]))
        row = block["rows"].setdefault(c["data_point"], {"data_point": c["data_point"], "label": c["display_label"] or c["data_point"].replace("_", " "),
                                                         "order": c["display_order"] if c["display_order"] is not None else 999, "cells": {}})
        key = (c["company_id"], c["data_point"], c["grain"], c["period_end"])
        state = states.get(key)
        mine = None
        if state:
            live = state[2]
            mine = live.get(user.id)
        if lead:
            css = (state[1] if state and state[0] == outcomes.FINAL else (state[0] if state else outcomes.UNREVIEWED))
        else:
            css = mine.outcome if mine else outcomes.UNREVIEWED
        row["cells"][(c["period_end"], c["grain"])] = {
            "cell": c, "state": state[0] if state else None, "outcome": state[1] if state else None, "mine": mine, "css": css,
            "verdict": None if hide_verdict else c.get("pipeline_verdict"),
        }
    out = []
    for statement in sorted(by_statement, key=lambda s: STATEMENT_ORDER.get(s, 9)):
        block = by_statement[statement]
        periods = sorted(block["periods"], key=lambda p: p[0], reverse=True)
        rows = sorted(block["rows"].values(), key=lambda r: (r["order"], r["data_point"]))
        for r in rows:
            r["ordered"] = [r["cells"].get(p) for p in periods]
        out.append({"statement": statement, "short": STATEMENT_SHORT.get(statement, statement), "periods": periods, "rows": rows})
    return out


def _company_page_data(wh, user, company_id, view_name, accession):
    """All warehouse reads of the company page (caller holds one read-only session)."""
    if view_name in ("statements", "unmapped"):
        filings = wh.company_filings(company_id)
        picked = pick_filing(filings, accession)
        review_map, prop_map = ({}, {})
        if picked:
            review_map, prop_map = _viewer_mapping_overlay(user, company_id, picked["accession"])
        data = load_filing_view(wh, company_id, picked["accession"] if picked else None,
                                mapping_reviews=review_map, proposals=prop_map, filings=filings)
        if data is None:
            raise Http404("Company not found")
        all_cells = data.get("cells") or wh.company_cells(company_id)
    else:
        company_row = wh.company(company_id)
        if company_row is None:
            raise Http404("Company not found")
        all_cells = wh.company_cells(company_id)
        data = {"company": company_row, "filings": wh.company_filings(company_id)}
    data["all_cells"] = all_cells
    data["served_cells"] = [c for c in all_cells if c["display"] == "SHOWN_VALUE"]
    return data


@reviewer_required
def company(request, company_id):
    view_name = request.GET.get("view", "statements")
    if view_name not in ("statements", "cells", "unmapped", "additions"):
        view_name = "statements"
    line_filter = request.GET.get("show", "all")
    accession = request.GET.get("filing") or None
    wh = _wh()
    hide_verdict = _hide_verdict_for(request.user)
    context = {"view_name": view_name, "line_filter": line_filter,
               "line_filters": [("all", "All lines"), ("mapped", "Mapped"), ("unmapped", "Unmapped"), ("excluded", "Excluded")], "hide_verdict": hide_verdict, "is_lead": is_lead(request.user)}
    try:
        with wh.session():  # one read-only transaction for the whole page
            data = _company_page_data(wh, request.user, company_id, view_name, accession)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    context.update(data)
    cells = data["served_cells"]

    states = outcomes.company_cell_states(company_id, cells, _expected_reviews(company_id))
    counts = Counter(s[0] for s in states.values())
    wrong = sum(1 for s in states.values() if s[0] == outcomes.FINAL and s[1] == Outcome.WRONG)
    additions, add_decided = outcomes.open_additions(company_id)
    proposals, _ = outcomes.open_proposals(company_id)
    signoff = _latest_signoff(company_id)
    current_sha = population_sha(cells)
    progress = {
        "served": len(cells), "reviewed": len(cells) - counts.get(outcomes.UNREVIEWED, 0), "final": counts.get(outcomes.FINAL, 0),
        "needs_lead": counts.get(outcomes.NEEDS_LEAD, 0), "in_review": counts.get(outcomes.IN_REVIEW, 0), "wrong": wrong,
        "additions": len(additions), "proposals": len(proposals),
    }
    progress["pct"] = int(progress["reviewed"] * 100 / progress["served"]) if progress["served"] else 0
    signed_current = signoff is not None and signoff.population_sha == current_sha
    progress["status"] = outcomes.status_label(progress, signed_current)
    context.update({
        "progress": progress, "signoff": signoff, "signoff_stale": signoff is not None and not signed_current,
        "can_sign_off": is_lead(request.user) and progress["served"] > 0 and progress["final"] == progress["served"] and progress["needs_lead"] == 0,
        "assignments": CompanyAssignment.objects.filter(company_id=company_id, active=True).select_related("reviewer"),
        "desk_reviewers": _desk_users() if is_lead(request.user) else [],
        "company_id": company_id,
    })
    if view_name == "cells":
        context["grid"] = _cell_grid(cells, states, request.user, hide_verdict, is_lead(request.user))
        context["blank_cells"] = [c for c in context["all_cells"] if c["display"] != "SHOWN_VALUE"][:400]
    if view_name == "additions":
        visible = additions if is_lead(request.user) else [a for a in additions if a.reviewer_id == request.user.id]
        for a in visible:
            a.decision = add_decided.get(a.id)
        context["additions"] = visible
    if view_name in ("statements", "unmapped") and context.get("view"):
        statements = context["view"]["statements"]
        if view_name == "unmapped":
            for st in statements:
                st["rows"] = [r for r in st["rows"] if r["status"] in ("unmapped", "excluded")]
        elif line_filter in ("mapped", "unmapped", "excluded"):
            for st in statements:
                st["rows"] = [r for r in st["rows"] if r["status"] in (line_filter, "heading")]
    audit.record(request, "company.view", "company", company_id, view=view_name, filing=accession or "")
    return render(request, "review/company.html", context)


@lead_required
@require_POST
def company_assign(request, company_id):
    company_row = _wh().company(company_id)
    if company_row is None:
        raise Http404
    wanted = {int(x) for x in request.POST.getlist("reviewers") if x.isdigit()}
    valid = set(_desk_users().filter(pk__in=wanted).values_list("pk", flat=True))
    with transaction.atomic():
        for assignment in CompanyAssignment.objects.filter(company_id=company_id):
            active = assignment.reviewer_id in valid
            if assignment.active != active:
                assignment.active = active
                assignment.save(update_fields=["active"])
        for reviewer_id in valid - set(CompanyAssignment.objects.filter(company_id=company_id).values_list("reviewer_id", flat=True)):
            CompanyAssignment.objects.create(company_id=company_id, ticker=company_row["ticker"] or "", company_name=company_row["company_name"] or "",
                                             reviewer_id=reviewer_id, assigned_by=request.user)
    audit.record(request, "company.assign", "company", company_id, reviewers=sorted(valid))
    messages.success(request, f"Assigned {len(valid)} reviewer(s). Two or more = blind double review.")
    return redirect("review:company", company_id)


# ---- cell review -------------------------------------------------------------------------------------------------------
def _batch_context(request, batch_id, key):
    if not batch_id:
        return None
    batch = get_object_or_404(ReviewBatch, pk=batch_id)
    cell = BatchCell.objects.filter(batch=batch, company_id=key[0], data_point=key[1], grain=key[2], period_end=key[3]).first()
    if cell is None:
        raise Http404
    if not is_lead(request.user) and not cell.assignments.filter(reviewer=request.user).exists():
        raise Http404  # blind: a reviewer cannot open someone else's batch assignment
    return batch


@reviewer_required
def cell_review(request, company_id, data_point, grain, period_end):
    period = _parse_date(period_end)
    key = (company_id, data_point, grain, period)
    batch = _batch_context(request, request.GET.get("batch") or request.POST.get("batch"), key)
    wh = _wh()
    try:
        with wh.session():
            cell = wh.cell(company_id, data_point, grain, period)
            if cell is None:
                raise Http404("No display state for this cell")
            certificate = wh.cell_certificate(company_id, data_point, grain, period)
            neighbours = wh.statement_neighbours(cell["position_accession"] or cell["shown_accession"], cell["fsn_stmt"],
                                                 cell["fsn_line"], cell["position_tag"], period, grain)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    served = cell["display"] == "SHOWN_VALUE"
    lead = is_lead(request.user)
    hide_verdict = _hide_verdict_for(request.user, batch)

    form = VerdictForm(request.POST or None)
    if request.method == "POST":
        if not served:
            raise PermissionDenied("Only served cells take a verdict")
        if form.is_valid():
            data = form.cleaned_data
            previous = Verdict.objects.filter(reviewer=request.user, company_id=company_id, data_point=data_point, grain=grain, period_end=period).order_by("-created_at", "-id").first()
            row = Verdict(
                company_id=company_id, ticker=cell["ticker"] or "", cik=cell["cik"] or "", data_point=data_point,
                statement=cell["statement"], grain=grain, period_end=period, reviewer=request.user, outcome=data["outcome"], reason=data["reason"],
                reviewer_value=data["reviewer_value"], location_note=data["location_note"], note=data["note"],
                served_value=cell["shown_value"], accession=cell["evidence_accession"] or cell["shown_accession"] or "",
                pipeline_verdict=cell["pipeline_verdict"] or "", batch=batch, supersedes=previous)
            row.full_clean()
            row.save()
            audit.record(request, "cell.verdict", "cell", f"{company_id}|{data_point}|{grain}|{period}", outcome=row.outcome,
                         reason=row.reason, reviewer_value=row.reviewer_value, id=row.pk, batch=batch.pk if batch else None)
            if batch:
                return redirect("review:queue")
            return redirect(reverse("review:next_cell", args=[company_id]) + f"?after={data_point}|{grain}|{period.isoformat()}")

    history = Verdict.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period).select_related("reviewer")
    if not lead:
        history = history.filter(reviewer=request.user)
    adjudications = Adjudication.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period).select_related("lead") if lead else []
    mine = history.filter(reviewer=request.user).order_by("-created_at", "-id").first()
    links = sec_links(cell["cik"], cell["evidence_accession"] or cell["shown_accession"], cell["r_page"])
    proof_links = {}
    if cell["shown_accession"] and cell["shown_accession"] != cell["evidence_accession"]:
        proof_links = sec_links(cell["cik"], cell["shown_accession"])
    if neighbours["report"] and not cell["r_page"]:
        links.update({"r_page": sec_links(cell["cik"], cell["position_accession"] or cell["shown_accession"], neighbours["report"]["r_page"]).get("r_page")})
    audit.record(request, "cell.view", "cell", f"{company_id}|{data_point}|{grain}|{period}")
    return render(request, "review/cell.html", {
        "cell": cell, "served": served, "certificate": certificate, "neighbours": neighbours, "links": links, "proof_links": proof_links,
        "form": form, "history": history.order_by("-created_at"), "adjudications": adjudications,
        "mine": mine, "hide_verdict": hide_verdict, "batch": batch, "is_lead": lead, "company_id": company_id,
        "dcml": (cell.get("checks") or {}).get("unit_scale", {}).get("dcml") if isinstance(cell.get("checks"), dict) else None,
        "uom": (cell.get("checks") or {}).get("unit_scale", {}).get("uom") if isinstance(cell.get("checks"), dict) else None,
    })


@reviewer_required
def next_cell(request, company_id):
    """Walk every served cell of the company: statement, line, newest period first; skip cells this reviewer has done."""
    after = request.GET.get("after", "")
    try:
        cells = [c for c in _wh().company_cells(company_id) if c["display"] == "SHOWN_VALUE"]
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    cells.sort(key=lambda c: (STATEMENT_ORDER.get(c["statement"], 9), c["display_order"] if c["display_order"] is not None else 999, c["data_point"], c["grain"], -c["period_end"].toordinal()))
    done = {}
    for v in Verdict.objects.filter(reviewer=request.user, company_id=company_id).order_by("created_at", "id"):
        done[(v.data_point, v.grain, v.period_end)] = v.served_value
    keys = [(c["data_point"], c["grain"], c["period_end"].isoformat()) for c in cells]
    start = 0
    if after:
        parts = after.split("|")
        if len(parts) == 3 and tuple(parts) in keys:
            start = keys.index(tuple(parts)) + 1
    for c in cells[start:] + cells[:start]:
        if done.get((c["data_point"], c["grain"], c["period_end"]), object()) != c["shown_value"]:
            return redirect("review:cell", company_id, c["data_point"], c["grain"], c["period_end"].isoformat())
    messages.success(request, "You have reviewed every served cell of this company.")
    return redirect(reverse("review:company", args=[company_id]) + "?view=cells")


# ---- FSN line: mapping review + proposal ----------------------------------------------------------------------------------
@reviewer_required
def fsn_line(request, company_id, accession, report, line):
    wh = _wh()
    try:
        data = load_filing_view(wh, company_id, accession)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    if not data or not data.get("view"):
        raise Http404
    row, statement = None, None
    for st in data["view"]["statements"]:
        for r in st["rows"]:
            if r["report"] == report and r["line"] == line:
                row, statement = r, st
    if row is None:
        raise Http404("Line not found in this filing")
    names = _data_point_names()
    base = {"company_id": company_id, "ticker": data["company"]["ticker"] or "", "cik": data["company"]["cik"] or "", "accession": accession, "stmt": row["stmt"],
            "report": report, "line": line, "tag": row["tag"], "plabel": row["plabel"] or "", "period": data["filing"]["period"]}
    review_form = MappingReviewForm(request.POST if request.POST.get("action") == "review" else None, data_points=names, prefix="mr")
    proposal_form = ProposalForm(request.POST if request.POST.get("action") == "propose" else None, data_points=names, prefix="mp")
    my_reviews = MappingReview.objects.filter(company_id=company_id, accession=accession, report=report, line=line, tag=row["tag"])
    my_proposals = MappingProposal.objects.filter(company_id=company_id, accession=accession, report=report, line=line, tag=row["tag"])
    if not is_lead(request.user):
        my_reviews = my_reviews.filter(reviewer=request.user)
        my_proposals = my_proposals.filter(reviewer=request.user)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "review" and review_form.is_valid():
            if row["status"] != "mapped" and row["status"] != "excluded":
                raise PermissionDenied("Only a mapped or excluded line has a mapping to review")
            previous = my_reviews.filter(reviewer=request.user).order_by("-created_at", "-id").first()
            decision = row["mapping"][0]["decision"] if row["mapping"] else ""
            obj = MappingReview(**base, our_decision=decision, our_data_point=", ".join(row["data_points"]), reviewer=request.user,
                                supersedes=previous, **review_form.cleaned_data)
            try:
                obj.save()
            except ValidationError as exc:
                review_form.add_error(None, exc)
            else:
                audit.record(request, "mapping.review", "fsn_line", f"{accession}|{report}|{line}", outcome=obj.outcome, id=obj.pk)
                return redirect(reverse("review:company", args=[company_id]) + f"?filing={accession}#l-{report}-{line}")
        if action == "propose" and proposal_form.is_valid():
            previous = my_proposals.filter(reviewer=request.user).order_by("-created_at", "-id").first()
            obj = MappingProposal(**base, reviewer=request.user, supersedes=previous, **proposal_form.cleaned_data)
            try:
                obj.save()
            except ValidationError as exc:
                proposal_form.add_error(None, exc)
            else:
                audit.record(request, "mapping.propose", "fsn_line", f"{accession}|{report}|{line}", kind=obj.kind, target=obj.target_label, id=obj.pk)
                return redirect(reverse("review:company", args=[company_id]) + f"?filing={accession}&view=unmapped")
    audit.record(request, "fsn_line.view", "fsn_line", f"{accession}|{report}|{line}")
    return render(request, "review/fsn_line.html", {
        **data, "row": row, "statement": statement, "cells_with_columns": list(zip(statement["columns"], row["cells"])),
        "review_form": review_form, "proposal_form": proposal_form,
        "my_reviews": my_reviews.select_related("reviewer").order_by("-created_at"), "my_proposals": my_proposals.select_related("reviewer").order_by("-created_at"),
        "hide_verdict": _hide_verdict_for(request.user), "company_id": company_id, "is_lead": is_lead(request.user),
    })


# ---- manual additions ------------------------------------------------------------------------------------------------------
@reviewer_required
def addition_new(request, company_id, supersedes_id=None):
    previous = None
    if supersedes_id is not None:
        previous = get_object_or_404(Addition, pk=supersedes_id, company_id=company_id)
        if previous.reviewer_id != request.user.id:
            raise PermissionDenied("Only the reviewer who added a row can revise it.")
    try:
        company_row = _wh().company(company_id)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    if company_row is None:
        raise Http404
    initial = {}
    if previous is not None:
        initial = {"kind": previous.kind, "label": previous.label, "statement": previous.statement, "maps_to_data_point": previous.maps_to_data_point,
                   "custom_field": previous.custom_field_id, "unit": previous.unit, "scale": format(previous.scale, "f"), "accession": previous.accession,
                   "location": previous.location, "xbrl_tag": previous.xbrl_tag, "note": previous.note,
                   "period_end_0": previous.period_end, "grain_0": previous.grain, "value_0": format(previous.value_as_printed, "f")}
    elif request.GET.get("data_point"):
        initial = {"kind": Addition.Kind.MISSING_PERIOD, "maps_to_data_point": request.GET["data_point"],
                   "period_end_0": request.GET.get("period_end"), "grain_0": request.GET.get("grain", "FY"),
                   "statement": request.GET.get("statement", "income_statement"), "label": request.GET["data_point"].replace("_", " ")}
    form = AdditionForm(request.POST or None, initial=initial, data_points=_data_point_names())
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        periods = data["periods"][:1] if previous is not None else data["periods"]
        created = []
        with transaction.atomic():
            group = previous.group if previous is not None else None
            for p in periods:
                kwargs = dict(kind=data["kind"], company_id=company_id, ticker=company_row["ticker"] or "", cik=company_row["cik"] or "",
                              label=data["label"],
                              statement=data["statement"], maps_to_data_point=data["maps_to_data_point"] or "",
                              custom_field=data["custom_field"], grain=p["grain"], period_end=p["period_end"], value_as_printed=p["value"],
                              scale=data["scale"], unit=data["unit"], accession=data["accession"], location=data["location"],
                              xbrl_tag=data["xbrl_tag"], note=data["note"], reviewer=request.user, supersedes=previous)
                if group is not None:
                    kwargs["group"] = group
                row = Addition.objects.create(**kwargs)
                group = row.group
                created.append(row)
        audit.record(request, "addition.create" if previous is None else "addition.revise", "company", company_id,
                     ids=[r.pk for r in created], supersedes=previous.pk if previous else None)
        messages.success(request, f"Recorded {len(created)} reviewer-added value(s); they go to the lead queue.")
        return redirect(reverse("review:company", args=[company_id]) + "?view=additions")
    return render(request, "review/addition_form.html", {"form": form, "company": company_row, "company_id": company_id, "previous": previous})


# ---- batches (secondary) ---------------------------------------------------------------------------------------------------
@lead_required
def batches(request):
    form = BatchForm(request.POST or None, reviewers=_desk_users())
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        seed = data["seed"] or secrets.token_hex(8)
        tickers = [t.strip().upper() for t in data["tickers"].split(",") if t.strip()]
        try:
            company_ids = None
            if tickers:
                company_ids = [r["company_id"] for r in _served_companies() if (r["ticker"] or "").upper() in tickers]
            population = _wh().served_population(company_ids=company_ids, statements=data["statements"] or None, grains=data["grains"] or None)
        except WarehouseUnavailable as exc:
            return _warehouse_error(request, exc)
        dims = data["strata"] or ["statement"]
        chosen = draw(population, data["sample_size"], seed, dims, data["double_share"])
        try:
            plan = split_reviewers(chosen, [u.pk for u in data["reviewers"]], seed)
        except ValueError as exc:
            form.add_error("reviewers", str(exc))
        else:
            with transaction.atomic():
                batch = ReviewBatch.objects.create(
                    name=data["name"], seed=seed, sample_size=len(chosen), double_share=data["double_share"], strata=dims,
                    filters={"tickers": tickers, "statements": data["statements"], "grains": data["grains"]},
                    population_count=len(population), population_sha=population_sha(population),
                    hide_pipeline_verdict=data["hide_pipeline_verdict"], created_by=request.user)
                for (position, reviewer_ids), row in zip(plan, chosen):
                    cell = BatchCell.objects.create(
                        batch=batch, company_id=row["company_id"], ticker=row["ticker"] or "", data_point=row["data_point"],
                        statement=row["statement"], grain=row["grain"], period_end=row["period_end"], served_value=row["shown_value"],
                        pipeline_verdict=row["pipeline_verdict"], stratum=row["stratum"], double_review=row["double_review"], position=position)
                    BatchAssignment.objects.bulk_create([BatchAssignment(cell=cell, reviewer_id=r) for r in reviewer_ids])
            audit.record(request, "batch.create", "batch", batch.pk, seed=seed, size=len(chosen), population=len(population), sha=batch.population_sha)
            messages.success(request, f"Batch created: {len(chosen)} cells from {len(population)} served cells, seed {seed}.")
            return redirect("review:batch", batch.pk)
    return render(request, "review/batches.html", {"form": form, "batches": ReviewBatch.objects.all()[:100]})


@lead_required
def batch_detail(request, batch_id):
    batch = get_object_or_404(ReviewBatch, pk=batch_id)
    if request.method == "POST" and request.POST.get("action") in ("close", "reopen"):
        batch.status = ReviewBatch.Status.CLOSED if request.POST["action"] == "close" else ReviewBatch.Status.OPEN
        batch.save(update_fields=["status"])
        audit.record(request, f"batch.{request.POST['action']}", "batch", batch.pk)
        return redirect("review:batch", batch.pk)
    cells = list(batch.cells.prefetch_related("assignments__reviewer"))
    verdicts = outcomes.latest_by_reviewer(Verdict.objects.filter(batch=batch))
    adjudications = outcomes.latest_adjudications(Adjudication.objects.filter(company_id__in={c.company_id for c in cells}))
    for c in cells:
        c.state = outcomes.cell_state(verdicts.get(c.key, {}), adjudications.get(c.key), 2 if c.double_review else 1)
    summary = Counter(c.state[0] for c in cells)
    return render(request, "review/batch_detail.html", {"batch": batch, "cells": cells, "summary": dict(summary),
                                                        "rate": _rate_for(cells)})


@reviewer_required
def queue(request):
    """The reviewer's own batch assignments, pending first. Never shows other reviewers' assignments."""
    assignments = BatchAssignment.objects.filter(reviewer=request.user, cell__batch__status=ReviewBatch.Status.OPEN).select_related("cell", "cell__batch")
    done = set(Verdict.objects.filter(reviewer=request.user, batch__isnull=False).values_list("batch_id", "company_id", "data_point", "grain", "period_end"))
    pending, finished = [], []
    for a in assignments:
        (finished if (a.cell.batch_id, *a.cell.key) in done else pending).append(a)
    if request.GET.get("go") == "next" and pending:
        return redirect(_assignment_url(pending[0]))
    return render(request, "review/queue.html", {"pending": pending, "finished": finished})


def _assignment_url(assignment):
    c = assignment.cell
    return reverse("review:cell", args=[c.company_id, c.data_point, c.grain, c.period_end.isoformat()]) + f"?batch={c.batch_id}"


@reviewer_required
def assignment(request, assignment_id):
    a = get_object_or_404(BatchAssignment.objects.select_related("cell"), pk=assignment_id)
    if a.reviewer_id != request.user.id and not is_lead(request.user):
        raise Http404  # blind assignments are invisible to other reviewers
    return redirect(_assignment_url(a))


def _rate_for(items):
    finals = [i.state for i in items if i.state[0] == outcomes.FINAL and i.state[1] in (Outcome.CORRECT, Outcome.WRONG)]
    errors = sum(1 for s in finals if s[1] == Outcome.WRONG)
    return stats.rate_summary(errors, len(finals))


# ---- desk settings (custom fields, pipeline-verdict visibility) ---------------------------------------------------------------------------------------------
@lead_required
def desk_settings(request):
    setting = DeskSetting.load()
    field_form = CustomFieldForm(request.POST if request.POST.get("action") == "field" else None)
    if request.method == "POST":
        if request.POST.get("action") == "verdict":
            setting.hide_pipeline_verdict = request.POST.get("hide_pipeline_verdict") == "on"
            setting.updated_by = request.user
            setting.save()
            audit.record(request, "settings.hide_pipeline_verdict", "settings", 1, value=setting.hide_pipeline_verdict)
            return redirect("review:settings")
        if request.POST.get("action") == "field" and field_form.is_valid():
            field = field_form.save(commit=False)
            field.created_by = request.user
            field.save()
            audit.record(request, "custom_field.create", "custom_field", field.pk, name=field.name)
            return redirect("review:settings")
        if request.POST.get("action") == "toggle_field":
            field = get_object_or_404(CustomField, pk=request.POST.get("field_id"))
            field.active = not field.active
            field.save(update_fields=["active"])
            audit.record(request, "custom_field.toggle", "custom_field", field.pk, active=field.active)
            return redirect("review:settings")
    return render(request, "review/settings.html", {"setting": setting, "field_form": field_form, "fields": CustomField.objects.all()})
