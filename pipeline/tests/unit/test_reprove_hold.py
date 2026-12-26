"""REPROVE_HOLD: a held rule's bump emits and plans no re-prove event; everything else is unchanged. No database."""

import contextlib
from pathlib import Path

import pytest

from scrooner_pipeline.orchestrator import planner, producers
from scrooner_pipeline.proof import rules

ROOT = Path(__file__).parents[3]


class Conn:
    def __init__(self):
        self.statements = []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, sql, params=None):
        self.statements.append((sql, params))


def emitted(monkeypatch, hold):
    if hold is None:
        monkeypatch.delenv("REPROVE_HOLD", raising=False)
    else:
        monkeypatch.setenv("REPROVE_HOLD", hold)
    got = []
    monkeypatch.setattr(
        producers, "emit_event", lambda conn, **k: got.append(k["versions"]) or 1
    )
    producers.proof_rule_versions(Conn())
    return {v["rule"].removeprefix("proof:") for v in got}


@pytest.mark.parametrize("hold", [None, "", " , "])
def test_no_hold_emits_every_rule(monkeypatch, hold):
    assert emitted(monkeypatch, hold) == set(rules.RULES)


def test_held_rules_are_not_emitted_and_are_reported(monkeypatch):
    v = rules.RULES["component_parts"].version
    hold = f"component_parts@{v}, proof:omitted_lines,unit_scale@999,typo"
    assert emitted(monkeypatch, hold) == set(rules.RULES) - {
        "component_parts",
        "omitted_lines",
    }
    assert planner.hold_report({r: x.version for r, x in rules.RULES.items()}) == {
        "skipped_rules": sorted([f"component_parts@{v}", "omitted_lines@1"]),
        "unmatched": ["typo", "unit_scale@999"],
    }


def test_an_event_already_on_file_for_a_held_rule_stays_unplanned(monkeypatch):
    monkeypatch.setenv("REPROVE_HOLD", "omitted_lines@1")
    monkeypatch.setattr(planner, "_plan_one", lambda *a: "queued")

    class Usage:
        def companies(self, rule_id):
            return ["111"]

    def ev(i, rule, version):
        return (i, "*", "rule_version", {"rule": f"proof:{rule}", "version": version}, "t")

    conn, report = Conn(), planner.PlanReport()
    planner._plan_chunk(
        conn,
        [ev(1, "omitted_lines", 1), ev(2, "omitted_lines", 2), ev(3, "unit_scale", 1)],
        Usage(),
        None,
        False,
        report,
        set(),
    )
    assert report.held == 1 and report.queued == 2
    assert [p[1] for _, p in conn.statements] == [2, 3]  # event 1 is never marked


@pytest.mark.parametrize(
    "workflow", ["pipeline-orchestrator.yml", "pipeline-orchestrator-reprove.yml"]
)
def test_the_plan_job_gets_the_repo_variable(workflow):
    text = (ROOT / ".github/workflows" / workflow).read_text()
    job = text.split("\n  plan:\n", 1)[1].split("    steps:\n", 1)[0]
    assert "REPROVE_HOLD: ${{ vars.REPROVE_HOLD }}" in job
