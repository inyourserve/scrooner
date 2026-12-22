"""Reviewer quality: gold placement, invisibility to reviewers, scoring math, calibration flag, error-rate exclusion."""
import json
import re
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from review import stats
from review.models import AppendOnlyError, BatchAssignment, BatchCell, DeskAuditEvent, Outcome, ReviewBatch, Verdict
from review.models_quality import (CalibrationClearance, GoldCell, GoldPlacement, QualitySetting, current_gold,
                                   flagged_reviewer_ids, gold_answers, gold_count, measurable_verdicts, place_gold,
                                   reviewer_quality, score, seed_gold_from_adjudications)

PE = date(2024, 12, 31)


def _user(name, role, email=""):
    user = get_user_model().objects.create_user(name, email=email, password="safe-test-password")
    user.groups.add(Group.objects.get(name=role))
    return user


@pytest.fixture
def people(db):
    return _user("rev-a", "Reviewer"), _user("rev-b", "Reviewer"), _user("lead-1", "Lead reviewer")


def _batch(lead, name="b1", filters=None):
    return ReviewBatch.objects.create(name=name, seed="s", sample_size=1, double_share=Decimal("0"), created_by=lead,
                                      strata=["statement"], filters=filters or {})


def _batch_cell(batch, reviewer, company_id=3, data_point="revenue", position=0, value=Decimal("100")):
    cell = BatchCell.objects.create(batch=batch, company_id=company_id, ticker="AAPL", data_point=data_point, statement="income_statement",
                                    grain="FY", period_end=PE, served_value=value, stratum="statement=income_statement", position=position)
    BatchAssignment.objects.create(cell=cell, reviewer=reviewer)
    return cell


def _gold(lead, company_id=9, data_point="cogs", expected=Outcome.CORRECT, value=None, served=Decimal("500"), ticker="MSFT"):
    return GoldCell.objects.create(company_id=company_id, ticker=ticker, data_point=data_point, statement="income_statement", grain="FY",
                                   period_end=PE, served_value=served, expected_outcome=expected, expected_value=value, created_by=lead)


def _verdict(reviewer, cell, outcome, value=None, served=None, reason=""):
    return Verdict.objects.create(company_id=cell.company_id, ticker=cell.ticker, data_point=cell.data_point, statement=cell.statement,
                                  grain=cell.grain, period_end=cell.period_end, reviewer=reviewer, outcome=outcome,
                                  reason=reason or ("other" if outcome == Outcome.WRONG else ""), reviewer_value=value,
                                  served_value=cell.served_value if served is None else served, batch=cell.batch)


# ================================================================================================== gold count / placement
@pytest.mark.parametrize("cells,share,expected", [(0, Decimal("0.05"), 0), (10, Decimal(0), 0), (5, Decimal("0.05"), 1),
                                                  (19, Decimal("0.05"), 1), (95, Decimal("0.05"), 5), (190, Decimal("0.05"), 10),
                                                  (90, Decimal("0.10"), 10)])
def test_gold_count_makes_gold_the_configured_share_of_the_final_list(cells, share, expected):
    assert gold_count(cells, share) == expected


@pytest.mark.django_db
def test_place_gold_tops_up_each_reviewer_and_is_idempotent(people):
    a, b, lead = people
    batch = _batch(lead)
    for i in range(19):
        _batch_cell(batch, a if i % 2 == 0 else b, data_point=f"dp{i}", position=i)
    golds = [_gold(lead, company_id=100 + i) for i in range(6)]
    placed = place_gold(batch, placed_by=lead, share=Decimal("0.10"))
    assert placed == {a.pk: 1, b.pk: 1}  # 10 and 9 cells at 10% -> 1 each
    assert place_gold(batch, placed_by=lead, share=Decimal("0.10")) == {}
    placements = list(GoldPlacement.objects.select_related("batch_cell"))
    assert {p.reviewer_id for p in placements} == {a.pk, b.pk}
    assert len({p.gold_id for p in placements}) == 2  # distinct cells
    positions = sorted(batch.cells.values_list("position", flat=True))
    assert positions == list(range(21))
    for p in placements:
        assert p.batch_cell.double_review is False and p.batch_cell.stratum == "statement=income_statement"
        assert p.batch_cell.served_value == Decimal("500")
    assert set(GoldPlacement.objects.values_list("gold_id", flat=True)) <= {g.pk for g in golds}


