"""Reviewer Desk core: sampling, outcomes (pure + DB), append-only models, roles."""
import random
from collections import Counter
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.test import RequestFactory

from review import outcomes, roles, sampling
from review.models import (
    Addition,
    Adjudication,
    AppendOnlyError,
    CompanySignoff,
    DeskAuditEvent,
    MappingProposal,
    MappingReview,
    Outcome,
    Verdict,
)

D = date(2024, 9, 28)


# ======================================================================================================== sampling
def _population(n_companies=5, points=("revenue", "cogs", "assets", "cash_from_ops"), years=range(2015, 2025)):
    statements = {"revenue": "income_statement", "cogs": "income_statement", "assets": "balance_sheet", "cash_from_ops": "cash_flow"}
    rows = []
    for cid in range(1, n_companies + 1):
        for dp in points:
            for year in years:
                rows.append({"company_id": cid, "data_point": dp, "statement": statements[dp], "grain": "I" if dp == "assets" else "FY",
                             "period_end": date(year, 12, 31), "shown_value": Decimal(cid * 1000 + year),
                             "pipeline_verdict": None if year == 2015 else "AGREE"})
    return rows


def _keys(sample):
    return [(r["company_id"], r["data_point"], r["grain"], r["period_end"], r["double_review"], r["stratum"]) for r in sample]


def test_same_seed_same_sample_regardless_of_row_order():
    pop = _population()
    shuffled = list(pop)
    random.Random(7).shuffle(shuffled)
    a = sampling.draw(pop, 60, seed="batch-1")
    b = sampling.draw(shuffled, 60, seed="batch-1")
    assert _keys(a) == _keys(b)
    assert _keys(a) != _keys(sampling.draw(pop, 60, seed="batch-2"))


def test_sample_is_unique_and_drawn_from_the_population():
    pop = _population()
    sample = sampling.draw(pop, 120, seed=3)
    keys = [sampling.cell_key(r) for r in sample]
    assert len(sample) == 120 and len(set(keys)) == 120
    assert set(keys) <= {sampling.cell_key(r) for r in pop}


def test_sample_never_exceeds_population():
    pop = _population(n_companies=1, years=range(2020, 2022))
    assert len(sampling.draw(pop, 10_000, seed=1)) == len(pop)
    assert sampling.draw([], 10, seed=1) == []


@pytest.mark.parametrize("n,share,expected", [(200, Decimal("0.10"), 20), (40, Decimal("0.25"), 10), (15, Decimal("0.10"), 2), (50, Decimal(0), 0)])
def test_double_review_share_matches_configuration(n, share, expected):
    sample = sampling.draw(_population(), n, seed="s", double_share=share)
    assert sum(r["double_review"] for r in sample) == expected


def test_stratification_is_proportional():
    pop = ([{"company_id": 1, "data_point": f"a{i}", "statement": "income_statement", "grain": "FY", "period_end": D, "pipeline_verdict": "AGREE"} for i in range(600)]
           + [{"company_id": 2, "data_point": f"b{i}", "statement": "balance_sheet", "grain": "I", "period_end": D, "pipeline_verdict": "AGREE"} for i in range(300)]
           + [{"company_id": 3, "data_point": f"c{i}", "statement": "cash_flow", "grain": "FY", "period_end": D, "pipeline_verdict": None} for i in range(100)])
    sample = sampling.draw(pop, 100, seed="strata")
    counts = Counter(r["company_id"] for r in sample)
    assert counts == {1: 60, 2: 30, 3: 10}
    assert {r["stratum"] for r in sample if r["company_id"] == 3} == {"company=3|statement=cash_flow|grain=FY|verdict=NO_PROOF"}


def test_allocate_largest_remainder():
    assert sampling.allocate({"a": 5, "b": 3, "c": 2}, 5) == {"a": 3, "b": 1, "c": 1}  # quotas 2.5/1.5/1.0, tie by name
    alloc = sampling.allocate({"a": 7, "b": 7, "c": 7}, 10)
    assert sum(alloc.values()) == 10 and max(alloc.values()) - min(alloc.values()) <= 1
    assert sampling.allocate({"a": 2, "b": 1}, 50) == {"a": 2, "b": 1}
    assert sampling.allocate({"a": 2}, 0) == {"a": 0}
    assert sampling.allocate({}, 5) == {}


def test_unknown_stratum_dimension_raises():
    with pytest.raises(ValueError):
        sampling.draw(_population(), 5, seed=1, dims=["sector"])


