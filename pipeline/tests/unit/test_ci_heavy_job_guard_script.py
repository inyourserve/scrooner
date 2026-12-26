"""scripts/ci/heavy_job_guard.sh against a stub `gh` (the workflows run it on ubuntu-latest with the real gh).

The stub answers `gh run list --workflow W --status S` from a per-call script: each call pops the next line of
<state>/<W>.<S> files ("rows" of "<id> <status> <url>", or the word FAIL for an API error)."""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
GUARD = ROOT / "scripts" / "ci" / "heavy_job_guard.sh"

STUB = r"""#!/usr/bin/env bash
# gh run list --repo R --workflow W --status S --limit N --json ... --jq ...
if [ "$1" = api ]; then cat "$STATE/api" 2>/dev/null; exit 0; fi
if [ "$1 $2" = "workflow run" ]; then echo "$*" >> "$STATE/dispatched"; echo "https://github.com/o/r/actions/runs/777"; exit 0; fi
if [ "$2" = view ]; then cat "$STATE/view.$3" 2>/dev/null || exit 1; exit 0; fi
wf=""; st=""; ev=""
while [ $# -gt 0 ]; do
  case "$1" in --workflow) wf=$2; shift;; --status) st=$2; shift;; --event) ev=$2; shift;; esac; shift
done
[ -z "$ev" ] || wf="$wf.$ev"
echo "$wf $st" >> "$STATE/calls"
[ "$st" = success ] && [ -f "$STATE/list" ] && { cat "$STATE/list"; exit 0; }
seq_file="$STATE/$wf.$st.seq"
if [ -f "$seq_file" ]; then
  n=$(cat "$STATE/$wf.$st.n" 2>/dev/null || echo 0)
  line=$(sed -n "$((n + 1))p" "$seq_file"); [ -z "$line" ] && line=$(tail -n 1 "$seq_file")
  echo $((n + 1)) > "$STATE/$wf.$st.n"
  [ "$line" = FAIL ] && { echo "HTTP 502" >&2; exit 1; }
  [ "$line" = NONE ] || echo "$line"
fi
exit 0
"""


def guard(tmp_path, *args, seqs=None, self_workflow=""):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    for (wf, status), lines in (seqs or {}).items():
        (state / f"{wf}.{status}.seq").write_text("\n".join(lines) + "\n")
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    gh = bindir / "gh"
    gh.write_text(STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STATE=str(state), GITHUB_REPOSITORY="o/r",
               HEAVY_GUARD_POLL_SECONDS="0", HEAVY_GUARD_SELF=self_workflow)
    return subprocess.run(["bash", str(GUARD), *args], capture_output=True, text=True, env=env, timeout=60)


RUN = "123 in_progress https://github.com/o/r/actions/runs/123"


def test_refuse_if_heavy_passes_when_nothing_runs(tmp_path):
    r = guard(tmp_path, "refuse-if-heavy")
    assert r.returncode == 0, r.stdout + r.stderr


def test_refuse_if_heavy_refuses_a_running_or_queued_heavy_job(tmp_path):
    assert guard(tmp_path, "refuse-if-heavy", seqs={("pipeline-refresh.yml", "in_progress"): [RUN]}).returncode == 1
    queued = "9 queued https://x"
    assert guard(tmp_path / "q", "refuse-if-heavy", seqs={("pipeline-sanity.yml", "queued"): [queued]}).returncode == 1


def test_refuse_if_heavy_fails_closed_on_an_api_error(tmp_path):
    r = guard(tmp_path, "refuse-if-heavy", seqs={("pipeline-recompute.yml", "pending"): ["FAIL"]})
    assert r.returncode == 1 and "could not list" in r.stdout


def test_wait_for_write_passes_without_a_write(tmp_path):
    assert guard(tmp_path, "wait-for-write", "5").returncode == 0


def test_wait_for_write_waits_until_the_write_ends(tmp_path):
    r = guard(tmp_path, "wait-for-write", "5",
              seqs={("pipeline-fsn-load-bulk.yml", "in_progress"): [RUN, RUN, "NONE"]})
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("waiting for the FSN production write") == 2


