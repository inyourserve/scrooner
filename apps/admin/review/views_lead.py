"""Lead reviewer pages: the lead queue, adjudication (append-only), company sign-off and the desk dashboards.

Everything here reads and writes Django's `default` database only. The warehouse is read (never written) for the
served cells of a company (sign-off) and for CIKs (filing links). Error rates are Decimal (stats.py), never float.
"""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from . import audit, handoff, models_quality, outcomes, stats, views_quality
from .forms import AdjudicationForm, LeadDecisionForm
from .models import (Addition, Adjudication, CompanyAssignment, CompanySignoff, LeadDecision, MappingProposal,
                     MappingReview, Outcome, ReviewBatch, Verdict, WrongReason)
from .roles import lead_required
from .warehouse import STATEMENT_SHORT, Warehouse, WarehouseUnavailable, population_sha

User = get_user_model()

QUEUE_TYPES = [
    ("wrong", "Wrong verdict"),
    ("disagreement", "Double-review disagreement"),
    ("addition", "Reviewer-added value"),
    ("proposal", "Mapping proposal"),
    ("new_field", "New-field proposal"),
    ("mapping_review", "Wrong mapping"),
]
AGE_CHOICES = [("", "Any age"), ("1", "Waiting 1+ day"), ("3", "Waiting 3+ days"), ("7", "Waiting 7+ days"), ("14", "Waiting 14+ days")]
DECISION_TARGETS = {
    LeadDecision.Target.ADDITION: Addition,
    LeadDecision.Target.PROPOSAL: MappingProposal,
    LeadDecision.Target.MAPPING_REVIEW: MappingReview,
}
OUTCOME_LABEL = dict(Outcome.choices)
REASON_LABEL = dict(WrongReason.choices)
SERVED_CACHE_KEY = "review_lead:served_companies"


# ---- shared helpers ------------------------------------------------------------------------------------------------
def served_companies():
    """[{company_id, ticker, company_name, cik, served_cells, ...}] from the warehouse, cached 5 minutes."""
    rows = cache.get(SERVED_CACHE_KEY)
    if rows is None:
        rows = Warehouse().served_companies()
        cache.set(SERVED_CACHE_KEY, rows, 300)
    return rows


def cik_lookup():
    try:
        return {int(r["company_id"]): r["cik"] for r in served_companies()}
    except WarehouseUnavailable:
        return {}


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise Http404("bad date") from exc


def _age_days(moment, now):
    return max(0, (now - moment).days)


def _cell_url(key):
    return reverse("review:adjudicate", args=[key[0], key[1], key[2], key[3].isoformat()])


def _item_url(target_type, target_id):
    return reverse("review:lead_item", args=[target_type, target_id])


def _expected_reviews(company_ids):
    counts = Counter(CompanyAssignment.objects.filter(active=True, company_id__in=list(company_ids)).values_list("company_id", flat=True))
    return {cid: max(1, n) for cid, n in counts.items()}


