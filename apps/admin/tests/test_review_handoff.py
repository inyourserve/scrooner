"""Reviewer changes -> pipeline (review/handoff.py): SQL shape, outbox, revisions / withdrawals, lead gate, statuses, pages.

Never touches a live database: the pipeline side is a fake psycopg connection (or a fake Handoff object).
"""
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse

from review import handoff
from review.handoff import Handoff, HandoffUnavailable
from review.models import Addition, Adjudication, LeadDecision, MappingProposal, MappingReview, Outcome, Verdict
from review.models_handoff import HandoffItem, HandoffReceipt
from review.roles import LEAD, REVIEWER

PE = date(2024, 12, 31)
ACC = "0000000007-25-000001"
INJECTION = "x'; delete from review.change; --"
EXACT = Decimal("383285000000.1234")


# ---- fake pipeline database -----------------------------------------------------------------------------------------
class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.description = None
        self._rows = []

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn._pipeline is not None:
            self.conn._pipeline.append(sql)
        columns, rows = self.conn.respond(sql, params)
        self.description = [(c,) for c in columns] if columns else None
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def close(self):
        pass


class FakePipelineDb:
    """psycopg-like connection holding review.change in memory (insert-on-conflict semantics of the contract)."""

    def __init__(self, fail=None):
        self.executed = []
        self.pipelines = []
        self._pipeline = None
        self.changes = {}  # desk_item_id -> {"id", "supersedes", "params"}
        self.status = {}  # change_id -> status row
        self.fail = fail

    @contextmanager
    def pipeline(self):
        self._pipeline = []
        try:
            yield
        finally:
            self.pipelines.append(self._pipeline)
            self._pipeline = None

    def cursor(self):
        return FakeCursor(self)

    def respond(self, sql, params):
        low = sql.strip().lower()
        if low.startswith(("begin", "set local", "commit", "rollback")):
            return [], []
        if self.fail is not None:
            raise self.fail
        if low.startswith("with ins as (insert into review.change"):
            desk_item_id, supersedes = params[0], params[-2]
            if desk_item_id in self.changes:
                return ["id"], [(self.changes[desk_item_id]["id"],)]
            parent = self.changes.get(supersedes, {}).get("id")
            self.changes[desk_item_id] = {"id": len(self.changes) + 1, "supersedes": parent, "params": params}
            return ["id"], [(self.changes[desk_item_id]["id"],)]
        if "from review.change c" in low:
            ids = next((p for p in params if isinstance(p, list)), None)
            rows = []
            for desk_item_id, change in self.changes.items():
                if ids is not None and change["id"] not in ids:
                    continue
                s = self.status.get(change["id"], {})
                rows.append((change["id"], desk_item_id, s.get("status"), s.get("detail"), s.get("filing_value"), s.get("new_value"),
                             s.get("created_at")))
            return ["change_id", "desk_item_id", "status", "detail", "filing_value", "new_value", "status_at"], rows
        raise AssertionError(f"unexpected SQL {sql}")

    @property
    def writes(self):
        return [(sql, p) for sql, p in self.executed if not sql.strip().lower().startswith(("begin", "set local", "commit", "rollback"))]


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


@pytest.fixture
def pipeline_db():
    """Every Handoff() built by the code under test talks to one in-memory fake pipeline database."""
    db = FakePipelineDb()
    with patch("review.handoff.Handoff", lambda *a, **k: Handoff(connection=db)):
        yield db


def _verdict(user, outcome, value=None, reason="", supersedes=None, served=Decimal("100"), data_point="revenue"):
    return Verdict.objects.create(company_id=7, ticker="ACME", cik="0000000007", data_point=data_point, statement="income_statement",
                                  grain="FY", period_end=PE, reviewer=user, outcome=outcome, reason=reason, reviewer_value=value,
                                  served_value=served, accession=ACC, supersedes=supersedes)


