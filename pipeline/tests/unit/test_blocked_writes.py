"""A canonical_fact write the guards drop must be loud and attributable (common/blocked_writes.py).

The DB tests run against the real triggers of 0113/0119/0123 (CI: Postgres 16)."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from scrooner_pipeline.common import blocked_writes as bw
from scrooner_pipeline.db import connection as dbc

PIPELINE = Path(__file__).resolve().parents[2]
SRC = PIPELINE / "src" / "scrooner_pipeline"


# ---------------------------------------------------------------- the writer's name


def _argv(monkeypatch, argv, run_id=None, override=None):
    monkeypatch.setattr(dbc.sys, "argv", argv)
    monkeypatch.setattr(dbc, "RUN_TOKEN", "tok1")
    for key, value in (("GITHUB_RUN_ID", run_id), ("SCROONER_WRITER_NAME", override)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    return dbc.writer_name()


def test_writer_name_is_the_program_and_command(monkeypatch):
    assert _argv(
        monkeypatch, ["/venv/bin/scrooner-map", "resolve-parser-results", "revenue"]
    ) == ("scrooner-map:resolve-parser-results@tok1")
    assert (
        _argv(
            monkeypatch,
            ["/x/mapper/per_share_release.py", "apply", "/pkg"],
            run_id="77",
        )
        == "per_share_release:apply@77.tok1"
    )
    assert (
        _argv(monkeypatch, ["scripts/shared_accession_apply.py", "--mode", "x"])
        == "shared_accession_apply@tok1"
    )
    assert (
        _argv(monkeypatch, ["-"], run_id="77", override="pipeline-recompute:population")
        == "pipeline-recompute:population@77.tok1"
    )
    assert _argv(monkeypatch, ["-"]) == "python-inline@tok1"


def test_writer_name_keeps_the_run_and_token_when_truncated(monkeypatch):
    name = _argv(monkeypatch, ["scrooner-map", "r" * 80], run_id="51663477269")
    assert len(name) == dbc.APPLICATION_NAME_LIMIT and name.endswith(
        "@51663477269.tok1"
    )


def test_two_jobs_of_one_run_with_the_same_pid_have_different_names():
    code = (
        "import os, sys; os.getpid = lambda: 7; sys.argv = ['scrooner-map', 'resolve-facts']; "
        "from scrooner_pipeline.db.connection import writer_name; print(writer_name())"
    )
    env = {**os.environ, "GITHUB_RUN_ID": "77", "SCROONER_WRITER_NAME": ""}
    names = [
        subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for _ in range(2)
    ]
    assert names[0] != names[1]
    assert all(n.startswith("scrooner-map:resolve-facts@77.") for n in names)


def test_exit_code_zero_is_a_clean_finish():
    import typer

    assert bw._finished_cleanly(typer.Exit(0)) and bw._finished_cleanly(
        SystemExit(None)
    )
    assert not bw._finished_cleanly(typer.Exit(2)) and not bw._finished_cleanly(
        ValueError()
    )


# ---------------------------------------------------------------- every writer is covered

WRITE_SQL = re.compile(
    r"(insert\s+into|delete\s+from|update|merge\s+into)\s+(\{schema\}\.|analytics\.)?canonical_fact(?![_a-z0-9])",
    re.I,
)

# every module that holds canonical_fact write SQL -> the CLI commands / mains through which it runs
ENTRY_POINTS = {
    "corporate_actions/stock_splits.py": ["jobs/map.py:resolve_conflict_fills_cmd"],
    "mapper/balance_identity.py": ["jobs/map.py:resolve_concept_fallbacks_cmd"],
    "mapper/canonical_archive.py": [
        "jobs/map.py:split_rebase_cmd",
        "jobs/map.py:split_rebase_restore_cmd",
        "mapper/interest_expense_era_release.py:main",
        "mapper/slot_is_not_presented.py:main",
        "jobs/normalize.py:demote_coregistrant_facts_cmd",
    ],
    # the certified hold's source-kind update, inside restore_before_image
    "mapper/certified_guard.py": ["jobs/map.py:restore_before_image_cmd"],
    "mapper/company_tag_map.py": [
        "jobs/map.py:resolve_facts_cmd",
        "jobs/map.py:tagmap_plan_cmd",
    ],
    "mapper/company_tag_map_plan.py": ["jobs/map.py:tagmap_plan_cmd"],
    "mapper/concept_fallback.py": [
        "jobs/map.py:resolve_concept_fallbacks_cmd",
        "jobs/map.py:resolve_statement_fallbacks_cmd",
        "jobs/map.py:resolve_balance_sheet_fallback_cmd",
        "jobs/map.py:resolve_employee_count_fallback_cmd",
    ],
    "mapper/conflict_resolution.py": ["jobs/map.py:resolve_conflict_fills_cmd"],
    "mapper/dedup_majority_resolver.py": ["jobs/map.py:resolve_dedup_holes_cmd"],
    # no command: purge_cells is called only by hand
    "mapper/periodic_source_repair.py": [],
    "mapper/resolve.py": ["jobs/map.py:resolve_facts_cmd"],
    "mapper/revenue_resolvers/net_lease_income.py": ["jobs/map.py:resolve_revenue_cmd"],
    "normalizer/cell_loader.py": [
        "jobs/cells.py:load_cmd",
        "jobs/cells.py:restore_cmd",
    ],
    "parsers/main_parser.py": ["jobs/map.py:resolve_parser_results_cmd"],
    "sanity/tag_investigator.py": [
        "jobs/sanity.py:investigate_cmd",
        "jobs/sanity.py:sweep_internal_tag_preferences_cmd",
        "jobs/incidents.py:verify_cmd",
    ],
}
# writers that reach canonical_fact through a variable table name or canonical_archive only
OTHER_ENTRY_POINTS = [
    "mapper/per_share_release.py:main",
    "mapper/tax_rate_release.py:main",
    "../../scripts/split_release_apply.py:main",
    "../../scripts/shared_accession_apply.py:main",
]


def test_every_module_with_canonical_fact_write_sql_has_a_listed_entry_point():
    found = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if WRITE_SQL.search(p.read_text())
    }
    assert found == set(ENTRY_POINTS), (
        "a canonical_fact writer is new or gone: list its command here and guard it"
    )


def test_every_entry_point_is_decorated():
    listed = {e for entries in ENTRY_POINTS.values() for e in entries} | set(
        OTHER_ENTRY_POINTS
    )
    missing = []
    for entry in sorted(listed):
        path, name = entry.split(":")
        fn = next(
            n
            for n in ast.parse((SRC / path).read_text()).body
            if isinstance(n, ast.FunctionDef) and n.name == name
        )
        if "fail_on_blocked_writes" not in [ast.unparse(d) for d in fn.decorator_list]:
            missing.append(entry)
    assert not missing


def test_the_inline_recompute_writers_are_guarded():
    text = (PIPELINE.parent / ".github/workflows/pipeline-recompute.yml").read_text()
    for step in ("Population-wide stages", "Merge company tag preferences"):
        block = (
            text.split(f"- name: {step}")[1]
            .split("- name:")[0]
            .split("\n  metrics:")[0]
        )
        assert "with blocked_writes.guard(), connect() as conn:" in block, step


# ---------------------------------------------------------------- against the real triggers


@pytest.fixture
def db(isolated_database_url, monkeypatch):
    """A company with one served revenue cell, owned by the tag map; get_connection() points at this database."""
    from tests.unit.test_company_tag_map_db import _seed

    monkeypatch.setattr(dbc.settings, "database_url", isolated_database_url)
    monkeypatch.delenv("SCROONER_WRITER_NAME", raising=False)
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, _fil, _fact = x["company"]("0000001001", True)
        conn.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) values (%s,%s,%s,1,'{}')",
            (co, x["rev"], per["in"]),
        )
        conn.execute(
            "insert into analytics.company_value_owner (company_id, owner) values (%s,'company_tag_map')",
            (co,),
        )
        conn.commit()
    return {
        "url": isolated_database_url,
        "co": co,
        "rev": x["rev"],
        "period": per["in"],
    }


def _write(conn, db, value, flags=False):
    if flags:
        conn.execute("set local scrooner.writer = 'company_tag_map'")
        conn.execute("set local scrooner.slot_writer = 'on'")
    conn.execute(
        "update analytics.canonical_fact set value = %s where company_id = %s",
        (value, db["co"]),
    )


def _query(db, sql, *params):
    with psycopg.connect(db["url"]) as conn:
        return conn.execute(sql, params).fetchall()


@pytest.mark.integration
def test_a_dropped_write_is_logged_under_the_writers_name_and_fails_the_writer(
    db, capsys
):
    with pytest.raises(SystemExit) as exit_:
        with bw.guard(), dbc.get_connection() as conn:
            _write(conn, db, 2)
    assert exit_.value.code == bw.BLOCKED_EXIT
    assert _query(db, "select application_name from analytics.owned_write_skipped") == [
        (dbc.writer_name(),)
    ]
    assert _query(
        db, "select value from analytics.canonical_fact where company_id = %s", db["co"]
    ) == [(1,)]
    assert f"writer={dbc.writer_name()} concept=" in capsys.readouterr().err


@pytest.mark.integration
def test_the_protected_cell_guard_is_counted_too(db):
    with psycopg.connect(db["url"]) as conn:
        conn.execute("delete from analytics.company_value_owner")
        conn.execute(
            "insert into analytics.slot_protected_cell (company_id, canonical_concept_id, period_id, rule_id, value, run_id, package_sha256) values (%s,%s,%s,'r',1,'run','sha')",
            (db["co"], db["rev"], db["period"]),
        )
        conn.commit()
    with pytest.raises(SystemExit):
        with bw.guard(), dbc.get_connection() as conn:
            _write(conn, db, 2)
    assert _query(
        db, "select application_name from analytics.slot_protected_write_skipped"
    ) == [(dbc.writer_name(),)]


@pytest.mark.integration
def test_only_this_writers_new_rows_count(db):
    with psycopg.connect(
        db["url"]
    ) as other:  # another writer's drop, committed while this one runs
        with bw.guard(), dbc.get_connection() as conn:
            _write(other, db, 3)
            other.commit()
            _write(conn, db, 2, flags=True)
    assert _query(
        db, "select value from analytics.canonical_fact where company_id = %s", db["co"]
    ) == [(2,)]
    assert _query(db, "select count(*) from analytics.owned_write_skipped") == [(1,)]
    with (
        dbc.get_connection() as conn
    ):  # a row already there under this writer's name ...
        _write(conn, db, 4)
    with bw.guard():  # ... is not one this run dropped
        pass


@pytest.mark.integration
def test_a_rolled_back_plan_is_quiet_and_a_failing_writer_keeps_its_error(db):
    with bw.guard(), dbc.get_connection() as conn:
        _write(conn, db, 2)
        conn.rollback()
    with pytest.raises(ValueError, match="own failure"):
        with bw.guard():
            with dbc.get_connection() as conn:
                _write(conn, db, 2)
            raise ValueError("own failure")


@pytest.mark.integration
def test_resolve_parser_results_skips_owned_companies_and_writes_the_rest(db):
    from scrooner_pipeline.jobs import map as map_job

    def parsed(conn, company_id, period_id, concept_id):
        conn.execute(
            "insert into analytics.concept_parser_result (company_id, canonical_concept_id, value, period_end, source_form, source_accession, source_report, parser_name) "
            "select %s, %s, 5, end_date, '10-K', 'a', 'R4', 'revenue_parser' from core.period where id = %s",
            (company_id, concept_id, period_id),
        )

    with psycopg.connect(db["url"]) as conn:
        ids = {}
        for name in ("revenue", "revenue_sanity_resolved"):
            conn.execute(
                "insert into analytics.canonical_concept (name, statement, combination_mode) values (%s,'income_statement','first_match') on conflict (name) do nothing",
                (name,),
            )
            ids[name] = conn.execute(
                "select id from analytics.canonical_concept where name = %s", (name,)
            ).fetchone()[0]
        free = conn.execute(
            "insert into core.company (cik, company_name) values ('0000009999', 'FREE') returning id"
        ).fetchone()[0]
        free_period = conn.execute(
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2018-01-01','2018-12-31','duration') returning id",
            (free,),
        ).fetchone()[0]
        conn.commit()
        conn.execute("set local scrooner.writer = 'company_tag_map'")
        conn.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) values (%s,%s,%s,1,'{}')",
            (db["co"], ids["revenue_sanity_resolved"], db["period"]),
        )
        parsed(conn, db["co"], db["period"], ids["revenue"])
        parsed(conn, free, free_period, ids["revenue"])
        conn.commit()
    result = CliRunner().invoke(map_job.app, ["resolve-parser-results", "revenue"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert (
        "'considered': 2" in result.output
        and "'skipped_owned': 1" in result.output
        and "'applied': 1" in result.output
    )
    rows = _query(
        db,
        "select company_id, value from analytics.canonical_fact where canonical_concept_id = %s order by company_id",
        ids["revenue_sanity_resolved"],
    )
    assert rows == sorted([(db["co"], 1), (free, 5)])
    assert _query(db, "select count(*) from analytics.owned_write_skipped") == [(0,)]


@pytest.mark.integration
def test_incidents_verify_refuses_an_owned_company_before_any_write(db, monkeypatch):
    from scrooner_pipeline.jobs import incidents

    calls = []
    monkeypatch.delenv("HYBRID_NEW_PATH", raising=False)
    monkeypatch.setattr(incidents, "verify_company", lambda *a, **k: calls.append(a))
    result = CliRunner().invoke(
        incidents.app, ["verify", str(db["co"]), "--no-yfinance"]
    )
    assert result.exit_code == 1, (result.output, result.exception)
    assert "refused, nothing written" in result.output and calls == []


@pytest.mark.integration
def test_the_tag_preference_merge_leaves_owned_companies_out(db, monkeypatch):
    """The merge `verify` and `investigate` run is population-wide, so it must skip owned companies itself."""
    from scrooner_pipeline.sanity import tag_investigator as ti

    monkeypatch.delenv("HYBRID_NEW_PATH", raising=False)
    with psycopg.connect(db["url"]) as conn:
        name = conn.execute(
            "select name from analytics.canonical_concept where id = %s", (db["rev"],)
        ).fetchone()[0]
        conn.execute(
            "insert into analytics.canonical_concept (name, statement, combination_mode) values ('merge_target', 'income_statement', 'first_match')"
        )
        free = conn.execute(
            "insert into core.company (cik, company_name) values ('0000009999', 'FREE') returning id"
        ).fetchone()[0]
        conn.execute(
            "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) values (%s,%s,%s,5,'{}')",
            (free, db["rev"], db["period"]),
        )
        conn.commit()
    with bw.guard(), dbc.get_connection() as conn:
        assert ti.resolve_company_tag_preferences(conn, name, "merge_target") == 1
    assert _query(db, "select count(*) from analytics.owned_write_skipped") == [(0,)]


@pytest.mark.integration
def test_the_daily_alert_names_the_last_day_only(db, capsys):
    assert bw.main(["--hours", "24"]) == 0
    with dbc.get_connection() as conn:
        _write(conn, db, 2)
    capsys.readouterr()
    assert bw.main(["--hours", "24"]) == 1
    out = capsys.readouterr().out
    assert (
        "analytics.owned_write_skipped: writer=" in out
        and "UPDATE rows=1 companies=1 ciks=0000001001" in out
    )
    with psycopg.connect(db["url"]) as conn:
        conn.execute(
            "update analytics.owned_write_skipped set skipped_at = now() - interval '25 hours'"
        )
        conn.commit()
    assert bw.main(["--hours", "24"]) == 0


@pytest.mark.integration
def test_the_alert_fails_when_it_cannot_see_a_skip_table(db):
    with psycopg.connect(db["url"]) as conn:
        conn.execute(
            "alter table analytics.owned_write_skipped rename to owned_write_skipped_gone"
        )
        conn.commit()
    assert bw.main([]) == 1