def test_split_reviewers_is_deterministic_balanced_and_blind_pairs_are_distinct():
    sample = sampling.draw(_population(), 100, seed="split", double_share=Decimal("0.20"))
    split = sampling.split_reviewers(sample, [3, 1, 2], seed="split")
    assert split == sampling.split_reviewers(sample, [1, 2, 3, 3], seed="split")
    load = Counter()
    for position, picked in split:
        need = 2 if sample[position]["double_review"] else 1
        assert len(picked) == need == len(set(picked))
        load.update(picked)
    assert sum(load.values()) == 120
    assert max(load.values()) - min(load.values()) <= 1


def test_split_reviewers_guards():
    sample = sampling.draw(_population(), 20, seed=1, double_share=Decimal("0.5"))
    with pytest.raises(ValueError):
        sampling.split_reviewers(sample, [], seed=1)
    with pytest.raises(ValueError):
        sampling.split_reviewers(sample, [9], seed=1)


# ======================================================================================================== outcomes (pure)
def _v(reviewer, outcome, served="100", vid=1, ts=1):
    return SimpleNamespace(id=vid, reviewer_id=reviewer, outcome=outcome, served_value=None if served is None else Decimal(served),
                           created_at=ts, key=(1, "revenue", "FY", D))


def test_cell_state_rules():
    C, W, U = Outcome.CORRECT, Outcome.WRONG, Outcome.UNSURE
    assert outcomes.cell_state({}) [:2] == (outcomes.UNREVIEWED, None)
    assert outcomes.cell_state({1: _v(1, C)})[:2] == (outcomes.FINAL, C)
    assert outcomes.cell_state({1: _v(1, W)})[:2] == (outcomes.NEEDS_LEAD, None)
    assert outcomes.cell_state({1: _v(1, C), 2: _v(2, U)})[:2] == (outcomes.NEEDS_LEAD, None)
    assert outcomes.cell_state({1: _v(1, C)}, expected_reviews=2)[:2] == (outcomes.IN_REVIEW, None)
    assert outcomes.cell_state({1: _v(1, C), 2: _v(2, C)}, expected_reviews=2)[:2] == (outcomes.FINAL, C)


def test_cell_state_adjudication_wins_unless_stale():
    adj = SimpleNamespace(outcome=Outcome.WRONG, served_value=Decimal("100"))
    reviews = {1: _v(1, Outcome.CORRECT), 2: _v(2, Outcome.WRONG)}
    assert outcomes.cell_state(reviews, adj)[:2] == (outcomes.FINAL, Outcome.WRONG)
    assert outcomes.cell_state(reviews, adj, current_value=Decimal("100.00"), check_value=True)[:2] == (outcomes.FINAL, Outcome.WRONG)
    # Served value changed since: adjudication and verdicts are about an old value -> back to unreviewed.
    assert outcomes.cell_state(reviews, adj, current_value=Decimal("101"), check_value=True)[:2] == (outcomes.UNREVIEWED, None)


def test_stale_verdict_drops_out_but_fresh_one_counts():
    reviews = {1: _v(1, Outcome.CORRECT, served="100"), 2: _v(2, Outcome.CORRECT, served="250")}
    state, outcome, live = outcomes.cell_state(reviews, current_value=Decimal("250"), check_value=True)
    assert (state, outcome, set(live)) == (outcomes.FINAL, Outcome.CORRECT, {2})


def test_latest_by_reviewer_keeps_each_reviewers_newest():
    rows = [_v(1, Outcome.WRONG, vid=1, ts=1), _v(2, Outcome.CORRECT, vid=2, ts=2), _v(1, Outcome.CORRECT, vid=3, ts=3)]
    latest = outcomes.latest_by_reviewer(reversed(rows))
    assert {rid: v.id for rid, v in latest[(1, "revenue", "FY", D)].items()} == {1: 3, 2: 2}


def test_current_rows_keeps_chain_heads():
    rows = [SimpleNamespace(id=1, supersedes_id=None), SimpleNamespace(id=2, supersedes_id=1), SimpleNamespace(id=3, supersedes_id=2),
            SimpleNamespace(id=4, supersedes_id=None)]
    assert [r.id for r in outcomes.current_rows(rows)] == [3, 4]


# ======================================================================================================== models (DB)
@pytest.fixture
def users(db):
    model = get_user_model()
    return model.objects.create_user("rev-a", password="x-test-pass-1"), model.objects.create_user("rev-b", password="x-test-pass-2")


def _verdict(reviewer, outcome=Outcome.CORRECT, supersedes=None, served="383285000000.1234", **extra):
    row = Verdict(company_id=1, ticker="AAPL", data_point="revenue", statement="income_statement", grain="FY", period_end=D,
                  reviewer=reviewer, outcome=outcome, served_value=Decimal(served) if isinstance(served, str) else served,
                  supersedes=supersedes, **extra)
    row.full_clean()
    row.save()
    return row