def _proposal(user, supersedes=None, data_point="other_income"):
    return MappingProposal.objects.create(company_id=7, ticker="ACME", cik="0000000007", accession=ACC, stmt="IS", report=4, line=9,
                                          tag="acme:OtherIncomeNet", plabel="Other income, net", period=PE,
                                          kind=MappingProposal.Kind.EXISTING, data_point=data_point, reviewer=user, supersedes=supersedes)


def _addition(user, supersedes=None, printed=Decimal("12.5")):
    return Addition.objects.create(kind=Addition.Kind.NEW_LINE, company_id=7, ticker="ACME", label="Deferred revenue",
                                   statement="balance_sheet", grain="I", period_end=PE, value_as_printed=printed,
                                   scale=Decimal("1000000"), accession=ACC, location="p. 44", reviewer=user, supersedes=supersedes)


# ======================================================================================================== SQL shape
def test_insert_is_one_parameterized_idempotent_insert_in_one_short_transaction(reviewer):
    db = FakePipelineDb()
    payload = handoff.build_payload({"desk_item_id": "verdict:1", "kind": "value_wrong", "company_id": 7, "ticker": INJECTION,
                                     "data_point": "revenue", "grain": "FY", "period_end": PE, "proposed_value": EXACT,
                                     "served_value": Decimal("100"), "served_proof_id": 55, "reviewer": "rev-a"})
    assert Handoff(connection=db, timeout_ms=999_999).insert_changes([(payload, "verdict:0")]) == [1]
    statements = [sql for sql, _ in db.executed]
    assert statements[0] == "begin" and statements[-1] == "commit"
    assert statements[1] == "set local statement_timeout = 30000"  # clamped, never 0 / unbounded
    assert len(db.pipelines) == 1 and len(db.pipelines[0]) == 4  # one round trip
    [(sql, params)] = db.writes
    assert "on conflict (desk_item_id) do nothing" in sql
    assert sql.count("%s") == len(params) and INJECTION not in sql
    assert params[handoff.COLUMNS.index("ticker")] == INJECTION
    money = params[handoff.COLUMNS.index("proposed_value")]
    assert isinstance(money, Decimal) and money == EXACT
    assert params[handoff.COLUMNS.index("period_end")] == PE
    assert params[-2:] == ["verdict:0", "verdict:1"]


def test_desk_never_issues_update_or_delete():
    sources = [handoff.INSERT_SQL, handoff.STATUS_SQL]
    for sql in sources:
        assert not re.search(r"\b(update|delete|truncate|drop|alter)\b", sql, re.I), sql
    text = open(handoff.__file__).read()
    assert not re.search(r"\"\s*(update|delete)\s", text, re.I)


def test_statuses_is_read_only_parameterized_and_bounded():
    db = FakePipelineDb()
    h = Handoff(connection=db)
    assert h.statuses(change_ids=[]) == [] and db.executed == []  # nothing to ask: no round trip
    h.statuses(company_id=7, reviewer=INJECTION, change_ids=[3, 1, 3], limit=10**9)
    assert db.executed[0][0] == "begin read only"
    [(sql, params)] = db.writes
    assert INJECTION not in sql and sql.count("%s") == len(params)
    assert params == [7, INJECTION, [1, 3], handoff.STATUS_MAX_ROWS]
    assert "review.change_current" in sql and sql.strip().endswith("limit %s")


def test_connection_problems_become_handoff_unavailable():
    psycopg = pytest.importorskip("psycopg")
    db = FakePipelineDb(fail=psycopg.OperationalError("server closed the connection"))
    with pytest.raises(HandoffUnavailable) as caught:
        Handoff(connection=db).insert_changes([(handoff.build_payload({"desk_item_id": "x:1", "kind": "withdraw", "company_id": 1,
                                                                       "reviewer": "r"}), None)])
    assert caught.value.transient
    db.fail = psycopg.errors.CheckViolation("bad kind")
    with pytest.raises(HandoffUnavailable) as caught:
        Handoff(connection=db).statuses(company_id=1)
    assert not caught.value.transient