def test_wait_for_write_is_bounded_when_the_write_hangs(tmp_path):
    r = guard(tmp_path, "wait-for-write", "0", seqs={("pipeline-fsn-load-bulk.yml", "in_progress"): [RUN]})
    assert r.returncode == 1 and "still in progress" in r.stdout


def test_wait_for_write_never_reads_an_api_error_as_no_write(tmp_path):
    """Fail closed: an error is 'unknown' and the job keeps waiting (here: until the API answers 'no write')."""
    r = guard(tmp_path, "wait-for-write", "5",
              seqs={("pipeline-fsn-load-bulk.yml", "in_progress"): ["FAIL", "FAIL", "NONE"]})
    assert r.returncode == 0
    assert r.stdout.count("::warning::could not list") >= 2
    hung = guard(tmp_path / "h", "wait-for-write", "0", seqs={("pipeline-fsn-load-bulk.yml", "in_progress"): ["FAIL"]})
    assert hung.returncode == 1 and "unknown" in hung.stdout


def test_a_queued_write_does_not_block_the_nightly(tmp_path):
    """Only a write in progress blocks: a queued write starts later and then refuses beside the running nightly."""
    r = guard(tmp_path, "wait-for-write", "5", seqs={("pipeline-fsn-load-bulk.yml", "queued"): ["7 queued https://x"]})
    assert r.returncode == 0


def test_wait_for_write_waits_for_the_filing_loader_but_not_for_itself(tmp_path):
    loader = ("pipeline-fsn-load-filings.yml", "in_progress")
    assert guard(tmp_path, "wait-for-write", "0", seqs={loader: [RUN]}).returncode == 1
    r = guard(tmp_path / "s", "wait-for-write", "0", seqs={loader: [RUN]}, self_workflow="pipeline-fsn-load-filings.yml")
    assert r.returncode == 0, r.stdout + r.stderr


def test_refuse_if_heavy_refuses_while_the_filing_loader_runs(tmp_path):
    assert guard(tmp_path, "refuse-if-heavy", seqs={("pipeline-fsn-load-filings.yml", "in_progress"): [RUN]}).returncode == 1


def test_refuse_if_heavy_skips_the_calling_workflow(tmp_path):
    """The onboarding workflows run refuse-if-heavy while they are themselves in progress: their own run must not
    refuse them (HEAVY_GUARD_SELF), but any other heavy workflow still does."""
    own = ("onboard-company-filings.yml", "in_progress")
    assert guard(tmp_path / "a", "refuse-if-heavy", seqs={own: [RUN]}).returncode == 1
    assert guard(tmp_path / "b", "refuse-if-heavy", seqs={own: [RUN]}, self_workflow="onboard-company-filings.yml").returncode == 0
    other = ("pipeline-refresh.yml", "in_progress")
    assert guard(tmp_path / "c", "refuse-if-heavy", seqs={other: [RUN]}, self_workflow="onboard-company-filings.yml").returncode == 1


def _jobs(text: str) -> dict[str, str]:
    """Top-level jobs of a workflow file -> their text (no YAML parser in the locked dependencies)."""
    body = text.split("\njobs:\n", 1)[1]
    out, name = {}, None
    for line in body.splitlines():
        if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":") and not line.strip().startswith("#"):
            name = line.strip()[:-1]
            out[name] = ""
        elif name:
            out[name] += line + "\n"
    return out