# ---- lead queue ----------------------------------------------------------------------------------------------------
def queue_items(now=None):
    """Flatten outcomes.lead_queue() into rows with one shape: type, company, label, reviewers, waiting since, url."""
    now = now or timezone.now()
    q = outcomes.lead_queue()
    items = []
    for cell in q["cells"]:
        key, reviews = cell["key"], cell["reviews"]
        since = max(v.created_at for v in reviews)
        wrong = [v for v in reviews if v.outcome == Outcome.WRONG]
        items.append({
            "type": "disagreement" if cell["disagreement"] else "wrong",
            "company_id": key[0], "ticker": cell["ticker"],
            "label": f"{key[1]} · {key[2]} · {key[3].isoformat()}",
            "detail": ", ".join(f"{v.reviewer.get_username()}: {OUTCOME_LABEL.get(v.outcome, v.outcome)}"
                                + (f" ({REASON_LABEL.get(v.reason, v.reason)})" if v.reason else "") for v in reviews),
            "statement": STATEMENT_SHORT.get(cell["statement"], cell["statement"] or ""),
            "reviewer_ids": {v.reviewer_id for v in reviews},
            "reviewers": sorted({v.reviewer.get_username() for v in reviews}),
            "since": since, "age": _age_days(since, now), "url": _cell_url(key),
            "wrong_count": len(wrong),
        })
    for a in q["additions"]:
        items.append({
            "type": "addition", "company_id": a.company_id, "ticker": a.ticker,
            "label": f"{a.label} · {a.grain} · {a.period_end.isoformat()}",
            "detail": f"{a.get_kind_display()}: {format(a.value, 'f')} {a.unit}" + (f" → {a.maps_to_data_point}" if a.maps_to_data_point else ""),
            "statement": STATEMENT_SHORT.get(a.statement, a.statement), "reviewer_ids": {a.reviewer_id},
            "reviewers": [a.reviewer.get_username()], "since": a.created_at, "age": _age_days(a.created_at, now),
            "url": _item_url("addition", a.pk),
        })
    for p in q["proposals"]:
        items.append({
            "type": "proposal" if p.kind == MappingProposal.Kind.EXISTING else "new_field",
            "company_id": p.company_id, "ticker": p.ticker,
            "label": f"{p.plabel or p.tag} (R{p.report} line {p.line})",
            "detail": f"{p.get_kind_display()}: {p.target_label}", "statement": p.stmt, "reviewer_ids": {p.reviewer_id},
            "reviewers": [p.reviewer.get_username()], "since": p.created_at, "age": _age_days(p.created_at, now),
            "url": _item_url("proposal", p.pk),
        })
    for r in q["mapping_reviews"]:
        items.append({
            "type": "mapping_review", "company_id": r.company_id, "ticker": r.ticker,
            "label": f"{r.plabel or r.tag} (R{r.report} line {r.line})",
            "detail": f"ours: {r.our_decision or '—'} {r.our_data_point or ''} → {r.get_right_target_kind_display()} {r.right_data_point}",
            "statement": r.stmt, "reviewer_ids": {r.reviewer_id}, "reviewers": [r.reviewer.get_username()],
            "since": r.created_at, "age": _age_days(r.created_at, now), "url": _item_url("mapping_review", r.pk),
        })
    items.sort(key=lambda i: i["since"])  # oldest first: the longest wait is handled first
    return items


def filter_queue(items, company="", kind="", reviewer="", age=""):
    company = company.strip().upper()
    if company:
        items = [i for i in items if (i["ticker"] or "").upper() == company or str(i["company_id"]) == company]
    if kind:
        items = [i for i in items if i["type"] == kind]
    if reviewer.isdigit():
        items = [i for i in items if int(reviewer) in i["reviewer_ids"]]
    if age.isdigit():
        items = [i for i in items if i["age"] >= int(age)]
    return items


@lead_required
def queue(request):
    all_items = queue_items()
    params = {k: request.GET.get(k, "") for k in ("company", "type", "reviewer", "age")}
    items = filter_queue(all_items, params["company"], params["type"], params["reviewer"], params["age"])
    reviewer_ids = set().union(*(i["reviewer_ids"] for i in all_items)) if all_items else set()
    counts = Counter(i["type"] for i in all_items)
    return render(request, "review/lead/queue.html", {
        "items": items[:500], "total": len(items), "truncated": len(items) > 500,
        "type_counts": [(v, label, counts[v]) for v, label in QUEUE_TYPES], "types": QUEUE_TYPES, "ages": AGE_CHOICES,
        "reviewers": User.objects.filter(pk__in=reviewer_ids).order_by("username"), "params": params,
    })


# ---- cell adjudication ------------------------------------------------------------------------------------------------
def _cell_history(key):
    company_id, data_point, grain, period_end = key
    verdicts = list(Verdict.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period_end)
                    .select_related("reviewer").order_by("created_at", "id"))
    adjudications = list(Adjudication.objects.filter(company_id=company_id, data_point=data_point, grain=grain, period_end=period_end)
                         .select_related("lead").order_by("created_at", "id"))
    return verdicts, adjudications


def _matches_a_review(data, live):
    for v in live.values():
        if v.outcome == data["outcome"] and (v.reason or "") == (data.get("reason") or "") and v.reviewer_value == data.get("reviewer_value"):
            return True
    return False


