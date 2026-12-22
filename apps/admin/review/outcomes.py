"""Turn append-only desk rows into current state: per-cell outcome, lead queue, company progress, error rates.

Rules
* A reviewer's current verdict on a cell is their newest Verdict row for that cell key.
* A verdict is about the value served when it was recorded. If the served value has since changed, it no longer counts
  (the cell is back to unreviewed) when the caller passes the current served values.
* Final outcome: the newest Adjudication if any; else, when every reviewer agrees and nobody said Wrong, that outcome;
  a Wrong or a disagreement goes to the lead queue; fewer reviews than expected (blind double review) = in review.
"""
from collections import defaultdict

from .models import Adjudication, Addition, LeadDecision, MappingProposal, MappingReview, Outcome, Verdict

UNREVIEWED = "unreviewed"
IN_REVIEW = "in_review"
NEEDS_LEAD = "needs_lead"
FINAL = "final"


def latest_by_reviewer(verdicts):
    """{key: {reviewer_id: newest Verdict}}"""
    out = defaultdict(dict)
    for v in sorted(verdicts, key=lambda v: (v.created_at, v.id)):
        out[v.key][v.reviewer_id] = v
    return out


def latest_adjudications(adjudications):
    out = {}
    for a in sorted(adjudications, key=lambda a: (a.created_at, a.id)):
        out[a.key] = a
    return out


def cell_state(reviews, adjudication=None, expected_reviews=1, current_value=None, check_value=False):
    """reviews: {reviewer_id: Verdict}. Returns (state, final_outcome or None, live reviews)."""
    live = {
        rid: v for rid, v in reviews.items()
        if not check_value or v.served_value == current_value
    }
    if adjudication is not None and (not check_value or adjudication.served_value in (None, current_value)):
        return FINAL, adjudication.outcome, live
    if not live:
        return UNREVIEWED, None, live
    outcomes = {v.outcome for v in live.values()}
    if Outcome.WRONG in outcomes or len(outcomes) > 1:
        return NEEDS_LEAD, None, live
    if len(live) < expected_reviews:
        return IN_REVIEW, None, live
    return FINAL, outcomes.pop(), live


def company_cell_states(company_id, served_cells, expected_reviews=1):
    """served_cells: warehouse rows (display SHOWN_VALUE) with shown_value. Returns {key: (state, outcome, live)}."""
    verdicts = latest_by_reviewer(Verdict.objects.filter(company_id=company_id))
    adjudications = latest_adjudications(Adjudication.objects.filter(company_id=company_id))
    states = {}
    for cell in served_cells:
        key = (int(cell["company_id"]), cell["data_point"], cell["grain"], cell["period_end"])
        states[key] = cell_state(verdicts.get(key, {}), adjudications.get(key), expected_reviews,
                                 current_value=cell.get("shown_value"), check_value=True)
    return states


def latest_decisions(target_type, ids=None):
    qs = LeadDecision.objects.filter(target_type=target_type)
    if ids is not None:
        qs = qs.filter(target_id__in=list(ids))
    out = {}
    for d in qs.order_by("created_at", "id"):
        out[d.target_id] = d
    return out


def current_rows(rows):
    """Drop rows superseded by a newer row (append-only edit chains); keep the head of each chain."""
    rows = list(rows)
    superseded = {r.supersedes_id for r in rows if r.supersedes_id}
    return [r for r in rows if r.id not in superseded]


def open_additions(company_id=None):
    qs = Addition.objects.select_related("reviewer", "custom_field")
    if company_id is not None:
        qs = qs.filter(company_id=company_id)
    rows = current_rows(qs)
    decided = latest_decisions(LeadDecision.Target.ADDITION, [r.id for r in rows])
    return rows, decided


def open_proposals(company_id=None):
    qs = MappingProposal.objects.select_related("reviewer", "custom_field")
    if company_id is not None:
        qs = qs.filter(company_id=company_id)
    rows = current_rows(qs)
    decided = latest_decisions(LeadDecision.Target.PROPOSAL, [r.id for r in rows])
    return rows, decided


def current_mapping_reviews(company_id=None, reviewer=None, accession=None):
    qs = MappingReview.objects.select_related("reviewer")
    if company_id is not None:
        qs = qs.filter(company_id=company_id)
    if reviewer is not None:
        qs = qs.filter(reviewer=reviewer)
    if accession is not None:
        qs = qs.filter(accession=accession)
    newest = {}
    for r in qs.order_by("created_at", "id"):
        newest[(r.reviewer_id, r.accession, r.report, r.line, r.tag)] = r
    return list(newest.values())