@pytest.mark.django_db
def test_place_gold_skips_cells_the_reviewer_already_judged_stale_values_and_other_filters(people):
    a, _b, lead = people
    batch = _batch(lead, filters={"statements": ["income_statement"]})
    _batch_cell(batch, a)
    judged = _gold(lead, company_id=50)
    stale = _gold(lead, company_id=51)
    balance = GoldCell.objects.create(company_id=52, ticker="X", data_point="assets", statement="balance_sheet", grain="I", period_end=PE,
                                      served_value=Decimal(1), expected_outcome=Outcome.CORRECT, created_by=lead)
    other_batch = _batch(lead, name="old")
    _verdict(a, _batch_cell(other_batch, a, company_id=50, data_point="cogs", value=Decimal("500")), Outcome.CORRECT)
    current = {judged.key: Decimal("500"), stale.key: Decimal("501"), balance.key: Decimal(1)}
    assert place_gold(batch, share=Decimal("0.4"), current_values=current) == {}
    ok = _gold(lead, company_id=53)
    current[ok.key] = Decimal("500")
    assert place_gold(batch, share=Decimal("0.4"), current_values=current) == {a.pk: 1}
    assert GoldPlacement.objects.get().gold_id == ok.pk


@pytest.mark.django_db
def test_place_gold_refuses_a_closed_batch(people):
    a, _b, lead = people
    batch = _batch(lead)
    _batch_cell(batch, a)
    batch.status = ReviewBatch.Status.CLOSED
    batch.save()
    with pytest.raises(ValueError):
        place_gold(batch, share=Decimal("0.05"))


# ================================================================================================== invisibility
class _Row(dict):
    def __missing__(self, _key):
        return None


def _fake_cell_page(company_id, data_point, grain, period_end):
    cell = _Row(company_id=company_id, data_point=data_point, grain=grain, period_end=period_end, display="SHOWN_VALUE",
                statement="income_statement", ticker="TICK", company_name="Name Co", cik="320193", shown_value=Decimal("777"),
                pipeline_verdict="AGREE", evidence_accession="0000320193-24-000123", shown_accession="0000320193-24-000123")
    return {"cell": cell, "certificate": None, "neighbours": {"report": None, "lines": []}}


def _normalise(html, batch_cell):
    html = re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "CSRF", html)
    for prefix in ("/c/", "/comments/cell/"):
        html = html.replace(f"{prefix}{batch_cell.company_id}/", f"{prefix}CID/")
    return html


@pytest.fixture
def gold_in_batch(people):
    a, _b, lead = people
    batch = _batch(lead)
    plain = _batch_cell(batch, a, company_id=3, data_point="cogs")  # same line, another company
    _gold(lead, company_id=9, data_point="cogs", expected=Outcome.WRONG, value=Decimal("480"))
    assert place_gold(batch, placed_by=lead, share=Decimal("0.5")) == {a.pk: 1}
    gold_cell = GoldPlacement.objects.get().batch_cell
    return a, lead, batch, plain, gold_cell


@pytest.mark.django_db
def test_gold_is_invisible_to_the_reviewer_in_html_and_json(client, gold_in_batch):
    a, lead, batch, plain, gold_cell = gold_in_batch
    client.force_login(a)

    queue = client.get(reverse("review:queue"))
    assert {x.cell_id for x in queue.context["pending"]} == {plain.pk, gold_cell.pk}
    assert "gold" not in queue.content.decode().lower()

    pages = {}
    with patch("review.views._wh") as wh:
        wh.return_value = MagicMock(cell_page=MagicMock(side_effect=_fake_cell_page))
        for c in (plain, gold_cell):
            url = reverse("review:cell", args=[c.company_id, c.data_point, c.grain, c.period_end.isoformat()]) + f"?batch={batch.pk}"
            response = client.get(url)
            assert response.status_code == 200
            html = response.content.decode()
            assert "gold" not in html.lower()
            pages[c.pk] = _normalise(html, c)
    assert pages[plain.pk] == pages[gold_cell.pk]  # same markup apart from the cell key itself

    for c in (plain, gold_cell):
        args = [c.company_id, c.data_point, c.grain, c.period_end.isoformat()]
        thread = client.get(reverse("review:comments_cell", args=args))
        assert thread.status_code == 200 and "gold" not in thread.content.decode().lower()
        payload = client.get(reverse("review:comments_cell", args=args) + "?format=json")
        assert "gold" not in json.dumps(payload.json()).lower()

    companies = client.get(reverse("review:company_search_api") + "?q=MSFT")
    assert "gold" not in companies.content.decode().lower()

    client.force_login(lead)  # positive control: the marker exists and leads see it
    lead_thread = client.get(reverse("review:comments_cell", args=[gold_cell.company_id, gold_cell.data_point, gold_cell.grain, PE.isoformat()]))
    assert "Gold (leads only)" in lead_thread.content.decode()