def _addition(reviewer, supersedes=None, value="1.5"):
    return Addition.objects.create(kind=Addition.Kind.NEW_LINE, company_id=1, label="Restructuring", statement="income_statement",
                                   grain="FY", period_end=D, value_as_printed=Decimal(value), scale=Decimal(1000000),
                                   accession="0000320193-24-000123", location="R4 line 12", reviewer=reviewer, supersedes=supersedes)


def test_verdict_cannot_be_updated_or_deleted(users):
    a, _ = users
    v = _verdict(a)
    v.outcome = Outcome.WRONG
    attempts = [
        v.save,
        lambda: Verdict.objects.filter(pk=v.pk).update(outcome=Outcome.WRONG),
        lambda: Verdict.objects.bulk_update([v], ["outcome"]),
        v.delete,
        lambda: Verdict.objects.all().delete(),
        lambda: Verdict.objects.update_or_create(pk=v.pk, defaults={"outcome": Outcome.WRONG}),
        lambda: a.review_verdicts.update(outcome=Outcome.WRONG),
    ]
    for attempt in attempts:
        with pytest.raises(AppendOnlyError), transaction.atomic():
            attempt()
    stored = Verdict.objects.get(pk=v.pk)
    assert stored.outcome == Outcome.CORRECT
    assert stored.served_value == Decimal("383285000000.1234")  # exact, never float


def test_verdict_edit_is_a_new_row_and_history_is_kept(users):
    a, _ = users
    first = _verdict(a, Outcome.CORRECT)
    second = _verdict(a, Outcome.WRONG, supersedes=first, reason="sign", reviewer_value=Decimal("-383285000000.1234"))
    assert Verdict.objects.count() == 2
    assert Verdict.objects.get(pk=first.pk).outcome == Outcome.CORRECT
    latest = outcomes.latest_by_reviewer(Verdict.objects.all())
    assert latest[(1, "revenue", "FY", D)][a.pk].pk == second.pk


def test_one_reviewer_cannot_change_another_reviewers_verdict(users):
    a, b = users
    va = _verdict(a, Outcome.CORRECT)
    _verdict(b, Outcome.WRONG, reason="scale")
    latest = outcomes.latest_by_reviewer(Verdict.objects.all())[(1, "revenue", "FY", D)]
    assert latest[a.pk].pk == va.pk and latest[a.pk].outcome == Outcome.CORRECT


def test_verdict_cannot_supersede_another_reviewers_verdict(users):
    """Model-level guard, same rule as Addition / MappingReview / MappingProposal."""
    a, b = users
    va = _verdict(a, Outcome.CORRECT)
    with pytest.raises((ValidationError, AppendOnlyError)):
        _verdict(b, Outcome.WRONG, supersedes=va, reason="scale")


def test_verdict_clean_rules(users):
    a, _ = users
    with pytest.raises(ValidationError):
        _verdict(a, Outcome.WRONG)  # Wrong needs a reason
    with pytest.raises(ValidationError):
        _verdict(a, Outcome.CORRECT, reason="sign")
    with pytest.raises(TypeError):
        _verdict(a, Outcome.CORRECT, served=0.1)  # floats refused for money


def test_addition_revision_only_by_its_reviewer_and_history_kept(users):
    a, b = users
    first = _addition(a)
    with pytest.raises(ValidationError):
        _addition(b, supersedes=first, value="2")
    second = _addition(a, supersedes=first, value="2")
    assert Addition.objects.count() == 2
    assert [r.pk for r in outcomes.current_rows(Addition.objects.all())] == [second.pk]
    assert second.value == Decimal("2000000")
    with pytest.raises(AppendOnlyError):
        Addition.objects.filter(pk=first.pk).update(label="changed")


def _line(reviewer, **extra):
    return dict(company_id=1, accession="0000320193-24-000123", stmt="IS", report=4, line=12, tag="us-gaap:Revenues", reviewer=reviewer, **extra)


def test_mapping_review_and_proposal_cannot_be_revised_by_another_reviewer(users):
    a, b = users
    review = MappingReview.objects.create(**_line(a, outcome=Outcome.CORRECT))
    with pytest.raises(ValidationError):
        MappingReview.objects.create(**_line(b, outcome=Outcome.CORRECT, supersedes=review))
    proposal = MappingProposal.objects.create(**_line(a, kind=MappingProposal.Kind.EXISTING, data_point="revenue"))
    with pytest.raises(ValidationError):
        MappingProposal.objects.create(**_line(b, kind=MappingProposal.Kind.EXISTING, data_point="cogs", supersedes=proposal))
    with pytest.raises(AppendOnlyError):
        review.delete()
    with pytest.raises(AppendOnlyError):
        MappingProposal.objects.filter(pk=proposal.pk).update(data_point="cogs")