def lead_queue():
    """Everything waiting for a lead: cell verdicts (Wrong or disagreement), additions, proposals, Wrong mapping reviews."""
    verdicts = latest_by_reviewer(Verdict.objects.select_related("reviewer").all())
    adjudications = latest_adjudications(Adjudication.objects.all())
    cells = []
    for key, reviews in verdicts.items():
        state, _outcome, live = cell_state(reviews, adjudications.get(key))
        if state == NEEDS_LEAD:
            sample = next(iter(live.values()))
            cells.append({"key": key, "ticker": sample.ticker, "statement": sample.statement, "reviews": list(live.values()),
                          "disagreement": len({v.outcome for v in live.values()}) > 1})
    cells.sort(key=lambda c: (c["ticker"], c["key"][1], c["key"][3]))

    additions, add_decided = open_additions()
    proposals, prop_decided = open_proposals()
    reviews = [r for r in current_mapping_reviews() if r.outcome == Outcome.WRONG]
    review_decided = latest_decisions(LeadDecision.Target.MAPPING_REVIEW, [r.id for r in reviews])
    return {
        "cells": cells,
        "additions": [a for a in additions if a.id not in add_decided],
        "proposals": [p for p in proposals if p.id not in prop_decided],
        "mapping_reviews": [r for r in reviews if r.id not in review_decided],
    }


def company_progress(company_ids, served_counts, expected_by_company=None):
    """Cheap list-page progress from desk rows only: {company_id: {...}} (no per-cell value check)."""
    expected_by_company = expected_by_company or {}
    company_ids = list(company_ids)
    verdicts = latest_by_reviewer(Verdict.objects.filter(company_id__in=company_ids))
    adjudications = latest_adjudications(Adjudication.objects.filter(company_id__in=company_ids))
    out = {cid: {"reviewed": 0, "final": 0, "wrong": 0, "needs_lead": 0, "additions": 0, "proposals": 0} for cid in company_ids}
    for key in set(verdicts) | set(adjudications):
        cid = key[0]
        state, outcome, _ = cell_state(verdicts.get(key, {}), adjudications.get(key), expected_by_company.get(cid, 1))
        bucket = out[cid]
        if state != UNREVIEWED:
            bucket["reviewed"] += 1
        if state == FINAL:
            bucket["final"] += 1
            if outcome == Outcome.WRONG:
                bucket["wrong"] += 1
        if state == NEEDS_LEAD:
            bucket["needs_lead"] += 1
    for row in current_rows(Addition.objects.filter(company_id__in=company_ids)):
        out[row.company_id]["additions"] += 1
    for row in current_rows(MappingProposal.objects.filter(company_id__in=company_ids)):
        out[row.company_id]["proposals"] += 1
    for cid, bucket in out.items():
        served = served_counts.get(cid, 0)
        bucket["served"] = served
        bucket["reviewed"] = min(bucket["reviewed"], served) if served else bucket["reviewed"]
        bucket["pct"] = int(bucket["reviewed"] * 100 / served) if served else 0
    return out


def status_label(progress, signed_off):
    if signed_off:
        return "signed_off"
    if progress["reviewed"] == 0 and not progress["additions"] and not progress["proposals"]:
        return "not_started"
    if progress["served"] and progress["final"] >= progress["served"] and progress["needs_lead"] == 0:
        return "done"
    return "in_progress"


# ---- progress buckets: one source for the company page, the path-to-done grid and the sign-off counts --------------
CORRECT = "correct"
WRONG = "wrong"
FINAL_OTHER = "final_other"  # final, everyone agreed on Unsure / Can't verify
BUCKETS = (UNREVIEWED, IN_REVIEW, NEEDS_LEAD, CORRECT, WRONG, FINAL_OTHER)
BUCKET_LABELS = {UNREVIEWED: "Unreviewed", IN_REVIEW: "In review", NEEDS_LEAD: "Needs lead", CORRECT: "Correct",
                 WRONG: "Wrong", FINAL_OTHER: "Final: unsure / can't verify"}


def bucket_of(state):
    """(state, outcome, live) from cell_state -> one of BUCKETS. FINAL splits by outcome."""
    if state is None:
        return UNREVIEWED
    kind, outcome = state[0], state[1]
    if kind != FINAL:
        return kind
    if outcome == Outcome.CORRECT:
        return CORRECT
    if outcome == Outcome.WRONG:
        return WRONG
    return FINAL_OTHER


def bucket_counts(states):
    """{bucket: n} over company_cell_states output, every bucket present. Sums to the served count; CORRECT + WRONG +
    FINAL_OTHER = final cells, WRONG = confirmed wrong (the sign-off's wrong_cells)."""
    counts = dict.fromkeys(BUCKETS, 0)
    for state in states.values():
        counts[bucket_of(state)] += 1
    return counts


def progress_from_states(states):
    """The company progress numbers (company page and sign-off) from company_cell_states output."""
    b = bucket_counts(states)
    served = len(states)
    final = b[CORRECT] + b[WRONG] + b[FINAL_OTHER]
    return {"served": served, "reviewed": served - b[UNREVIEWED], "final": final, "needs_lead": b[NEEDS_LEAD],
            "in_review": b[IN_REVIEW], "wrong": b[WRONG], "unreviewed": b[UNREVIEWED], "buckets": b,
            "pct": int((served - b[UNREVIEWED]) * 100 / served) if served else 0}