@lead_required
def cell(request, company_id, data_point, grain, period_end):
    key = (company_id, data_point, grain, _parse_date(period_end))
    verdicts, adjudications = _cell_history(key)
    if not verdicts and not adjudications:
        raise Http404("No review recorded for this cell")
    live = outcomes.latest_by_reviewer(verdicts).get(key, {})
    current_adj = adjudications[-1] if adjudications else None
    state, final_outcome, _ = outcomes.cell_state(live, current_adj)
    newest = max(live.values(), key=lambda v: (v.created_at, v.id)) if live else None
    newest_wrong = max((v for v in live.values() if v.outcome == Outcome.WRONG), key=lambda v: (v.created_at, v.id), default=None)

    if request.method == "POST":
        form = AdjudicationForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            amended = not _matches_a_review(data, live)
            if amended and not data.get("note", "").strip():
                form.add_error("note", "Amending (an outcome, reason or value no reviewer gave) needs a note.")
            elif data["outcome"] != Outcome.CORRECT and data["outcome"] != Outcome.WRONG and not data.get("note", "").strip():
                form.add_error("note", "Unsure / Can't verify from a lead needs a note saying what is missing.")
            else:
                source = newest or (current_adj if current_adj else None)
                with transaction.atomic():
                    row = Adjudication.objects.create(
                        company_id=key[0], ticker=getattr(source, "ticker", ""), cik=getattr(source, "cik", "") or "", data_point=key[1],
                        statement=getattr(source, "statement", ""), grain=key[2], period_end=key[3], lead=request.user,
                        outcome=data["outcome"], reason=data.get("reason") or "", correct_value=data.get("reviewer_value"),
                        note=data.get("note", ""), served_value=getattr(source, "served_value", None),
                        accession=getattr(source, "accession", "") or "")
                    change = handoff.record_adjudication(row)
                    audit.record(request, "lead.adjudicate", "cell", f"{key[0]}|{key[1]}|{key[2]}|{key[3].isoformat()}",
                                 adjudication=row.pk, outcome=row.outcome, reason=row.reason, correct_value=row.correct_value,
                                 amended=amended, supersedes_adjudication=current_adj.pk if current_adj else None)
                handoff.try_publish([change])
                messages.success(request, "Adjudication recorded." + (" (amended)" if amended else ""))
                return redirect(request.POST.get("next") or reverse("review:lead"))
    else:
        initial = {"outcome": Outcome.WRONG} if newest_wrong else {}
        if newest_wrong:
            initial.update(reason=newest_wrong.reason, reviewer_value=newest_wrong.reviewer_value)
        form = AdjudicationForm(initial=initial)

    return render(request, "review/lead/cell.html", {
        "key": key, "ticker": getattr(newest, "ticker", "") or getattr(current_adj, "ticker", ""),
        "statement": getattr(newest, "statement", ""), "verdicts": verdicts, "adjudications": adjudications,
        "live": sorted(live.values(), key=lambda v: v.reviewer.get_username()), "state": state, "final_outcome": final_outcome,
        "current_adj": current_adj, "served_value": getattr(newest, "served_value", None),
        "pipeline_verdict": getattr(newest, "pipeline_verdict", ""), "form": form,
        "next": request.GET.get("next", ""),
        "company_url": _safe_reverse("review:company", key[0]),
    })


def _safe_reverse(name, *args):
    try:
        return reverse(name, args=args)
    except Exception:  # the company page belongs to another module; the lead page must not break without it
        return ""


# ---- additions / proposals / mapping reviews ---------------------------------------------------------------------------
def _chain(model, target):
    """Every row of the target's append-only edit chain, oldest first (rows it superseded, transitively)."""
    rows = [target]
    seen = {target.pk}
    current = target
    while current.supersedes_id and current.supersedes_id not in seen:
        current = model.objects.get(pk=current.supersedes_id)
        seen.add(current.pk)
        rows.append(current)
    return list(reversed(rows))


