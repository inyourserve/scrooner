"""Lead queue, adjudication, sign-off, dashboard and exports of the Reviewer Desk (review/views_lead.py, review/export.py)."""
import csv
import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from review import export
from review.models import (Addition, Adjudication, AppendOnlyError, CompanySignoff, DeskAuditEvent, LeadDecision,
                           MappingProposal, Outcome, Verdict)
from review.roles import ADMIN, LEAD, REVIEWER
from review.warehouse import population_sha

PE = date(2024, 12, 31)
CIK_LOOKUP = "review.export.cik_lookup"


def _user(name, role):
    user = get_user_model().objects.create_user(name, password="safe-test-password")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def reviewer(db):
    return _user("rev-a", REVIEWER)


@pytest.fixture
def reviewer_b(db):
    return _user("rev-b", REVIEWER)


@pytest.fixture
def lead(db):
    return _user("lead-1", LEAD)


def _verdict(user, outcome, data_point="revenue", reason="", value=None, served=Decimal("100"), company_id=7, ticker="ACME"):
    return Verdict.objects.create(company_id=company_id, ticker=ticker, data_point=data_point, statement="income_statement", grain="FY",
                                  period_end=PE, reviewer=user, outcome=outcome, reason=reason, reviewer_value=value,
                                  served_value=served, accession="0000000007-25-000001", pipeline_verdict="AGREE")


def _addition(user):
    return Addition.objects.create(kind=Addition.Kind.NEW_LINE, company_id=7, ticker="ACME", label="Deferred revenue, =cmd",
                                   statement="balance_sheet", grain="I", period_end=PE, value_as_printed=Decimal("12.5"),
                                   scale=Decimal("1000000"), accession="0000000007-25-000001", location="p. 44", reviewer=user)


def _proposal(user):
    return MappingProposal.objects.create(company_id=7, ticker="ACME", accession="0000000007-25-000001", stmt="IS", report=4, line=9,
                                          tag="acme:OtherIncomeNet", plabel="Other income, net", kind=MappingProposal.Kind.NEW_FIELD,
                                          new_field_name="other_income", definition="Non-operating other income", statement="income_statement",
                                          unit="USD", reviewer=user)


LEAD_GET_PAGES = [
    ("review:lead", []),
    ("review:lead_companies", []),
    ("review:dashboard", []),
    ("review:adjudicate", [7, "revenue", "FY", PE.isoformat()]),
    ("review:lead_item", ["addition", 1]),
]
EXPORTS = ["review:export_wrong", "review:export_additions", "review:export_proposals"]


# ---- permissions ----------------------------------------------------------------------------------------------------
@pytest.mark.django_db
@pytest.mark.parametrize("name,args", LEAD_GET_PAGES + [(e, []) for e in EXPORTS])
def test_reviewer_gets_403_on_lead_pages_and_exports(client, reviewer, name, args):
    client.force_login(reviewer)
    assert client.get(reverse(name, args=args)).status_code == 403


@pytest.mark.django_db
def test_reviewer_cannot_post_adjudication_decision_or_signoff(client, reviewer):
    target = _addition(reviewer)
    client.force_login(reviewer)
    assert client.post(reverse("review:adjudicate", args=[7, "revenue", "FY", PE.isoformat()]), {"outcome": "correct"}).status_code == 403
    assert client.post(reverse("review:lead_item", args=["addition", target.pk]), {"decision": "confirmed"}).status_code == 403
    assert client.post(reverse("review:company_signoff", args=[7]), {"note": "x"}).status_code == 403
    assert not Adjudication.objects.exists() and not LeadDecision.objects.exists() and not CompanySignoff.objects.exists()


@pytest.mark.django_db
def test_anonymous_is_sent_to_desk_login(client):
    response = client.get(reverse("review:lead"))
    assert response.status_code == 302 and response.url.startswith("/review/login/")


@pytest.mark.django_db
def test_lead_and_admin_can_open_lead_pages(client, lead, reviewer):
    _verdict(reviewer, Outcome.WRONG, reason="sign", value=Decimal("-100"))
    _addition(reviewer)
    admin = _user("admin-1", ADMIN)
    for user in (lead, admin):
        client.force_login(user)
        with patch("review.views_lead.served_companies", return_value=[]), patch("review.views_lead.Warehouse") as wh:
            wh.return_value.company_tag_map.return_value = []
            for name, args in LEAD_GET_PAGES:
                if name == "review:lead_item":
                    args = ["addition", Addition.objects.get().pk]
                assert client.get(reverse(name, args=args)).status_code == 200, name


