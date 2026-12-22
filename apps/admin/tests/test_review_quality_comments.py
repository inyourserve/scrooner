"""Comment threads: permissions, blind rule, mentions, append-only, audit."""
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.urls import reverse

from review.models import (Addition, Adjudication, AppendOnlyError, BatchAssignment, BatchCell, CompanyAssignment,
                           DeskAuditEvent, Outcome, ReviewBatch)
from review.models_quality import Comment

PE = date(2024, 12, 31)
ARGS = [3, "revenue", "FY", PE.isoformat()]


def _user(name, role):
    user = get_user_model().objects.create_user(name, email=f"{name}@example.com", password="safe-test-password")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def people(db):
    return _user("rev-a", "Reviewer"), _user("rev-b", "Reviewer"), _user("rev-c", "Reviewer"), _user("lead-1", "Lead reviewer")


def _post(client, user, body, url=None):
    client.force_login(user)
    return client.post(url or reverse("review:comments_cell", args=ARGS), {"body": body})


def _thread(client, user, url=None):
    client.force_login(user)
    response = client.get((url or reverse("review:comments_cell", args=ARGS)) + "?format=json")
    assert response.status_code == 200
    return [c["body"] for c in response.json()["comments"]]


def _blind_double_review(lead, a, b):
    batch = ReviewBatch.objects.create(name="b", seed="s", sample_size=1, double_share=Decimal("1"), created_by=lead)
    cell = BatchCell.objects.create(batch=batch, company_id=3, ticker="AAPL", data_point="revenue", statement="income_statement",
                                    grain="FY", period_end=PE, served_value=Decimal("1"), stratum="x", double_review=True, position=0)
    BatchAssignment.objects.create(cell=cell, reviewer=a)
    BatchAssignment.objects.create(cell=cell, reviewer=b)
    return cell


@pytest.mark.django_db
def test_open_cell_thread_is_shared_audited_and_mentions_email(client, people):
    a, b, _c, lead = people
    assert _post(client, a, "Is this the restated figure? @rev-b @lead-1 @nobody").status_code == 302
    comment = Comment.objects.get()
    assert set(comment.mentions) == {b.pk, lead.pk}
    assert sorted(m.to[0] for m in mail.outbox) == ["lead-1@example.com", "rev-b@example.com"]
    assert "restated figure" in mail.outbox[0].body and "/review/comments/cell/3/revenue/FY/2024-12-31/" in mail.outbox[0].body
    event = DeskAuditEvent.objects.get(action="comment.add")
    assert event.actor_id == a.pk and event.detail["comment"] == comment.pk
    assert _thread(client, b) == ["Is this the restated figure? @rev-b @lead-1 @nobody"]
    page = client.get(reverse("review:comments_cell", args=ARGS))
    assert "restated figure" in page.content.decode()


@pytest.mark.django_db
def test_blind_rule_hides_other_reviewers_comments_until_adjudication(client, people):
    a, b, _c, lead = people
    _blind_double_review(lead, a, b)
    _post(client, a, "A thinks scale is off @rev-b")
    _post(client, lead, "Lead: check the 10-K/A")
    _post(client, b, "B thinks it matches")
    assert mail.outbox == []  # rev-b may not see A's comment, so is not told about it
    assert DeskAuditEvent.objects.filter(action="comment.add").order_by("id").first().detail["mentions_withheld"] == [b.pk]
    assert _thread(client, a) == ["A thinks scale is off @rev-b", "Lead: check the 10-K/A"]
    assert _thread(client, b) == ["Lead: check the 10-K/A", "B thinks it matches"]
    html = client.get(reverse("review:comments_cell", args=ARGS)).content.decode()
    assert "scale is off" not in html
    assert len(_thread(client, lead)) == 3
    Adjudication.objects.create(company_id=3, ticker="AAPL", data_point="revenue", statement="income_statement", grain="FY", period_end=PE,
                                lead=lead, outcome=Outcome.CORRECT, served_value=Decimal("1"))
    assert len(_thread(client, b)) == 3 and len(_thread(client, a)) == 3


