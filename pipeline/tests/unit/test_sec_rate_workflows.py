"""SEC budget across GitHub runners (audit 2026-12-25 row 30): the sum of what the workflows may send at once stays at
2 requests a second. Every job that declares SEC_USER_AGENT either has the database secret (all such jobs together go
through one gate at SHARED_RPS) or a static share; the static shares add up to at most CI_STATIC_RESERVE_RPS and each
such job runs once at a time. Jobs are read from the workflow text (no YAML dependency)."""

from __future__ import annotations

import re
from pathlib import Path

from scrooner_pipeline.common import sec_rate

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github/workflows"
DB_SECRET = "DATABASE_URL: ${{ secrets.DATABASE_URL }}"
SHARE = re.compile(r'^\s+SCROONER_SEC_RUNNER_RPS:\s*"?([0-9.]+)"?\s*$', re.M)
NOT_FETCHERS = {
    # (workflow, job): why a job that declares SEC_USER_AGENT needs neither
    (
        "pipeline-fsn-extract-predecessors.yml",
        "sets",
    ): "lists periods in Storage; Settings only requires the variable",
    (
        "bs-port-gate.yml",
        "gate",
    ): "retired (skipped unless ALLOW_RETIRED_WORKFLOWS); sec_rate refuses its first request",
}


def _jobs(text: str) -> tuple[str, dict[str, str]]:
    """(everything above `jobs:`, job id -> job block)."""
    head, _, body = text.partition("\njobs:\n")
    parts = re.split(r"^  ([A-Za-z0-9_-]+):[ \t]*$", body, flags=re.M)
    return head, dict(zip(parts[1::2], parts[2::2], strict=True))


def budget(files: dict[str, str]) -> tuple[dict[tuple[str, str], float], list[str]]:
    """Static shares by (workflow, job), and everything that makes the total unprovable."""
    shares: dict[tuple[str, str], float] = {}
    problems: list[str] = []
    for name, text in files.items():
        if "SCROONER_SEC_LIMITER" in text:
            problems.append(f"{name}: SCROONER_SEC_LIMITER is for the test suite only")
        head, jobs = _jobs(re.sub(r"^[ \t]*#.*\n", "", text, flags=re.M))
        for job, block in jobs.items():
            share = SHARE.search(block) or SHARE.search(head)
            fetches = "SEC_USER_AGENT" in block or "SEC_USER_AGENT" in head
            if share:
                shares[(name, job)] = float(share.group(1))
                if "matrix:" in block:
                    problems.append(
                        f"{name}:{job}: a static share on a matrix job is multiplied"
                    )
                if not re.search(r"^concurrency:", head, re.M):
                    problems.append(
                        f"{name}:{job}: a static share needs a workflow concurrency group"
                    )
            elif fetches and (name, job) not in NOT_FETCHERS:
                if DB_SECRET not in block and DB_SECRET not in head:
                    problems.append(
                        f"{name}:{job}: neither the database secret nor SCROONER_SEC_RUNNER_RPS"
                    )
    return shares, problems


def _files() -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(WORKFLOWS.glob("*.yml"))}


def test_workflows_stay_within_the_total():
    shares, problems = budget(_files())
    assert not problems, problems
    assert shares, "no static share found: the parser no longer reads the workflows"
    assert sum(shares.values()) <= sec_rate.CI_STATIC_RESERVE_RPS + 1e-9, shares
    assert (
        sec_rate.SHARED_RPS + sec_rate.CI_STATIC_RESERVE_RPS
        <= sec_rate.SEC_RATE_CEILING + 1e-9
    )


def test_a_fetching_job_without_gate_or_share_is_reported():
    wf = "name: x\njobs:\n  a:\n    env:\n      SEC_USER_AGENT: ${{ secrets.SEC_USER_AGENT }}\n"
    assert budget({"x.yml": wf})[1]


def test_a_static_share_on_a_matrix_is_reported():
    wf = (
        "concurrency:\n  group: g\njobs:\n  a:\n    strategy:\n      matrix:\n        s: [1, 2]\n"
        '    env:\n      SEC_USER_AGENT: x\n      SCROONER_SEC_RUNNER_RPS: "0.1"\n'
    )
    assert budget({"x.yml": wf})[1]
