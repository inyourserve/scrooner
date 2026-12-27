"""The universe grows past 5,000 rows (a regeneration gives 5,283): every reader of a rank takes its upper bound from the
list (cohort.rank_bound), so no row is rejected, left out of the sweep or counted as unranked."""

import csv
import os
import re
import subprocess
from pathlib import Path

import pytest
from scrooner_pipeline.certification import cert_state
from scrooner_pipeline.certification import population_audit as pa
from scrooner_pipeline.orchestrator import cohort

SIZE = 5283
WORKFLOWS = Path(__file__).parents[3] / ".github/workflows"


@pytest.fixture
def universe(tmp_path, monkeypatch):
    path = tmp_path / cohort.SUMMARY
    path.parent.mkdir(parents=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "company_id", "cik", "ticker", "excluded"])
        w.writerows([i, i, str(i).zfill(10), f"T{i}", ""] for i in range(1, SIZE + 1))
    monkeypatch.setenv("TOP100_RANK_SOURCE", str(path))
    return tmp_path


class Companies:
    """core.company for cohort.resolve; it may ask nothing else."""

    def execute(self, sql, params=None):
        assert "from core.company" in sql, sql
        self.rows = [(i, str(i).zfill(10)) for i in params[0]]
        return self

    def fetchall(self):
        return self.rows


def test_parse_ranks_handles_a_list_above_5000_rows(universe):
    assert cohort.rank_bound() == SIZE
    assert cohort.parse_ranks(f"1-{SIZE}") == (1, SIZE)
    assert cohort.parse_ranks(f"5001-{SIZE}") == (5001, SIZE)
    assert cohort.parse_ranks("all") == (1, SIZE)
    with pytest.raises(ValueError, match=f"<= {SIZE}"):
        cohort.parse_ranks(f"1-{SIZE + 1}")


def test_the_bound_is_read_from_the_root_it_is_given(universe, monkeypatch):
    monkeypatch.delenv("TOP100_RANK_SOURCE")
    assert cohort.parse_ranks("all", universe) == (1, SIZE)
    assert [
        m.rank for m in cohort.resolve(Companies(), f"{SIZE}-{SIZE}", universe)
    ] == [SIZE]


def test_certification_count_counts_every_row(universe, monkeypatch):
    monkeypatch.setattr(cohort, "launch_members", lambda conn, members: members)
    monkeypatch.setattr(cert_state, "company_states", lambda conn, ids, registry: {})
    assert cohort.certification_count(Companies(), universe)["launch"] == SIZE


def _env_default(name: str, key: str) -> str:
    """The value a scheduled or push run gives `key`: the literal fallback of the workflow expression."""
    text = (WORKFLOWS / name).read_text()
    line = re.search(rf"^  {key}: (.*)$", text, re.MULTILINE).group(1)
    return re.search(r"!= 'workflow_dispatch' && '([^']+)'", line).group(1)


def _ranks_check(name: str, ranks: str) -> int:
    """The workflow's own shell check of the ranks input, run in bash."""
    text = (WORKFLOWS / name).read_text()
    line = next(ln for ln in text.splitlines() if '"$RANKS" | grep -Eq' in ln)
    return subprocess.run(
        ["bash", "-c", line.strip()], env={**os.environ, "RANKS": ranks}
    ).returncode


def test_scheduled_sweep_plans_every_row(universe):
    ranks = _env_default("pipeline-orchestrator.yml", "RANKS")
    assert _ranks_check("pipeline-orchestrator.yml", ranks) == 0
    members = cohort.resolve(Companies(), ranks)
    assert len(members) == SIZE and members[-1].rank == SIZE
    # the full plan moves the rule-change base only for the value the schedule passes
    assert (
        f'[ "$RANKS" = "{ranks}" ]'
        in (WORKFLOWS / "pipeline-orchestrator.yml").read_text()
    )


def test_the_full_list_keeps_one_stored_scope_name():
    """The watermark and rank_change rows of the full sweep stay where the 1-5000 sweep wrote them."""
    assert cohort.scope_name("all") == "1-5000"
    assert cohort.scope_name("101-1000") == "101-1000"


def test_reprove_ranks_input_takes_ranks_above_5000(universe):
    for ranks in (f"5001-{SIZE}", "all"):
        assert _ranks_check("pipeline-orchestrator-reprove.yml", ranks) == 0
    assert len(cohort.resolve(Companies(), f"5001-{SIZE}")) == SIZE - 5000


def test_population_audit_ranks_every_row(universe):
    assert pa.rank_band(SIZE) == pa.rank_band(1001) == f"r1001-{SIZE}"
    assert pa.rank_band(SIZE + 1) == pa.rank_band(None) == pa.UNRANKED
    ranks = {cid: r for r, _t, cid in cohort.summary_members()}
    frame = pa.build_frame([(SIZE, "revenue", "2025-12-31", "FY", "")], ranks, {})
    assert frame[0].band == f"r1001-{SIZE}"


class Snapshot(Companies):
    """Companies, plus a screening snapshot that lists the excluded ones first by market cap."""

    def __init__(self, ids):
        self.ids = ids

    def execute(self, sql, params=None):
        if "from core.company" in sql:
            return super().execute(sql, params)
        self.rows = [(i, f"T{i}") for i in self.ids]
        return self


@pytest.mark.parametrize("ranks", ["all", f"1-{SIZE}", f"5001-{SIZE}"])
def test_resolve_never_fills_a_slot_left_by_excluded_tail_rows_with_an_excluded_company_from_the_snapshot(
    universe, ranks
):
    tail = range(SIZE - 2, SIZE + 1)
    path = universe / cohort.SUMMARY
    lines = path.read_text().splitlines()
    for i in tail:
        lines[i] = f"{i},{i},{i:010d},T{i},excluded:delisted_no_ticker: Form 15"
    path.write_text("\n".join(lines) + "\n")
    members = cohort.resolve(Snapshot(list(tail)), ranks)
    assert not {m.company_id for m in members} & set(tail)
    assert max(m.rank for m in members) == SIZE - 3  # the excluded ranks stay empty


def test_the_stored_scope_name_is_never_shown_by_the_workflows():
    for name in ("pipeline-orchestrator.yml", "pipeline-orchestrator-reprove.yml"):
        assert cohort.ALL_RANKS_SCOPE not in (WORKFLOWS / name).read_text(), name
