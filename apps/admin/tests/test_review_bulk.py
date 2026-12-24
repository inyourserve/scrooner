"""Reviewer Desk v2: bulk Correct (column / row), the path-to-done grid and its reconciliation with sign-off, home."""
from collections import Counter
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from review import bulk, outcomes, views, views_lead
from review.models import (Adjudication, AppendOnlyError, BatchAssignment, BatchCell, BulkAction, CompanyAssignment,
                           Outcome, ReviewBatch, Verdict)
from review.roles import LEAD, REVIEWER

CID = 7
ACC = "0000320193-24-000123"
P24, P23 = date(2024, 9, 28), date(2023, 9, 30)
COLS = [{"ddate": date(2024, 9, 30), "qtrs": 4, "label": "FY to 2024-09-30", "grain": "FY"},
        {"ddate": date(2023, 9, 30), "qtrs": 4, "label": "FY to 2023-09-30", "grain": "FY"}]


def served(dp, period, value, fsn_line=3, statement="income_statement"):
    return {"company_id": CID, "data_point": dp, "grain": "FY", "period_end": period, "display": "SHOWN_VALUE",
            "shown_value": Decimal(value), "fsn_line": fsn_line, "statement": statement, "evidence_accession": ACC,
            "shown_accession": ACC, "pipeline_verdict": "PROVEN", "display_order": 1, "display_label": dp.title(), "fsn_stmt": "IS"}


def vcell(fsn, cell=None, sec_state="match", role="line"):
    return {"fsn": None if fsn is None else Decimal(fsn), "sec": None, "sec_state": sec_state, "served": cell,
            "served_role": role if cell else None,
            "served_matches": bool(cell) and role == "line" and fsn is not None and cell["shown_value"] == Decimal(fsn)}


def build():
    """Two columns, six mapped lines. Column FY2024: revenue ok, cogs ok, opex SEC differs, tax ours differs,
    interest no FSN position, other_income ok (sample cell). Row revenue also has FY2022 outside the filing."""
    cells = {
        ("revenue", P24): served("revenue", P24, 100), ("revenue", P23): served("revenue", P23, 90),
        ("revenue", date(2022, 9, 24)): served("revenue", date(2022, 9, 24), 80),
        ("cogs", P24): served("cogs", P24, 60), ("cogs", P23): served("cogs", P23, 55),
        ("opex", P24): served("opex", P24, 20), ("tax", P24): served("tax", P24, 7),
        ("interest", P24): served("interest", P24, 3, fsn_line=None), ("other_income", P24): served("other_income", P24, 1),
    }

    def row(line, dp, fsn24, fsn23=None, sec24="match"):
        return {"report": 2, "line": line, "stmt": "IS", "plabel": dp.title(), "tag": f"us-gaap:{dp}", "status": "mapped",
                "unit": "", "scale": 1,
                "mapping": [{"decision": "concept", "data_point": dp}], "data_points": [dp],
                "cells": [vcell(fsn24, cells.get((dp, P24)), sec_state=sec24), vcell(fsn23, cells.get((dp, P23)))]}
    rows = [row(1, "revenue", 100, 90), row(2, "cogs", 60, 55), row(3, "opex", 20, sec24="differs"),
            row(4, "tax", 8), row(5, "interest", 3), row(6, "other_income", 1),
            {"report": 2, "line": 7, "stmt": "IS", "plabel": "Unmapped", "tag": "x:y", "status": "unmapped", "mapping": [], "unit": "", "scale": 1,
             "data_points": [], "cells": [vcell(5), vcell(6)]}]
    statement = {"report": 2, "stmt": "IS", "stmt_name": "Income statement", "shortname": "Statements of operations",
                 "columns": [dict(c) for c in COLS], "rows": rows}
    return {"company": {"company_id": CID, "ticker": "ACME", "cik": "0000000007", "company_name": "Acme"},
            "filings": [{"accession": ACC}], "filing": {"accession": ACC, "period": P24},
            "view": {"statements": [statement], "counts": {"unmapped": 1}, "data_point_labels": {}}, "cells": list(cells.values())}