def test_non_postgres_alias_is_unavailable_not_a_crash(db):
    with pytest.raises(HandoffUnavailable):
        Handoff().statuses(company_id=1)  # tests run the handoff alias on SQLite


# ======================================================================================================== outbox
def test_wrong_verdict_is_queued_with_exact_decimal_and_published(reviewer, pipeline_db):
    v = _verdict(reviewer, Outcome.WRONG, value=EXACT, reason="sign")
    item = handoff.record_verdict(v, served_proof_id=42)
    assert item.desk_item_id == f"verdict:{v.pk}" and item.kind == "value_wrong"
    assert item.payload["proposed_value"] == "383285000000.1234" and item.payload["served_proof_id"] == 42
    assert item.payload["reviewer"] == "rev-a" and item.payload["reason"] == "sign"
    result = handoff.publish_pending()
    assert result["published"] == 1 and HandoffReceipt.objects.get(item=item).change_id == 1
    sent = pipeline_db.changes[item.desk_item_id]["params"]
    assert sent[handoff.COLUMNS.index("proposed_value")] == EXACT


def test_correct_verdict_is_never_published(reviewer, pipeline_db):
    v = _verdict(reviewer, Outcome.CORRECT)
    assert handoff.record_verdict(v) is None
    assert not HandoffItem.objects.exists() and handoff.publish_pending()["published"] == 0
    assert pipeline_db.changes == {}


def test_publish_is_idempotent(reviewer, pipeline_db):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    assert handoff.publish_pending()["published"] == 1
    assert handoff.publish_pending()["published"] == 0  # receipt recorded: nothing pending
    # the pipeline already has the row but the desk lost the receipt (crash after commit): re-send gets the same id
    pipeline_db.changes[item.desk_item_id]["id"] = 1
    assert Handoff(connection=pipeline_db).insert_changes([(item.payload, None)]) == [1]
    assert len(pipeline_db.changes) == 1
    assert handoff.record_verdict(Verdict.objects.get(pk=item.source_id)) == item  # same desk row -> same item


def test_failed_publish_is_retried_by_the_command(reviewer, pipeline_db):
    psycopg = pytest.importorskip("psycopg")
    pipeline_db.fail = psycopg.OperationalError("connection refused")
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    assert handoff.try_publish([item])["published"] == 0
    assert not HandoffReceipt.objects.exists()
    with pytest.raises(CommandError):
        call_command("publish_review_changes", stdout=StringIO())
    pipeline_db.fail = None
    out = StringIO()
    call_command("publish_review_changes", stdout=out)
    assert "sent now: 1" in out.getvalue() and HandoffReceipt.objects.filter(item=item).exists()
    out = StringIO()
    call_command("publish_review_changes", stdout=out)
    assert "unsent before: 0 · sent now: 0" in out.getvalue()


def test_try_publish_never_raises(reviewer):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    with patch("review.handoff.publish_pending", side_effect=RuntimeError("boom")):
        assert handoff.try_publish([item]) is None


def test_refused_change_does_not_block_the_others(reviewer):
    class Picky:
        def insert_changes(self, payloads):
            if any(p["desk_item_id"].startswith("proposal:") for p, _ in payloads):
                raise HandoffUnavailable("refused", transient=False)
            return list(range(1, len(payloads) + 1))

    a = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    p = handoff.record_proposal(_proposal(reviewer))
    b = handoff.record_addition(_addition(reviewer))
    result = handoff.publish_pending(handoff=Picky())
    assert (result["published"], result["failed"]) == (2, 1)
    assert set(HandoffReceipt.objects.values_list("item_id", flat=True)) == {a.pk, b.pk}
    assert p.pk not in set(HandoffReceipt.objects.values_list("item_id", flat=True))


@override_settings(REVIEW_PUBLISH_ENABLED=False)
def test_publish_switch_off_keeps_items_unsent(reviewer, pipeline_db):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    assert item is not None and handoff.publish_pending()["disabled"]
    assert pipeline_db.executed == [] and not HandoffReceipt.objects.exists()


