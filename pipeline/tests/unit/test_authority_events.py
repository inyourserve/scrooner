"""A flip of core.fact.is_authoritative queues a re-resolve for every company whose cells cite the fact, and the tag-map
selector cites authoritative rows only (2026-12-27: 83 cells of companies 5808 / 1432 cited facts that had lost
authority). DB tests: CI Postgres 16."""

from __future__ import annotations

import ast
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from scrooner_pipeline.common import cell_store as cs
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import resolve as resolve_mod
from scrooner_pipeline.normalizer import conflict_latest_filed, dedupe, derived, restatements
from scrooner_pipeline.normalizer.authority_events import EVENT_SOURCE
from scrooner_pipeline.orchestrator import planner, stages
from scrooner_pipeline.orchestrator.worker import Item
from scrooner_pipeline.sanity.tag_investigator import resolve_company_tag_preferences
from tests.unit.test_company_tag_map_db import _one, _seed

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "pipeline" / "src" / "scrooner_pipeline"
# everywhere Python that can touch the warehouse lives, not only src/
ROOTS = ("pipeline/src", "pipeline/scripts", "scripts", "apps", "data-team", ".github", "mind")
# a statement that changes the flag (an UPDATE's SET, or an upsert's "..., is_authoritative = true"), not a filter
FLAG_WRITE = re.compile(r"set\s+is_authoritative\s*=|is_authoritative\s*=\s*excluded|true,\s*is_authoritative\s*=\s*true")
CELL_WRITE = re.compile(r"(insert\s+into|update)\s+(analytics|\{[a-z_]+\})\.canonical_fact\b", re.I)

# Functions that write canonical_fact WITHOUT mapper/cell_rules.authority_gate (inventory 2026-12-27). Whether each cites
# authoritative facts only is NOT verified here. The list may only shrink: a new writer goes through the gate.
_P = "pipeline/src/scrooner_pipeline/"
UNGATED_CELL_WRITERS = {
    _P + f
    for f in (
        "corporate_actions/stock_splits.py:resolve_retroactive_split_adjustments",
        "mapper/balance_identity.py:apply_identity",
        "mapper/certified_guard.py:restore_before_image",
        "mapper/concept_fallback.py:resolve_fallback_for_company",
        "mapper/concept_fallback.py:resolve_total_debt_components",
        "mapper/concept_fallback.py:resolve_arithmetic_fallback",
        "mapper/concept_fallback.py:resolve_depreciation_and_amortization_max",
        "mapper/concept_fallback.py:resolve_capex_with_software",
        "mapper/concept_fallback.py:resolve_employee_count_fallback",
        "mapper/concept_fallback.py:resolve_balance_sheet_identity_fallback",
        "mapper/conflict_resolution.py:resolve_baseline_passthrough",
        "mapper/conflict_resolution.py:refresh_stale_fills",
        "mapper/conflict_resolution.py:resolve_conflict_fill",
        "mapper/conflict_resolution.py:resolve_split_like_conflicts",
        "mapper/conflict_resolution.py:resolve_operating_income_arithmetic_fallback",
        "mapper/dedup_majority_resolver.py:resolve_majority_vote_for_concept",
        "mapper/dedup_majority_resolver.py:_flush",
        "mapper/resolve.py:resolve_for_company",
        "mapper/revenue_resolvers/net_lease_income.py:run",
        "normalizer/cell_loader.py:_load_company",
        "parsers/main_parser.py:resolve_parser_results",
    )
} | {
    "pipeline/scripts/slot_records/" + f
    for f in (
        "bs_before_image.py:<module>",
        "capex_release_package.py:<module>",
        "cash_release_package.py:<module>",
        "cf_release_package.py:<module>",
        "da_release_package.py:<module>",
        "is_package.py:main",
        "is_reason_package.py:main",
    )
}


def _strings(nodes) -> str:
    return "".join(x.value for x in nodes if isinstance(x, ast.Constant) and isinstance(x.value, str))