# ---- queue ------------------------------------------------------------------------------------------------------------
@pytest.mark.django_db
def test_queue_lists_wrong_disagreement_and_proposals_and_filters(client, lead, reviewer, reviewer_b):
    _verdict(reviewer, Outcome.WRONG, reason="sign", value=Decimal("-100"))
    _verdict(reviewer, Outcome.CORRECT, data_point="cogs")
    _verdict(reviewer_b, Outcome.UNSURE, data_point="cogs")
    _verdict(reviewer, Outcome.CORRECT, data_point="sga")  # agreed, not in the queue
    _proposal(reviewer_b)
    client.force_login(lead)
    response = client.get(reverse("review:lead"))
    items = response.context["items"]
    assert sorted(i["type"] for i in items) == ["disagreement", "new_field", "wrong"]
    filtered = client.get(reverse("review:lead"), {"type": "wrong"}).context["items"]
    assert [i["type"] for i in filtered] == ["wrong"]
    by_reviewer = client.get(reverse("review:lead"), {"reviewer": reviewer_b.pk}).context["items"]
    assert sorted(i["type"] for i in by_reviewer) == ["disagreement", "new_field"]
    assert client.get(reverse("review:lead"), {"company": "OTHER"}).context["items"] == []
    assert client.get(reverse("review:lead"), {"age": "7"}).context["items"] == []


# ---- adjudication is append-only --------------------------------------------------------------------------------------
@pytest.mark.django_db
def test_adjudication_appends_and_keeps_history(client, lead, reviewer):
    v = _verdict(reviewer, Outcome.WRONG, reason="sign", value=Decimal("-100"))
    url = reverse("review:adjudicate", args=[7, "revenue", "FY", PE.isoformat()])
    client.force_login(lead)
    # confirm the reviewer's Wrong: no note needed
    assert client.post(url, {"outcome": "wrong", "reason": "sign", "reviewer_value": "-100"}).status_code == 302
    # amend without a note is refused, nothing written
    response = client.post(url, {"outcome": "wrong", "reason": "scale", "reviewer_value": "-100000"})
    assert response.status_code == 200 and "note" in response.context["form"].errors
    assert Adjudication.objects.count() == 1
    # amend with a note: a second row; the first stays untouched
    assert client.post(url, {"outcome": "wrong", "reason": "scale", "reviewer_value": "-100000", "note": "printed in thousands"}).status_code == 302
    rows = list(Adjudication.objects.order_by("id"))
    assert [(r.reason, r.correct_value) for r in rows] == [("sign", Decimal("-100")), ("scale", Decimal("-100000"))]
    assert rows[1].served_value == Decimal("100") and rows[1].accession == v.accession
    assert Verdict.objects.count() == 1
    with pytest.raises(AppendOnlyError):
        rows[0].delete()
    with pytest.raises(AppendOnlyError):
        Adjudication.objects.filter(pk=rows[0].pk).update(note="x")
    page = client.get(url)
    assert len(page.context["adjudications"]) == 2 and page.context["state"] == "final"
    assert DeskAuditEvent.objects.filter(action="lead.adjudicate").count() == 2
    assert client.get(reverse("review:lead")).context["items"] == []


@pytest.mark.django_db
def test_item_decision_appends_and_requires_notes(client, lead, reviewer):
    target = _addition(reviewer)
    url = reverse("review:lead_item", args=["addition", target.pk])
    client.force_login(lead)
    assert "note" in client.post(url, {"decision": "rejected"}).context["form"].errors
    bad = client.post(url, {"decision": "confirmed_corrected", "note": "scale"}).context["form"].errors
    assert "corrected_value" in bad
    assert client.post(url, {"decision": "confirmed"}).status_code == 302
    assert client.post(url, {"decision": "confirmed_corrected", "corrected_value": "12500", "note": "printed in thousands"}).status_code == 302
    decisions = list(LeadDecision.objects.order_by("id"))
    assert [d.decision for d in decisions] == ["confirmed", "confirmed_corrected"]
    assert decisions[1].corrected_value == Decimal("12500")
    assert len(client.get(url).context["decisions"]) == 2


# ---- sign-off ---------------------------------------------------------------------------------------------------------
def _served(value=Decimal("100")):
    return [{"company_id": 7, "data_point": "revenue", "grain": "FY", "period_end": PE, "display": "SHOWN_VALUE", "shown_value": value}]


def _patch_wh(cells):
    wh = patch("review.views_lead.Warehouse")
    mock = wh.start()
    company = {"company_id": 7, "ticker": "ACME", "company_name": "Acme Corp", "cik": "7"}
    mock.return_value.company.return_value = company
    mock.return_value.company_cells.return_value = cells
    mock.return_value.company_overview.return_value = {"company": company, "filings": [], "cells": cells}
    mock.return_value.session.return_value.__enter__.return_value = mock.return_value
    return wh


