"""scripts/ci/heavy_job_guard.sh against a stub `gh` (the workflows run it on ubuntu-latest with the real gh).

The stub answers `gh run list --workflow W --status S` from a per-call script: each call pops the next line of
<state>/<W>.<S> files ("rows" of "<id> <status> <url>", or the word FAIL for an API error)."""

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GUARD = ROOT / "scripts" / "ci" / "heavy_job_guard.sh"

STUB = r"""#!/usr/bin/env bash
# gh run list --repo R --workflow W --status S --limit N --json ... --jq ...
wf=""; st=""
while [ $# -gt 0 ]; do
  case "$1" in --workflow) wf=$2; shift;; --status) st=$2; shift;; esac; shift
done
echo "$wf $st" >> "$STATE/calls"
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
              seqs={("pipeline-fsn-write.yml", "in_progress"): [RUN, RUN, "NONE"]})
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("waiting for the FSN production write") == 2


def test_wait_for_write_is_bounded_when_the_write_hangs(tmp_path):
    r = guard(tmp_path, "wait-for-write", "0", seqs={("pipeline-fsn-write.yml", "in_progress"): [RUN]})
    assert r.returncode == 1 and "still in progress" in r.stdout


def test_wait_for_write_never_reads_an_api_error_as_no_write(tmp_path):
    """Fail closed: an error is 'unknown' and the job keeps waiting (here: until the API answers 'no write')."""
    r = guard(tmp_path, "wait-for-write", "5",
              seqs={("pipeline-fsn-write.yml", "in_progress"): ["FAIL", "FAIL", "NONE"]})
    assert r.returncode == 0
    assert r.stdout.count("::warning::could not list") >= 2
    hung = guard(tmp_path / "h", "wait-for-write", "0", seqs={("pipeline-fsn-write.yml", "in_progress"): ["FAIL"]})
    assert hung.returncode == 1 and "unknown" in hung.stdout


def test_a_queued_write_does_not_block_the_nightly(tmp_path):
    """Only a write in progress blocks: a queued write starts later and then refuses beside the running nightly."""
    r = guard(tmp_path, "wait-for-write", "5", seqs={("pipeline-fsn-write.yml", "queued"): ["7 queued https://x"]})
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
        assert "\n  actions: read\n" in text.split("\njobs:\n", 1)[0], name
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
    other = ("pipeline-fsn-write.yml", "in_progress")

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
