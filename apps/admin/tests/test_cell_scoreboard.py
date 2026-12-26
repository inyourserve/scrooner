"""Cell scoreboard (coverage.scoreboard): roll-up arithmetic, the snapshot job and the /coverage/ page."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse

from coverage import scoreboard
from operations.models import CellScoreboardSnapshot

# company: [id, ticker, name, shown, hidden, open]
PAYLOAD = {
    "total": [700, 100, 200],
    "source_updated_at": "2026-12-26T06:38:30+00:00",
    "grains": [["FY", 500, 60, 40], ["Q", 100, 20, 150], ["I", 100, 20, 10]],
    "data_points": [["revenue", 300, 0, 0], ["total_debt", 200, 50, 150], ["gross_profit", 200, 50, 50]],
    "companies": [
        ["1", "AAA", "Alpha Inc", 300, 100, 0],
        ["2", "BBB", "Beta Corp", 380, 0, 20],
        ["3", "CCC", "Gamma Ltd", 20, 0, 180],
    ],
    "reasons": [["blank", 150], ["no <line> line on the IS", 50]],
}
EMPTY_LEGACY = {"latest": None, "previous": None, "history": [], "weakest": []}


def test_summarize_counts_hidden_cells_as_done_and_open_cells_as_remaining():
    board = scoreboard.summarize(PAYLOAD)
    total = board["total"]
    assert (total["scope"], total["shown"], total["hidden"], total["done"], total["open"]) == (1000, 700, 100, 800, 200)
    assert (total["done_pct"], total["shown_pct"], total["hidden_pct"], total["open_pct"]) == (
        Decimal("80.0"), Decimal("70.0"), Decimal("10.0"), Decimal("20.0"))
    assert (total["companies"], total["companies_done"], total["companies_open"]) == (3, 1, 2)
    assert total["cells_per_company"] == Decimal("333")


def test_summarize_ranks_what_is_left_and_running_totals_reach_the_whole():
    board = scoreboard.summarize(PAYLOAD)
    assert [(r["label"], r["open"], r["share_pct"], r["cumulative_pct"]) for r in board["reasons"]] == [
        ("blank", 150, Decimal("75.0"), Decimal("75.0")),
        ("no <line> line on the IS", 50, Decimal("25.0"), Decimal("100.0")),
    ]
    # a data point with nothing open is not in the "remaining" table
    assert [(d["key"], d["open"], d["done_pct"]) for d in board["data_points"]] == [
        ("total_debt", 150, Decimal("62.5")), ("gross_profit", 50, Decimal("83.3"))]
    assert [g["key"] for g in board["grains"]] == ["FY", "Q", "I"]
    assert board["grains"][1]["label"] == "Quarter (Q)" and board["grains"][1]["done_pct"] == Decimal("44.4")
    assert [c["ticker"] for c in board["closest"]] == ["BBB", "CCC"]
    assert [c["ticker"] for c in board["most_open"]] == ["CCC", "BBB"]
    assert board["reasons_rest"] is None and board["data_points_rest"] is None


def test_summarize_puts_each_company_in_one_completeness_band():
    bands = {b["label"]: b for b in scoreboard.summarize(PAYLOAD)["bands"]}
    assert bands["100% done"]["companies"] == 1 and bands["100% done"]["open"] == 0
    assert bands["90 to 99.9%"]["companies"] == 1 and bands["90 to 99.9%"]["open"] == 20  # BBB, 95.0%
    assert bands["Below 50%"]["companies"] == 1 and bands["Below 50%"]["share_pct"] == Decimal("90.0")  # CCC, 10.0%
    assert sum(b["companies"] for b in bands.values()) == 3
    assert sum(b["open"] for b in bands.values()) == 200


def test_summarize_reports_the_groups_below_the_top_n_so_the_table_adds_up():
    payload = PAYLOAD | {"reasons": [[f"cause {i:02d}", 100 - i] for i in range(30)]}
    payload["total"] = [0, 0, sum(cells for _, cells in payload["reasons"])]
    board = scoreboard.summarize(payload)
    assert len(board["reasons"]) == scoreboard.TOP_N and board["reason_count"] == 30
    rest = board["reasons_rest"]
    assert rest["groups"] == 5 and rest["open"] == sum(100 - i for i in range(25, 30))
    assert sum(r["open"] for r in board["reasons"]) + rest["open"] == board["total"]["open"]


def test_normalize_reason_folds_cell_detail_into_one_cause_and_keeps_reason_codes():
    lines = frozenset({"gross_profit", "operating_expenses", "goodwill"})
    a = scoreboard.normalize_reason("no gross_profit line on the IS of this filing", lines)
    b = scoreboard.normalize_reason("no operating_expenses_resolved line on the IS of this filing", lines)
    assert a == b == "no <line> line on the IS of this filing"
    assert scoreboard.normalize_reason("no goodwill line on the balance sheet face", lines) == "no <line> line on the balance sheet face"
    # a reason code is not a data point: it stays readable
    assert scoreboard.normalize_reason("no filing-checked mapping covers this period (era_unmapped)", lines) == (
        "no filing-checked mapping covers this period (era_unmapped)")
    assert scoreboard.normalize_reason("quarter_instant_never_derived", lines) == "quarter_instant_never_derived"
    assert scoreboard.normalize_reason("3 fact(s) under InterestExpense for this period") == "# fact(s) under <Tag> for this period"
    assert scoreboard.normalize_reason("") == "no reason recorded"


class _FakeCursor:
    def __init__(self, rows):
        self.rows, self.executed = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append(sql)

    def fetchall(self):
        return self.rows


class _FakeConnection:
    vendor = "postgresql"

    def __init__(self, rows):
        self._cursor = _FakeCursor(rows)

    def cursor(self):
        return self._cursor


def test_collect_sets_its_own_timeout_and_folds_rows_into_the_stored_payload():
    stamp = datetime(2026, 12, 26, 6, 38, tzinfo=timezone.utc)
    rows = [
        ("total", None, 5, 1, 4, stamp, None, None),
        ("grain", "FY", 5, 1, 4, stamp, None, None),
        ("data_point", "gross_profit", 5, 1, 4, stamp, None, None),
        ("data_point", "total_debt", 0, 0, 0, stamp, None, None),
        ("company", "7", 5, 1, 4, stamp, "AAA", "Alpha Inc"),
        ("reason", "no gross_profit line on the IS", 0, 0, 3, stamp, None, None),
        ("reason", "no total_debt line on the IS", 0, 0, 1, stamp, None, None),
        ("reason", "held (era_unmapped)", 0, 0, 2, stamp, None, None),
    ]
    connection = _FakeConnection(rows)

    @contextmanager
    def no_transaction(using=None):
        assert using == "warehouse"
        yield

    with patch.object(scoreboard, "connections", {"warehouse": connection}), patch.object(scoreboard.transaction, "atomic", no_transaction):
        payload = scoreboard.collect()
    executed = connection.cursor().executed
    assert executed[0] == "set local statement_timeout = 600000" and executed[1].startswith("set local work_mem")
    assert "analytics.cell_display_state" in executed[2]
    assert payload == {
        "total": [5, 1, 4], "source_updated_at": stamp.isoformat(), "grains": [["FY", 5, 1, 4]],
        "data_points": [["gross_profit", 5, 1, 4], ["total_debt", 0, 0, 0]], "companies": [["7", "AAA", "Alpha Inc", 5, 1, 4]],
        "reasons": [["no <line> line on the IS", 4], ["held (era_unmapped)", 2]],
    }


@pytest.mark.django_db
def test_refresh_command_stores_a_snapshot_and_reports_it():
    out = StringIO()
    with patch.object(scoreboard, "collect", return_value=PAYLOAD):
        call_command("refresh_cell_scoreboard", stdout=out)
    snapshot = CellScoreboardSnapshot.objects.get()
    assert (snapshot.cells_in_scope, snapshot.cells_verified, snapshot.cells_hidden, snapshot.cells_open, snapshot.companies) == (1000, 700, 100, 200, 3)
    assert snapshot.payload == PAYLOAD
    assert "200 open (80.0% done)" in out.getvalue()


@pytest.mark.django_db
def test_refresh_stores_nothing_when_the_warehouse_returns_no_cells():
    with patch.object(scoreboard, "collect", return_value={"total": None, "companies": [], "reasons": []}):
        with pytest.raises(RuntimeError):
            scoreboard.refresh()
    assert not CellScoreboardSnapshot.objects.exists()


def _staff(client):
    client.force_login(get_user_model().objects.create_user("operator", password="safe-test-password", is_staff=True))


@pytest.mark.django_db
def test_coverage_page_requires_staff(client):
    response = client.get(reverse("coverage:dashboard"))
    assert response.status_code == 302 and response.url.startswith("/admin/login/")


@pytest.mark.django_db
def test_coverage_page_without_a_snapshot_says_how_to_take_one(client):
    _staff(client)
    with patch("coverage.views.load_coverage_dashboard", return_value=EMPTY_LEGACY):
        response = client.get(reverse("coverage:dashboard"))
    assert response.status_code == 200
    assert b"No cell scoreboard snapshot yet" in response.content and b"refresh_cell_scoreboard" in response.content


@pytest.mark.django_db
def test_coverage_page_shows_the_latest_snapshot_and_the_change_since_the_one_before(client):
    _staff(client)
    earlier = dict(PAYLOAD, total=[650, 100, 250])
    with patch.object(scoreboard, "collect", side_effect=[earlier, PAYLOAD]):
        scoreboard.refresh()
        scoreboard.refresh()
    with patch("coverage.views.load_coverage_dashboard", return_value=EMPTY_LEGACY):
        response = client.get(reverse("coverage:dashboard"))
    assert response.status_code == 200
    board = response.context["board"]
    assert board["total"]["open"] == 200 and board["total"]["done_pct"] == Decimal("80.0")
    assert [h["open_change"] for h in board["history"]] == [-50, None]
    html = response.content.decode()
    for text in ("Cells needed for 100%", "1,000", "80.0%", "Remaining, by cause", "no &lt;line&gt; line on the IS",
                 "total_debt", "Quarter (Q)", "Closest to 100%", "BBB", "Beta Corp", "-50", "Old-system coverage scores"):
        assert text in html, text