@pytest.mark.parametrize("model,kwargs", [
    (Adjudication, lambda u: dict(company_id=1, data_point="revenue", grain="FY", period_end=D, lead=u, outcome=Outcome.CORRECT)),
    (CompanySignoff, lambda u: dict(company_id=1, lead=u, served_cells=1, reviewed_cells=1, wrong_cells=0, population_sha="0" * 64)),
    (DeskAuditEvent, lambda u: dict(actor=u, action="test")),
])
def test_other_append_only_models(users, model, kwargs):
    row = model.objects.create(**kwargs(users[0]))
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        model.objects.filter(pk=row.pk).update(company_id=2) if hasattr(row, "company_id") else model.objects.filter(pk=row.pk).update(action="x")
    with pytest.raises(AppendOnlyError):
        row.delete()


def test_company_cell_states_uses_newest_verdict_and_current_value(users):
    a, b = users
    first = _verdict(a, Outcome.WRONG, reason="sign")
    _verdict(a, Outcome.CORRECT, supersedes=first)
    _verdict(b, Outcome.CORRECT)
    key = (1, "revenue", "FY", D)
    cell = {"company_id": 1, "data_point": "revenue", "grain": "FY", "period_end": D, "shown_value": Decimal("383285000000.1234")}
    assert outcomes.company_cell_states(1, [cell], expected_reviews=2)[key][:2] == (outcomes.FINAL, Outcome.CORRECT)
    moved = dict(cell, shown_value=Decimal("1"))
    assert outcomes.company_cell_states(1, [moved])[key][:2] == (outcomes.UNREVIEWED, None)


def test_lead_queue_and_progress(users):
    a, b = users
    _verdict(a, Outcome.CORRECT)
    _verdict(b, Outcome.WRONG, reason="scale")
    queue = outcomes.lead_queue()
    assert len(queue["cells"]) == 1 and queue["cells"][0]["disagreement"] is True
    progress = outcomes.company_progress([1], {1: 4})
    assert progress[1]["needs_lead"] == 1 and progress[1]["reviewed"] == 1 and progress[1]["pct"] == 25
    Adjudication.objects.create(company_id=1, data_point="revenue", grain="FY", period_end=D, lead=a, outcome=Outcome.CORRECT)
    assert outcomes.lead_queue()["cells"] == []
    assert outcomes.company_progress([1], {1: 4})[1]["final"] == 1


# ======================================================================================================== roles
def _fake_user(perms, authenticated=True, active=True):
    return SimpleNamespace(is_authenticated=authenticated, is_active=active, has_perm=lambda p: p in perms)


def test_role_of_picks_highest_role():
    assert roles.role_of(_fake_user({roles.PERM_REVIEW})) == roles.REVIEWER
    assert roles.role_of(_fake_user({roles.PERM_REVIEW, roles.PERM_LEAD})) == roles.LEAD
    assert roles.role_of(_fake_user({roles.PERM_ADMIN})) == roles.ADMIN
    assert roles.role_of(_fake_user(set())) is None


def test_desk_permission_decorator():
    view = roles.lead_required(lambda request: HttpResponse("ok"))
    factory = RequestFactory()

    request = factory.get("/review/lead/")
    request.user = AnonymousUser()
    response = view(request)
    assert response.status_code == 302 and response.url.startswith(roles.LOGIN_URL)

    for user in (_fake_user({roles.PERM_REVIEW}), _fake_user({roles.PERM_LEAD}, active=False)):
        request = factory.get("/review/lead/")
        request.user = user
        with pytest.raises(PermissionDenied):
            view(request)

    request = factory.get("/review/lead/")
    request.user = _fake_user({roles.PERM_LEAD})
    assert view(request).status_code == 200


@pytest.mark.django_db
def test_role_groups_carry_the_documented_permissions():
    model = get_user_model()
    for role, codenames in roles.ROLE_PERMISSIONS.items():
        group = Group.objects.get(name=role)
        assert set(group.permissions.values_list("codename", flat=True)) == set(codenames)
        user = model.objects.create_user(f"u-{len(codenames)}", password="x-test-pass-3")
        user.groups.add(group)
        user = model.objects.get(pk=user.pk)
        assert roles.role_of(user) == role
        assert not user.is_staff
