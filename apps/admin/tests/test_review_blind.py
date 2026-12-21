"""Blind batch assignments: a reviewer can never open, list or be redirected to another reviewer's assignment."""
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from review.models import BatchAssignment, BatchCell, ReviewBatch


def _user(name, role):
    user = get_user_model().objects.create_user(name, password="safe-test-password")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def batch_setup(db):
    a, b, lead = _user("rev-a", "Reviewer"), _user("rev-b", "Reviewer"), _user("lead-1", "Lead reviewer")
    batch = ReviewBatch.objects.create(name="b1", seed="s", sample_size=1, double_share=Decimal("0"), created_by=lead)
    cell = BatchCell.objects.create(batch=batch, company_id=3, ticker="AAPL", data_point="revenue", statement="income_statement",
                                    grain="FY", period_end=date(2025, 9, 27), served_value=Decimal("1"), stratum="x", position=0)
    assignment = BatchAssignment.objects.create(cell=cell, reviewer=a)
    return a, b, lead, batch, assignment


def _cell_url(batch):
    return reverse("review:cell", args=[3, "revenue", "FY", "2025-09-27"]) + f"?batch={batch.pk}"


def test_other_reviewer_gets_404_on_blind_cell_and_assignment(client, batch_setup):
    _a, b, _lead, batch, assignment = batch_setup
    client.force_login(b)
    assert client.get(_cell_url(batch)).status_code == 404
    assert client.get(reverse("review:assignment", args=[assignment.pk])).status_code == 404
    assert client.post(_cell_url(batch), {"outcome": "correct", "batch": batch.pk}).status_code == 404


def test_other_reviewer_queue_does_not_list_it(client, batch_setup):
    _a, b, _lead, _batch, _assignment = batch_setup
    client.force_login(b)
    response = client.get(reverse("review:queue"))
    assert response.status_code == 200
    assert response.context["pending"] == [] and response.context["finished"] == []


def test_owner_is_redirected_to_the_cell(client, batch_setup):
    a, _b, _lead, batch, assignment = batch_setup
    client.force_login(a)
    response = client.get(reverse("review:assignment", args=[assignment.pk]))
    assert response.status_code == 302 and response.url == _cell_url(batch)
    assert [x.pk for x in client.get(reverse("review:queue")).context["pending"]] == [assignment.pk]
