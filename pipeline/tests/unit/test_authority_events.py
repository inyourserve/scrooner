"""A flip of core.fact.is_authoritative queues a re-resolve for every company whose cells cite the fact, and the tag-map
selector cites authoritative rows only (2026-12-27: 83 cells of companies 5808 / 1432 cited facts that had lost
authority). DB tests: CI Postgres 16."""

from __future__ import annotations

import ast
import re
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import cell_store as cs
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import resolve as resolve_mod
from scrooner_pipeline.normalizer import conflict_latest_filed, dedupe, derived, restatements
from scrooner_pipeline.normalizer.authority_events import EVENT_SOURCE
from scrooner_pipeline.orchestrator import planner
from tests.unit.test_company_tag_map_db import _one, _seed

SRC = Path(__file__).resolve().parents[2] / "src" / "scrooner_pipeline"
# a statement that changes the flag (an UPDATE's SET, or an upsert's "..., is_authoritative = true"), not a filter
WRITES = re.compile(r"set\s+is_authoritative\s*=|is_authoritative\s*=\s*excluded|true,\s*is_authoritative\s*=\s*true")


def test_every_function_that_writes_the_flag_emits_the_event():
    missing, seen = [], 0
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        # module-level SQL constants that write the flag count for the functions that use them
        sql_names = {
            t.id
            for n in tree.body
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and WRITES.search(str(n.value.value))
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        for fn in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
            nodes = [x for stmt in body for x in ast.walk(stmt)]
            text = " ".join(x.value for x in nodes if isinstance(x, ast.Constant) and isinstance(x.value, str))
            if not (WRITES.search(text) or any(isinstance(x, ast.Name) and x.id in sql_names for x in nodes)):
                continue
            seen += 1
            if not any(isinstance(x, ast.Name) and x.id == "emit_authority_flips" for x in nodes):
                missing.append(f"{path.relative_to(SRC)}:{fn.name}")
    assert seen >= 12, "the scan no longer finds the writers"
    assert not missing, f"is_authoritative is written without a re-resolve event: {missing}"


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
