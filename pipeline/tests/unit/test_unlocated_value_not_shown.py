"""A value without an accession and R page is never SHOWN (canary 2026-12-26: MA note facts, a WMT sum part)."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from scrooner_pipeline.db import connection
from scrooner_pipeline.mapper import top100_coverage as t


def row(data_point, value, acc, page, **kw):
    return {
        "data_point": data_point,
        "display": t.SHOWN_VALUE,
        "shown_value": value,
        "accession": acc,
        "r_page": page,
        "parts": "",
        **kw,
    }


@pytest.mark.parametrize(
    "data_point,acc,value",
    [
        ("cash_paid_for_interest", "0001141391-18-000009", "135000000"),
        ("cash_paid_for_interest", "0001141391-19-000013", "153000000"),
        ("sbc", "0001141391-16-000085", "122000000"),
        ("sbc", "0001141391-17-000014", "148000000"),
    ],
)
def test_a_note_value_without_an_r_page_is_open_not_shown(data_point, acc, value):
    bare = row(data_point, value, acc, "")
    paged = row(data_point, value, acc, "R54.htm")
    assert t.open_unlocated([bare, paged]) == 1
    assert (bare["display"], bare["reason_code"]) == (t.OPEN, t.NO_LOCATOR)
    assert "no accession or R page" in bare["reason"]
    assert paged["display"] == t.SHOWN_VALUE


def test_a_sum_with_a_part_without_an_r_page_is_open():
    acc = "0000104169-21-000033"
    parts = (
        f"GainsLossesOnExtinguishmentOfDebt=-8368000000@{acc}#;"
        f"NonoperatingIncomeExpense=-8368000000@{acc}#R2"
    )
    r = row("other_income_expense_net", "-16736000000", acc, "R2.htm", parts=parts)
    assert t.open_unlocated([r]) == 1
    assert "part GainsLossesOnExtinguishmentOfDebt" in r["reason"]


def test_a_derived_quarter_names_filings_only_and_stays_shown():
    r = row(
        "sbc",
        "49000000",
        "0001141391-17-000125",
        "",
        parts="ShareBasedCompensation[2q]=88000000@0001141391-17-000125; "
        "-ShareBasedCompensation[1q]=39000000@0001141391-17-000063",
        grain="Q",
        badge="derived:6m-q1",
    )
    assert t.open_unlocated([r]) == 0


def test_the_export_opens_unlocated_values_before_it_writes_display_state(
    monkeypatch, tmp_path
):
    class Written(Exception):
        pass

    def display_state(rows, out_cells, now, write):
        raise Written([r["display"] for r in rows])

    bare = row("sbc", "122000000", "0001141391-16-000085", "")
    monkeypatch.setattr(t, "universe", lambda *a: [])
    monkeypatch.setattr(t, "select_companies", lambda *a: [])
    monkeypatch.setattr(t, "build_rows_chunked", lambda *a: ([bare], {}))
    monkeypatch.setattr(t, "load_fix_pages", lambda *a: {})
    monkeypatch.setattr(t, "_display_state", display_state)
    conn = SimpleNamespace(execute=lambda *a: None)
    monkeypatch.setattr(connection, "get_connection", lambda: nullcontext(conn))
    with pytest.raises(Written) as written:
        t.main(tmp_path, tmp_path, tmp_path, quarters=False)
    assert written.value.args[0] == [t.OPEN]