@lead_required
def item(request, target_type, target_id):
    model = DECISION_TARGETS.get(target_type)
    if model is None:
        raise Http404
    target = get_object_or_404(model.objects.select_related("reviewer"), pk=target_id)
    chain = _chain(model, target)
    newer = model.objects.filter(supersedes=target).first()
    decisions = list(LeadDecision.objects.filter(target_type=target_type, target_id__in=[r.pk for r in chain])
                     .select_related("lead").order_by("created_at", "id"))
    group_rows = []
    if model is Addition:
        group_rows = [a for a in outcomes.current_rows(Addition.objects.filter(group=target.group)) if a.pk != target.pk]

    if request.method == "POST":
        if newer is not None:
            messages.error(request, "This row was revised by its reviewer; decide on the newest version.")
            return redirect(_item_url(target_type, newer.pk))
        form = LeadDecisionForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            note = data.get("note", "").strip()
            decision = data["decision"]
            if decision == LeadDecision.Decision.CONFIRMED_CORRECTED:
                if model is Addition and data.get("corrected_value") is None:
                    form.add_error("corrected_value", "Give the corrected value (full units).")
                if model is not Addition and not data.get("corrected_target", "").strip():
                    form.add_error("corrected_target", "Give the corrected data point or field name.")
                if not note:
                    form.add_error("note", "Amending needs a note.")
            elif decision == LeadDecision.Decision.REJECTED and not note:
                form.add_error("note", "Say why it is rejected.")
            if not form.errors:
                corrected = decision == LeadDecision.Decision.CONFIRMED_CORRECTED
                with transaction.atomic():
                    row = LeadDecision.objects.create(
                        target_type=target_type, target_id=target.pk, company_id=target.company_id, lead=request.user,
                        decision=decision, corrected_value=data.get("corrected_value") if corrected else None,
                        corrected_target=data.get("corrected_target", "").strip() if corrected else "", note=note)
                    change = handoff.record_lead_decision(row, target)
                    audit.record(request, "lead.decide", target_type, target.pk, decision=row.decision, decision_id=row.pk,
                                 corrected_value=row.corrected_value, corrected_target=row.corrected_target,
                                 previous_decision=decisions[-1].pk if decisions else None)
                handoff.try_publish([change])
                messages.success(request, f"Decision recorded: {row.get_decision_display()}.")
                return redirect(request.POST.get("next") or reverse("review:lead"))
    else:
        form = LeadDecisionForm()

    return render(request, "review/lead/item.html", {
        "target_type": target_type, "type_label": LeadDecision.Target(target_type).label, "target": target, "chain": chain,
        "newer": newer, "decisions": decisions, "current_decision": decisions[-1] if decisions else None, "form": form,
        "group_rows": group_rows, "next": request.GET.get("next", ""),
        "thread": views_quality.item_thread_context(request, target_type, target),
    })


# ---- company sign-off ---------------------------------------------------------------------------------------------------
def _desk_company_ids():
    ids = set(CompanyAssignment.objects.filter(active=True).values_list("company_id", flat=True))
    ids |= set(Verdict.objects.values_list("company_id", flat=True).distinct())
    ids |= set(CompanySignoff.objects.values_list("company_id", flat=True).distinct())
    return ids


@lead_required
def signoffs(request):
    ids = _desk_company_ids()
    error = None
    served = {}
    try:
        served = {int(r["company_id"]): r for r in Warehouse().served_companies(company_ids=ids)}
    except WarehouseUnavailable as exc:
        error = str(exc)
    progress = outcomes.company_progress(ids, {cid: r["served_cells"] for cid, r in served.items()}, _expected_reviews(ids))
    latest = {}
    for s in CompanySignoff.objects.filter(company_id__in=ids).select_related("lead").order_by("created_at", "id"):
        latest[s.company_id] = s
    tickers = dict(CompanyAssignment.objects.filter(company_id__in=ids).values_list("company_id", "ticker"))
    tickers.update({v.company_id: v.ticker for v in Verdict.objects.filter(company_id__in=ids).only("company_id", "ticker") if v.ticker})
    rows = []
    for cid in ids:
        p = progress[cid]
        rows.append({
            "company_id": cid, "ticker": (served.get(cid) or {}).get("ticker") or tickers.get(cid, ""),
            "name": (served.get(cid) or {}).get("company_name", ""), "progress": p, "signoff": latest.get(cid),
            "status": outcomes.status_label(p, latest.get(cid) is not None),
        })
    rows.sort(key=lambda r: (r["status"] != "done", r["ticker"] or "~", r["company_id"]))
    return render(request, "review/lead/signoffs.html", {"rows": rows, "error": error})


