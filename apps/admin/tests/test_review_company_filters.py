"""Company page line filters (?show=...), applied server-side to the statements view."""
from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.urls import reverse

from review.roles import REVIEWER

SERVED_OK = {"data_point": "revenue"}


def _cell(sec_state="match", served=None, role="line", matches=True):
    return {"sec_state": sec_state, "served": served, "served_role": role, "served_matches": matches}


ROWS = [
    {"label": "Heading", "status": "heading", "cells": [_cell(sec_state="differs")]},
    {"label": "clean", "status": "mapped", "cells": [_cell(), _cell(served=SERVED_OK)]},
    {"label": "sec differs", "status": "unmapped", "cells": [_cell(), _cell(sec_state="differs")]},
    {"label": "ours differs", "status": "mapped", "cells": [_cell(served=SERVED_OK, matches=False)]},
    {"label": "component total differs", "status": "mapped", "cells": [_cell(served=SERVED_OK, role="component_of", matches=False)]},
    {"label": "no served value", "status": "excluded", "cells": [_cell(served=None, matches=False)]},
]


def _page_data(*_args, **_kwargs):
    return {"company": {"company_id": 7, "ticker": "ACME", "company_name": "Acme"}, "filings": [],
            "view": {"statements": [{"code": "IS", "rows": deepcopy(ROWS)}]}, "all_cells": [], "served_cells": []}


@pytest.fixture
def rows_for(client, db):
    user = get_user_model().objects.create_user("r@example.com", password="x-Long-Pass-2026")
    user.groups.add(Group.objects.get(name=REVIEWER))
    client.force_login(user)

    def get(**params):
        captured = {}

        def fake_render(_request, _template, context, **_kw):
            captured.update(context)
            return HttpResponse("ok")

        with patch("review.views._wh", return_value=MagicMock()), patch("review.views._company_page_data", _page_data), \
                patch("review.views.render", fake_render):
            assert client.get(reverse("review:company", args=[7]), params).status_code == 200
        return captured, [r["label"] for r in captured["view"]["statements"][0]["rows"]]
    return get


def test_differs_keeps_only_lines_whose_sec_or_own_value_differs(rows_for):
    _, labels = rows_for(show="differs")
    assert labels == ["sec differs", "ours differs"]


def test_all_keeps_every_line_and_unused_line_filters_context_is_gone(rows_for):
    context, labels = rows_for(show="all")
    assert labels == [r["label"] for r in ROWS]
    assert context["line_filter"] == "all" and "line_filters" not in context


def test_default_is_differs_when_any_line_differs_and_summary_counts_them(rows_for):
    context, labels = rows_for()
    assert context["line_filter"] == "differs"
    assert labels == ["sec differs", "ours differs"]
    assert context["summary"]["differ"] == 2


def test_default_is_all_when_nothing_differs(client, db):
    from review import views

    clean = [{"label": "clean", "status": "mapped", "cells": [_cell(), _cell(served=SERVED_OK)]}]
    statements = [{"code": "IS", "rows": deepcopy(clean)}]
    assert views.annotate_disagreements(statements) == 0
    row = statements[0]["rows"][0]
    assert row["differs"] is False and [c["differs"] for c in row["cells"]] == [False, False]


def test_agree_needs_fsn_sec_match_and_ours_equal():
    from review import views

    rows = [{"status": "mapped", "cells": [
        {"fsn": 5, "sec_state": "match", "served": SERVED_OK, "served_role": "line", "served_matches": True},   # all three agree
        {"fsn": 5, "sec_state": "missing", "served": None, "served_role": None, "served_matches": False},      # no SEC: no tick
        {"fsn": 5, "sec_state": "match", "served": SERVED_OK, "served_role": "line", "served_matches": False},  # ours differs
    ]}]
    assert views.annotate_disagreements([{"rows": rows}]) == 1
    assert [c["agree"] for c in rows[0]["cells"]] == [True, False, False]
    assert [c["differs"] for c in rows[0]["cells"]] == [False, False, True]


def test_status_filter_keeps_headings(rows_for):
    _, labels = rows_for(show="mapped")
    assert labels == ["Heading", "clean", "ours differs", "component total differs"]