def make_user(name, role=REVIEWER):
    user = get_user_model().objects.create_user(name, password="x-Long-Pass-2026")
    user.groups.add(Group.objects.get(name=role))
    return user


@contextmanager
def warehouse(page=None, positions=None):
    page = page or build()
    wh = MagicMock()
    with patch("review.views._wh", return_value=wh), \
            patch("review.views.load_filing_view", lambda *_a, **_k: page), \
            patch("review.bulk.positions", lambda *_a, **_k: positions or {}):
        yield page


def column_params(**extra):
    return {"scope": "column", "filing": ACC, "report": 2, "period": "2024-09-30", "qtrs": 4, **extra}


def post_bulk(client, params, expected):
    return client.post(reverse("review:bulk", args=[CID]), {**params, "expected": expected})


@pytest.fixture
def reviewer(client, db):
    user = make_user("r1@example.com")
    client.force_login(user)
    return user


# ======================================================================================================== bulk verify
def test_column_bulk_writes_one_correct_verdict_per_eligible_cell(client, reviewer):
    with warehouse():
        response = post_bulk(client, column_params(note="printed p. 52"), 3)
    assert response.status_code == 302
    action = BulkAction.objects.get()
    rows = list(Verdict.objects.order_by("data_point"))
    # revenue, cogs, other_income; opex (SEC differs), tax (ours differs), interest (no position) are left out
    assert [v.data_point for v in rows] == ["cogs", "other_income", "revenue"]
    assert all(v.outcome == Outcome.CORRECT and v.bulk_id == action.pk and v.reviewer == reviewer and v.batch is None for v in rows)
    assert [v.served_value for v in rows] == [Decimal(60), Decimal(1), Decimal(100)]
    assert action.count == 3 and action.scope == "column" and action.accession == ACC and action.period == date(2024, 9, 30)
    assert action.note == "printed p. 52"
    reasons = {e["data_point"]: e["reason"] for e in action.excluded}
    assert reasons == {"opex": bulk.SEC_DIFFERS, "tax": bulk.OURS_DIFFERS, "interest": bulk.NO_POSITION}


def test_bulk_excludes_own_wrong_adjudicated_wrong_and_open_sample_cells(client, reviewer):
    other = make_user("r2@example.com")
    lead = make_user("lead@example.com", LEAD)
    Verdict.objects.create(company_id=CID, data_point="revenue", grain="FY", period_end=P24, reviewer=reviewer,
                           outcome=Outcome.WRONG, reason="sign", served_value=Decimal(100))
    Adjudication.objects.create(company_id=CID, data_point="cogs", grain="FY", period_end=P24, lead=lead,
                                outcome=Outcome.WRONG, reason="scale", served_value=Decimal(60))
    batch = ReviewBatch.objects.create(name="s", seed="1", sample_size=1, double_share=Decimal(0))
    cell = BatchCell.objects.create(batch=batch, company_id=CID, data_point="other_income", statement="income_statement",
                                    grain="FY", period_end=P24, stratum="x", position=0)
    BatchAssignment.objects.create(cell=cell, reviewer=other)
    with warehouse():
        response = client.get(reverse("review:bulk", args=[CID]), column_params(partial=1))
    reasons = {i["cell"]["data_point"]: i["reason"] for i in response.context["excluded"]}
    assert reasons["revenue"] == bulk.WRONG and reasons["cogs"] == bulk.WRONG and reasons["other_income"] == bulk.SAMPLE
    assert response.context["eligible"] == []
    assert b"Record Correct on 0 cells" in response.content


def test_reviewer_does_not_learn_another_reviewers_blind_wrong(client, reviewer):
    other = make_user("r2@example.com")
    Verdict.objects.create(company_id=CID, data_point="revenue", grain="FY", period_end=P24, reviewer=other,
                           outcome=Outcome.WRONG, reason="sign", served_value=Decimal(100))
    with warehouse():
        response = client.get(reverse("review:bulk", args=[CID]), column_params())
    assert "revenue" in {i["cell"]["data_point"] for i in response.context["eligible"]}