def _signoff_state(company_id):
    wh = Warehouse()
    overview = wh.company_overview(company_id)  # one round trip
    company_row = overview["company"]
    if company_row is None:
        raise Http404("Company not found")
    cells = [c for c in overview["cells"] if c["display"] == "SHOWN_VALUE"]
    expected = _expected_reviews([company_id]).get(company_id, 1)
    states = outcomes.company_cell_states(company_id, cells, expected)
    by_state = defaultdict(list)
    for c in cells:
        key = (int(c["company_id"]), c["data_point"], c["grain"], c["period_end"])
        by_state[states[key][0]].append({**c, "key": key, "url": _cell_url(key)})
    additions, add_decided = outcomes.open_additions(company_id)
    proposals, prop_decided = outcomes.open_proposals(company_id)
    wrong_maps = [r for r in outcomes.current_mapping_reviews(company_id) if r.outcome == Outcome.WRONG]
    map_decided = outcomes.latest_decisions(LeadDecision.Target.MAPPING_REVIEW, [r.id for r in wrong_maps])
    open_items = (
        [("addition", a, _item_url("addition", a.pk)) for a in additions if a.id not in add_decided]
        + [("proposal", p, _item_url("proposal", p.pk)) for p in proposals if p.id not in prop_decided]
        + [("mapping_review", r, _item_url("mapping_review", r.pk)) for r in wrong_maps if r.id not in map_decided]
    )
    # Verdicts recorded on a value we no longer serve do not count (cell is back to unreviewed).
    stale = 0
    for c in by_state[outcomes.UNREVIEWED]:
        if Verdict.objects.filter(company_id=company_id, data_point=c["data_point"], grain=c["grain"], period_end=c["period_end"]).exists():
            stale += 1
    complete = bool(cells) and len(by_state[outcomes.FINAL]) == len(cells) and not open_items
    return {
        "company": company_row, "cells": cells, "states": states, "by_state": by_state, "open_items": open_items,
        "stale": stale, "complete": complete, "expected_reviews": expected,
        "wrong": sum(1 for s in states.values() if s[0] == outcomes.FINAL and s[1] == Outcome.WRONG),
        "additions": len(additions), "sha": population_sha(cells) if cells else "",
    }


@lead_required
def signoff(request, company_id):
    try:
        st = _signoff_state(company_id)
    except WarehouseUnavailable as exc:
        return render(request, "review/warehouse_error.html", {"error": str(exc)}, status=503)
    history = list(CompanySignoff.objects.filter(company_id=company_id).select_related("lead").order_by("-created_at", "-id"))
    if request.method == "POST":
        if not st["complete"]:
            messages.error(request, "Cannot sign off: the company still has outstanding items (listed below).")
        else:
            company_row = st["company"]
            with transaction.atomic():
                row = CompanySignoff.objects.create(
                    company_id=company_id, ticker=company_row.get("ticker") or "", lead=request.user,
                    served_cells=len(st["cells"]), reviewed_cells=len(st["by_state"][outcomes.FINAL]), wrong_cells=st["wrong"],
                    additions=st["additions"], population_sha=st["sha"], note=request.POST.get("note", "")[:2000])
                audit.record(request, "company.signoff", "company", company_id, signoff=row.pk, sha=row.population_sha,
                             served=row.served_cells, wrong=row.wrong_cells)
            messages.success(request, "Company signed off.")
            return redirect("review:company_signoff", company_id)
    rate = stats.rate_summary(st["wrong"], sum(1 for s in st["states"].values() if s[0] == outcomes.FINAL and s[1] in (Outcome.CORRECT, Outcome.WRONG)))
    return render(request, "review/lead/signoff.html", {
        **st, "history": history, "rate": rate,
        "current_signoff_valid": bool(history) and history[0].population_sha == st["sha"],
        "unreviewed": st["by_state"][outcomes.UNREVIEWED], "in_review": st["by_state"][outcomes.IN_REVIEW],
        "needs_lead": st["by_state"][outcomes.NEEDS_LEAD],
        "counts": {k: len(v) for k, v in st["by_state"].items()},
    })


# ---- dashboards ---------------------------------------------------------------------------------------------------------
class _Cell:
    __slots__ = ("key", "state", "outcome", "sample", "reason", "live")

    def __init__(self, key, state, outcome, sample, reason, live):
        self.key, self.state, self.outcome, self.sample, self.reason, self.live = key, state, outcome, sample, reason, live


def _rate(cells):
    """Measured error rate over final Correct/Wrong cells (Unsure and Can't verify are not a measurement)."""
    measured = [c for c in cells if c.state == outcomes.FINAL and c.outcome in (Outcome.CORRECT, Outcome.WRONG)]
    return stats.rate_summary(sum(1 for c in measured if c.outcome == Outcome.WRONG), len(measured))