def test_every_heavy_workflow_waits_for_the_write_before_any_other_job():
    """The two directions stay symmetric: each workflow the write refuses to start beside also waits for the write,
    and no job of it starts before that wait (a job without `needs` would start at once)."""
    heavy = GUARD.read_text().split("HEAVY_WORKFLOWS=(", 1)[1].split(")", 1)[0].split()
    wf_dir = ROOT / ".github" / "workflows"
    for name in heavy:
        text = (wf_dir / name).read_text()
        if "\n  workflow_call:" in text and "\n  workflow_dispatch:" not in text and "\n  schedule:" not in text:
            continue  # a reusable stage runs inside its caller, which waits
        head = text.split("\njobs:\n", 1)[0]
        assert "\n  actions: read\n" in head or "\n  actions: write\n" in head, name
        jobs = _jobs(text)
        assert "wait-for-fsn-write" in jobs, name
        roots = [j for j, b in jobs.items() if j != "wait-for-fsn-write" and "\n    needs:" not in "\n" + b]
        assert not roots, (name, roots)


def test_wait_for_idle_passes_when_nothing_runs_and_ignores_queued(tmp_path):
    assert guard(tmp_path, "wait-for-idle", "5", "top100-flow.yml").returncode == 0
    r = guard(tmp_path / "q", "wait-for-idle", "5", "top100-flow.yml", seqs={("top100-flow.yml", "queued"): ["9 queued https://x"]})
    assert r.returncode == 0, r.stdout  # a queued run waits behind us: two waiting guards must never block each other


def test_wait_for_idle_waits_for_in_progress_then_passes(tmp_path):
    r = guard(tmp_path, "wait-for-idle", "5", "top100-flow.yml", "pipeline-refresh.yml",
              seqs={("pipeline-refresh.yml", "in_progress"): [RUN, "NONE"]})
    assert r.returncode == 0 and r.stdout.count("waiting for idle") == 1


def test_wait_for_idle_is_bounded_and_fails_closed(tmp_path):
    assert guard(tmp_path, "wait-for-idle", "0", "top100-flow.yml", seqs={("top100-flow.yml", "in_progress"): [RUN]}).returncode == 1
    r = guard(tmp_path / "f", "wait-for-idle", "0", "top100-flow.yml", seqs={("top100-flow.yml", "in_progress"): ["FAIL"]})
    assert r.returncode == 1 and "possibly in progress" in r.stdout
    # a workflow does not wait for itself
    assert guard(tmp_path / "s", "wait-for-idle", "0", "top100-flow.yml", seqs={("top100-flow.yml", "in_progress"): [RUN]},
                 self_workflow="top100-flow.yml").returncode == 0


def test_wait_for_write_ignores_only_the_named_workflow(tmp_path):
    """HEAVY_GUARD_IGNORE clears one write workflow (the insert-only bulk load); any other write is still waited for."""
    import os as _os

    bulk = ("pipeline-fsn-load-bulk.yml", "in_progress")
    other = ("pipeline-fsn-load-filings.yml", "in_progress")

    def run(sub, seqs):
        _os.environ["HEAVY_GUARD_IGNORE"] = "pipeline-fsn-load-bulk.yml"
        try:
            return guard(tmp_path / sub, "wait-for-write", "0", seqs=seqs)
        finally:
            del _os.environ["HEAVY_GUARD_IGNORE"]

    assert run("a", {bulk: [RUN]}).returncode == 0  # cleared
    assert run("b", {other: [RUN]}).returncode == 1  # not cleared
    assert guard(tmp_path / "c", "wait-for-write", "0", seqs={bulk: [RUN]}).returncode == 1  # no ignore set: waits


def _turn(tmp, run_id, seqs):
    import os as _os

    _os.environ["GITHUB_RUN_ID"] = str(run_id)
    try:
        return guard(tmp, "wait-for-turn", "w.yml", "0", seqs=seqs)
    finally:
        del _os.environ["GITHUB_RUN_ID"]


def test_wait_for_turn_is_fifo_and_never_waits_for_later_or_own_runs(tmp_path):
    later = "900 queued https://x"
    own = "500 in_progress https://x"
    assert _turn(tmp_path / "a", 500, {("w.yml", "in_progress"): [own], ("w.yml", "queued"): [later]}).returncode == 0
    earlier = "400 in_progress https://x"
    r = _turn(tmp_path / "b", 500, {("w.yml", "in_progress"): [earlier]})
    assert r.returncode == 1 and "400" in r.stdout  # an earlier run is active: wait (bounded to 0 min here)
    assert _turn(tmp_path / "c", 500, {("w.yml", "pending"): ["450 pending https://x"]}).returncode == 1  # an earlier PENDING run counts