# ================================================================================================== scoring
def _answer_gold(reviewer, lead, batch, hits, misses, company_base, when=None, miss_outcome=Outcome.CORRECT):
    """Place hits+misses Wrong-expected gold cells directly and record the reviewer's answers."""
    for i in range(hits + misses):
        g = _gold(lead, company_id=company_base + i, expected=Outcome.WRONG, value=Decimal("480"))
        cell = BatchCell.objects.create(batch=batch, company_id=g.company_id, ticker=g.ticker, data_point=g.data_point, statement=g.statement,
                                        grain=g.grain, period_end=g.period_end, served_value=g.served_value, stratum="x", position=1000 + i)
        BatchAssignment.objects.create(cell=cell, reviewer=reviewer)
        GoldPlacement.objects.create(gold=g, batch_cell=cell, reviewer=reviewer, placed_by=lead)
        if i < hits:
            v = _verdict(reviewer, cell, Outcome.WRONG, value=Decimal("480"))
        elif miss_outcome == Outcome.WRONG:
            v = _verdict(reviewer, cell, Outcome.WRONG, value=Decimal("481"))  # wrong right-value is a miss
        else:
            v = _verdict(reviewer, cell, miss_outcome)
        if when is not None:  # append-only rows: back-date through the table, as a fixture only
            with connection.cursor() as cur:
                cur.execute(f"update {Verdict._meta.db_table} set created_at = %s where id = %s", [when, v.pk])


@pytest.mark.django_db
def test_score_math_matches_stats_and_counts_only_first_answer(people):
    a, _b, lead = people
    batch = _batch(lead)
    _answer_gold(a, lead, batch, hits=17, misses=2, company_base=1000)
    _answer_gold(a, lead, batch, hits=0, misses=1, company_base=2000, miss_outcome=Outcome.WRONG)
    answers = gold_answers()
    assert len(answers) == 20
    # a later revision to the right answer does not change the score: the first answer counts
    missed = next(x for x in answers if not x.hit)
    Verdict.objects.create(company_id=missed.gold.company_id, ticker="MSFT", data_point="cogs", grain="FY", period_end=PE, reviewer=a,
                           outcome=Outcome.WRONG, reason="other", reviewer_value=Decimal("480"), served_value=Decimal("500"),
                           batch=batch, supersedes=missed.verdict)
    s = score(gold_answers())
    assert (s["n"], s["correct"]) == (20, 17)
    assert s["accuracy"] == Decimal(17) / Decimal(20) and s["accuracy_pct"] == Decimal("85.00")
    assert s["lower"] == Decimal(1) - stats.wilson_upper(3, 20)
    assert isinstance(s["lower"], Decimal) and Decimal("0.6") < s["lower"] < Decimal("0.85")
    assert score([]) == {"n": 0, "correct": 0, "accuracy": None, "lower": None, "accuracy_pct": None, "lower_pct": None}


@pytest.mark.django_db
def test_changed_served_value_or_retired_gold_stops_counting(people, client):
    a, _b, lead = people
    batch = _batch(lead)
    _answer_gold(a, lead, batch, hits=2, misses=0, company_base=3000)
    _first, second = gold_answers()
    # the reviewer judged a different served value than the gold answer is about -> void
    stale = _gold(lead, company_id=3100, served=Decimal("500"))
    cell = BatchCell.objects.create(batch=batch, company_id=3100, ticker="MSFT", data_point="cogs", statement="income_statement", grain="FY",
                                    period_end=PE, served_value=Decimal("600"), stratum="x", position=5000)
    GoldPlacement.objects.create(gold=stale, batch_cell=cell, reviewer=a)
    _verdict(a, cell, Outcome.CORRECT, served=Decimal("600"))
    assert len(gold_answers()) == 2
    client.force_login(lead)
    assert client.post(reverse("review:gold_retire", args=[second.gold.pk])).status_code == 302
    assert current_gold([second.gold.key])[second.gold.key].active is False
    assert len(gold_answers()) == 1
    assert DeskAuditEvent.objects.filter(action="quality.gold_retire").exists()


