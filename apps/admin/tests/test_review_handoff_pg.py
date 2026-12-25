"""review.change round trip against real Postgres: publish -> pipeline writes a status -> statuses() / describe().

Needs SCROONER_TEST_DATABASE_URL (CI's Postgres 16 service). Creates a throwaway database with the contract DDL
(review.change, review.change_status, review.change_current; pipeline migration 0151 owns the real one) and, when the
test user may create roles, a throwaway writer role with exactly the desk's grants (INSERT on review.change, SELECT on
the three objects). Drops both afterwards. Never the live database.
"""
import os
from pathlib import Path
import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402

from review import handoff  # noqa: E402
from review.handoff import Handoff, HandoffUnavailable  # noqa: E402
from review.models import Outcome, Verdict  # noqa: E402
from review.models_handoff import HandoffReceipt  # noqa: E402

BASE_URL = os.getenv("SCROONER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="SCROONER_TEST_DATABASE_URL not set (CI Postgres service)")

CONTRACT_DDL = """
create schema review;
create table review.change (
    id bigserial primary key,
    desk_item_id text unique not null,
    kind text not null check (kind in ('value_wrong', 'mapping_change', 'new_field', 'withdraw')),
    company_id bigint not null, cik text, ticker text, data_point text, grain text, period_end date, accession text,
    fsn_report int, fsn_line int, tag text, proposed_data_point text, proposed_value numeric, proposed_unit text,
    served_value numeric, served_proof_id bigint, reason text, note text, reviewer text not null,
    supersedes bigint references review.change(id), submitted_at timestamptz not null default now());
create table review.change_status (
    id bigserial primary key, change_id bigint not null references review.change(id),
    status text not null check (status in ('received', 'checking', 'confirmed_wrong', 'rule_proposed', 'live',
                                           'proof_failed', 'needs_human', 'superseded', 'withdrawn')),
    detail text, filing_value numeric, new_value numeric, rule_id text, proof_id bigint, cell_state text,
    produced_by text, versions jsonb, created_at timestamptz not null default now());
create view review.change_current as
    select distinct on (change_id) * from review.change_status order by change_id, created_at desc, id desc;
"""

# The real migration is the contract: when the monorepo is checked out, run it instead of the copy above, so the desk
# and the pipeline can never drift apart silently.
MIGRATION = Path(__file__).resolve().parents[3] / "pipeline" / "db" / "pending" / "0151_review_desk_feedback_loop.sql"
if MIGRATION.exists():
    CONTRACT_DDL = MIGRATION.read_text()

EXACT = Decimal("383285000000.1234")
PE = date(2024, 12, 31)


@pytest.fixture(scope="module")
def pg():
    name = f"review_handoff_fixture_{uuid.uuid4().hex[:10]}"
    role = f"review_desk_writer_t{uuid.uuid4().hex[:8]}"
    password = uuid.uuid4().hex
    admin = psycopg.connect(BASE_URL, autocommit=True)
    admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    url = psycopg.conninfo.make_conninfo(BASE_URL, dbname=name)
    owner = psycopg.connect(url, autocommit=True)
    writer = None
    try:
        owner.execute(CONTRACT_DDL)
        try:
            owner.execute(sql.SQL("create role {} login password {}").format(sql.Identifier(role), sql.Literal(password)))
        except psycopg.errors.InsufficientPrivilege:
            role = None
        if role:
            for stmt in ("grant usage on schema review to {r}", "grant insert, select on review.change to {r}",
                         "grant usage on sequence review.change_id_seq to {r}",
                         "grant select on review.change_status, review.change_current to {r}"):
                owner.execute(sql.SQL(stmt).format(r=sql.Identifier(role)))
            writer = psycopg.connect(psycopg.conninfo.make_conninfo(url, user=role, password=password), autocommit=True)
        yield {"owner": owner, "writer": writer or owner, "least_privilege": writer is not None}
    finally:
        if writer is not None:
            writer.close()
        owner.close()
        admin.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))
        if role:
            admin.execute(sql.SQL("drop role if exists {}").format(sql.Identifier(role)))
        admin.close()


@pytest.fixture
def desk(pg, django_user_model, db):
    user = django_user_model.objects.create_user("rev-pg", password="safe-test-password")
    with patch("review.handoff.Handoff", lambda *a, **k: Handoff(connection=pg["writer"])):
        yield user