def test_wait_for_turn_fails_closed_on_an_api_error(tmp_path):
    r = _turn(tmp_path / "d", 500, {("w.yml", "queued"): ["FAIL"]})
    assert r.returncode == 1 and "possibly active" in r.stdout


def test_reprove_and_orchestrator_have_no_concurrency_group_and_queue_by_turn():
    root = Path(__file__).parents[3] / ".github/workflows"
    for name in ("pipeline-orchestrator-reprove.yml", "pipeline-orchestrator.yml"):
        text = (root / name).read_text()
        code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        assert "\nconcurrency:" not in code, name  # a group cancels the older pending run
        assert f"wait-for-turn {name}" in code, name


def test_reprove_workflow_uses_the_planned_shard_count_for_the_modulus():
    """Regression 2026-11-29: the matrix had 1 shard (1 pending item) but the work step hardcoded --shards 4, so a company whose
    cik % 4 != 0 was never claimed and the run succeeded having done nothing."""
    text = (Path(__file__).parents[3] / ".github/workflows/pipeline-orchestrator-reprove.yml").read_text()
    assert "--shards ${{ needs.plan.outputs.shards }}" in text and "--shards 4 --wall-clock" not in text


def test_scheduled_orchestrator_sweeps_5000_companies_with_at_most_4_shards_after_the_nightly():
    text = (Path(__file__).parents[3] / ".github/workflows/pipeline-orchestrator.yml").read_text()
    assert "(github.event_name != 'workflow_dispatch' && '1-5000')" in text
    assert "(github.event_name != 'workflow_dispatch' && '12')" in text  # up to 12 shards, admission-gated to 70 connections
    assert 'cron: "17 3 * * *"' in text  # after the nightly refresh (12:23Z nominal, observed ends up to 01:34Z)
    assert "pipeline-refresh.yml" in text.split("wait-for-idle", 1)[1].split("\n", 1)[0]  # never beside a running nightly
    assert "timeout-minutes: 345" in text and "$((WALL * 60))" in text  # wall-clock capped; leftovers stay queued
    assert "needs.canary-gate.result == 'success'" in text  # the canary gate stays in place


def test_shards_do_not_wait_for_the_ingest_job():
    text = (Path(__file__).parents[3] / ".github/workflows/pipeline-orchestrator.yml").read_text()
    jobs = _jobs(text)
    for name in ("work", "canary-work"):
        needs = next(ln for ln in jobs[name].splitlines() if ln.strip().startswith("needs:"))
        assert "ingest" not in needs, (name, needs)  # 616 stage-1 companies once held every shard for hours


# -- the orchestrator, resolver-data-refresh and resolver-rediff exclude each other ---------------------------------------
ORC, REFRESH, REDIFF = "pipeline-orchestrator.yml", "resolver-data-refresh.yml", "resolver-rediff.yml"


def _turn_calls(workflow: str) -> list[list[str]]:
    """The wait-for-turn arguments a workflow really passes."""
    text = (ROOT / ".github" / "workflows" / workflow).read_text()
    return [ln.split("heavy_job_guard.sh ", 1)[1].split() for ln in text.splitlines()
            if "heavy_job_guard.sh wait-for-turn" in ln and not ln.lstrip().startswith("#")]


def _start(tmp_path, workflow, run_id, active: dict[str, int], max_minutes="0"):
    """Run that workflow's own wait as run <run_id> while the runs in `active` (workflow -> id) are in progress."""
    (args,) = _turn_calls(workflow)
    args[2] = max_minutes
    os.environ["GITHUB_RUN_ID"] = str(run_id)
    try:
        seqs = {(wf, "in_progress"): [f"{i} in_progress https://x"] for wf, i in active.items()}
        return guard(tmp_path, *args, seqs=seqs, self_workflow=workflow)
    finally:
        del os.environ["GITHUB_RUN_ID"]


