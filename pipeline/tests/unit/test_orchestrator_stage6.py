"""Stage 6 recomputes the company's metrics (audit 2026-12-25 row 10): it was an unconditional skip."""

import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.mapper import company_metrics
from scrooner_pipeline.mapper.shown_source import SHOWN_CELL_PATH_RULE
from scrooner_pipeline.orchestrator import cohort, stages, worker

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _flag_off(monkeypatch):
    monkeypatch.delenv(rule_flags.ENV_ENABLED, raising=False)
    monkeypatch.delenv(rule_flags.ENV_DRYRUN, raising=False)


def _runner(tmp_path, code=0, tail="company-metrics: stages=12 computed=5 null=1"):
    cmds = []

    def run_cmd(cmd, *, log, env=None, cwd=None, timeout=0):
        cmds.append(cmd)
        return code, tail

    member = cohort.Member(1, "AAA", 7, "0000000001")
    runner = stages.FlowRunner(
        None, {member.cik: member}, tmp_path / "out", root=tmp_path, run=run_cmd
    )
    return runner, cmds


def _item(versions=None, dry_run=False):
    return worker.Item(1, "0000000001", 3, [], versions or {}, dry_run, 0)


def test_flag_off_is_an_explicit_skip(tmp_path):
    runner, cmds = _runner(tmp_path)
    res = runner.run(6, _item())
    assert res.status == "skipped" and "flag off" in res.detail["reason"]
    assert cmds == []


@pytest.mark.parametrize("versions", [{}, {"proof_only": True}])
def test_flag_on_runs_the_company_metric_stages(tmp_path, monkeypatch, versions):
    monkeypatch.setenv(rule_flags.ENV_ENABLED, SHOWN_CELL_PATH_RULE)
    runner, cmds = _runner(tmp_path)
    res = runner.run(6, _item(versions))
    assert res.status == "done" and "computed=5" in res.detail["summary"]
    assert cmds[0][-3:] == [
        "scrooner_pipeline.mapper.company_metrics",
        "--cik",
        "0000000001",
    ]


def test_flag_on_dry_run_writes_nothing_and_a_failure_is_raised(tmp_path, monkeypatch):
    monkeypatch.setenv(rule_flags.ENV_ENABLED, SHOWN_CELL_PATH_RULE)
    runner, cmds = _runner(tmp_path, code=1, tail="metric stage calculate failed")
    assert runner.run(6, _item(dry_run=True)).status == "skipped" and cmds == []
    with pytest.raises(worker.Permanent):
        runner.run(6, _item())


class FakeConn:
    def __init__(self):
        self.sql = []

    def execute(self, sql):
        self.sql.append(sql)

    def commit(self):
        pass


def test_company_metrics_sets_the_timeout_and_stops_on_an_errored_stage(monkeypatch):
    ran = []

    def stage(name, errored):
        def fn(conn, ciks):
            assert conn.sql == ["set statement_timeout = '120s'"]
            ran.append(name)
            return {"errored": errored, "computed": 1, "null": 0}

        return name, fn

    monkeypatch.setattr(
        company_metrics, "STAGES", (stage("a", 0), stage("b", 1), stage("c", 0))
    )
    with pytest.raises(company_metrics.MetricStageFailed, match="stage b"):
        company_metrics.run(FakeConn(), "0000000001")
    assert ran == ["a", "b"]
