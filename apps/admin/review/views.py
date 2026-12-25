import csv
import logging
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

from . import audit, bulk, handoff, outcomes, stats
from .filing_view import as_date, load_filing_view
from .forms import AdditionForm, BatchForm, CustomFieldForm, MappingReviewForm, ProposalForm, VerdictForm
from .models import (Addition, Adjudication, BatchAssignment, BatchCell, CompanyAssignment, CompanySignoff, CustomField,
                     BulkAction, DeskAuditEvent, DeskSetting, Invitation, LeadDecision, MappingProposal, MappingReview,
                     Outcome, ReviewBatch, Verdict, WrongReason)
from .roles import (ADMIN, LEAD, REVIEWER, admin_required, export_required, is_lead, lead_required, reviewer_required,
                    role_of)
from .models_quality import place_gold
from .sampling import draw, split_reviewers
from .views_changes import attach_statement_badges
from .views_quality import cell_thread_context
from .warehouse import (STATEMENT_ORDER, STATEMENT_SHORT, Warehouse, WarehouseUnavailable, cell_key, population_sha, sec_links)

User = get_user_model()
logger = logging.getLogger(__name__)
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
def _last_company(user):
    """The company this reviewer last worked on: newest verdict, addition, proposal or company view of theirs."""
    candidates = []
    for model in (Verdict, Addition, MappingProposal, MappingReview):
        row = model.objects.filter(reviewer=user).order_by("-created_at", "-id").values("company_id", "ticker", "created_at").first()
        if row:
            candidates.append(row)
    event = (DeskAuditEvent.objects.filter(actor=user, action="company.view", target_type="company")
             .order_by("-created_at", "-id").values("target_id", "created_at").first())
    if event and str(event["target_id"]).isdigit():
        candidates.append({"company_id": int(event["target_id"]), "ticker": "", "created_at": event["created_at"]})
    if not candidates:
        return None
    best = max(candidates, key=lambda r: r["created_at"])
    if not best["ticker"]:
        known = (Verdict.objects.filter(company_id=best["company_id"]).exclude(ticker="").values_list("ticker", flat=True).first()
                 or CompanyAssignment.objects.filter(company_id=best["company_id"]).exclude(ticker="").values_list("ticker", flat=True).first())
        best["ticker"] = known or ""
    return best


def next_unreviewed(user, cells):
    """First served cell (walk-through order) this reviewer has no verdict on at the current value, and how many remain."""
    cells = [c for c in cells if c["display"] == "SHOWN_VALUE"]
    cells.sort(key=lambda c: (STATEMENT_ORDER.get(c["statement"], 9), c["display_order"] if c["display_order"] is not None else 999,
                              c["data_point"], c["grain"], -c["period_end"].toordinal()))
    if not cells:
        return None, 0
    done = {}
    for v in Verdict.objects.filter(reviewer=user, company_id=cells[0]["company_id"]).order_by("created_at", "id"):
        done[(v.data_point, v.grain, v.period_end)] = v.served_value
    todo = [c for c in cells if done.get((c["data_point"], c["grain"], c["period_end"]), object()) != c["shown_value"]]
    return (todo[0] if todo else None), len(todo)


def _my_open_items(user, lq):
    """This reviewer's items still waiting for a lead (lq: outcomes.lead_queue())."""
    items = []
    for c in lq["cells"]:
        mine = [v for v in c["reviews"] if v.reviewer_id == user.id]
        if mine:
            key = c["key"]
            items.append({"kind": "Wrong verdict" if mine[0].outcome == Outcome.WRONG else "Disagreement",
                          "what": f"{c['ticker'] or key[0]} · {key[1].replace('_', ' ')} · {key[2]} {key[3].isoformat()}",
                          "url": reverse("review:cell", args=[key[0], key[1], key[2], key[3].isoformat()]), "when": mine[0].created_at})
    for a in lq["additions"]:
        if a.reviewer_id == user.id:
            items.append({"kind": "Addition", "what": f"{a.ticker or a.company_id} · {a.label} · {a.period_end.isoformat()}",
                          "url": reverse("review:company", args=[a.company_id]) + "?view=additions", "when": a.created_at})
    for p in lq["proposals"]:
        if p.reviewer_id == user.id:
            items.append({"kind": "Mapping proposal", "what": f"{p.ticker or p.company_id} · {p.plabel or p.tag} → {p.target_label}",
                          "url": reverse("review:fsn_line", args=[p.company_id, p.accession, p.report, p.line]), "when": p.created_at})
    for r in lq["mapping_reviews"]:
        if r.reviewer_id == user.id:
            items.append({"kind": "Wrong mapping", "what": f"{r.ticker or r.company_id} · {r.plabel or r.tag}",
                          "url": reverse("review:fsn_line", args=[r.company_id, r.accession, r.report, r.line]), "when": r.created_at})
    items.sort(key=lambda i: i["when"], reverse=True)
    return items