@pytest.mark.parametrize("first,second", [(ORC, REFRESH), (REFRESH, ORC), (ORC, REDIFF), (REDIFF, ORC),
                                          (REFRESH, REDIFF), (REDIFF, REFRESH)])
def test_the_later_run_waits_and_the_earlier_one_never_does(tmp_path, first, second):
    both = {first: 100, second: 200}  # a waiting run is in progress for GitHub, so each side sees the other
    later = _start(tmp_path / "later", second, 200, both)
    assert later.returncode == 1 and "100" in later.stdout, later.stdout + later.stderr
    earlier = _start(tmp_path / "earlier", first, 100, both)
    assert earlier.returncode == 0, earlier.stdout + earlier.stderr  # no mutual wait


def test_no_resolver_writer_uses_wait_for_idle_on_another():
    """wait-for-idle counts a run that is itself waiting, so two of these waiting on each other would deadlock."""
    for name in (ORC, REFRESH, REDIFF):
        for line in (ROOT / ".github" / "workflows" / name).read_text().splitlines():
            if "heavy_job_guard.sh wait-for-idle" in line:
                assert not {ORC, REFRESH, REDIFF} & set(line.split()), (name, line)


def test_the_refresh_job_starts_only_after_its_turn():
    jobs = _jobs((ROOT / ".github" / "workflows" / REFRESH).read_text())
    assert "\n    needs: wait-for-turn\n" in "\n" + jobs["refresh"]


def _push_run(tmp_path, newer: list[str], event="push"):
    out = tmp_path / "out"
    tmp_path.mkdir(parents=True, exist_ok=True)
    out.write_text("")
    os.environ.update(GITHUB_RUN_ID="500", GITHUB_OUTPUT=str(out), HEAVY_GUARD_SUPERSEDE_EVENT=event)
    try:
        earlier = ["400 in_progress https://x"]
        r = guard(tmp_path, "wait-for-turn", ORC, "0", seqs={(ORC, "in_progress"): earlier, (f"{ORC}.push", "queued"): newer})
    finally:
        for k in ("GITHUB_RUN_ID", "GITHUB_OUTPUT", "HEAVY_GUARD_SUPERSEDE_EVENT"):
            del os.environ[k]
    return r, out.read_text()


def test_a_push_run_gives_way_to_a_newer_push_run(tmp_path):
    r, out = _push_run(tmp_path / "a", ["900"])
    assert r.returncode == 0 and "superseded=true" in out, r.stdout + r.stderr
    r, out = _push_run(tmp_path / "b", ["450"])  # older than this run: not a successor
    assert r.returncode == 1 and out == ""
    r, out = _push_run(tmp_path / "c", ["FAIL"])  # unreadable: keeps its place
    assert r.returncode == 1 and out == ""


def test_a_dispatched_or_scheduled_run_is_never_superseded(tmp_path):
    r, out = _push_run(tmp_path, ["900"], event="")
    assert r.returncode == 1 and out == ""
    text = (ROOT / ".github" / "workflows" / ORC).read_text()
    assert "HEAVY_GUARD_SUPERSEDE_EVENT: ${{ github.event_name == 'push' && 'push' || '' }}" in text
    assert "if: needs.wait-for-fsn-write.outputs.superseded != 'true'" in _jobs(text)["plan"]


def test_a_superseded_run_never_becomes_the_diff_base(tmp_path):
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "state" / "api").write_text("900\n")  # the run ids that uploaded orchestrator-superseded
    bindir_runs = "900 2026-12-26T10:00:00Z skipped-head\n800 2026-12-26T09:00:00Z planned-head\n"
    (tmp_path / "state" / "list").write_text(bindir_runs)
    r = guard(tmp_path, "last-planned-run")
    assert r.returncode == 0 and r.stdout.strip() == "2026-12-26T09:00:00Z planned-head", r.stdout + r.stderr
    text = (ROOT / ".github" / "workflows" / ORC).read_text()
    assert text.count("heavy_job_guard.sh last-planned-run") == 2 and "name: orchestrator-superseded" in text