@pytest.mark.django_db
def test_company_level_double_review_is_blind_too(client, people):
    a, b, _c, lead = people
    for r in (a, b):
        CompanyAssignment.objects.create(company_id=3, ticker="AAPL", reviewer=r, assigned_by=lead)
    _post(client, a, "mine")
    assert _thread(client, b) == []
    CompanyAssignment.objects.filter(reviewer=b).update(active=False)
    assert _thread(client, b) == ["mine"]


def _addition(reviewer):
    return Addition.objects.create(kind=Addition.Kind.NEW_LINE, company_id=3, ticker="AAPL", label="Restricted cash",
                                   statement="balance_sheet", grain="I", period_end=PE, value_as_printed=Decimal("12.5"), scale=Decimal(1000),
                                   accession="0000320193-24-000123", location="R4 line 7", reviewer=reviewer)


@pytest.mark.django_db
def test_item_thread_is_for_its_reviewer_and_leads_only(client, people):
    a, b, c, lead = people
    item = _addition(a)
    url = reverse("review:comments_item", args=["addition", item.pk])
    assert _post(client, lead, "Which page? @rev-a @rev-c", url).status_code == 302
    assert [m.to[0] for m in mail.outbox] == ["rev-a@example.com"]  # rev-c cannot see this item
    assert _post(client, a, "Page 54, note 7", url).status_code == 302
    assert _thread(client, a, url) == ["Which page? @rev-a @rev-c", "Page 54, note 7"]
    assert len(_thread(client, lead, url)) == 2
    client.force_login(b)
    assert client.get(url).status_code == 404
    assert client.post(url, {"body": "sneaky"}).status_code == 404
    assert client.get(reverse("review:comments_item", args=["nonsense", item.pk])).status_code == 404
    assert Comment.objects.count() == 2


@pytest.mark.django_db
def test_comments_are_append_only_and_need_a_body(client, people):
    a, *_rest = people
    _post(client, a, "first")
    comment = Comment.objects.get()
    comment.body = "edited"
    with pytest.raises(AppendOnlyError):
        comment.save()
    with pytest.raises(AppendOnlyError):
        Comment.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        Comment.objects.update(body="x")
    with pytest.raises(AppendOnlyError):
        comment.delete()
    assert _post(client, a, "   ").status_code == 200
    assert Comment.objects.count() == 1


@pytest.mark.django_db
def test_next_redirect_stays_on_this_site(client, people):
    a, *_rest = people
    client.force_login(a)
    url = reverse("review:comments_cell", args=ARGS)
    assert client.post(url, {"body": "x", "next": "https://evil.example/"}).url == url
    assert client.post(url, {"body": "y", "next": "/review/queue/"}).url == "/review/queue/"


@pytest.mark.django_db
def test_earlier_discussion_is_hidden_while_the_cell_is_an_unanswered_gold_cell(client, people):
    from review.models import Verdict
    from review.models_quality import GoldCell, place_gold
    a, _b, _c, lead = people
    _post(client, lead, "Lead: the right value is 480")
    batch = ReviewBatch.objects.create(name="g", seed="s", sample_size=1, double_share=Decimal("0"), created_by=lead)
    other = BatchCell.objects.create(batch=batch, company_id=4, ticker="X", data_point="cogs", statement="income_statement", grain="FY",
                                     period_end=PE, served_value=Decimal("1"), stratum="x", position=0)
    BatchAssignment.objects.create(cell=other, reviewer=a)
    GoldCell.objects.create(company_id=3, ticker="AAPL", data_point="revenue", statement="income_statement", grain="FY", period_end=PE,
                            served_value=Decimal("1"), expected_outcome=Outcome.WRONG, expected_value=Decimal("480"), created_by=lead)
    assert place_gold(batch, share=Decimal("0.5")) == {a.pk: 1}
    assert _thread(client, a) == []
    _post(client, a, "Looking at R4")
    assert _thread(client, a) == ["Looking at R4"]
    Verdict.objects.create(company_id=3, ticker="AAPL", data_point="revenue", grain="FY", period_end=PE, reviewer=a, outcome=Outcome.CORRECT,
                           served_value=Decimal("1"), batch=batch)
    assert _thread(client, a) == ["Lead: the right value is 480", "Looking at R4"]