def _writers(pattern: re.Pattern, guard: str) -> tuple[set[str], set[str]]:
    """(all, unguarded) "path:function" across ROOTS whose code holds `pattern` in a string, directly or through a
    module-level constant; unguarded = never names `guard`. Top-level code is "path:<module>"."""
    every, bare = set(), set()
    for root in ROOTS:
        for path in sorted((REPO / root).rglob("*.py")):
            if {"tests", ".venv", "node_modules"} & set(path.parts) or path.name.startswith("test_"):
                continue
            tree = ast.parse(path.read_text())
            rel = path.relative_to(REPO).as_posix()
            consts = {
                t.id
                for n in tree.body
                if isinstance(n, ast.Assign) and pattern.search(_strings(ast.walk(n.value)))
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            used: set[str] = set()
            for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
                body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
                nodes = [x for stmt in body for x in ast.walk(stmt)]
                names = {x.id for x in nodes if isinstance(x, ast.Name)}
                if not (pattern.search(_strings(nodes)) or names & consts):
                    continue
                used |= names & consts
                every.add(f"{rel}:{fn.name}")
                if guard not in names | {x.attr for x in nodes if isinstance(x, ast.Attribute)}:
                    bare.add(f"{rel}:{fn.name}")
            top = [
                x
                for n in tree.body
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign))
                for x in ast.walk(n)
            ]
            docstring = ast.get_docstring(tree, clean=False) or ""
            if (consts - used) or pattern.search(_strings(top).replace(docstring, "")):
                every.add(f"{rel}:<module>")
                bare.add(f"{rel}:<module>")
    return every, bare


def test_every_function_that_writes_the_flag_emits_the_event():
    every, missing = _writers(FLAG_WRITE, "emit_authority_flips")
    assert len(every) >= 12, "the scan no longer finds the writers"
    assert not missing, f"is_authoritative is written without a re-resolve event: {missing}"


def test_every_canonical_fact_writer_is_gated_or_listed():
    every, ungated = _writers(CELL_WRITE, "authority_gate")
    gated = every - ungated
    assert _P + "mapper/company_tag_map.py:resolve_for_company" in gated
    assert _P + "sanity/tag_investigator.py:resolve_company_tag_preferences" in gated
    assert ungated == UNGATED_CELL_WRITERS, (
        f"new ungated canonical_fact writers: {sorted(ungated - UNGATED_CELL_WRITERS)}; "
        f"listed but gone or now gated: {sorted(UNGATED_CELL_WRITERS - ungated)}"
    )


def _cell(conn, co, concept, period, fact_ids, value="110"):
    conn.execute(
        "insert into analytics.canonical_fact (company_id, canonical_concept_id, period_id, value, source_fact_ids) "
        "values (%s,%s,%s,%s,%s)",
        (co, concept, period, Decimal(value), fact_ids),
    )


def _events(conn):
    return conn.execute(
        "select cik, cause, versions from ops.pipeline_event where source = %s order by id", (EVENT_SOURCE,)
    ).fetchall()


