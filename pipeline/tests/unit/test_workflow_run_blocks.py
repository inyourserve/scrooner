"""Workflow mistakes that kept scheduled jobs red (2026-12-26)."""

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def folded_runs(text: str) -> list[int]:
    """Lines (1-based) of a one-line `run:` continued on the next line without `|`: YAML folds both into one command."""
    lines, bad = text.splitlines(), []
    for i, line in enumerate(lines[:-1]):
        m = re.match(r"^(\s*(?:- )?)run: (?![|>])\S", line)
        if m and lines[i + 1].strip():
            after = lines[i + 1]
            if len(after) - len(after.lstrip()) > len(m.group(1)):
                bad.append(i + 1)
    return bad


@pytest.mark.unit
def test_folded_run_is_found():
    assert folded_runs("    - run: a > out\n        cat out\n    - run: b\n") == [1]
    assert folded_runs("      run: |\n        a\n        b\n      if: x\n") == []


@pytest.mark.unit
def test_no_workflow_folds_two_commands_into_one():
    bad = {f.name: n for f in sorted(WORKFLOWS.glob("*.yml")) if (n := folded_runs(f.read_text()))}
    assert bad == {}


@pytest.mark.unit
def test_hourly_coverage_export_does_not_build_quarter_cells_it_discards():
    text = (WORKFLOWS / "top100-coverage-hourly.yml").read_text()
    assert re.search(r"run: .*top100_coverage\.py .*--no-quarters", text)
    assert "top100-coverage-quarters" not in text  # if quarters are ever published here, build them again
