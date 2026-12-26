"""PIPELINE-AUDIT-2026-12-25 row 1: a rules release must reach every company whose resolver file is older."""

import json
import sys
from pathlib import Path

from scrooner_pipeline.orchestrator import __main__ as cli
from scrooner_pipeline.orchestrator import producers, versions
from scrooner_pipeline.orchestrator.cohort import Member

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "data-team/tags/line_map/tools"))
import data_refresh as dr  # noqa: E402


class NoFsnTable:
    """annual_ciks on a database without fsn.filing: every asked cik counts as ingested."""

    def execute(self, sql, params=None):
        return self

    def fetchone(self):
        return (None,)


def repo(tmp_path, stamps: dict[str, str]) -> Path:
    lm = tmp_path / "data-team/tags/line_map"
    (lm / "resolver").mkdir(parents=True)
    (lm / "CHANGELOG.md").write_text("| .97 | x |\n| .104 | x |\n| .104.d1 | x |\n")
    for t, s in stamps.items():
        (lm / "resolver" / f"{t}.csv").write_text(
            f"cik,ticker,resolver_version\n1,{t},{s}\n1,{t},{s}\n"
        )
    return tmp_path


STAMPS = {
    "OLD": "resolver-all110-.97.d34",
    "NEW": "resolver-all110-.104.d3",
    "ODD": "dev",
}


def members():
    return [
        Member(r, t, r, str(r).zfill(10))
        for r, t in enumerate(("NONE", "OLD", "NEW", "ODD"), 1)
    ]


def test_producer_lists_every_file_behind_the_current_rules(tmp_path):
    root = repo(tmp_path, STAMPS)
    got = producers.resolver_behind(NoFsnTable(), members(), root)
    assert [m.ticker for m in got] == ["OLD", "ODD"]


def test_a_run_company_leaves_the_list_until_the_next_release(tmp_path):
    root = repo(tmp_path, STAMPS)
    versions.record_checked(["OLD", "ODD"], 104, root)  # re-resolved, rows unchanged
    assert producers.resolver_behind(NoFsnTable(), members(), root) == []
    log = root / "data-team/tags/line_map/CHANGELOG.md"
    log.write_text(log.read_text() + "| .105 | x |\n")
    got = producers.resolver_behind(NoFsnTable(), members(), root)
    assert [m.ticker for m in got] == ["OLD", "NEW", "ODD"]


def test_the_drain_keeps_behind_companies_and_drops_current_ones(tmp_path, capsys):
    root = repo(tmp_path, STAMPS)
    rank = root / "rank.csv"
    rank.write_text("cik,ticker\n9,NONE\n")
    argv = ["next-batch", "--repo", str(root), "--rank-source", str(rank)]
    dr.main([*argv, "--queue", "NONE,OLD,NEW,ODD", "--size", "10"])
    out = json.loads(capsys.readouterr().out)
    assert out["batch"] == "NONE,OLD,ODD"
    assert out["ciks"] == "9,1,1"


def test_resolve_records_the_scope_even_when_no_row_changed(tmp_path, monkeypatch):
    root = repo(tmp_path, {"OLD": "resolver-all110-.97"})
    work = root / "work"
    (work / "x").mkdir(parents=True)
    (work / "scope.json").write_text(json.dumps({"tickers": ["OLD"]}))
    monkeypatch.setattr(dr.subprocess, "run", lambda *a, **k: None)
    from scrooner_pipeline.mapper import resolver_files

    def split(src, out, prune):
        out.mkdir(parents=True)
        (out / "OLD.csv").write_text(
            "cik,ticker,resolver_version\n1,OLD,resolver-all110-.104.d2\n" * 1
            + "1,OLD,resolver-all110-.104.d2\n"
        )
        return {"OLD": 2}

    monkeypatch.setattr(resolver_files, "split_all110", split)
    args = type("A", (), {"repo": str(root), "work": str(work), "version": ".104.d2"})
    dr.cmd_resolve(args)
    assert json.loads((work / "changed.json").read_text())["changed"] == []
    assert versions.checked_rules(root) == {"OLD": 104}
    assert versions.behind_rules(["OLD"], root) == set()


def test_the_plan_puts_behind_companies_in_the_resolver_batch(monkeypatch, capsys):
    miss, behind = members()[:1], members()[1:2]

    class Conn:
        def execute(self, *a, **k):
            return self

        def fetchone(self):
            return (0,)

    zero = lambda *a, **k: 0  # noqa: E731
    monkeypatch.setattr(cli.cohort, "resolve", lambda *a: members())
    monkeypatch.setattr(cli.cohort, "retired", dict)
    monkeypatch.setattr(cli.cohort, "awaiting_first_annual", lambda *a: [])
    for name in (
        "seed_templates",
        "new_filings",
        "first_loads",
        "rank_changes",
        "display_contract_lag",
        "stale_resolves",
        "stale_proofs",
    ):
        monkeypatch.setattr(producers, name, zero)
    monkeypatch.setattr(
        producers, "classify_expectations", lambda *a, **k: {"held": set()}
    )
    monkeypatch.setattr(producers, "resolver_ready", lambda *a: set())
    monkeypatch.setattr(producers, "proof_rule_versions", lambda c: (0, {}, set()))
    monkeypatch.setattr(producers, "resolver_missing", lambda *a: miss)
    monkeypatch.setattr(producers, "resolver_behind", lambda *a: behind)
    monkeypatch.setattr(producers, "resolver_waiting", lambda *a: frozenset())
    for name in ("retire_excluded", "reblock_without_annual", "unblock_resolved"):
        monkeypatch.setattr(cli.planner, name, zero)
    monkeypatch.setattr(cli.planner, "plan_events", lambda *a, **k: cli.planner.PlanReport())
    monkeypatch.setattr(cli.planner, "sweep", lambda *a, **k: cli.planner.PlanReport())
    monkeypatch.setattr(cli.versions, "current", lambda *a: {})
    a = type(
        "A",
        (),
        dict(
            ranks="1-10",
            dry_run=True,
            base=None,
            head=None,
            resolver_batch=25,
            shards=1,
        ),
    )
    cli.cmd_plan(a, Conn())
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["resolver_batch"] == "NONE,OLD"
    assert (out["resolver_missing"], out["resolver_behind"]) == (1, 1)
