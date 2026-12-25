"""A push made with GITHUB_TOKEN starts no workflow, so the publishing job dispatches the judge (audit row 32).
The publish script's side (it sets `requests` only when it pushed request files) is in test_orchestrator.py."""

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"


def _jobs(text):
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def test_the_orchestrator_publish_dispatches_the_judge():
    publish = _jobs((WORKFLOWS / "pipeline-orchestrator.yml").read_text())["publish"]
    assert "actions: write" in publish and "gh workflow run display-certify-auto.yml" in publish
    assert "if: steps.pub.outputs.requests != ''" in publish and "id: pub" in publish
    auto = (WORKFLOWS / "display-certify-auto.yml").read_text()
    assert "  workflow_dispatch:\n" in auto and 'BASE="$INPUT_BASE"' in auto
    assert "github.event_name == 'workflow_dispatch'" in _jobs(auto)["trigger"]