@pytest.mark.integration
def test_stage2e_flip_of_a_cited_fact_queues_one_re_resolve(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, fil, fact = x["company"]("0000002001", True)
        cited = fact("Revenues", "in", "old", "100")
        fact("Revenues", "in", "new", "110")  # disagrees: Stage 2e demotes both
        other, oper, _, ofact = x["company"]("0000002002", True)  # flips too, but no cell cites it
        ofact("Revenues", "in", "old", "1")
        ofact("Revenues", "in", "new", "2")
        _cell(conn, co, x["rev"], per["in"], [cited], "100")
        conn.commit()

        dedupe.resolve_authoritative_for_company(conn, co)
        dedupe.resolve_authoritative_for_company(conn, other)

        [(cik, cause, versions)] = _events(conn)
        assert (cik, cause, versions["from_stage"]) == ("0000002001", "rule_version", 3)
        assert versions["authority_flip"]["fact_ids"] == [cited] and versions["authority_flip"]["cells"] == 1
        # nothing left to flip: no second event
        dedupe.resolve_authoritative_for_company(conn, co)
        assert len(_events(conn)) == 1
        # the planner turns it into a stage 3 (resolve) work item
        planner.plan_events(conn, cohort={"0000002001"})
        assert conn.execute("select cik, from_stage from ops.work_item").fetchall() == [("0000002001", 3)]


@pytest.mark.integration
def test_successor_that_cites_predecessor_history_is_queued(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        old_co, per, fil, fact = x["company"]("0000002101", True)
        new_co, nper, _, _ = x["company"]("0000002102", True)
        cited = fact("Revenues", "in", "old", "100")
        fact("Revenues", "in", "new", "110")
        conn.execute(
            "insert into core.company_history_source (company_id, source_cik, relation, source_name, valid_from, "
            "valid_to, reason) values (%s,'0000002101','predecessor','old co','2000-01-01','2019-12-31','test')",
            (new_co,),
        )
        _cell(conn, new_co, x["rev"], nper["in"], [cited], "100")
        conn.commit()
        dedupe.resolve_authoritative_for_company(conn, old_co)
        assert [e[0] for e in _events(conn)] == ["0000002102"]


@pytest.mark.integration
def test_other_writers_queue_the_cited_flip(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)

        # restatement: the original is demoted; a re-run over the same pair flips nothing
        co, per, fil, fact = x["company"]("0000002201", True)
        orig = fact("Revenues", "in", "old", "100")
        fact("Revenues", "in", "new", "110", auth=False)
        conn.execute("update core.filing set amends_filing_id = %s where id = %s", (fil["old"], fil["new"]))
        _cell(conn, co, x["rev"], per["in"], [orig], "100")
        conn.commit()
        restatements.supersede_facts_for_company(conn, co)
        restatements.supersede_facts_for_company(conn, co)
        assert [e[0] for e in _events(conn)] == ["0000002201"]

        # a derived fact retired by the current method
        co2, per2, fil2, fact2 = x["company"]("0000002202", True)
        dfact = fact2("Revenues", "in", "new", "5")
        conn.execute("update core.fact set is_derived = true where id = %s", (dfact,))
        _cell(conn, co2, x["rev"], per2["in"], [dfact], "5")
        conn.commit()
        start, end = conn.execute("select start_date, end_date from core.period where id = %s", (per2["in"],)).fetchone()
        unit, concept = x["unit"], x["tags"]["Revenues"]
        derived._retire_derived(conn, co2, [(concept, unit, start, end)], {(start, end): per2["in"]})
        assert _events(conn)[-1][0] == "0000002202"

        # the tag-map duplicate cleanup demotes a non-periodic copy
        co3, per3, fil3, fact3 = x["company"]("0000002203", True)
        proxy = fact3("Revenues", "in", "new", "9")
        conn.execute("update core.filing set form = 'DEF 14A' where id = %s", (fil3["new"],))
        _cell(conn, co3, x["rev"], per3["in"], [proxy], "9")
        conn.commit()
        conflict_latest_filed.resolve_duplicate_authoritative(conn, [co3])
        conn.commit()
        assert _events(conn)[-1][0] == "0000002203" and len(_events(conn)) == 3


def _opex_map(conn, x, co, accession):
    calc = _one(conn, "insert into fsn.filing (accession, cik, form, fsn_set) values (%s,'0','10-K','t') returning id", accession)
    pt, ca, cb = (_one(conn, "insert into fsn.tag (tag, version) values (%s,'2018') returning id", t) for t in ("OperatingExpenses", "OpA", "OpB"))
    for c in (ca, cb):
        conn.execute("insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) values (%s,1,%s,%s,%s,1)", (calc, c, pt, c))
    for t in ("OpA", "OpB"):
        conn.execute(
            "insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision, canonical_concept_id, "
            "parent_concept_id, sign, era_from, evidence_cal_parent, decided_by, rule_id) values "
            "(%s,'us-gaap',%s,'IS','component',null,%s,1,'2015-01-01','OperatingExpenses','t','tm.r@1')",
            (co, t, x["opex"]),
        )


@pytest.mark.integration
def test_selector_cites_the_authoritative_row_of_a_same_value_copy(isolated_database_url, monkeypatch):
    monkeypatch.setenv("SCROONER_RULES_ENABLED", "company_tag_map.select@1")
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, fil, fact = x["company"]("0000002301", True)
        a_auth = fact("OpA", "in", "old", "10")  # authority sits on the older filing
        a_copy = fact("OpA", "in", "new", "10", auth=False)  # same value printed again
        b = fact("OpB", "in", "new", "5")
        _opex_map(conn, x, co, "0000002301-new")
        # the filing prints this period as a face column, so its copy is a print a sum may read
        conn.execute("update core.filing set period_of_report = '2018-12-31' where company_id = %s", (co,))
        conn.commit()
        prints = ctm._load_fact_vintages(conn, co, {("us-gaap", "OpA")})[("us-gaap", "OpA")][per["in"]]
        # both filings print it, and both prints CITE the authoritative row
        assert [(p.accession, p.fact_id) for p in prints] == [("0000002301-new", a_auth), ("0000002301-old", a_auth)]
        conn.rollback()
        assert resolve_mod.resolve(conn, {"0000002301"})["errored"] == 0
        value, ids = conn.execute(
            "select value, source_fact_ids from analytics.canonical_fact where company_id = %s and canonical_concept_id = %s",
            (co, x["opex"]),
        ).fetchone()
        assert value == 15 and sorted(ids) == sorted([a_auth, b]) and a_copy not in ids


@pytest.mark.integration
def test_only_a_non_authoritative_copy_is_a_held_null(isolated_database_url, monkeypatch):
    monkeypatch.setenv("SCROONER_RULES_ENABLED", "company_tag_map.select@1")
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, fil, fact = x["company"]("0000002401", True)
        fact("Revenues", "in", "new", "110", auth=False)
        conn.execute("insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision, canonical_concept_id, era_from, decided_by, rule_id) values (%s,'us-gaap','Revenues','IS','concept',%s,'2015-01-01','t','tm.r@1')", (co, x["rev"]))
        conn.commit()
        managed = resolve_mod._load_managed_concept_ids(conn)
        conn.execute("set local scrooner.writer = 'company_tag_map'")
        conn.execute("set local scrooner.slot_writer = 'on'")
        run_id = cs.start_rule_run(conn, ctm.RULE_ID, "dry_run", "on", ["0000002401"])
        stats = ctm.resolve_for_company(conn, co, managed, ctm.load_concept_info(conn), run_id, commit=False)
        assert {"canonical_concept_id": x["rev"], "period_id": per["in"], "reason": "no_authoritative_fact"} in stats["held"]
        assert [b["reason_code"] for b in stats["blanks"] if b["period_id"] == per["in"]] == ["no_authoritative_fact"]
        assert _one(conn, "select count(*) from analytics.canonical_fact where company_id = %s", co) == 0


@pytest.mark.integration
def test_tag_preference_writer_cites_authoritative_facts_only(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        rev, resolved = x["rev"], _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('tm_rev_resolved','income_statement','first_match') returning id")
        co, per, fil, fact = x["company"]("0000002501", True)
        third = _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date) values (%s,'0000002501-third','10-K','2019-04-01') returning id", co)

        def copy(period, filing, value):
            return _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) values (%s,%s,%s,%s,%s,%s,false,%s) returning id",
                        co, x["tags"]["SalesRevenueNet"], x["unit"], per[period], filing, Decimal(value), x["raw"])

        # "in": the mode value's highest fact id is a non-authoritative copy of the authoritative number -> re-cited
        auth = fact("SalesRevenueNet", "in", "old", "90")
        copy("in", fil["new"], "90")
        # "out": the mode value (two copies) has no authoritative copy -> held, and never filled from the primary
        fact("SalesRevenueNet", "out", "old", "100")
        copy("out", fil["new"], "77")
        copy("out", third, "77")
        conn.execute("insert into analytics.company_tag_preference (company_id, canonical_concept_id, taxonomy, tag, evidence) values (%s,%s,'us-gaap','SalesRevenueNet','t')", (co, rev))
        _cell(conn, co, rev, per["out"], [auth], "555")
        # another company without a preference: a primary cell citing a non-authoritative fact is never copied
        co2, per2, fil2, fact2 = x["company"]("0000002502", True)
        good = fact2("Revenues", "in", "new", "8")
        bad = fact2("Revenues", "out", "new", "9", auth=False)
        _cell(conn, co2, rev, per2["in"], [good], "8")
        _cell(conn, co2, rev, per2["out"], [bad], "9")
        conn.commit()

        resolve_company_tag_preferences(conn, "tm_rev", "tm_rev_resolved")

        rows = conn.execute("select company_id, period_id, value, source_fact_ids from analytics.canonical_fact where canonical_concept_id = %s order by 1, 2", (resolved,)).fetchall()
        assert rows == [(co, per["in"], 90, [auth]), (co2, per2["in"], 8, [good])]