# ======================================================================================================== revisions
def test_revision_supersedes_and_correct_withdraws(reviewer, pipeline_db):
    v1 = _verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale")
    first = handoff.record_verdict(v1)
    v2 = _verdict(reviewer, Outcome.WRONG, value=Decimal(6), reason="scale", supersedes=v1)
    second = handoff.record_verdict(v2)
    assert second.supersedes == first
    v3 = _verdict(reviewer, Outcome.CORRECT, supersedes=v2)
    withdrawal = handoff.record_verdict(v3)
    assert withdrawal.kind == "withdraw" and withdrawal.desk_item_id == f"withdraw:verdict:{v2.pk}" and withdrawal.supersedes == second
    assert handoff.record_verdict(_verdict(reviewer, Outcome.CORRECT, supersedes=v3)) is None  # nothing open any more
    handoff.publish_pending()
    ids = {k: v["id"] for k, v in pipeline_db.changes.items()}
    assert pipeline_db.changes[second.desk_item_id]["supersedes"] == ids[first.desk_item_id]
    assert pipeline_db.changes[withdrawal.desk_item_id]["supersedes"] == ids[second.desk_item_id]
    assert pipeline_db.changes[withdrawal.desk_item_id]["params"][1] == "withdraw"


def test_revision_waits_for_its_predecessor(reviewer):
    v1 = _verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale")
    first = handoff.record_verdict(v1)
    second = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(6), reason="scale", supersedes=v1))
    sent = []

    class Recorder:
        def insert_changes(self, payloads):
            sent.extend(payloads)
            return list(range(1, len(payloads) + 1))

    result = handoff.publish_pending(items=[second], handoff=Recorder())
    assert result == {"published": 0, "waiting": 1, "failed": 0, "error": "", "disabled": False} and sent == []
    handoff.publish_pending(handoff=Recorder(), batch_size=1)
    assert [(p["desk_item_id"], s) for p, s in sent] == [(first.desk_item_id, None), (second.desk_item_id, first.desk_item_id)]


def test_other_reviewers_changes_are_separate_chains(reviewer, reviewer_b):
    a = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    b = handoff.record_verdict(_verdict(reviewer_b, Outcome.WRONG, value=Decimal(7), reason="scale"))
    assert b.supersedes is None and a.chain_key != b.chain_key
    assert handoff.record_verdict(_verdict(reviewer_b, Outcome.CORRECT)).supersedes == b
    assert handoff.open_item(a.chain_key) == a


def test_kinds_of_mapping_and_addition_changes(reviewer):
    review = MappingReview.objects.create(company_id=7, ticker="ACME", accession=ACC, stmt="IS", report=4, line=3, tag="Revenues",
                                          plabel="Net sales", our_decision="concept", our_data_point="revenue", outcome=Outcome.WRONG,
                                          right_target_kind=MappingReview.Target.DATA_POINT, right_data_point="other_revenue",
                                          reviewer=reviewer)
    item = handoff.record_mapping_review(review)
    assert item.kind == "mapping_change" and item.payload["proposed_data_point"] == "other_revenue"
    assert (item.fsn_report, item.fsn_line, item.payload["tag"]) == (4, 3, "Revenues")
    correct = MappingReview.objects.create(company_id=7, ticker="ACME", accession=ACC, stmt="IS", report=4, line=3, tag="Revenues",
                                           outcome=Outcome.CORRECT, reviewer=reviewer, supersedes=review)
    assert handoff.record_mapping_review(correct).kind == "withdraw"
    p1 = _proposal(reviewer)
    first = handoff.record_proposal(p1)
    assert first.kind == "mapping_change" and first.payload["proposed_data_point"] == "other_income"
    assert handoff.record_proposal(_proposal(reviewer, supersedes=p1, data_point="other_nonop")).supersedes == first
    a1 = _addition(reviewer)
    added = handoff.record_addition(a1)
    assert added.kind == "new_field" and added.payload["proposed_value"] == "12500000.0"
    assert handoff.record_addition(_addition(reviewer, supersedes=a1, printed=Decimal("13"))).supersedes == added