@pytest.mark.django_db
def test_signoff_blocked_until_complete_then_recorded(client, lead, reviewer):
    client.force_login(lead)
    url = reverse("review:company_signoff", args=[7])
    wh = _patch_wh(_served())
    try:
        assert client.get(url).context["complete"] is False
        client.post(url, {"note": "early"})
        assert not CompanySignoff.objects.exists()
        _verdict(reviewer, Outcome.CORRECT)
        assert client.get(url).context["complete"] is True
        assert client.post(url, {"note": "done"}).status_code == 302
    finally:
        wh.stop()
    s = CompanySignoff.objects.get()
    assert (s.served_cells, s.reviewed_cells, s.wrong_cells, s.ticker) == (1, 1, 0, "ACME")
    assert s.population_sha == population_sha(_served())
    assert DeskAuditEvent.objects.filter(action="company.signoff").exists()


@pytest.mark.django_db
def test_signoff_blocked_by_open_addition(client, lead, reviewer):
    _verdict(reviewer, Outcome.CORRECT)
    _addition(reviewer)
    client.force_login(lead)
    wh = _patch_wh(_served())
    try:
        assert client.get(reverse("review:company_signoff", args=[7])).context["complete"] is False
    finally:
        wh.stop()


# ---- dashboard --------------------------------------------------------------------------------------------------------
@pytest.mark.django_db
def test_dashboard_rates_agreement_and_confusion(client, lead, reviewer, reviewer_b):
    for dp in ("revenue", "cogs", "sga"):
        _verdict(reviewer, Outcome.CORRECT, data_point=dp)
    _verdict(reviewer_b, Outcome.CORRECT, data_point="revenue")
    _verdict(reviewer, Outcome.WRONG, data_point="capex", reason="sign", value=Decimal("1"))
    Adjudication.objects.create(company_id=7, ticker="ACME", data_point="capex", statement="income_statement", grain="FY", period_end=PE,
                                lead=lead, outcome=Outcome.WRONG, reason="sign", correct_value=Decimal("1"), served_value=Decimal("100"))
    client.force_login(lead)
    ctx = client.get(reverse("review:dashboard")).context
    assert (ctx["overall"]["errors"], ctx["overall"]["n"]) == (1, 4)
    assert ctx["overall"]["rate_pct"] == Decimal("25.00")
    assert isinstance(ctx["overall"]["cp_upper_pct"], Decimal) and ctx["overall"]["cp_upper_pct"] > Decimal("25")
    assert ctx["agreement"]["pairs"] == 1 and ctx["agreement"]["observed_pct"] == Decimal("100.00")
    assert [r["name"] for r in ctx["by_reason"]] == ["Sign"]
    row = next(r for r in ctx["confusion_rows"] if r["pipeline"] == "AGREE")
    assert row["total"] == 4
    assert sum(r["total"] for r in ctx["throughput_rows"]) == 5


# ---- exports ------------------------------------------------------------------------------------------------------------
def _csv(response):
    assert response["Content-Type"].startswith("text/csv")
    return list(csv.reader(io.StringIO(response.content.decode())))


@pytest.mark.django_db
def test_exports_columns_links_and_audit(client, lead, reviewer):
    _verdict(reviewer, Outcome.WRONG, reason="sign", value=Decimal("-100"))
    Adjudication.objects.create(company_id=7, ticker="ACME", data_point="revenue", statement="income_statement", grain="FY", period_end=PE,
                                lead=lead, outcome=Outcome.WRONG, reason="sign", correct_value=Decimal("-100.000000000001"),
                                served_value=Decimal("100"), accession="0000000007-25-000001")
    _addition(reviewer)
    _proposal(reviewer)
    client.force_login(lead)
    with patch(CIK_LOOKUP, return_value={7: "0000000007"}):
        wrong = _csv(client.get(reverse("review:export_wrong")))
        additions = _csv(client.get(reverse("review:export_additions")))
        proposals = _csv(client.get(reverse("review:export_proposals")))
    assert wrong[0] == export.WRONG_VALUES_COLUMNS and len(wrong) == 2
    row = dict(zip(wrong[0], wrong[1]))
    assert row["correct_value"] == "-100.000000000001" and row["reviewers"] == "rev-a"
    assert row["filing_index_url"] == "https://www.sec.gov/Archives/edgar/data/7/000000000725000001/0000000007-25-000001-index.htm"
    assert additions[0] == export.ADDITIONS_COLUMNS
    add = dict(zip(additions[0], additions[1]))
    assert add["value_full_units"] == "12500000.0" and add["lead_decision"] == "pending"
    assert add["label"].startswith("Deferred")
    assert proposals[0] == export.PROPOSALS_COLUMNS
    prop = dict(zip(proposals[0], proposals[1]))
    assert prop["proposed_target"] == "new: other_income" and prop["r_page_url"].endswith("/R4.htm")
    assert all(len(r) == len(h[0]) for h in (wrong, additions, proposals) for r in h)
    actions = set(DeskAuditEvent.objects.values_list("action", flat=True))
    assert {"export.wrong_values", "export.additions", "export.mapping_proposals"} <= actions


def test_csv_cells_neutralise_formulas_and_keep_decimals():
    assert export._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert export._cell(Decimal("-1.50")) == "-1.50"
    assert export._cell(None) == ""
