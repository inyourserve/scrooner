"""CSV exports of desk findings (lead / admin only). Every export writes a DeskAuditEvent.

Filing links are built from CIK + accession (warehouse.sec_links); the desk never fetches sec.gov. Money columns are
exact Decimal text, never float. Text cells that a spreadsheet would run as a formula are prefixed with a quote.
"""
import csv
from decimal import Decimal

from django.http import HttpResponse

from . import audit, outcomes
from .models import Adjudication, LeadDecision, Outcome, Verdict
from .roles import export_required
from .views_lead import cik_lookup
from .warehouse import sec_links

WRONG_VALUES_COLUMNS = [
    "ticker", "company_id", "cik", "statement", "data_point", "grain", "period_end", "served_value", "correct_value",
    "reason", "reviewers", "reviewer_values", "filing_location", "lead", "lead_note", "decided_at", "accession",
    "filing_index_url", "filing_viewer_url",
]
ADDITIONS_COLUMNS = [
    "ticker", "company_id", "cik", "kind", "label", "statement", "maps_to_data_point", "custom_field", "grain",
    "period_end", "value_as_printed", "scale", "value_full_units", "unit", "accession", "location", "xbrl_tag", "note",
    "reviewer", "created_at", "lead_decision", "lead_value_full_units", "lead", "lead_note", "decided_at",
    "filing_index_url",
]
PROPOSALS_COLUMNS = [
    "record_type", "ticker", "company_id", "cik", "accession", "stmt", "report", "line", "tag", "printed_label",
    "period", "our_decision", "our_data_point", "proposal_kind", "proposed_target", "new_field_definition",
    "statement", "unit", "note", "reviewer", "created_at", "lead_decision", "lead_target", "lead", "lead_note",
    "decided_at", "filing_index_url", "r_page_url",
]
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, bool):
        return "true" if value else "false"
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def csv_response(filename, header, rows):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    writer = csv.writer(response)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_cell(v) for v in row])
    return response


def _decision_cols(decision):
    if decision is None:
        return ["pending", "", "", "", ""]
    return [decision.decision, None, decision.lead.get_username(), decision.note, decision.created_at]


def wrong_value_rows(ciks):
    """Cells whose final outcome is Wrong: the newest adjudication per cell says Wrong."""
    latest = outcomes.latest_adjudications(Adjudication.objects.select_related("lead"))
    wrong = {key: adj for key, adj in latest.items() if adj.outcome == Outcome.WRONG}
    verdicts = outcomes.latest_by_reviewer(
        Verdict.objects.filter(company_id__in={k[0] for k in wrong}, outcome=Outcome.WRONG).select_related("reviewer"))
    rows = []
    for key, adj in sorted(wrong.items(), key=lambda kv: (kv[1].ticker, kv[0][1], kv[0][2], kv[0][3])):
        company_id, data_point, grain, period_end = key
        reviews = sorted(verdicts.get(key, {}).values(), key=lambda v: v.reviewer.get_username())
        cik = getattr(adj, "cik", "") or ciks.get(company_id)
        links = sec_links(cik, adj.accession)
        rows.append([
            adj.ticker, company_id, cik, adj.statement, data_point, grain, period_end, adj.served_value, adj.correct_value,
            adj.reason, "; ".join(v.reviewer.get_username() for v in reviews),
            "; ".join(format(v.reviewer_value, "f") for v in reviews if v.reviewer_value is not None),
            "; ".join(v.location_note for v in reviews if v.location_note), adj.lead.get_username(), adj.note,
            adj.created_at, adj.accession, links.get("index", ""), links.get("viewer", ""),
        ])
    return rows


def addition_rows(ciks):
    additions, decided = outcomes.open_additions()
    rows = []
    for a in sorted(additions, key=lambda a: (a.ticker, a.label, a.period_end, a.id)):
        d = decided.get(a.id)
        dec = _decision_cols(d)
        dec[1] = d.corrected_value if d is not None else None
        cik = a.cik or ciks.get(a.company_id)
        rows.append([
            a.ticker, a.company_id, cik, a.kind, a.label, a.statement, a.maps_to_data_point,
            a.custom_field.name if a.custom_field_id else "", a.grain, a.period_end, a.value_as_printed, a.scale, a.value,
            a.unit, a.accession, a.location, a.xbrl_tag, a.note, a.reviewer.get_username(), a.created_at,
            *dec, sec_links(cik, a.accession).get("index", ""),
        ])
    return rows


def proposal_rows(ciks):
    proposals, decided = outcomes.open_proposals()
    reviews = [r for r in outcomes.current_mapping_reviews() if r.outcome == Outcome.WRONG]
    review_decided = outcomes.latest_decisions(LeadDecision.Target.MAPPING_REVIEW, [r.id for r in reviews])
    rows = []
    for p in sorted(proposals, key=lambda p: (p.ticker, p.accession, p.report, p.line, p.id)):
        d = decided.get(p.id)
        dec = _decision_cols(d)
        dec[1] = d.corrected_target if d is not None else ""
        cik = p.cik or ciks.get(p.company_id)
        links = sec_links(cik, p.accession, f"R{p.report}.htm")
        rows.append([
            "proposal", p.ticker, p.company_id, cik, p.accession, p.stmt, p.report, p.line, p.tag, p.plabel, p.period,
            "", "", p.kind, p.target_label, p.definition, p.statement, p.unit, p.note, p.reviewer.get_username(),
            p.created_at, *dec, links.get("index", ""), links.get("r_page", ""),
        ])
    for r in sorted(reviews, key=lambda r: (r.ticker, r.accession, r.report, r.line, r.id)):
        d = review_decided.get(r.id)
        dec = _decision_cols(d)
        dec[1] = d.corrected_target if d is not None else ""
        cik = r.cik or ciks.get(r.company_id)
        links = sec_links(cik, r.accession, f"R{r.report}.htm")
        rows.append([
            "wrong_mapping", r.ticker, r.company_id, cik, r.accession, r.stmt, r.report, r.line, r.tag, r.plabel, r.period,
            r.our_decision, r.our_data_point, r.right_target_kind, r.right_data_point, "", "", "", r.note,
            r.reviewer.get_username(), r.created_at, *dec, links.get("index", ""), links.get("r_page", ""),
        ])
    return rows


def _export(request, filename, header, build):
    ciks = cik_lookup()
    rows = build(ciks)
    audit.record(request, f"export.{filename.removesuffix('.csv')}", "export", filename, rows=len(rows),
                 filing_links=bool(ciks))
    return csv_response(filename, header, rows)


@export_required
def wrong_values(request):
    return _export(request, "wrong_values.csv", WRONG_VALUES_COLUMNS, wrong_value_rows)


@export_required
def additions(request):
    return _export(request, "additions.csv", ADDITIONS_COLUMNS, addition_rows)


@export_required
def mapping_proposals(request):
    return _export(request, "mapping_proposals.csv", PROPOSALS_COLUMNS, proposal_rows)