# ======================================================================================================== lead gate
@override_settings(REVIEW_LEAD_GATE=True)
def test_lead_gate_on_publishes_only_after_the_lead(reviewer, lead):
    v = _verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale")
    assert handoff.record_verdict(v) is None
    assert handoff.record_addition(_addition(reviewer)) is None
    adj = Adjudication.objects.create(company_id=7, ticker="ACME", data_point="revenue", grain="FY", period_end=PE, lead=lead,
                                      outcome=Outcome.WRONG, reason="scale", correct_value=Decimal("5.5"), served_value=Decimal(100))
    item = handoff.record_adjudication(adj)
    assert item.desk_item_id == f"adjudication:{adj.pk}" and item.payload["proposed_value"] == "5.5"
    later = Adjudication.objects.create(company_id=7, ticker="ACME", data_point="revenue", grain="FY", period_end=PE, lead=lead,
                                        outcome=Outcome.CORRECT, served_value=Decimal(100))
    assert handoff.record_adjudication(later).kind == "withdraw"
    addition = Addition.objects.get()
    decision = LeadDecision.objects.create(target_type="addition", target_id=addition.pk, company_id=7, lead=lead,
                                           decision=LeadDecision.Decision.CONFIRMED_CORRECTED, corrected_value=Decimal("13000000"),
                                           note="scale")
    sent = handoff.record_lead_decision(decision, addition)
    assert sent.desk_item_id == f"decision:{decision.pk}" and sent.reviewer == reviewer
    assert sent.payload["proposed_value"] == "13000000" and "Confirmed by lead lead-1" in sent.payload["note"]
    rejected = LeadDecision.objects.create(target_type="addition", target_id=addition.pk, company_id=7, lead=lead,
                                           decision=LeadDecision.Decision.REJECTED, note="no")
    assert handoff.record_lead_decision(rejected, addition).supersedes == sent


def test_lead_gate_off_ignores_lead_steps(reviewer, lead):
    adj = Adjudication.objects.create(company_id=7, ticker="ACME", data_point="revenue", grain="FY", period_end=PE, lead=lead,
                                      outcome=Outcome.WRONG, reason="scale", correct_value=Decimal("5.5"))
    assert handoff.record_adjudication(adj) is None
    assert handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale")) is not None


# ======================================================================================================== statuses
def test_status_mapping_and_local_states(reviewer, pipeline_db):
    sent = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale", data_point="revenue"))
    live = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale", data_point="cogs"))
    failed = handoff.record_proposal(_proposal(reviewer))
    handoff.publish_pending()
    unsent = handoff.record_addition(_addition(reviewer))
    ids = {k: v["id"] for k, v in pipeline_db.changes.items()}
    at = datetime(2026, 12, 25, tzinfo=timezone.utc)
    pipeline_db.status[ids[live.desk_item_id]] = {"status": "live", "detail": "Now served from the filing.", "filing_value": Decimal(5),
                                                  "new_value": Decimal(5), "created_at": at}
    pipeline_db.status[ids[failed.desk_item_id]] = {"status": "proof_failed", "detail": "The filing prints 7."}
    rows, error = handoff.describe([sent, live, failed, unsent])
    by = {r["item"].pk: r for r in rows}
    assert error == ""
    assert (by[sent.pk]["status"], by[sent.pk]["label"]) == ("sent", "Sent, waiting for the pipeline")
    assert (by[live.pk]["label"], by[live.pk]["terminal"], by[live.pk]["new_value"]) == ("Live", True, Decimal(5))
    assert by[failed.pk]["label"] == "Filing doesn't support this" and by[failed.pk]["tone"] == "bad"
    assert by[unsent.pk]["label"] == "Not yet sent" and by[unsent.pk]["can_withdraw"]
    assert handoff.label_of("confirmed_wrong") == "Filing confirms you're right — fix queued"
    assert handoff.label_of("needs_human") == "Needs a person" and handoff.label_of("checking") == "Checking against the filing"
    handoff.withdraw(sent, reviewer)
    rows, _ = handoff.describe([sent])
    assert rows[0]["status"] == "withdrawn" and not rows[0]["can_withdraw"]