@pytest.mark.integration
def test_a_fact_cited_only_by_a_metric_row_queues_a_recompute(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, fil, fact = x["company"]("0000002601", True)
        cited = fact("Revenues", "in", "old", "100")
        fact("Revenues", "in", "new", "110")
        metric = _one(conn, "insert into analytics.metric_definition (metric_name, formula_description) values ('tm_metric','t') returning id")
        conn.execute("insert into analytics.metric_value (company_id, metric_definition_id, period_start, period_end, period_label, value, source_fact_ids) values (%s,%s,'2018-01-01','2018-12-31','FY',1,%s)", (co, metric, [cited]))
        conn.commit()
        dedupe.resolve_authoritative_for_company(conn, co)
        [(cik, _, versions)] = _events(conn)
        assert cik == "0000002601" and versions["recompute_metrics"] is True
        assert (versions["authority_flip"]["cells"], versions["authority_flip"]["metric_rows"]) == (0, 1)


@pytest.mark.integration
def test_an_authority_flip_restarts_a_queued_items_checkpoints(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        x = _seed(conn)
        co, per, fil, fact = x["company"]("0000002701", True)
        cited = fact("Revenues", "in", "old", "100")
        fact("Revenues", "in", "new", "110")
        _cell(conn, co, x["rev"], per["in"], [cited], "100")
        item = _one(conn, "insert into ops.work_item (cik, from_stage, causes, versions, versions_hash, status) values ('0000002701',3,'{rule_version}','{}',%s,'retry_wait') returning id", "0" * 64)
        conn.execute("insert into ops.work_item_stage (work_item_id, stage, stage_name, status, attempt) values (%s,3,'resolve','done',1)", (item,))
        conn.commit()
        dedupe.resolve_authoritative_for_company(conn, co)
        planner.plan_events(conn, cohort={"0000002701"})
        assert conn.execute("select count(*) from ops.work_item_stage where work_item_id = %s", (item,)).fetchone()[0] == 0


def test_stage6_recomputes_for_an_authority_flip_with_the_shown_path_flag_off(tmp_path, monkeypatch):
    monkeypatch.delenv("SCROONER_RULES_ENABLED", raising=False)
    ran = []

    def run(cmd, **kw):
        ran.append(cmd)
        return 0, "company-metrics: stages=12 computed=1 null=0"

    member = SimpleNamespace(company_id=1, cik="0000000001", ticker="T", rank=1)
    runner = stages.FlowRunner(None, {"0000000001": member}, tmp_path, root=tmp_path, run=run)

    def item(versions):
        return Item(1, "0000000001", 3, ["rule_version"], versions, False, 0)

    assert runner.stage6(item({})).status == "skipped" and ran == []
    flip = {"rule_version": [{"from_stage": 3, "recompute_metrics": True}]}
    assert runner.stage6(item(flip)).status == "done"
    assert ran[0][-2:] == ["--cik", "0000000001"]