GATE_STUB = r"""#!/usr/bin/env bash
# gh run list --workflow W --status in_progress -> ids in $STATE/W.ids; gh run view ID -> the jq program applied to $STATE/ID.json
wf=""; id=""; q=""
[ "$2" = view ] && id=$3
while [ $# -gt 0 ]; do case "$1" in --workflow) wf=$2; shift;; --jq) q=$2; shift;; esac; shift; done
if [ -n "$id" ]; then [ -f "$STATE/$id.json" ] || exit 1; jq -r "$q" "$STATE/$id.json"; exit 0; fi
[ -f "$STATE/$wf.ids" ] && cat "$STATE/$wf.ids"
exit 0
"""
ORCH, SANITY, EXTRACT, NIGHTLY = (
    "pipeline-orchestrator.yml",
    "pipeline-sanity.yml",
    "pipeline-standard-extract.yml",
    "pipeline-refresh.yml",
)


def _run_json(gate, plan="in_progress"):
    step = {
        "holds": {"status": "completed", "conclusion": "success"},
        "waiting": {"status": "in_progress", "conclusion": ""},
        "not_yet": {"status": "queued", "conclusion": ""},
    }[gate]
    return {
        "jobs": [
            {"name": "wait", "status": "completed", "steps": [{"name": "Heavy database gate", **step}]},
            {"name": "Events, planner, daily sweep", "status": plan, "steps": []},
        ]
    }


def _gate(tmp_path, runs, self_workflow, me=500):
    state, bindir = tmp_path / "state", tmp_path / "bin"
    state.mkdir(parents=True)
    bindir.mkdir()
    for workflow, rid, body in runs:
        with (state / f"{workflow}.ids").open("a") as f:
            f.write(f"{rid}\n")
        if body is not None:
            (state / f"{rid}.json").write_text(json.dumps(body))
    gh = bindir / "gh"
    gh.write_text(GATE_STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STATE=str(state), GITHUB_REPOSITORY="o/r",
               GITHUB_RUN_ID=str(me), HEAVY_GUARD_POLL_SECONDS="0", HEAVY_GUARD_SELF=self_workflow)
    r = subprocess.run(["bash", str(GUARD), "gate", "0"], capture_output=True, text=True, env=env, timeout=60)
    return r.returncode == 0


@pytest.mark.parametrize(
    "runs, self_workflow, opens",
    [
        ([], SANITY, True),
        ([(SANITY, 900, _run_json("holds"))], ORCH, False),  # a later run that already works
        ([(EXTRACT, 100, _run_json("holds"))], ORCH, False),
        ([(EXTRACT, 100, _run_json("holds"))], NIGHTLY, False),
        ([(ORCH, 100, _run_json("holds"))], EXTRACT, False),  # planning
        ([(ORCH, 100, _run_json("holds", plan="completed"))], EXTRACT, True),  # only its shards are left
        ([(ORCH, 100, _run_json("not_yet"))], EXTRACT, True),  # still in an earlier wait: blocking it could deadlock
        ([(SANITY, 100, _run_json("waiting"))], EXTRACT, False),  # earlier in the queue
        ([(SANITY, 900, _run_json("waiting"))], EXTRACT, True),  # later in the queue
        ([(SANITY, 100, None)], EXTRACT, False),  # API error: closed
        ([(EXTRACT, 100, _run_json("holds"))], EXTRACT, True),  # its own workflow has its own queue
        ([("pipeline-recalc.yml", 900, _run_json("holds"))], NIGHTLY, False),  # the nightly waits for a recalculation
    ],
)
def test_one_gate_keeps_the_heavy_jobs_apart(tmp_path, runs, self_workflow, opens):
    assert _gate(tmp_path, runs, self_workflow) is opens