def test_describe_survives_pipeline_outage(reviewer):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    HandoffReceipt.objects.create(item=item, change_id=9)
    rows, error = handoff.describe([item])  # handoff alias is SQLite in tests -> unavailable
    assert error and rows[0]["status"] == "sent"


# ======================================================================================================== pages
class _Row(dict):
    def __missing__(self, key):  # a warehouse row has many more columns; the ones not set here are null
        return None


def _cell_page(proof_id=42):
    cell = _Row({"display": "SHOWN_VALUE", "ticker": "ACME", "cik": "0000000007", "statement": "income_statement",
            "shown_value": Decimal("100"), "evidence_accession": ACC, "shown_accession": ACC, "pipeline_verdict": "PROVEN",
            "proof_id": proof_id})
    return {"cell": cell, "certificate": None, "neighbours": {"report": None, "lines": []}, "table": None}


def test_wrong_verdict_from_the_cell_page_is_sent_and_correct_is_not(client, reviewer, pipeline_db):
    client.force_login(reviewer)
    wh = MagicMock()
    wh.cell_page.return_value = _cell_page()
    url = reverse("review:cell", args=[7, "revenue", "FY", PE.isoformat()])
    with patch("review.views._wh", return_value=wh):
        assert client.post(url, {"outcome": "wrong", "reason": "sign", "reviewer_value": "-100.5"}).status_code == 302
    item = HandoffItem.objects.get()
    assert item.payload["served_proof_id"] == 42 and item.payload["proposed_value"] == "-100.5"
    assert HandoffReceipt.objects.filter(item=item).exists()  # published right after the save
    with patch("review.views._wh", return_value=wh):
        client.post(url, {"outcome": "correct"})
    assert list(HandoffItem.objects.values_list("kind", flat=True).order_by("id")) == ["value_wrong", "withdraw"]
    assert pipeline_db.changes[f"withdraw:{item.desk_item_id}"]["supersedes"] == 1


def test_save_survives_pipeline_outage(client, reviewer):
    client.force_login(reviewer)
    wh = MagicMock()
    wh.cell_page.return_value = _cell_page()
    with patch("review.views._wh", return_value=wh):
        response = client.post(reverse("review:cell", args=[7, "revenue", "FY", PE.isoformat()]),
                               {"outcome": "wrong", "reason": "sign", "reviewer_value": "1"})
    assert response.status_code == 302
    assert Verdict.objects.count() == 1 and HandoffItem.objects.count() == 1 and not HandoffReceipt.objects.exists()


def test_my_changes_page_reviewer_sees_own_lead_sees_all(client, reviewer, reviewer_b, lead, pipeline_db):
    mine = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    theirs = handoff.record_proposal(_proposal(reviewer_b))
    handoff.publish_pending()
    pipeline_db.status[pipeline_db.changes[mine.desk_item_id]["id"]] = {"status": "confirmed_wrong",
                                                                        "detail": "The filing prints 5 on R4 line 1."}
    client.force_login(reviewer)
    response = client.get(reverse("review:changes"))
    assert response.status_code == 200
    assert [r["item"].pk for r in response.context["rows"]] == [mine.pk]
    body = response.content.decode()
    assert "Filing confirms you&#x27;re right — fix queued" in body and "The filing prints 5 on R4 line 1." in body
    assert "My changes" in body
    client.force_login(lead)
    response = client.get(reverse("review:changes"))
    assert {r["item"].pk for r in response.context["rows"]} == {mine.pk, theirs.pk}
    response = client.get(reverse("review:changes"), {"reviewer": reviewer_b.pk})
    assert [r["item"].pk for r in response.context["rows"]] == [theirs.pk]
    response = client.get(reverse("review:changes"), {"status": "confirmed_wrong"})
    assert [r["item"].pk for r in response.context["rows"]] == [mine.pk]


