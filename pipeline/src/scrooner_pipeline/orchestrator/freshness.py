"""Never write proofs with superseded rules (f4, 2026-11-29).

A long re-prove kept writing cell_proof with the pre_filing v1 rule for an hour after main moved to v2, making cells stale again.
Before each company a proof-writing shard asks whether main's proof rules or detector differ from the code it checked out. If so
it stops cleanly (the item stays queued) and the workflow re-dispatches itself on the new sha. The comparison is the git blob
of `proof/rules.py` (the rule registry and its versions) and `proof/prove.py` (DETECTOR_VERSION and the rule implementations)
at HEAD versus at origin/main, so any change to a rule version or its owner code counts.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
FILES = (
    "pipeline/src/scrooner_pipeline/proof/rules.py",
    "pipeline/src/scrooner_pipeline/proof/prove.py",
)


def _git(repo: Path, *a: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True)
    except (
        OSError
    ) as e:  # no such directory / no git: the caller treats it as "cannot decide"
        return subprocess.CompletedProcess(["git", *a], 1, "", str(e))


def main_proof_code_changed(
    repo: Path = ROOT, remote: str = "origin", branch: str = "main"
) -> bool:
    """True when `branch` on `remote` holds different proof rules or detector code than this checkout's HEAD.
    A fetch or lookup failure answers False and is printed (the shard proceeds; f1's in-proof write guard still refuses an
    older-code write)."""
    f = _git(repo, "fetch", "-q", "--depth=1", remote, branch)
    if f.returncode:
        print(f"freshness: fetch failed ({f.stderr.strip()[:120]}); proceeding")
        return False
    for path in FILES:
        here = _git(repo, "rev-parse", f"HEAD:{path}")
        there = _git(repo, "rev-parse", f"FETCH_HEAD:{path}")
        if here.returncode or there.returncode:
            print(f"freshness: cannot read {path}; proceeding")
            return False
        if here.stdout.strip() != there.stdout.strip():
            return True
    return False


NIGHTLY = "pipeline-refresh.yml"


def nightly_active(workflow: str = NIGHTLY) -> bool:
    """True while the nightly refresh has a run in progress (the sweep never runs beside it: a worker checks before each company
    and yields, leaving its items queued for the next run). `gh` needs GH_TOKEN and GITHUB_REPOSITORY (set in the workflow); when it
    cannot answer the worker proceeds, the guard job at the start of the run already waited for an in-progress nightly."""
    try:
        r = subprocess.run(
            [
                "gh",
                "run",
                "list",
                "--workflow",
                workflow,
                "--status",
                "in_progress",
                "--limit",
                "5",
                "--json",
                "databaseId",
                "--jq",
                "length",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.strip() not in ("", "0")


def should_stop() -> bool:
    """The worker's stop check: main's proof rules moved on, or the nightly refresh started."""
    return main_proof_code_changed() or nightly_active()