def test_every_gated_workflow_runs_the_gate_before_its_work():
    gated = GUARD.read_text().split("GATED_WORKFLOWS=(", 1)[1].split(")", 1)[0].split()
    assert sorted(gated) == sorted([ORCH, SANITY, EXTRACT, NIGHTLY, "pipeline-recalc.yml"])
    for name in gated:
        jobs = _jobs((ROOT / ".github" / "workflows" / name).read_text())
        first = jobs["wait-for-fsn-write"]
        assert "- name: Heavy database gate\n" in first, name
        assert f"HEAVY_GUARD_SELF: {name}\n" in first and "heavy_job_guard.sh gate 330" in first, name
    orch = (ROOT / ".github" / "workflows" / ORCH).read_text()
    assert "name: Events, planner, daily sweep\n" in orch  # the job name gate_state reads


# -- waiting never fails the resolver chain (release review 2026-12-26) ----------------------------------------------------
PAST, FUTURE = "0", "9999999999"
EXW = "pipeline-standard-extract.yml"


@pytest.mark.parametrize("view,deadline,code", [
    ("completed/success", PAST, 0),  # finished: taken even when the budget is spent
    ("completed/failure", FUTURE, 1),  # a real failure stays a failure
    ("in_progress/", PAST, 3),  # still unfinished at the deadline: defer
    (None, PAST, 3),  # unreadable run: defer, never "success"
])
def test_wait_until_run(tmp_path, view, deadline, code):
    (tmp_path / "state").mkdir()
    if view:
        (tmp_path / "state" / "view.5").write_text(view + "\n")
    r = guard(tmp_path, "wait-until", deadline, "run", "5")
    assert r.returncode == code, r.stdout + r.stderr


def test_wait_until_idle_counts_a_pending_run_and_stops_at_the_deadline(tmp_path):
    assert guard(tmp_path / "a", "wait-until", PAST, "idle", EXW).returncode == 0
    assert guard(tmp_path / "b", "wait-until", PAST, "idle", EXW, seqs={(EXW, "pending"): [RUN]}).returncode == 3
    assert guard(tmp_path / "c", "wait-until", PAST, "idle", EXW, seqs={(EXW, "queued"): ["FAIL"]}).returncode == 3
    r = guard(tmp_path / "d", "wait-until", FUTURE, "idle", EXW, seqs={(EXW, "in_progress"): [RUN, "NONE"]})
    assert r.returncode == 0 and r.stdout.count("waiting for idle") == 1, r.stdout