def test_reviewer_cannot_bulk_a_company_assigned_blind_to_other_reviewers(client, reviewer):
    a, b = make_user("a@example.com"), make_user("b@example.com")
    for user in (a, b):
        CompanyAssignment.objects.create(company_id=CID, reviewer=user)
    with warehouse():
        assert client.get(reverse("review:bulk", args=[CID]), column_params()).status_code == 403
        assert post_bulk(client, column_params(), 3).status_code == 403
    assert not Verdict.objects.exists() and not BulkAction.objects.exists()
    CompanyAssignment.objects.create(company_id=CID, reviewer=reviewer)  # once assigned, the reviewer may
    with warehouse():
        assert post_bulk(client, column_params(), 3).status_code == 302
    assert Verdict.objects.filter(reviewer=reviewer).count() == 3


def test_stale_confirm_count_writes_nothing(client, reviewer):
    with warehouse():
        response = post_bulk(client, column_params(), 5)
    assert response.status_code == 409
    assert not Verdict.objects.exists() and not BulkAction.objects.exists()


def test_bulk_is_append_only_and_skips_cells_already_correct(client, reviewer):
    with warehouse():
        post_bulk(client, column_params(), 3)
        again = client.get(reverse("review:bulk", args=[CID]), column_params())
    assert again.context["eligible"] == [] and len(again.context["already"]) == 3
    first = list(Verdict.objects.order_by("id"))
    # the served value of revenue changes: the old verdict no longer counts, a new bulk adds a superseding row
    page = build()
    for st in page["view"]["statements"]:
        for row in st["rows"]:
            for c in row["cells"]:
                if c["served"] and c["served"]["data_point"] == "revenue" and c["served"]["period_end"] == P24:
                    c["served"]["shown_value"] = Decimal(101)
                    c["fsn"] = Decimal(101)
                    c["served_matches"] = True
    with warehouse(page):
        assert post_bulk(client, column_params(), 1).status_code == 302
    assert Verdict.objects.count() == 4 and BulkAction.objects.count() == 2
    newest = Verdict.objects.order_by("-id").first()
    revenue_first = next(v for v in first if v.data_point == "revenue")
    assert newest.data_point == "revenue" and newest.served_value == Decimal(101) and newest.supersedes_id == revenue_first.pk
    assert list(Verdict.objects.filter(pk__in=[v.pk for v in first]).values_list("served_value", flat=True).order_by("id")) == \
        [v.served_value for v in first]  # earlier rows untouched
    with pytest.raises(AppendOnlyError):
        BulkAction.objects.all().update(count=0)
    with pytest.raises(AppendOnlyError):
        BulkAction.objects.first().delete()


def test_row_bulk_covers_every_served_year_and_checks_years_outside_the_filing(client, reviewer):
    positions = {("revenue", "FY", date(2022, 9, 24)): {"fsn_line": 3, "position_value": Decimal(80), "shown_value": Decimal(80)}}
    params = {"scope": "row", "filing": ACC, "report": 2, "line": 1}
    with warehouse(positions=positions):
        assert post_bulk(client, params, 3).status_code == 302
    assert sorted(Verdict.objects.values_list("period_end", flat=True)) == [date(2022, 9, 24), P23, P24]
    action = BulkAction.objects.get()
    assert action.scope == "row" and action.line == 1 and action.data_points == ["revenue"]


def test_row_bulk_excludes_out_of_filing_year_whose_position_value_differs(client, reviewer):
    positions = {("revenue", "FY", date(2022, 9, 24)): {"fsn_line": 3, "position_value": Decimal(79), "shown_value": Decimal(80)}}
    with warehouse(positions=positions):
        response = client.get(reverse("review:bulk", args=[CID]), {"scope": "row", "filing": ACC, "report": 2, "line": 1})
    assert [(i["cell"]["period_end"], i["reason"]) for i in response.context["excluded"]] == [(date(2022, 9, 24), bulk.OURS_DIFFERS)]
    assert len(response.context["eligible"]) == 2


def test_unknown_column_or_line_is_404(client, reviewer):
    with warehouse():
        assert client.get(reverse("review:bulk", args=[CID]), column_params(period="2020-01-31")).status_code == 404
        assert client.get(reverse("review:bulk", args=[CID]), {"scope": "row", "filing": ACC, "report": 2, "line": 7}).status_code == 404
        assert client.get(reverse("review:bulk", args=[CID]), column_params(scope="cell")).status_code == 404


