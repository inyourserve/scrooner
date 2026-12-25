"""PIPELINE-AUDIT-2026-12-25 row 14: a loader or writer fix must re-run the companies, so it must move their versions."""

import re
import shutil
from pathlib import Path

from scrooner_pipeline.orchestrator import versions
from scrooner_pipeline.orchestrator.cohort import Member
from scrooner_pipeline.orchestrator.store import versions_hash

REPO = Path(__file__).resolve().parents[3]
PKG = "pipeline/src/scrooner_pipeline"
EDITED = (
    f"{PKG}/mapper/structural_loader.py",
    f"{PKG}/mapper/cell_display_state.py",
    f"{PKG}/fsn_store/load.py",
    f"{PKG}/fsn_store/dim_note_rules.json",
    f"{PKG}/proof/rules.py",
)


class NoFilings:
    def execute(self, *a, **k):
        return self

    def fetchall(self):
        return []


def copy_sources(tmp_path: Path) -> Path:
    for d in ("mapper", "fsn_store", "proof"):
        shutil.copytree(REPO / PKG / d, tmp_path / PKG / d)
    return tmp_path


def served_hash(root: Path) -> str:
    m = Member(1, "AAA", 1, "0000000001")
    return versions_hash(versions.current(NoFilings(), [m], root)[m.cik])


def test_a_change_to_any_loader_or_writer_source_moves_the_company_versions(tmp_path):
    root = copy_sources(tmp_path)
    for rel in EDITED:
        before = served_hash(root)
        p = root / rel
        text = p.read_text()
        added = '{"x": 1}' if p.suffix == ".json" else "\n_A_LOADER_FIX = 1\n"
        p.write_text(text + added)
        assert served_hash(root) != before, rel


def test_a_comment_or_blank_line_reruns_nothing(tmp_path):
    root = copy_sources(tmp_path)
    before = served_hash(root)
    p = root / EDITED[0]
    p.write_text(p.read_text() + "\n\n# only a comment\n")
    assert served_hash(root) == before


def test_the_workflow_runs_on_a_push_to_every_tracked_source():
    """Push paths and the sweep's canary diff name every LOADER_SOURCES directory or file."""
    text = (REPO / ".github/workflows/pipeline-orchestrator.yml").read_text()
    push = text[text.index("\n  push:") : text.index("\n  workflow_dispatch:")]
    paths = re.findall(r'- "([^"]+)"', push)
    canary = next(ln for ln in text.splitlines() if "git diff --name-only" in ln)
    for pattern in versions.LOADER_SOURCES:
        source = pattern.split("/**")[0]
        assert any(source == p.removesuffix("/**") for p in paths), source
        dirs = [d.rstrip(')";') for d in canary.split()]
        assert any(d.startswith("pipeline/") and source.startswith(d) for d in dirs), (
            source
        )