def dashboard_cells(company_id=None, statement=None, batch=None):
    qs = Verdict.objects.select_related("reviewer")
    adj_qs = Adjudication.objects.all()
    if company_id is not None:
        qs, adj_qs = qs.filter(company_id=company_id), adj_qs.filter(company_id=company_id)
    if statement:
        qs, adj_qs = qs.filter(statement=statement), adj_qs.filter(statement=statement)
    keys = double_keys = None
    if batch is not None:
        keys = set(batch.cells.values_list("company_id", "data_point", "grain", "period_end"))
        double_keys = set(batch.cells.filter(double_review=True).values_list("company_id", "data_point", "grain", "period_end"))
        qs = qs.filter(company_id__in={k[0] for k in keys})
    verdicts = [v for v in qs if keys is None or v.key in keys]
    # flagged reviewers (needs calibration) and answers to gold cells never enter the measured error rate
    by_key = outcomes.latest_by_reviewer(models_quality.measurable_verdicts(verdicts))
    adjudications = outcomes.latest_adjudications(adj_qs)
    expected = _expected_reviews({k[0] for k in by_key})
    cells = []
    for key, reviews in by_key.items():
        need = 2 if double_keys and key in double_keys else expected.get(key[0], 1)
        adj = adjudications.get(key)
        state, outcome, live = outcomes.cell_state(reviews, adj, need)
        sample = max(reviews.values(), key=lambda v: (v.created_at, v.id))
        reason = (adj.reason if adj else "") or (sample.reason if outcome == Outcome.WRONG else "")
        cells.append(_Cell(key, state, outcome, sample, reason, live))
    return cells, verdicts


def _grouped(cells, fn):
    groups = defaultdict(list)
    for c in cells:
        groups[fn(c)].append(c)
    return [{"name": name, "cells": len(group), "rate": _rate(group)} for name, group in sorted(groups.items(), key=lambda kv: str(kv[0]))]


def _throughput(verdicts, since):
    """Rows: date, then per reviewer the number of verdict rows recorded that day (revisions count as work)."""
    counts = defaultdict(Counter)
    names = set()
    for v in verdicts:
        day = timezone.localtime(v.created_at).date()
        if day >= since:
            name = v.reviewer.get_username()
            counts[day][name] += 1
            names.add(name)
    names = sorted(names)
    rows = [{"day": d, "counts": [counts[d][n] for n in names], "total": sum(counts[d].values())} for d in sorted(counts, reverse=True)]
    totals = Counter()
    for c in counts.values():
        totals.update(c)
    active_days = Counter()
    for c in counts.values():
        for n in c:
            active_days[n] += 1
    per_reviewer = [{"name": n, "verdicts": totals[n], "days": active_days[n],
                     "per_day": (Decimal(totals[n]) / Decimal(active_days[n])).quantize(Decimal("0.1")) if active_days[n] else None}
                    for n in names]
    return names, rows, per_reviewer


def _agreement(cells):
    pairs = []
    by_pair = defaultdict(list)
    for c in cells:
        live = sorted(c.live.values(), key=lambda v: v.reviewer_id)
        if len(live) >= 2:
            a, b = live[0], live[1]
            pairs.append((a.outcome, b.outcome))
            by_pair[(a.reviewer.get_username(), b.reviewer.get_username())].append((a.outcome, b.outcome))

    def summary(p):
        n, observed, kappa = stats.cohen_kappa(p)
        return {"pairs": n, "observed_pct": stats.pct(observed), "kappa": kappa.quantize(Decimal("0.001")) if kappa is not None else None}

    return summary(pairs), [{"reviewers": f"{a} / {b}", **summary(p)} for (a, b), p in sorted(by_pair.items())]


def _confusion(cells):
    human = [o for o, _ in Outcome.choices] + ["pending"]
    pipeline = sorted({c.sample.pipeline_verdict or "NO_PROOF" for c in cells})
    table = {p: Counter() for p in pipeline}
    for c in cells:
        table[c.sample.pipeline_verdict or "NO_PROOF"][c.outcome if c.state == outcomes.FINAL else "pending"] += 1
    return ([OUTCOME_LABEL.get(h, "Pending (not final)") for h in human],
            [{"pipeline": p, "counts": [table[p][h] for h in human], "total": sum(table[p].values())} for p in pipeline])