# ================================================================================================== flag + exclusion
@pytest.mark.django_db
def test_threshold_flags_needs_calibration_and_clearance_restarts_the_window(people, client):
    a, b, lead = people
    batch = _batch(lead)
    _answer_gold(a, lead, batch, hits=17, misses=3, company_base=4000)    # 85% over 20 -> flagged
    _answer_gold(b, lead, batch, hits=17, misses=2, company_base=5000)    # 89% over 19 -> too few
    rows = {r["user"].pk: r for r in reviewer_quality()}
    assert rows[a.pk]["flagged"] is True and rows[b.pk]["flagged"] is False
    assert flagged_reviewer_ids() == {a.pk}
    _answer_gold(b, lead, batch, hits=1, misses=0, company_base=5100)     # 18/20 = 90% -> not below the threshold
    assert flagged_reviewer_ids() == {a.pk}

    setting = QualitySetting.load()
    setting.accuracy_threshold = Decimal("0.95")
    setting.save()
    assert flagged_reviewer_ids() == {a.pk, b.pk}
    setting.min_gold = 21
    setting.save()
    assert flagged_reviewer_ids() == set()
    setting.min_gold, setting.accuracy_threshold = 20, Decimal("0.90")
    setting.save()

    client.force_login(lead)
    page = client.get(reverse("review:quality"))
    assert page.status_code == 200 and "Needs calibration" in page.content.decode()
    assert client.post(reverse("review:quality_clear", args=[a.pk]), {"note": ""}).status_code == 302
    assert not CalibrationClearance.objects.exists()  # a note is required
    client.post(reverse("review:quality_clear", args=[a.pk]), {"note": "walked through scale errors"})
    clearance = CalibrationClearance.objects.get()
    assert (clearance.gold_n, clearance.gold_correct) == (20, 17)
    assert flagged_reviewer_ids() == set()
    assert DeskAuditEvent.objects.filter(action="quality.clear", target_id=str(a.pk)).exists()
    later = timezone.now() + timedelta(seconds=5)
    _answer_gold(a, lead, batch, hits=10, misses=10, company_base=6000, when=later)
    assert flagged_reviewer_ids() == {a.pk}  # 50% over 20 since clearance


@pytest.mark.django_db
def test_quality_pages_are_for_leads_only(people, client):
    a, _b, _lead = people
    client.force_login(a)
    assert client.get(reverse("review:quality")).status_code == 403
    assert client.post(reverse("review:quality_clear", args=[a.pk]), {"note": "self"}).status_code == 403
    assert client.post(reverse("review:gold_seed")).status_code == 403
    assert not CalibrationClearance.objects.exists()


@pytest.mark.django_db
def test_flagged_reviewers_and_gold_answers_leave_the_measured_error_rate(people):
    a, b, lead = people
    batch = _batch(lead)
    _answer_gold(a, lead, batch, hits=10, misses=10, company_base=7000)
    regular_a = _verdict(a, _batch_cell(batch, a, company_id=1, data_point="sga"), Outcome.WRONG, value=Decimal(1))
    regular_b = _verdict(b, _batch_cell(batch, b, company_id=2, data_point="sga"), Outcome.CORRECT)
    _answer_gold(b, lead, batch, hits=1, misses=0, company_base=8000)
    every = list(Verdict.objects.all())
    kept = measurable_verdicts(every)
    assert [v.pk for v in kept] == [regular_b.pk]
    assert regular_a not in kept  # flagged reviewer: excluded until cleared
    CalibrationClearance.objects.create(reviewer=a, lead=lead, note="ok")
    assert {v.pk for v in measurable_verdicts(every)} == {regular_a.pk, regular_b.pk}  # gold answers stay out


@pytest.mark.django_db
def test_seed_from_adjudications_and_gold_rows_are_append_only(people):
    from review.models import Adjudication
    _a, _b, lead = people
    common = dict(ticker="ACME", statement="income_statement", grain="FY", period_end=PE, lead=lead)
    Adjudication.objects.create(company_id=1, data_point="revenue", outcome=Outcome.CORRECT, served_value=Decimal("10"), **common)
    Adjudication.objects.create(company_id=1, data_point="cogs", outcome=Outcome.WRONG, reason="scale", correct_value=Decimal("1000"),
                                served_value=Decimal("1"), **common)
    Adjudication.objects.create(company_id=1, data_point="sga", outcome=Outcome.UNSURE, served_value=Decimal("5"), **common)
    created = seed_gold_from_adjudications(lead)
    assert sorted((g.data_point, g.expected_outcome, g.expected_value) for g in created) == [
        ("cogs", "wrong", Decimal("1000")), ("revenue", "correct", None)]
    assert seed_gold_from_adjudications(lead) == []
    g = created[0]
    with pytest.raises(AppendOnlyError):
        g.save()
    with pytest.raises(AppendOnlyError):
        GoldCell.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        GoldPlacement.objects.update(reviewer=lead)