def test_statements_page_shows_column_buttons_with_eligible_counts(client, reviewer):
    page = build()
    with patch("review.views._wh", return_value=MagicMock()), \
            patch("review.views._company_page_data", lambda *_a, **_k: {**page, "all_cells": page["cells"], "served_cells": page["cells"]}):
        response = client.get(reverse("review:company", args=[CID]), {"show": "all", "filing": ACC})
    assert response.status_code == 200
    cols = response.context["view"]["statements"][0]["columns"]
    assert [c["bulk"]["eligible"] for c in cols] == [3, 2]
    html = response.content.decode()
    assert "Column matches (3)" in html and "Row correct for all years" in html
    assert "data-bulk-dialog" in html


# ======================================================================================================== path to done
def _mixed_states(reviewer):
    """A served set with every bucket: correct, wrong (adjudicated), needs lead, in review, final unsure, unreviewed."""
    other = make_user("r2@example.com")
    lead = make_user("lead@example.com", LEAD)
    cells = [served(dp, date(year, 9, 30), 10 + year) for dp in ("revenue", "cogs") for year in range(2015, 2025)]
    cells += [served("assets", date(year, 9, 30), 5, statement="balance_sheet") for year in (2019, 2024)]

    def v(cell, user, outcome, **kw):
        Verdict.objects.create(company_id=CID, data_point=cell["data_point"], grain="FY", period_end=cell["period_end"],
                               reviewer=user, outcome=outcome, served_value=cell["shown_value"], **kw)
    for cell in cells[:6]:
        v(cell, reviewer, Outcome.CORRECT)
        v(cell, other, Outcome.CORRECT)
    v(cells[6], reviewer, Outcome.WRONG, reason="sign")
    Adjudication.objects.create(company_id=CID, data_point=cells[6]["data_point"], grain="FY", period_end=cells[6]["period_end"],
                                lead=lead, outcome=Outcome.WRONG, reason="sign", served_value=cells[6]["shown_value"])
    v(cells[7], reviewer, Outcome.CORRECT)
    v(cells[7], other, Outcome.WRONG, reason="sign")              # needs lead
    v(cells[8], reviewer, Outcome.CORRECT)                         # in review (two expected)
    v(cells[9], reviewer, Outcome.UNSURE)
    v(cells[9], other, Outcome.UNSURE)                             # final unsure
    v(cells[10], reviewer, Outcome.CORRECT)
    cells[10] = {**cells[10], "shown_value": Decimal(1)}           # value changed since: back to unreviewed
    for user in (reviewer, other):
        CompanyAssignment.objects.create(company_id=CID, reviewer=user)
    return cells


def test_progress_grid_reconciles_exactly_with_signoff_counts(reviewer):
    cells = _mixed_states(reviewer)
    states = outcomes.company_cell_states(CID, cells, expected_reviews=2)
    grid = views.progress_grid(cells, states)
    slots = Counter(i["bucket"] for block in grid["blocks"] for row in block["rows"] for slot in row["slots"] for i in slot)
    keys = [bulk.cell_key(i["cell"]) for block in grid["blocks"] for row in block["rows"] for slot in row["slots"] for i in slot]
    assert len(keys) == len(set(keys)) == len(cells)        # every served cell exactly once
    assert grid["years"] == list(range(2015, 2025))

    wh = MagicMock()
    wh.company_overview.return_value = {"company": {"company_id": CID, "ticker": "ACME"}, "cells": cells}
    with patch("review.views_lead.Warehouse", return_value=wh):
        st = views_lead._signoff_state(CID)
    by_state = {k: len(v) for k, v in st["by_state"].items()}
    progress = outcomes.progress_from_states(states)
    assert dict(slots) == {k: n for k, n in outcomes.bucket_counts(states).items() if n}
    assert slots[outcomes.CORRECT] + slots[outcomes.WRONG] + slots[outcomes.FINAL_OTHER] == by_state[outcomes.FINAL] == progress["final"]
    assert slots[outcomes.WRONG] == st["wrong"] == progress["wrong"] == 1
    assert slots[outcomes.NEEDS_LEAD] == by_state[outcomes.NEEDS_LEAD] == 1
    assert slots[outcomes.IN_REVIEW] == by_state[outcomes.IN_REVIEW] == 1
    assert slots[outcomes.UNREVIEWED] == by_state[outcomes.UNREVIEWED] == len(cells) - 10
    assert slots[outcomes.CORRECT] == 6 and slots[outcomes.FINAL_OTHER] == 1