def test_wait_for_idle_defers_green_only_for_a_run_really_in_progress(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("HEAVY_GUARD_DEFER", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    r = guard(tmp_path / "a", "wait-for-idle", "0", EXW, seqs={(EXW, "in_progress"): [RUN]})
    assert r.returncode == 0 and out.read_text() == "deferred=true\n", r.stdout + r.stderr
    out.write_text("")
    r = guard(tmp_path / "b", "wait-for-idle", "0", EXW, seqs={(EXW, "in_progress"): ["FAIL"]})
    assert r.returncode == 1 and out.read_text() == ""


def _step_script(workflow: str, name: str) -> str:
    """The `run: |` block of one named step."""
    text = (ROOT / ".github" / "workflows" / workflow).read_text()
    body = text.split(f"- name: {name}", 1)[1].split("        run: |\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    return "\n".join(lines) + "\n"


# busy() asks `--jq length`: answer a count, as gh does
COUNTING_STUB = """#!/usr/bin/env bash
case "$*" in *"--jq length"*) "$STATE/plain" "$@" | grep -c . || true; exit 0;; esac
exec "$STATE/plain" "$@"
"""


def _extract_step(tmp_path, *, mode="dispatch", deferrals="0", budget="0", view=None, seqs=None):
    state, bindir, out = tmp_path / "state", tmp_path / "bin", tmp_path / "out"
    state.mkdir(parents=True)
    bindir.mkdir()
    if view:
        (state / "view.777").write_text(view + "\n")
    for (wf, status), lines in (seqs or {}).items():
        (state / f"{wf}.{status}.seq").write_text("\n".join(lines) + "\n")
    for path, body in ((state / "plain", STUB), (bindir / "gh", COUNTING_STUB), (bindir / "sleep", "#!/bin/sh\n")):
        path.write_text(body)
        path.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STATE=str(state), GITHUB_REPOSITORY="o/r", REPO="o/r",
               HEAVY_GUARD_POLL_SECONDS="0", GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
               W=str(tmp_path / "w"), T="unused.py", IN_EXTRACT="", SCIKS="1,2", SCOPE="AAA,BBB", MODE=mode,
               IN_TICKERS="AAA,BBB" if mode == "dispatch" else "", IN_QUEUE="CCC,DDD", BATCH="150", IN_REFUSALS="1",
               IN_DEFERRALS=deferrals, WAIT_BUDGET_MIN=budget)
    script = _step_script(REFRESH, "Extract covering the scope")
    r = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=ROOT, capture_output=True, text=True, env=env, timeout=60)
    calls = (state / "dispatched").read_text().splitlines() if (state / "dispatched").exists() else []
    return r, out.read_text() if out.exists() else "", calls


def _again(calls):
    return [c for c in calls if "resolver-data-refresh.yml" in c]


@pytest.mark.parametrize("mode", ["dispatch", "push"])
def test_refresh_defers_green_and_keeps_its_queue_when_the_extract_outlasts_the_budget(tmp_path, mode):
    r, out, calls = _extract_step(tmp_path, mode=mode, view="in_progress/")
    assert r.returncode == 0 and out == "deferred=true\n", r.stdout + r.stderr
    assert [c for c in calls if EXW in c], calls  # it did dispatch the extract before waiting
    (again,) = _again(calls)
    for part in ("tickers=AAA,BBB", "queue=CCC,DDD", "batch=150", "refusals=1", "deferrals=1"):
        assert f"-f {part}" in again, again


def test_refresh_never_dispatches_a_second_extract_beside_an_unfinished_one(tmp_path):
    r, out, calls = _extract_step(tmp_path, seqs={(EXW, "in_progress"): [RUN]})
    assert r.returncode == 0 and out == "deferred=true\n", r.stdout + r.stderr
    assert calls == _again(calls) and len(calls) == 1, calls


def test_refresh_stops_green_after_four_deferrals(tmp_path):
    r, out, calls = _extract_step(tmp_path, deferrals="4", view="in_progress/")
    assert "stopping" in r.stdout and r.returncode == 0 and out == "deferred=true\n" and not _again(calls), r.stdout + r.stderr


def test_refresh_still_fails_when_the_extract_fails(tmp_path):
    r, out, calls = _extract_step(tmp_path, view="completed/failure", budget="150")
    assert r.returncode == 1 and "deferred" not in out and not _again(calls), r.stdout + r.stderr
    assert "extract run 777 did not succeed" in r.stdout  # stopped there, not at a later command


def test_the_resolver_waits_fit_their_job_timeouts():
    jobs = _jobs((ROOT / ".github" / "workflows" / REFRESH).read_text())
    budget = int(jobs["refresh"].split('WAIT_BUDGET_MIN: "', 1)[1].split('"', 1)[0])
    timeout = int(jobs["refresh"].split("timeout-minutes: ", 1)[1].split()[0])
    assert (budget, timeout) == (150, 300)  # half the job stays for the refresh itself
    assert "seq 1 " not in _step_script(REFRESH, "Extract covering the scope")  # no wait outside the shared budget
    assert "steps.x.outputs.deferred != 'true'" in jobs["refresh"]  # a deferred run never advances the queue
    rediff = _jobs((ROOT / ".github" / "workflows" / REDIFF).read_text())
    assert "HEAVY_GUARD_DEFER=true scripts/ci/heavy_job_guard.sh wait-for-idle 30 " in rediff["wait-for-fsn-write"]
    assert "needs.wait-for-fsn-write.outputs.deferred != 'true'" in rediff["plan"]
    assert "needs.plan.result == 'success'" in rediff["apply"]  # !cancelled() would otherwise run it after a skipped plan