@reviewer_required
def home(request):
    mine = list(CompanyAssignment.objects.filter(reviewer=request.user, active=True))
    progress, served = {}, {}
    error = None
    if mine:
        try:
            ids = [a.company_id for a in mine]
            served = {row["company_id"]: row["served_cells"] for row in _wh().served_companies(company_ids=ids)}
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
    rows.sort(key=lambda r: (r["status"] in ("done", "signed_off"), -r["progress"]["pct"], r["assignment"].ticker))

    lq = outcomes.lead_queue()
    resume = _last_company(request.user)
    if resume is None and rows:
        first = next((r for r in rows if r["status"] not in ("done", "signed_off")), rows[0])
        resume = {"company_id": first["assignment"].company_id, "ticker": first["assignment"].ticker, "created_at": None}
    if resume is not None:
        resume["company_url"] = reverse("review:company", args=[resume["company_id"]])
        try:
            cells = _wh().company_cells(resume["company_id"])
        except WarehouseUnavailable as exc:
            error = error or str(exc)
        else:
            cell, remaining = next_unreviewed(request.user, cells)
            resume["remaining"] = remaining
            resume["served"] = sum(1 for c in cells if c["display"] == "SHOWN_VALUE")
            if cell is not None:
                resume["cell"] = cell
                resume["cell_url"] = reverse("review:cell", args=[cell["company_id"], cell["data_point"], cell["grain"], cell["period_end"].isoformat()])
    open_items = _my_open_items(request.user, lq)
    for change in handoff.open_change_rows(request.user):
        item = change["item"]
        open_items.append({"kind": change["label"], "css": f"tone-{change['tone']}", "when": item.created_at,
                           "what": f"{item.ticker or item.company_id} · {change['kind_label']} · {item.label}",
                           "url": reverse("review:changes") + f"#ch-{item.pk}"})
    open_items.sort(key=lambda i: i["when"], reverse=True)
    return render(request, "review/home.html", {
        "assigned": rows, "pending_batch": len(pending), "error": error, "resume": resume, "lead_gate": handoff.lead_gate(),
        "open_items": open_items[:20],
        "lead_waiting": sum(len(v) for v in lq.values()) if is_lead(request.user) else None,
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
    """All warehouse reads of the company page: one round trip (one READ ONLY transaction)."""
    if view_name in ("statements", "unmapped"):
        data = load_filing_view(wh, company_id, accession,
                                overlay=lambda picked_accession: _viewer_mapping_overlay(user, company_id, picked_accession))
        if data is None:
            raise Http404("Company not found")
        all_cells = data["cells"]
    else:
        overview = wh.company_overview(company_id)
        if overview["company"] is None:
            raise Http404("Company not found")
        all_cells = overview["cells"]
        data = {"company": overview["company"], "filings": overview["filings"]}
    data["all_cells"] = all_cells
    data["served_cells"] = [c for c in all_cells if c["display"] == "SHOWN_VALUE"]
    return data


def cell_differs(row, c):
    """One rule for the "differs" highlight, filter and summary: SEC differs from the filing, or our served line value
    differs from it (a component line feeds another line's total, so its served total is not compared)."""
    if row.get("status") == "heading":
        return False
    return c.get("sec_state") == "differs" or bool(c.get("served") and c.get("served_role") != "component_of" and not c.get("served_matches"))


def annotate_disagreements(statements):
    """Mark every FSN cell agree / differs and every line differs; return the number of lines that differ."""
    lines_differ = 0
    for st in statements:
        for r in st["rows"]:
            r["differs"] = False
            for c in r["cells"]:
                c["differs"] = cell_differs(r, c)
                # one number + a tick: the filing value is there, SEC holds the same, and ours (if any) is the same
                c["agree"] = (not c["differs"] and c.get("fsn") is not None and c.get("sec_state") == "match"
                              and (not c.get("served") or c.get("served_role") == "component_of" or c.get("served_matches")))
                r["differs"] = r["differs"] or c["differs"]
            lines_differ += r["differs"]
    return lines_differ


def _bulk_allowed(user, company_id):
    """Blind double review: when a lead assigned the company, only its assigned reviewers may bulk-verify it."""
    assigned = set(CompanyAssignment.objects.filter(company_id=company_id, active=True).values_list("reviewer_id", flat=True))
    return not assigned or user.id in assigned


def _bulk_columns(statements, states, user, sample_keys, lead):
    """Per statement column: how many served line cells a bulk Correct would cover now (shown on the button)."""
    for st in statements:
        for index, col in enumerate(st["columns"]):
            candidates = bulk.column_candidates(st, index)
            eligible, already, excluded = bulk.plan(candidates, user=user, states=states, sample_keys=sample_keys, lead=lead)
            col["bulk"] = {"served": len(candidates), "eligible": len(eligible), "already": len(already), "excluded": len(excluded)}
        for r in st["rows"]:
            r["line_dps"] = bulk.line_data_points(r) if r.get("status") == "mapped" else []


def _personal_states(states, user):
    """Blind double review: a reviewer's grid shows only their own verdicts (other reviewers stay hidden)."""
    out = {}
    for key, state in states.items():
        mine = state[2].get(user.id)
        if mine is None:
            out[key] = (outcomes.UNREVIEWED, None, {})
        else:
            out[key] = (outcomes.FINAL, mine.outcome, {user.id: mine})
    return out


def progress_grid(cells, states):
    """Path to done: data points (rows, by statement) x years (columns). Every served cell lands in exactly one slot,
    coloured by outcomes.bucket_of, so the slot counts equal outcomes.bucket_counts(states)."""
    years = sorted({c["period_end"].year for c in cells})
    if years:
        years = list(range(years[0], years[-1] + 1))
    blocks = defaultdict(dict)
    for c in cells:
        key = bulk.cell_key(c)
        row = blocks[c["statement"]].setdefault(c["data_point"], {
            "data_point": c["data_point"], "label": c.get("display_label") or "",
            "order": c["display_order"] if c.get("display_order") is not None else 999, "years": defaultdict(list)})
        row["years"][c["period_end"].year].append({"cell": c, "bucket": outcomes.bucket_of(states.get(key))})
    out = []
    for statement in sorted(blocks, key=lambda s: STATEMENT_ORDER.get(s, 9)):
        rows = sorted(blocks[statement].values(), key=lambda r: (r["order"], r["data_point"]))
        for r in rows:
            r["slots"] = [sorted(r["years"].get(y, []), key=lambda i: (i["cell"]["period_end"], i["cell"]["grain"])) for y in years]
        out.append({"statement": statement, "short": STATEMENT_SHORT.get(statement, statement), "rows": rows})
    return {"years": years, "blocks": out}


@reviewer_required
def company(request, company_id):
    view_name = request.GET.get("view", "statements")
    if view_name not in ("statements", "cells", "unmapped", "additions", "progress"):
        view_name = "statements"
    line_filter = request.GET.get("show") or ""
    accession = request.GET.get("filing") or None
    wh = _wh()
    lead = is_lead(request.user)
    hide_verdict = _hide_verdict_for(request.user)
    context = {"view_name": view_name, "hide_verdict": hide_verdict, "is_lead": lead}
    try:
        data = _company_page_data(wh, request.user, company_id, view_name, accession)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    context.update(data)
    cells = data["served_cells"]

    expected = _expected_reviews(company_id)
    states = outcomes.company_cell_states(company_id, cells, expected)
    additions, add_decided = outcomes.open_additions(company_id)
    proposals, _ = outcomes.open_proposals(company_id)
    signoff = _latest_signoff(company_id)
    current_sha = population_sha(cells)
    progress = outcomes.progress_from_states(states)
    progress.update({"additions": len(additions), "proposals": len(proposals)})
    signed_current = signoff is not None and signoff.population_sha == current_sha
    progress["status"] = outcomes.status_label(progress, signed_current)
    context.update({
        "progress": progress, "signoff": signoff, "signoff_stale": signoff is not None and not signed_current,
        "can_sign_off": lead and progress["served"] > 0 and progress["final"] == progress["served"] and progress["needs_lead"] == 0,
        "assignments": CompanyAssignment.objects.filter(company_id=company_id, active=True).select_related("reviewer"),
        "desk_reviewers": _desk_users() if lead else [],
        "company_id": company_id, "bulk_allowed": _bulk_allowed(request.user, company_id),
    })
    if view_name == "cells":
        context["grid"] = _cell_grid(cells, states, request.user, hide_verdict, lead)
        context["blank_cells"] = [c for c in context["all_cells"] if c["display"] != "SHOWN_VALUE"][:400]
    if view_name == "progress":
        personal = not lead and expected > 1
        grid_states = _personal_states(states, request.user) if personal else states
        state_filter = request.GET.get("state", "")
        context.update({
            "pgrid": progress_grid(cells, grid_states), "personal": personal,
            "state_filter": state_filter if state_filter in outcomes.BUCKETS else "",
            "bucket_rows": [{"bucket": b, "label": outcomes.BUCKET_LABELS[b], "n": n}
                            for b, n in outcomes.bucket_counts(grid_states).items()],
        })
    if view_name == "additions":
        visible = additions if lead else [a for a in additions if a.reviewer_id == request.user.id]
        for a in visible:
            a.decision = add_decided.get(a.id)
        context["additions"] = visible
    if view_name in ("statements", "unmapped") and context.get("view"):
        statements = context["view"]["statements"]
        lines_differ = annotate_disagreements(statements)
        real = [r for st in statements for r in st["rows"] if r["status"] != "heading"]
        context["chip_counts"] = {status: sum(1 for r in real if r["status"] == status) for status in ("mapped", "unmapped", "excluded")}
        context["chip_counts"]["differs"] = lines_differ
        context["summary"] = {"differ": lines_differ, "unmapped": context["view"].get("counts", {}).get("unmapped", 0),
                              "unreviewed": progress["unreviewed"]}
        if line_filter not in ("all", "mapped", "unmapped", "excluded", "differs"):
            line_filter = "differs" if lines_differ and view_name == "statements" else "all"
        if view_name == "statements" and context.get("filing") and context["bulk_allowed"]:
            _bulk_columns(statements, states, request.user, bulk.open_sample_keys(company_id), lead)
        if view_name == "unmapped":
            for st in statements:
                st["rows"] = [r for r in st["rows"] if r["status"] in ("unmapped", "excluded")]
        elif line_filter in ("mapped", "unmapped", "excluded"):
            for st in statements:
                st["rows"] = [r for r in st["rows"] if r["status"] in (line_filter, "heading")]
        elif line_filter == "differs":
            # same rule as the rv-td-differs highlight in company/statements.html (cell_differs)
            for st in statements:
                st["rows"] = [r for r in st["rows"] if r["differs"]]
    if view_name in ("statements", "unmapped") and context.get("view") and context.get("filing"):
        try:
            badges = handoff.company_badges(request.user, lead, company_id)
        except Exception:  # noqa: BLE001 - badges are a hint; the statements must render without them
            logger.exception("change badges failed for company %s", company_id)
        else:
            attach_statement_badges(context["view"]["statements"], badges, context["filing"]["accession"])
    context["line_filter"] = line_filter or "all"
    audit.record(request, "company.view", "company", company_id, view=view_name, filing=accession or "")
    return render(request, "review/company.html", context)


# ---- bulk Correct ---------------------------------------------------------------------------------------------------------
def _bulk_request(request, company_id):
    """Parse and recompute a bulk action from the warehouse (never from the client): returns the plan context."""
    params = request.POST if request.method == "POST" else request.GET
    scope = params.get("scope")
    if scope not in (BulkAction.Scope.COLUMN, BulkAction.Scope.ROW):
        raise Http404("unknown scope")
    accession = params.get("filing") or ""
    try:
        report = int(params.get("report", ""))
    except ValueError as exc:
        raise Http404("bad report") from exc
    wh = _wh()
    with wh.session():
        data = load_filing_view(wh, company_id, accession)
        if not data or not data.get("view") or data["filing"]["accession"] != accession:
            raise Http404("Filing not found")
        statement = bulk.find_statement(data["view"], report)
        if statement is None:
            raise Http404("Statement not found")
        served = [c for c in data["cells"] if c["display"] == "SHOWN_VALUE"]
        column = row = None
        positions = {}
        if scope == BulkAction.Scope.COLUMN:
            try:
                period, qtrs = as_date(params.get("period", "")), int(params.get("qtrs", ""))
            except ValueError as exc:
                raise Http404("bad column") from exc
            index = next((i for i, col in enumerate(statement["columns"]) if col["ddate"] == period and col["qtrs"] == qtrs), None)
            if index is None:
                raise Http404("Column not found")
            column = statement["columns"][index]
            candidates = bulk.column_candidates(statement, index)
        else:
            try:
                row = bulk.find_row(statement, int(params.get("line", "")))
            except ValueError as exc:
                raise Http404("bad line") from exc
            if row is None or row["status"] != "mapped":
                raise Http404("Line not found")
            row["line_dps"] = bulk.line_data_points(row)
            candidates = bulk.row_candidates(statement, row, served)
            positions = bulk.positions(wh, company_id)
    states = outcomes.company_cell_states(company_id, served, _expected_reviews(company_id))
    eligible, already, excluded = bulk.plan(candidates, user=request.user, states=states, positions_by_key=positions,
                                            sample_keys=bulk.open_sample_keys(company_id), lead=is_lead(request.user))
    return {"scope": scope, "scope_label": BulkAction.Scope(scope).label, "company": data["company"], "filing": data["filing"],
            "statement": statement, "column": column, "row": row, "eligible": eligible, "already": already,
            "excluded": excluded, "company_id": company_id, "accession": accession}


@reviewer_required
def bulk_verify(request, company_id):
    """GET: the confirm dialog (count, cells, exclusions). POST: write one Correct verdict per eligible cell."""
    if not _bulk_allowed(request.user, company_id):
        raise PermissionDenied("This company is assigned to other reviewers for blind review.")
    try:
        ctx = _bulk_request(request, company_id)
    except WarehouseUnavailable as exc:
        return _warehouse_error(request, exc)
    back = reverse("review:company", args=[company_id]) + f"?filing={ctx['accession']}#r{ctx['statement']['report']}"
    ctx["back"] = back
    if request.method == "POST":
        try:
            expected = int(request.POST.get("expected", ""))
        except ValueError:
            expected = -1
        if expected != len(ctx["eligible"]):
            messages.error(request, "The cells changed since the dialog opened; check the new list and confirm again.")
            return render(request, "review/company/bulk_confirm.html", ctx, status=409)
        if not ctx["eligible"]:
            messages.error(request, "Nothing to verify: every cell is excluded or already verified by you.")
            return redirect(back)
        action = bulk.apply(user=request.user, company=ctx["company"], scope=ctx["scope"], accession=ctx["accession"],
                            eligible=ctx["eligible"], excluded=ctx["excluded"], note=request.POST.get("note", ""),
                            statement=ctx["statement"], column=ctx["column"], row=ctx["row"])
        audit.record(request, "cell.bulk_verdict", "bulk", action.pk, scope=action.scope, count=action.count,
                     excluded=len(action.excluded), accession=action.accession, report=action.report)
        messages.success(request, f"Recorded Correct on {action.count} cell(s)"
                         + (f"; {len(action.excluded)} left out (listed on the confirm screen)." if action.excluded else "."))
        return redirect(back)
    template = "review/company/_bulk_dialog.html" if request.GET.get("partial") else "review/company/bulk_confirm.html"
    return render(request, template, ctx)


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
        page = wh.cell_page(company_id, data_point, grain, period)  # one round trip
        if page is None:
            raise Http404("No display state for this cell")
        cell, certificate, neighbours, table = page["cell"], page["certificate"], page["neighbours"], page.get("table")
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
            with transaction.atomic():
                row.save()
                change = handoff.record_verdict(row, served_proof_id=cell.get("proof_id"))
            handoff.try_publish([change])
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
    try:
        cell_change = handoff.company_badges(request.user, lead, company_id)["cells"].get((handoff.base_data_point(data_point), grain, period))
    except Exception:  # noqa: BLE001 - a hint only
        logger.exception("change badge failed for cell %s", key)
        cell_change = None
    return render(request, "review/cell.html", {
        "cell": cell, "served": served, "certificate": certificate, "neighbours": neighbours, "table": table, "links": links, "proof_links": proof_links,
        "form": form, "history": history.order_by("-created_at"), "adjudications": adjudications,
        "mine": mine, "hide_verdict": hide_verdict, "batch": batch, "is_lead": lead, "company_id": company_id, "cell_change": cell_change,
        "thread": cell_thread_context(request, key),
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
                with transaction.atomic():
                    obj.save()
                    change = handoff.record_mapping_review(obj)
            except ValidationError as exc:
                review_form.add_error(None, exc)
            else:
                handoff.try_publish([change])
                audit.record(request, "mapping.review", "fsn_line", f"{accession}|{report}|{line}", outcome=obj.outcome, id=obj.pk)
                return redirect(reverse("review:company", args=[company_id]) + f"?filing={accession}#l-{report}-{line}")
        if action == "propose" and proposal_form.is_valid():
            previous = my_proposals.filter(reviewer=request.user).order_by("-created_at", "-id").first()
            obj = MappingProposal(**base, reviewer=request.user, supersedes=previous, **proposal_form.cleaned_data)
            try:
                with transaction.atomic():
                    obj.save()
                    change = handoff.record_proposal(obj)
            except ValidationError as exc:
                proposal_form.add_error(None, exc)
            else:
                handoff.try_publish([change])
                audit.record(request, "mapping.propose", "fsn_line", f"{accession}|{report}|{line}", kind=obj.kind, target=obj.target_label, id=obj.pk)
                return redirect(reverse("review:company", args=[company_id]) + f"?filing={accession}&view=unmapped")
    audit.record(request, "fsn_line.view", "fsn_line", f"{accession}|{report}|{line}")
    return render(request, "review/fsn_line.html", {
        **data, "row": row, "statement": statement, "cells_with_columns": list(zip(statement["columns"], row["cells"])),
        "review_form": review_form, "proposal_form": proposal_form,
        "my_reviews": my_reviews.select_related("reviewer").order_by("-created_at"), "my_proposals": my_proposals.select_related("reviewer").order_by("-created_at"),
        "hide_verdict": _hide_verdict_for(request.user), "company_id": company_id, "is_lead": is_lead(request.user),
        "lead_gate": handoff.lead_gate(),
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
        created, changes = [], []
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
                changes.append(handoff.record_addition(row))
        audit.record(request, "addition.create" if previous is None else "addition.revise", "company", company_id,
                     ids=[r.pk for r in created], supersedes=previous.pk if previous else None)
        handoff.try_publish(changes)
        where = "the lead queue" if handoff.lead_gate() else "the pipeline's check against the filing (see My changes)"
        messages.success(request, f"Recorded {len(created)} reviewer-added value(s); they go to {where}.")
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
                placed = place_gold(batch, placed_by=request.user, current_values={cell_key(r): r["shown_value"] for r in population})
            audit.record(request, "batch.create", "batch", batch.pk, seed=seed, size=len(chosen), population=len(population), sha=batch.population_sha,
                         gold_placed=sum(placed.values()))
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