def test_progress_page_renders_and_blind_reviewer_sees_only_own_verdicts(client, reviewer):
    cells = _mixed_states(reviewer)
    data = {"company": {"company_id": CID, "ticker": "ACME", "company_name": "Acme", "cik": "7"}, "filings": [],
            "all_cells": cells, "served_cells": cells}
    with patch("review.views._wh", return_value=MagicMock()), patch("review.views._company_page_data", lambda *_a, **_k: data):
        client.force_login(reviewer)
        response = client.get(reverse("review:company", args=[CID]), {"view": "progress", "state": "unreviewed"})
    assert response.status_code == 200 and response.context["personal"] is True
    counts = {b["bucket"]: b["n"] for b in response.context["bucket_rows"]}
    assert counts[outcomes.NEEDS_LEAD] == 0 and counts[outcomes.IN_REVIEW] == 0   # no hint of the other reviewer
    assert counts[outcomes.WRONG] == 1 and counts[outcomes.CORRECT] == 8 and counts[outcomes.FINAL_OTHER] == 1
    assert sum(counts.values()) == len(cells)
    assert response.context["state_filter"] == "unreviewed" and b"rv-sq--unreviewed" in response.content


# ======================================================================================================== home
def test_home_continues_with_the_last_company_and_its_next_unreviewed_cell(client, reviewer):
    cells = [served("revenue", P24, 100), served("cogs", P24, 60)]
    cells[0]["display_order"], cells[1]["display_order"] = 1, 2
    Verdict.objects.create(company_id=CID, ticker="ACME", data_point="revenue", grain="FY", period_end=P24, reviewer=reviewer,
                           outcome=Outcome.CORRECT, served_value=Decimal(100))
    wh = MagicMock()
    wh.company_cells.return_value = cells
    with patch("review.views._wh", return_value=wh):
        response = client.get(reverse("review:home"))
    resume = response.context["resume"]
    assert resume["company_id"] == CID and resume["ticker"] == "ACME"
    assert resume["cell"]["data_point"] == "cogs" and resume["remaining"] == 1
    assert "Continue where you left off" in response.content.decode()
    assert "Companies assigned to you" not in response.content.decode()  # the zero cards are gone


def test_home_lists_my_wrong_verdict_waiting_for_a_lead(client, reviewer):
    Verdict.objects.create(company_id=CID, ticker="ACME", data_point="revenue", grain="FY", period_end=P24, reviewer=reviewer,
                           outcome=Outcome.WRONG, reason="sign", served_value=Decimal(100))
    wh = MagicMock()
    wh.company_cells.return_value = []
    with patch("review.views._wh", return_value=wh):
        response = client.get(reverse("review:home"))
    items = response.context["open_items"]
    assert [i["kind"] for i in items] == ["Wrong verdict"] and "revenue" in items[0]["what"]


def test_home_counts_only_my_companies_and_shows_a_notice_when_the_database_is_slow(client, reviewer):
    from review.warehouse import WarehouseUnavailable
    CompanyAssignment.objects.create(company_id=CID, ticker="ACME", reviewer=reviewer)
    wh = MagicMock()
    wh.served_companies.side_effect = WarehouseUnavailable("The pipeline database took too long to answer. Try again in a minute.")
    wh.company_cells.return_value = []
    with patch("review.views._wh", return_value=wh):
        response = client.get(reverse("review:home"))
    assert response.status_code == 200
    wh.served_companies.assert_called_once_with(company_ids=[CID])  # never the whole display-state table
    assert "took too long" in response.content.decode()