def mapping_counts(company_id=None):
    reviews = outcomes.current_mapping_reviews(company_id)
    proposals, prop_decided = outcomes.open_proposals(company_id)
    additions, add_decided = outcomes.open_additions(company_id)
    wrong = [r for r in reviews if r.outcome == Outcome.WRONG]
    rev_decided = outcomes.latest_decisions(LeadDecision.Target.MAPPING_REVIEW, [r.id for r in wrong])

    def status(rows, decided):
        c = Counter(decided[r.id].decision if r.id in decided else "open" for r in rows)
        return {"total": len(rows), "open": c["open"], "confirmed": c["confirmed"], "corrected": c["confirmed_corrected"], "rejected": c["rejected"]}

    by_kind = defaultdict(list)
    for p in proposals:
        by_kind[p.get_kind_display()].append(p)
    return {
        "reviewed_lines": len({(r.accession, r.report, r.line, r.tag) for r in reviews}),
        "reviews": {OUTCOME_LABEL.get(k, k): n for k, n in Counter(r.outcome for r in reviews).items()},
        "wrong_mappings": status(wrong, rev_decided),
        "proposals": status(proposals, prop_decided),
        "proposals_by_kind": [(k, status(v, prop_decided)) for k, v in sorted(by_kind.items())],
        "additions": status(additions, add_decided),
    }


def _fsn_tag_map_counts(company_id):
    """The company's own tag-map decisions (mapped / excluded ...) from the warehouse; None when unavailable."""
    try:
        rows = Warehouse().company_tag_map(company_id)
    except WarehouseUnavailable:
        return None
    return sorted(Counter(r["decision"] or "undecided" for r in rows).items())


@lead_required
def dashboard(request):
    company_param = request.GET.get("company", "").strip()
    statement = request.GET.get("statement", "").strip()
    batch_id = request.GET.get("batch", "").strip()
    days = request.GET.get("days", "30")
    days = int(days) if days.isdigit() and 0 < int(days) <= 365 else 30
    company_id = int(company_param) if company_param.isdigit() else None
    if company_param and company_id is None:
        hit = (Verdict.objects.filter(ticker__iexact=company_param).values_list("company_id", flat=True).first()
               or CompanyAssignment.objects.filter(ticker__iexact=company_param).values_list("company_id", flat=True).first())
        company_id = hit if hit is not None else -1
    batch = get_object_or_404(ReviewBatch, pk=batch_id) if batch_id.isdigit() else None

    cells, verdicts = dashboard_cells(company_id, statement or None, batch)
    measured_n = _rate(cells)["n"]
    wrong_cells = [c for c in cells if c.state == outcomes.FINAL and c.outcome == Outcome.WRONG]
    reason_counts = Counter(c.reason or "unspecified" for c in wrong_cells)
    by_reason = [{"name": REASON_LABEL.get(r, r), "errors": n, **stats.rate_summary(n, measured_n)} for r, n in reason_counts.most_common()]
    since = timezone.localdate() - timedelta(days=days - 1)
    names, throughput_rows, per_reviewer = _throughput(verdicts, since)
    agreement, agreement_pairs = _agreement(cells)
    human_labels, confusion_rows = _confusion(cells)
    audit.record(request, "dashboard.view", "desk", company_id or "", statement=statement, batch=batch.pk if batch else None)
    return render(request, "review/dashboard/index.html", {
        "quality": models_quality.dashboard_summary(),
        "overall": _rate(cells), "state_counts": Counter(c.state for c in cells), "cells_total": len(cells),
        "by_company": _grouped(cells, lambda c: c.sample.ticker or str(c.key[0])),
        "by_statement": _grouped(cells, lambda c: STATEMENT_SHORT.get(c.sample.statement, c.sample.statement or "?")),
        "by_reason": by_reason,
        "throughput_names": names, "throughput_rows": throughput_rows, "per_reviewer": per_reviewer, "days": days,
        "agreement": agreement, "agreement_pairs": agreement_pairs,
        "human_labels": human_labels, "confusion_rows": confusion_rows,
        "mapping": mapping_counts(company_id), "fsn_map": _fsn_tag_map_counts(company_id) if company_id and company_id > 0 else None,
        "params": {"company": company_param, "statement": statement, "batch": batch_id, "days": days},
        "statements": [("income_statement", "Income statement"), ("balance_sheet", "Balance sheet"), ("cash_flow", "Cash flow")],
        "batches": ReviewBatch.objects.all()[:50], "batch": batch,
    })