def test_withdraw_from_my_changes(client, reviewer, reviewer_b, pipeline_db):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    client.force_login(reviewer_b)
    assert client.post(reverse("review:change_withdraw", args=[item.pk])).status_code == 403
    client.force_login(reviewer)
    assert client.get(reverse("review:change_withdraw", args=[item.pk])).status_code == 405
    assert client.post(reverse("review:change_withdraw", args=[item.pk])).status_code == 302
    assert HandoffItem.objects.filter(kind="withdraw", supersedes=item).count() == 1
    assert {f"withdraw:{item.desk_item_id}", item.desk_item_id} == set(pipeline_db.changes)
    client.post(reverse("review:change_withdraw", args=[item.pk]))
    assert HandoffItem.objects.filter(kind="withdraw").count() == 1
    rows = client.get(reverse("review:changes")).context["rows"]
    assert rows[0]["status"] == "withdrawn"


def test_home_lists_open_changes(client, reviewer, pipeline_db):
    item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    done = handoff.record_proposal(_proposal(reviewer))
    handoff.publish_pending()
    pipeline_db.status[pipeline_db.changes[done.desk_item_id]["id"]] = {"status": "live"}
    client.force_login(reviewer)
    with patch("review.views._wh", return_value=MagicMock(company_cells=MagicMock(return_value=[]))):
        response = client.get(reverse("review:home"))
    changes = [i for i in response.context["open_items"] if i.get("css", "").startswith("tone-")]
    assert [i["url"] for i in changes] == [reverse("review:changes") + f"#ch-{item.pk}"]
    assert "Sent, waiting for the pipeline" in response.content.decode()


def test_badges_on_statements_view_and_cell_page(client, reviewer, reviewer_b, pipeline_db):
    from review.views_changes import attach_statement_badges

    cell_item = handoff.record_verdict(_verdict(reviewer, Outcome.WRONG, value=Decimal(5), reason="scale"))
    line_item = handoff.record_proposal(_proposal(reviewer))
    other = handoff.record_verdict(_verdict(reviewer_b, Outcome.WRONG, value=Decimal(9), reason="scale", data_point="cogs"))
    handoff.publish_pending()
    badges = handoff.company_badges(reviewer, False, 7)
    assert set(badges["cells"]) == {("revenue", "FY", PE)}  # a reviewer never sees another reviewer's change
    assert set(badges["lines"]) == {(ACC, 4, 9)}
    served = {"data_point": "revenue", "grain": "FY", "period_end": PE}
    statements = [{"rows": [{"report": 4, "line": 9, "cells": [{"served": served}, {"served": None}]},
                            {"report": 4, "line": 10, "cells": []}]}]
    attach_statement_badges(statements, badges, ACC)
    rows = statements[0]["rows"]
    assert rows[0]["change"]["item"] == line_item and rows[0]["cells"][0]["change"]["item"] == cell_item
    assert rows[1]["change"] is None and "change" not in rows[0]["cells"][1]
    assert set(handoff.company_badges(reviewer_b, True, 7)["cells"]) == {("revenue", "FY", PE), ("cogs", "FY", PE)}
    assert other.pk

    # the templates render the badge
    from django.template.loader import render_to_string
    html = render_to_string("review/_change_badge.html", {"change": rows[0]["change"]})
    assert "Sent, waiting for the pipeline" in html and f"#ch-{line_item.pk}" in html
    client.force_login(reviewer)
    wh = MagicMock()
    wh.cell_page.return_value = _cell_page()
    with patch("review.views._wh", return_value=wh), patch("review.views.cell_thread_context", return_value={}):
        response = client.get(reverse("review:cell", args=[7, "revenue", "FY", PE.isoformat()]))
    assert response.status_code == 200 and response.context["cell_change"]["item"] == cell_item
    assert "your change:" in response.content.decode()
