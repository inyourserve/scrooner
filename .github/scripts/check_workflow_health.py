"""Checks one workflow's recent SCHEDULED run history via `gh run list`
and exits non-zero if there's a real failure pattern. Extracted out of
workflow-health-check.yml's own `run:` block (2026-09-08) -- an earlier
version embedded this directly as a multi-line Python heredoc inside a
YAML `run: |` block, which silently broke the workflow at parse time:
YAML requires every line inside a block scalar to stay indented at or
past the block's own base indentation, and the embedded Python's
unindented lines (e.g. `import json, sys` at column 0) fell below that
base, so YAML terminated the block early and the rest parsed as
invalid top-level YAML. A real script file has no such conflict
between YAML's indentation rules and Python's own."""

import json
import os
import re
import subprocess
import sys

# A database that cannot be reached is escalated on the FIRST failed run (2026-12-22..24 outage: Supavisor
# EAUTHQUERY for ~66 hours while the generic "3 of 5 failed" rule kept waiting).
DB_FAILURE = re.compile(
    r"EAUTHQUERY|Failed to connect to database|connection to database not available|"
    r"connection to server .* failed|could not connect to server|connection timeout expired|\{:error, :timeout\}",
    re.I,
)


def db_failure_line(log_text: str) -> str | None:
    """First log line that shows the database was unreachable, or None."""
    for line in log_text.splitlines():
        if DB_FAILURE.search(line):
            return re.sub(r"^\S+Z\s+", "", line).strip()[:300]
    return None


def latest_failed_run_db_line(run_id: str) -> str | None:
    log = subprocess.run(["gh", "run", "view", run_id, "--log-failed"], capture_output=True, text=True)
    return db_failure_line(log.stdout) if log.returncode == 0 else None


CI_WORKFLOW = "ci.yml"


def judged_runs(runs: list[dict]) -> list[dict]:
    """The finished runs (newest first) that say something about health. `skipped` never does. `cancelled` is neutral
    only when a later run succeeded, or when a newer push replaced it (concurrency cancels the older push); otherwise
    the work was not done (a crashed plan cancelling its own run, a timeout, a lost queue slot) and it counts."""
    out, succeeded, newer_push_shas = [], False, set()
    for r in runs:
        conclusion, event = r.get("conclusion"), r.get("event")
        if conclusion and conclusion != "skipped":
            superseded = event == "push" and bool(newer_push_shas - {r.get("headSha")})
            if not (conclusion == "cancelled" and (succeeded or superseded)):
                out.append(r)
            succeeded = succeeded or conclusion == "success"
        if event == "push":
            newer_push_shas.add(r.get("headSha"))
    return out


def main(workflow_file: str) -> int:
    is_ci = workflow_file == CI_WORKFLOW
    # ci.yml gates every production writer (heavy_job_guard.sh require-green), so it is judged on main pushes
    result = subprocess.run(
        ["gh", "run", "list", "--workflow", workflow_file, "--limit", "30" if is_ci else "5",
         "--json", "conclusion,createdAt,event,databaseId,headSha", *(["--branch", "main"] if is_ci else [])],
        capture_output=True, text=True,
    )
    runs = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else []
    if result.returncode != 0:
        print(f"  could not list the runs: {result.stderr.strip()[:300]}")
        return 1

    # A successful manual dispatch proves the workflow works just as well as
    # a scheduled one. Runs still in progress have no conclusion yet ("") and
    # must not count as failures.
    events = ("push",) if is_ci else ("schedule", "workflow_dispatch")
    scheduled = [r for r in runs if r.get("event") in events]
    if not [r for r in scheduled if r.get("conclusion")]:
        print("  no scheduled runs found yet (new workflow, or not committed long enough to have run) -- not flagging")
        return 0

    for r in [r for r in scheduled if r.get("conclusion")][:5]:
        print(f"  {r.get('createdAt')}: {r.get('conclusion')}")

    scheduled = judged_runs(scheduled)[:5]
    if not scheduled:
        print("  only skipped or superseded runs -- not flagging")
        return 0
    failures = [r for r in scheduled if r.get("conclusion") != "success"]
    if scheduled[0].get("conclusion") != "success" and scheduled[0].get("databaseId"):
        line = latest_failed_run_db_line(str(scheduled[0]["databaseId"]))
        if line:
            print(f"  DATABASE UNREACHABLE in the latest run: {line}")
            out = os.environ.get("DB_FAILURE_FILE")
            if out:
                with open(out, "a", encoding="utf-8") as fh:
                    fh.write(f"- `{workflow_file}`: {line}\n")
            return 1
    if is_ci and scheduled[0].get("conclusion") != "success":
        print(f"  the latest judged ci.yml run on main is {scheduled[0].get('conclusion')}")
        return 1
    if len(failures) == len(scheduled):
        print("  ALL recent scheduled runs failed")
        return 1
    if len(failures) >= 3:
        print(f"  {len(failures)}/{len(scheduled)} recent scheduled runs failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
