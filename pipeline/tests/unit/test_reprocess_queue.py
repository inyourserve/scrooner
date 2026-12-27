"""Cap and order of the nightly never-normalized queue (normalizer/reprocess_queue.py)."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from scrooner_pipeline.normalizer import reprocess_queue as q

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 28)
ON = {"NIGHTLY_QUEUE_SCALING": "on"}


def test_scaling_off_keeps_the_fixed_hundred():
    assert q.queue_cap({"ELAPSED_SECS": "60"}, others=150) == (100, "fixed cap, NIGHTLY_QUEUE_SCALING off")
    assert q.queue_cap({"NIGHTLY_QUEUE_SCALING": "true"}, others=0)[0] == 100
    assert q.queue_cap({"UNNORMALIZED_LIMIT": "1"}, others=0)[0] == 1


def test_a_backlog_fits_in_one_night_and_the_ceiling_holds():
    # nightly defaults: (7000 - 60 - 300) // 9 = 737, less 150 already selected
    assert q.queue_cap({**ON, "ELAPSED_SECS": "60"}, others=150) == (587, "run time budget")
    assert q.queue_cap({**ON, "ELAPSED_SECS": "60"}, others=0) == (600, "ceiling UNNORMALIZED_LIMIT")
    assert q.queue_cap({**ON, "UNNORMALIZED_LIMIT": "900", "REPROCESS_BUDGET_SECS": "0"}, others=0) == (818, "stage time cap")
    assert q.queue_cap({**ON, "REPROCESS_BUDGET_SECS": "0", "STAGE_TIMEOUT_SECS": "0"}, others=5000) == (
        600,
        "ceiling UNNORMALIZED_LIMIT",
    )


def test_time_already_used_and_companies_already_selected_shrink_the_cap():
    assert q.queue_cap({**ON, "ELAPSED_SECS": "3000"}, others=100) == (311, "run time budget")
    assert q.queue_cap(ON, others=400) == (344, "run time budget")


def test_a_full_night_still_takes_the_floor_and_the_ceiling_beats_the_floor():
    assert q.queue_cap(ON, others=1017) == (100, "floor UNNORMALIZED_FLOOR")
    assert q.queue_cap({**ON, "UNNORMALIZED_LIMIT": "1"}, others=1017) == (1, "floor UNNORMALIZED_FLOOR")


def test_the_job_cap_counts_the_steps_that_ran_before_the_script():
    env = {**ON, "JOB_STARTED_AT": "1000"}
    # 72 minutes in: (10800 - 4320 - 300) // 9 = 686
    assert q.queue_cap(env, others=100, now=1000 + 4320) == (586, "job time cap")
    assert q.queue_cap(env, others=100, now=1000 + 60) == (600, "ceiling UNNORMALIZED_LIMIT")
    assert q.queue_cap(ON, others=100, now=10**9) == (600, "ceiling UNNORMALIZED_LIMIT")


def test_the_workflow_records_when_the_job_started():
    text = (Path(__file__).resolve().parents[3] / ".github/workflows/pipeline-refresh.yml").read_text()
    job = text[text.index("name: SEC filing index and reprocess") : text.index("\n  operational-gate:")]
    assert 'echo "JOB_STARTED_AT=$(date +%s)" >> "$GITHUB_ENV"' in job and "timeout-minutes: 180" in job


def test_ranked_first_by_rank_then_unranked_by_cik():
    ranks = {"C": 1, "B": 2}
    assert q.pick(["D", "B", "A", "C"], 10, ranks, DAY) == (["C", "B", "A", "D"], [])


def test_over_the_cap_one_slot_in_five_rotates_and_no_company_is_starved():
    ranked = [f"R{n:02d}" for n in range(20)]
    ranks = {cik: n for n, cik in enumerate(ranked)}
    queue = ["U1", "U2", *ranked]
    head, rotated = q.pick(queue, 10, ranks, DAY)
    assert head == ranked[:8] and len(rotated) == 2 and not set(rotated) & set(head)
    assert q.pick(queue, 10, ranks, DAY) == (head, rotated)  # deterministic
    # the ranked head never leaves the queue here (never normalizable): the others still each get a night
    seen = set()
    for n in range(200):
        seen.update(q.pick(queue, 10, ranks, DAY + timedelta(days=n))[1])
    assert seen == set(queue) - set(head)


def test_ranks_come_from_the_universe_file(tmp_path, capsys):
    assert q.load_ranks()["0001045810"] == 1
    assert q.load_ranks(tmp_path / "absent.csv") == {}
    assert "no universe ranks" in capsys.readouterr().err


def test_the_workflow_passes_every_switch_defaulting_to_off():
    text = (Path(__file__).resolve().parents[3] / ".github/workflows/pipeline-refresh.yml").read_text()
    for name, steps in (("LIVE_REFETCH", 1), ("NEW_FORMS", 2), ("STATUS_NULL_INGEST", 2), ("QUEUE_SCALING", 1)):
        assert text.count(f"NIGHTLY_{name}: ${{{{ vars.NIGHTLY_{name} || 'off' }}}}") == steps, name
