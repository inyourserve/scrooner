"""The writers around the tag-map write: the DQC hold goes through the shared replace guard, and every writer without
a guard is disabled while SCROONER_DRAIN_WINDOW=on."""

from __future__ import annotations

import importlib
from datetime import date

import psycopg
import pytest

from scrooner_pipeline.common.replace_guard import (
    DRAIN_ENV,
    ReplaceWouldDropCells,
    WriterDisabled,
)
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import company_tag_map_plan as plan
from scrooner_pipeline.mapper import dqc_checks as dqc

from test_x262_print_gates import _Db

# (module, function, positional args after the connection): the stage writes nothing and says so
SKIPPED = [
    ("mapper.concept_fallback", "resolve_fallback_for_company", (1, 1, 1, 1)),
    ("mapper.concept_fallback", "resolve_total_debt_components", (set(),)),
    ("mapper.concept_fallback", "resolve_arithmetic_fallback", (1, 1, 1, 1, None)),
    ("mapper.concept_fallback", "resolve_depreciation_and_amortization_max", ()),
    ("mapper.concept_fallback", "resolve_capex_with_software", ()),
    ("mapper.concept_fallback", "resolve_employee_count_fallback", (set(),)),
    ("sanity.tag_investigator", "resolve_company_tag_preferences", ("a", "b")),
    ("parsers.main_parser", "resolve_parser_results", ("a",)),
]


def _fn(module, name):
    return getattr(importlib.import_module(f"scrooner_pipeline.{module}"), name)


@pytest.mark.parametrize("module,name,args", SKIPPED)
def test_a_stage_without_a_guard_does_nothing_in_the_drain_window(
    monkeypatch, module, name, args
):
    monkeypatch.setenv(DRAIN_ENV, "on")
    _fn(module, name)(None, *args)  # any database use would fail on None


def test_an_operator_write_without_a_guard_is_refused_in_the_drain_window(
    monkeypatch,
):
    monkeypatch.setenv(DRAIN_ENV, "on")
    calls = [
        lambda: _fn("mapper.canonical_archive", "archive_and_remove")(
            None, [1], reason_code="r", run_id="x"
        ),
        lambda: _fn("mapper.canonical_archive", "restore_run")(None, "x"),
        lambda: _fn("mapper.periodic_source_repair", "purge_cells")(None, [], None),
        lambda: _fn("normalizer.cell_loader", "restore")(
            None, None, [1], ["a"], apply=True
        ),
    ]
    for call in calls:
        with pytest.raises(WriterDisabled):
            call()


@pytest.mark.integration
def test_the_dqc_hold_of_a_year_to_date_cell_passes_the_guard_with_a_tp_reason(
    isolated_database_url, monkeypatch
):
    """Dhairya 2026-12-27 guard ruling, within founder 11-04/11-11/11-16."""
    start, end = date(2026, 1, 1), date(2026, 6, 30)
    with psycopg.connect(isolated_database_url) as conn:
        db = _Db(conn, "0000000996")
        concept = db.concept("dqc_revenue", "income_statement")
        db.fact(
            "Revenues", "2026-01-01", "2026-06-30", "5",
            "0000000996-26-000001", "10-Q", "2026-08-01",
        )  # fmt: skip
        period = conn.execute(
            "select id from core.period where company_id = %s", (db.co,)
        ).fetchone()[0]
        insert = (
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, "
            "source_fact_ids) values (%s,%s,%s,5,'{}')"
        )
        conn.execute(insert, (db.co, concept, period))
        hit = dqc.Hit(
            "DQC-1", db.co, "dqc_revenue", concept, period, start, end, "duration", {}, "hold", True
        )  # fmt: skip
        with (
            monkeypatch.context() as m
        ):  # a hold with no valid reason is a silent disappearance
            m.setattr(ctm, "hold_keys", lambda *_: set())
            with pytest.raises(ReplaceWouldDropCells):
                with conn.transaction():
                    plan.hold_dqc_cells(
                        conn, db.co, str(db.run), [hit], {"cells": [], "blanks": []}, {}
                    )
        plan.hold_dqc_cells(
            conn, db.co, str(db.run), [hit], {"cells": [], "blanks": []}, {}
        )
        assert conn.execute(
            "select period_grain, state from analytics.cell_blank_reason where company_id = %s",
            (db.co,),
        ).fetchall() == [("TP", "defect")]
