"""Quality wiring in the shared pages: cell thread on the cell page, dashboard exclusion and panel, lead item thread, nav."""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from review.models import Addition, Outcome, Verdict
from review.models_quality import CalibrationClearance, Comment

PE = date(2024, 12, 31)


def _user(name, role):
    user = get_user_model().objects.create_user(name, password="safe-test-password")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.mark.django_db
def test_dashboard_leaves_out_flagged_reviewers_until_cleared(client):
    from tests.test_review_quality import _answer_gold, _batch
    a, b, lead = _user("rev-a", "Reviewer"), _user("rev-b", "Reviewer"), _user("lead-1", "Lead reviewer")
    batch = _batch(lead)
    _answer_gold(a, lead, batch, hits=10, misses=10, company_base=7000)
    for reviewer, dp, outcome in ((a, "sga", Outcome.WRONG), (b, "rnd", Outcome.CORRECT)):
        Verdict.objects.create(company_id=1, ticker="ACME", data_point=dp, statement="income_statement", grain="FY", period_end=PE,
                               reviewer=reviewer, outcome=outcome, reason="other" if outcome == Outcome.WRONG else "",
                               reviewer_value=Decimal(1) if outcome == Outcome.WRONG else None, served_value=Decimal(5))
    client.force_login(lead)
    ctx = client.get(reverse("review:dashboard")).context
    assert (ctx["overall"]["errors"], ctx["overall"]["n"]) == (0, 1)
    assert [r["user"].pk for r in ctx["quality"]["flagged"]] == [a.pk]
    assert "Reviewer calibration" in client.get(reverse("review:dashboard")).content.decode()
    CalibrationClearance.objects.create(reviewer=a, lead=lead, note="ok")
    ctx = client.get(reverse("review:dashboard")).context
    assert ctx["overall"]["n"] == 1  # a's Wrong is now pending the lead (needs_lead), still not a final measurement
    assert ctx["state_counts"]["needs_lead"] == 1


@pytest.mark.django_db
def test_cell_page_shows_the_thread_and_lead_item_page_too(client):
    from tests.test_review_quality import _fake_cell_page
    a, lead = _user("rev-a", "Reviewer"), _user("lead-1", "Lead reviewer")
    client.force_login(a)
    client.post(reverse("review:comments_cell", args=[3, "revenue", "FY", PE.isoformat()]), {"body": "R4 shows 12,500"})
    with patch("review.views._wh") as wh:
        wh.return_value = MagicMock(cell_page=MagicMock(side_effect=_fake_cell_page))
        html = client.get(reverse("review:cell", args=[3, "revenue", "FY", PE.isoformat()])).content.decode()
    assert "R4 shows 12,500" in html and 'id="comments"' in html
    item = Addition.objects.create(kind=Addition.Kind.NEW_LINE, company_id=3, ticker="AAPL", label="Restricted cash", statement="balance_sheet",
                                   grain="I", period_end=PE, value_as_printed=Decimal("12.5"), scale=Decimal(1000), accession="0000320193-24-000123",
                                   location="R4", reviewer=a)
    Comment.objects.create(target_type="addition", thread=f"addition|{item.pk}", company_id=3, target_id=item.pk, author=a, body="see note 7")
    client.force_login(lead)
    html = client.get(reverse("review:lead_item", args=["addition", item.pk])).content.decode()
    assert "see note 7" in html and 'href="/review/quality/"' in html