def _wrong(user, value, supersedes=None):
    return Verdict.objects.create(company_id=7, ticker="ACME", cik="0000000007", data_point="revenue", statement="income_statement",
                                  grain="FY", period_end=PE, reviewer=user, outcome=Outcome.WRONG, reason="sign",
                                  reviewer_value=value, served_value=Decimal("100.5"), accession="0000000007-25-000001",
                                  supersedes=supersedes)


def test_publish_status_round_trip(pg, desk):
    owner = pg["owner"]
    v1 = _wrong(desk, EXACT)
    first = handoff.record_verdict(v1, served_proof_id=42)
    second = handoff.record_verdict(_wrong(desk, Decimal("-1.5"), supersedes=v1))
    assert handoff.publish_pending()["published"] == 2
    rows = owner.execute("select id, desk_item_id, kind, proposed_value, served_value, served_proof_id, period_end, supersedes, reviewer "
                         "from review.change order by id").fetchall()
    assert [(r[1], r[2]) for r in rows] == [(first.desk_item_id, "value_wrong"), (second.desk_item_id, "value_wrong")]
    assert rows[0][3] == EXACT and isinstance(rows[0][3], Decimal) and rows[0][4] == Decimal("100.5") and rows[0][5] == 42
    assert rows[0][6] == PE and rows[1][7] == rows[0][0] and rows[0][8] == "rev-pg"

    # idempotent: sending again inserts nothing and returns the same ids
    again = Handoff(connection=pg["writer"]).insert_changes([(first.payload, None), (second.payload, first.desk_item_id)])
    assert again == [rows[0][0], rows[1][0]]
    assert owner.execute("select count(*) from review.change").fetchone()[0] == 2

    # the pipeline writes statuses; the desk reads the newest per change
    change_id = HandoffReceipt.objects.get(item=second).change_id
    owner.execute("insert into review.change_status (change_id, status, detail, produced_by, created_at) values (%s, 'received', 'Got it.', 'test', now() - interval '1 minute')",
                  [change_id])
    owner.execute("insert into review.change_status (change_id, status, detail, produced_by, filing_value, new_value) "
                  "values (%s, 'live', 'Now served from R4 line 1.', 'test', -1.5, -1.5)", [change_id])
    statuses = Handoff(connection=pg["writer"]).statuses(reviewer="rev-pg")
    by = {s["desk_item_id"]: s for s in statuses}
    assert by[second.desk_item_id]["status"] == "live" and by[second.desk_item_id]["new_value"] == Decimal("-1.5")
    assert by[first.desk_item_id]["status"] is None
    rows, error = handoff.describe([first, second])
    labels = {r["item"].pk: r["label"] for r in rows}
    assert error == "" and labels == {first.pk: "Superseded", second.pk: "Live"}

    # withdraw goes through as its own change pointing at the open one
    third = handoff.record_verdict(Verdict.objects.create(
        company_id=7, ticker="ACME", data_point="revenue", grain="FY", period_end=PE, reviewer=desk, outcome=Outcome.CORRECT,
        served_value=Decimal("100.5"), supersedes=Verdict.objects.get(pk=second.source_id)))
    handoff.try_publish([third])
    kind, parent = owner.execute("select kind, supersedes from review.change where desk_item_id = %s", [third.desk_item_id]).fetchone()
    assert kind == "withdraw" and parent == change_id


def test_writer_role_cannot_update_delete_or_write_statuses(pg):
    if not pg["least_privilege"]:
        pytest.skip("test user may not create roles")
    writer = pg["writer"]
    for statement in ("update review.change set note = 'x'", "delete from review.change",
                      "insert into review.change_status (change_id, status) values (1, 'live')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement)


def test_refused_insert_is_not_transient(pg, desk):
    bad = handoff.build_payload({"desk_item_id": "bad:1", "kind": "not_a_kind", "company_id": 7, "reviewer": "r"})
    with pytest.raises(HandoffUnavailable) as caught:
        Handoff(connection=pg["writer"]).insert_changes([(bad, None)])
    assert not caught.value.transient
    assert pg["writer"].execute("select 1").fetchone() == (1,)  # the connection is usable after the rolled-back batch
